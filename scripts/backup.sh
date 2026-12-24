#!/bin/sh

# Backs up all CENTCOM persistent data to a timestamped directory, prunes old
# backups, and optionally syncs the new backup to S3. If some parts fail, the
# parts that succeeded are still synced (with an INCOMPLETE marker) and the run
# fails.
#
# Configuration (via .env or environment):
#   BACKUP_ROOT       Local backup destination (default: ~/centcom-backups)
#   BACKUP_RETENTION  Days to retain local backups (default: 100)
#   BACKUP_S3_BUCKET  S3 bucket name; S3 sync is skipped when unset
#   BACKUP_S3_PREFIX  Key prefix inside the bucket (default: centcom)
#   BACKUP_AGE_RECIPIENT  age public key(s), age1..., separated by commas or spaces.
#                         When set, the S3 and replica copies are encrypted
#                         (name.tar.gz.age); local copies stay plain. Restores and
#                         drills need BACKUP_AGE_IDENTITY. See docs/backups.md.
#   BACKUP_REPLICA_HOST  SSH target (e.g. northcom.local) that also receives each
#                        backup, so a copy survives losing this host's disk; copying
#                        is skipped when unset. Needs key-based SSH from this host.
#   BACKUP_REPLICA_DIR   Directory on that host (default: centcom-backups-replica/<this
#                        host>, relative to its home); retention matches BACKUP_RETENTION
#
# A failed backup emails DNS_ALERT_TO (see scripts/alerts.py), and a successful
# one records the time in $BACKUP_ROOT/.last-success for scripts/alert-watch.py.

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$ROOT_DIR"

# .env may contain values with spaces (e.g. SSH keys), which are not
# shell-safe, so extract only the backup settings instead of sourcing it.
env_get() {
	grep "^$1=" .env 2>/dev/null | head -n 1 | cut -d= -f2-
}

if [ -f .env ]; then
	BACKUP_ROOT="${BACKUP_ROOT:-$(env_get BACKUP_ROOT)}"
	BACKUP_RETENTION="${BACKUP_RETENTION:-$(env_get BACKUP_RETENTION)}"
	BACKUP_S3_BUCKET="${BACKUP_S3_BUCKET:-$(env_get BACKUP_S3_BUCKET)}"
	BACKUP_S3_PREFIX="${BACKUP_S3_PREFIX:-$(env_get BACKUP_S3_PREFIX)}"
	BACKUP_REPLICA_HOST="${BACKUP_REPLICA_HOST:-$(env_get BACKUP_REPLICA_HOST)}"
	BACKUP_REPLICA_DIR="${BACKUP_REPLICA_DIR:-$(env_get BACKUP_REPLICA_DIR)}"
	BACKUP_AGE_RECIPIENT="${BACKUP_AGE_RECIPIENT:-$(env_get BACKUP_AGE_RECIPIENT)}"
	# The aws-cli container gets its own credentials only, not the rest of .env.
	for key in AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_REGION; do
		value="$(env_get "$key")"
		[ -z "$value" ] || export "$key=$value"
	done
fi

# Alerting must never change the backup's own result.
notify_failure() {
	python3 "$SCRIPT_DIR/alerts.py" "[centcom] backup FAILED on $(hostname -s)" <<ALERT || true
The backup on $(hostname -s) exited with status $1 at $(date '+%F %T').
Failed parts:${failures:- (none recorded; see the log)}

Last lines of ~/centcom/backup.log:
$(tail -n 30 "$ROOT_DIR/backup.log" 2>/dev/null)
ALERT
}

# Stopped services are restarted even if the script fails; a failure is reported.
on_exit() {
	status=$?
	if type restart_services >/dev/null 2>&1; then
		restart_services || true
	fi
	if [ -n "${encrypted_root:-}" ]; then
		rm -rf "$encrypted_root"
	fi
	if [ "$status" -ne 0 ]; then
		notify_failure "$status"
	fi
	exit "$status"
}
trap on_exit EXIT

BACKUP_ROOT="${BACKUP_ROOT:-$HOME/centcom-backups}"
BACKUP_RETENTION="${BACKUP_RETENTION:-100}"
case "$BACKUP_RETENTION" in
	0*|*[!0-9]*)
		echo "BACKUP_RETENTION must be a positive whole number of days" >&2
		exit 1
		;;
esac
services="$(docker compose config --services)"
has_service() {
	printf '%s\n' "$services" | grep -Fxq "$1"
}
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="$BACKUP_ROOT/$TIMESTAMP"

failures=""

# Archives a mount (named volume or host path) using a throwaway container so
# no archive tooling or read permissions are needed on the host. Extra
# arguments are passed to tar (e.g. --exclude patterns).
archive_mount() {
	name="$1"
	source="$2"
	shift 2

	echo "Backing up $name"
	case "$source" in
		/*)
			if [ ! -d "$source" ]; then
				echo "✗ Missing directory for $name: $source" >&2
				failures="$failures $name"
				return 0
			fi
			;;
		*)
			if ! docker volume inspect "$source" >/dev/null 2>&1; then
				echo "✗ Missing or inaccessible volume for $name: $source" >&2
				failures="$failures $name"
				return 0
			fi
			;;
	esac
	if docker run --rm -v "$source":/source:ro -v "$BACKUP_DIR":/backup alpine \
		tar czf "/backup/$name.tar.gz" -C /source "$@" .; then
		return 0
	fi

	echo "✗ Failed to back up $name"
	failures="$failures $name"
	return 0
}

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_ROOT" "$BACKUP_DIR"

# Some services are stopped briefly so their sqlite databases are archived
# consistently; all stopped services are restarted even if the script fails.
stopped_services=""

stop_service() {
	running="$(docker compose ps -q --status running "$1")"
	if [ -n "$running" ]; then
		echo "Stopping $1 for a consistent backup"
		docker compose stop "$1"
		stopped_services="$stopped_services $1"
	fi
}

restart_services() {
	for svc in $stopped_services; do
		echo "Restarting $svc"
		docker compose start "$svc"
	done
	stopped_services=""
}

# Applications whose data is plain volumes (openGym, openNutrition, Karakeep, Doop, Executor,
# Vaultwarden, and any added later) are listed under `backup` in services.toml: which
# Compose services own the data, whether to stop them for a consistent copy, which
# volumes to archive and what to leave out. The plan is one line per application:
# stop flag, services, then volume[=exclude,exclude] entries, separated by tabs.
# The backup runs only on a host that runs the first service. Services are restarted
# after each application, and again on exit if the script dies in between.
if ! backup_plan="$(python3 "$SCRIPT_DIR/services.py" backups)"; then
	echo "✗ Could not read the backup plan from services.toml" >&2
	exit 1
fi
tab="$(printf '\t')"
while IFS="$tab" read -r stop svcs vols; do
	[ -n "$svcs" ] || continue
	gate="${svcs%% *}"
	has_service "$gate" || continue
	if [ "$stop" = 1 ]; then
		for svc in $svcs; do
			stop_service "$svc"
		done
	fi
	for vol in $vols; do
		name="${vol%%=*}"
		# Patterns can contain *, so turn globbing off while building the tar arguments.
		set -f
		set --
		case "$vol" in
			*=*)
				for pattern in $(printf '%s' "${vol#*=}" | tr ',' ' '); do
					set -- "$@" --exclude "$pattern"
				done
				;;
		esac
		set +f
		archive_mount "$name" "centcom_$name" "$@"
	done
	restart_services
done <<EOF
$backup_plan
EOF

# Remaining named volumes (live archives; their sqlite data is low-write).
# Pi-hole: query history (pihole-FTL.db) and the compiled blocklist are
# excluded. gravity.db also holds adlists, allow/deny rules, groups and clients
# (not rebuildable), so a consistent config-only copy (gravity-config.db: live
# DB via sqlite .backup with the gravity/antigravity tables emptied) is made
# first and archived alongside pihole.toml and Pi-hole's config_backups/.
# gravity_backups/ is excluded: it rotates hourly and fills with whatever state
# gravity last ran against.
if has_service pihole; then
pihole_cfg=/etc/pihole/gravity-config.db
if docker compose exec -T pihole sh -c "rm -f $pihole_cfg && pihole-FTL sqlite3 /etc/pihole/gravity.db \".backup $pihole_cfg\" && pihole-FTL sqlite3 $pihole_cfg 'delete from gravity; delete from antigravity; vacuum;'"; then
	adlists="$(docker compose exec -T pihole pihole-FTL sqlite3 -readonly $pihole_cfg 'select count(*) from adlist;' | tr -d '\r')"
	count_file="$BACKUP_ROOT/.pihole-adlist-count"
	previous="$(cat "$count_file" 2>/dev/null || echo 0)"
	echo "Pi-hole adlists: $adlists (previous backup: $previous)"
	if [ "${adlists:-0}" -lt "$previous" ]; then
		echo "✗ Pi-hole adlist count dropped from $previous to $adlists" >&2
		failures="$failures pihole_adlists"
	fi
	echo "$adlists" >"$count_file"
else
	echo "✗ Failed to create Pi-hole gravity-config.db" >&2
	failures="$failures pihole_gravity_config"
fi
archive_mount pihole_data centcom_pihole_data \
	--exclude './gravity.db' \
	--exclude './gravity_old.db' \
	--exclude './gravity_backups' \
	--exclude './pihole-FTL.db' \
	--exclude './pihole-FTL.db-wal' \
	--exclude './pihole-FTL.db-shm' \
	--exclude './listsCache' \
	--exclude './listsCache/*'
archive_mount pihole_dnsmasq centcom_pihole_dnsmasq
fi

# Beszel: historical metrics (system_stats, container_stats) are excluded by
# pruning a working copy of the PocketBase database. Monitor definitions
# (systems), users, alert config, and the hub's SSH key are kept. The hub is
# stopped briefly for a consistent copy.
if has_service beszel; then
stop_service beszel
echo "Backing up beszel_data"
if ! docker volume inspect centcom_beszel_data >/dev/null 2>&1; then
	echo "✗ Missing or inaccessible volume for beszel_data" >&2
	failures="$failures beszel_data"
elif ! docker run --rm -v centcom_beszel_data:/source:ro -v "$BACKUP_DIR":/backup alpine sh -c '
	apk add --no-cache sqlite >/dev/null &&
	cp -a /source /work &&
	sqlite3 /work/data.db "DELETE FROM system_stats; DELETE FROM container_stats; VACUUM;" &&
	rm -f /work/data.db-wal /work/data.db-shm &&
	tar czf /backup/beszel_data.tar.gz -C /work .
'; then
	echo "✗ Failed to back up beszel_data"
	failures="$failures beszel_data"
fi
restart_services

fi
if has_service beszel-agent; then
	archive_mount beszel_agent_data centcom_beszel_agent_data
fi
if has_service caddy; then
archive_mount caddy_data centcom_caddy_data
fi

# Host-path data.
# FreshRSS: saved feed items are excluded (users/*/db.sqlite, cache, favicons).
# Feeds, categories, and per-feed settings are captured by exporting OPML into
# the data dir first; config.php files are included as-is.
if has_service rss; then
	if [ -z "$(docker compose ps -q --status running rss)" ]; then
		echo "✗ FreshRSS is not running; cannot export OPML" >&2
		failures="$failures freshrss-opml"
	else
		echo "Exporting FreshRSS OPML"
		if ! docker compose exec -T rss sh -c '
			set -e
			cd /var/www/FreshRSS
			users="$(./cli/list-users.php)"
			for u in $users; do
				tmp="data/.opml-$u.xml.tmp"
				if ./cli/export-opml-for-user.php --user "$u" > "$tmp" && [ -s "$tmp" ]; then
					mv "$tmp" "data/opml-$u.xml"
				else
					rm -f "$tmp"
					exit 1
				fi
			done
		'; then
			echo "✗ Failed to export FreshRSS OPML" >&2
			failures="$failures freshrss-opml"
		fi
	fi
	archive_mount freshrss_data "$ROOT_DIR/data" \
		--exclude './cache' \
		--exclude './favicons' \
		--exclude './users/*/db.sqlite'
	archive_mount freshrss_extensions "$ROOT_DIR/extensions"
fi
if has_service golink; then
	archive_mount golink_data /opt/golink/data
fi


echo "Backup written to $BACKUP_DIR"

# A failed part must not keep the parts that succeeded off-site (the archives are
# independent files), so the sync below still runs. INCOMPLETE marks the
# timestamp as partial, and the run still fails: older backups are not pruned
# and no success is recorded.
if [ -n "$failures" ]; then
	printf 'Incomplete backup; failed parts:%s\n' "$failures" > "$BACKUP_DIR/INCOMPLETE"
	echo "Backup incomplete:$failures; syncing what succeeded, not pruning older backups" >&2
fi

# What leaves this host: the backup directory itself, or an encrypted copy of it
# when BACKUP_AGE_RECIPIENT is set. Nothing is sent if encrypting fails.
upload_dir="$BACKUP_DIR"
if [ -n "${BACKUP_S3_BUCKET:-}${BACKUP_REPLICA_HOST:-}" ]; then
	if [ -z "${BACKUP_AGE_RECIPIENT:-}" ]; then
		echo "Warning: BACKUP_AGE_RECIPIENT is not set; off-site copies are not encrypted"
	else
		encrypted_root="$BACKUP_ROOT/.encrypted-$TIMESTAMP"
		mkdir -p "$encrypted_root/$TIMESTAMP"
		echo "Encrypting the off-site copy"
		if docker run --rm -e "RECIPIENTS=$(printf '%s' "$BACKUP_AGE_RECIPIENT" | tr ',' ' ')" \
			-v "$BACKUP_DIR":/in:ro -v "$encrypted_root/$TIMESTAMP":/out alpine sh -c '
			set -eu
			apk add --no-cache age >/dev/null
			args=""
			for recipient in $RECIPIENTS; do args="$args -r $recipient"; done
			for file in /in/*.tar.gz; do
				[ -e "$file" ] || continue
				age $args -o "/out/${file##*/}.age" "$file"
				chmod 644 "/out/${file##*/}.age"
			done
			[ ! -f /in/INCOMPLETE ] || cp /in/INCOMPLETE /out/
		'; then
			upload_dir="$encrypted_root/$TIMESTAMP"
		else
			echo "✗ Encryption failed; nothing was sent off this host" >&2
			failures="$failures encrypt"
			upload_dir=""
		fi
	fi
fi

# Sync the new backup to S3 using the stack's existing AWS credentials.
if [ -n "${BACKUP_S3_BUCKET:-}" ] && [ -n "$upload_dir" ]; then
	BACKUP_S3_PREFIX="${BACKUP_S3_PREFIX:-centcom}"
	host="$(hostname -s)"
	case "$host" in
		''|*[!a-zA-Z0-9._-]*)
			echo "Invalid hostname for the backup prefix" >&2
			exit 1
			;;
	esac
	BACKUP_S3_PREFIX="${BACKUP_S3_PREFIX%/}/$host"
	echo "Syncing to s3://$BACKUP_S3_BUCKET/$BACKUP_S3_PREFIX/$TIMESTAMP/"
	if ! docker run --rm -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_REGION \
		-v "$upload_dir":/backup:ro amazon/aws-cli:2.27.49 \
		s3 sync /backup "s3://$BACKUP_S3_BUCKET/$BACKUP_S3_PREFIX/$TIMESTAMP/" --no-progress; then
		echo "✗ S3 sync failed"
		failures="$failures s3-sync"
	fi
elif [ -z "${BACKUP_S3_BUCKET:-}" ]; then
	echo "BACKUP_S3_BUCKET is not set; skipping S3 sync"
fi

# Copy the new backup to another host so one dead disk does not take the backups
# with it. A tar stream over SSH needs nothing but sh and tar on the other end; the
# copy lands in a staging directory and is moved into place only when complete.
if [ -n "${BACKUP_REPLICA_HOST:-}" ] && [ -n "$upload_dir" ]; then
	replica_dir="${BACKUP_REPLICA_DIR:-centcom-backups-replica/$(hostname -s)}"
	case "$BACKUP_REPLICA_HOST$replica_dir" in
		*[!a-zA-Z0-9._@/-]*)
			echo "✗ BACKUP_REPLICA_HOST and BACKUP_REPLICA_DIR may only contain letters, digits and ._@/-" >&2
			failures="$failures replica"
			replica_dir=""
			;;
	esac
	case "$BACKUP_REPLICA_HOST" in
		-*) echo "✗ BACKUP_REPLICA_HOST must not start with -" >&2; failures="$failures replica"; replica_dir="" ;;
	esac
	if [ -n "$replica_dir" ]; then
		case "$replica_dir" in
			/*) replica_base="$replica_dir" ;;
			*) replica_base="\$HOME/$replica_dir" ;;
		esac
		# As locally, older copies are pruned only when nothing has failed.
		replica_prune=":"
		if [ -z "$failures" ]; then
			replica_prune="find \"\$d\" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*-[0-9]*' -mtime +$((BACKUP_RETENTION - 1)) -exec rm -rf -- {} +"
		fi
		echo "Copying to $BACKUP_REPLICA_HOST:$replica_dir/$TIMESTAMP/"
		if ! tar -C "$(dirname "$upload_dir")" -cf - "$TIMESTAMP" | ssh -o BatchMode=yes -o ConnectTimeout=10 \
			"$BACKUP_REPLICA_HOST" "set -eu; d=\"$replica_base\"; mkdir -p \"\$d\"; chmod 700 \"\$d\"; \
rm -rf \"\$d/.incoming\"; mkdir \"\$d/.incoming\"; tar -C \"\$d/.incoming\" -xf -; \
rm -rf \"\$d/$TIMESTAMP\"; mv \"\$d/.incoming/$TIMESTAMP\" \"\$d/$TIMESTAMP\"; rmdir \"\$d/.incoming\"; \
$replica_prune"; then
			echo "✗ Copy to $BACKUP_REPLICA_HOST failed" >&2
			failures="$failures replica"
		fi
	fi
fi

if [ -n "$failures" ]; then
	echo "Backup completed with failures:$failures"
	exit 1
fi

# Prune timestamped backup directories after their retention period.
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d \
	-name '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]' \
	-mtime "+$((BACKUP_RETENTION - 1))" -exec rm -rf -- {} +

offsite=false
if [ -n "${BACKUP_S3_BUCKET:-}" ]; then
	offsite=true
fi
docker run --rm -v centcom_status_data:/status alpine sh -c '
	printf "{\"last_success\":\"%s\",\"offsite\":%s}\n" "$1" "$2" > /status/last-backup.tmp &&
	mv /status/last-backup.tmp /status/last-backup.json
' sh "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$offsite"

date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_ROOT/.last-success"

echo "Backup completed successfully"
