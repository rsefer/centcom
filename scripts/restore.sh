#!/bin/sh

# Restores a single archive produced by scripts/backup.sh into its Docker
# volume or host path. The target's existing contents are replaced.
#
# To rebuild a whole host from one backup, use `make restore-host` instead: it stops, restores,
# starts and verifies every service and runs the post-restore steps below.
#
# Usage: ./scripts/restore.sh <path/to/archive.tar.gz>
# A gzip-compressed archive downloaded with a .tar suffix is also supported.
# Example: ./scripts/restore.sh ~/centcom-backups/20260101-031500/opengym_data.tar.gz
#
# Note: opengym_data backups exclude uploaded media (uploads/), so restored
# instances will be missing progress photos.
#
# Volumes listed under `backup` in services.toml are accepted automatically; the
# bespoke ones (Pi-hole, Beszel, Caddy, FreshRSS, GoLink) are named below in this script.
#
# Stop the service that owns the data first, e.g.:
#   docker compose stop opengym-api   (for opengym_data)
#   docker compose stop pihole        (for pihole_data / pihole_dnsmasq)
#   docker compose stop vaultwarden   (for vaultwarden_data)
#   docker compose stop karakeep      (for karakeep_data)
#   docker compose stop doop doop-db  (for doop_data and doop_pg)
#   docker compose stop executor      (for executor_data)
#   docker compose stop nutrition nutrition-db  (for nutrition_data and nutrition_pg)
#
# karakeep_data: the backup leaves out queue.db (recreated on start) and the
# Meilisearch index (karakeep_meili is not backed up). After restoring, start
# Karakeep and rebuild search from Admin > Background Jobs > Reindex.
#
# pihole_data: after restoring, start pihole and run
#   docker compose exec pihole sh -c 'cp /etc/pihole/gravity-config.db /etc/pihole/gravity.db && chown pihole:pihole /etc/pihole/gravity.db && pihole -g'
# to restore adlists, rules, groups and clients and rebuild the blocklist.

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"

if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
	echo "Usage: $0 <path/to/archive.tar.gz>"
	exit 1
fi

ARCHIVE="$(CDPATH= cd -- "$(dirname -- "$1")" && pwd)/$(basename "$1")"
NAME="$(basename "$ARCHIVE")"
case "$NAME" in
	*.tar.gz) NAME="${NAME%.tar.gz}" ;;
	*.tar) NAME="${NAME%.tar}" ;;
	*) echo "Expected a .tar.gz or .tar backup archive" >&2; exit 1 ;;
esac

# Volumes of applications listed under `backup` in services.toml are restorable
# without being named here. Only the bespoke backups in scripts/backup.sh are.
if ! registry_volumes="$(python3 "$SCRIPT_DIR/services.py" backup-volumes)"; then
	echo "Could not read the backup volumes from services.toml" >&2
	exit 1
fi
in_registry() {
	for volume in $registry_volumes; do
		if [ "$volume" = "$1" ]; then
			return 0
		fi
	done
	return 1
}

case "$NAME" in
	pihole_data|pihole_dnsmasq|beszel_data|beszel_agent_data|caddy_data)
		TARGET="centcom_$NAME"
		TARGET_KIND="volume"
		;;
	freshrss_data)
		TARGET="$ROOT_DIR/data"
		TARGET_KIND="path"
		;;
	freshrss_extensions)
		TARGET="$ROOT_DIR/extensions"
		TARGET_KIND="path"
		;;
	golink_data)
		TARGET="/opt/golink/data"
		TARGET_KIND="path"
		;;
	*)
		if in_registry "$NAME"; then
			TARGET="centcom_$NAME"
			TARGET_KIND="volume"
		else
			echo "Unknown archive '$NAME'; cannot determine restore target"
			exit 1
		fi
		;;
esac

# Replacing files under a running service corrupts its data.
if [ "$TARGET_KIND" = "volume" ]; then
	in_use="$(docker ps --filter "volume=$TARGET" --format '{{.Names}}')"
else
	# The volume filter does not match the host side of a bind mount.
	running="$(docker ps -q)"
	mounts=""
	if [ -n "$running" ]; then
		mounts="$(docker inspect --format '{{$name := .Name}}{{range .Mounts}}{{$name}}|{{.Source}}{{println}}{{end}}' $running)"
	fi
	in_use="$(printf '%s\n' "$mounts" | awk -F '|' -v target="$TARGET" '$2 == target { sub("^/", "", $1); print $1 }')"
fi
if [ -n "$in_use" ]; then
	echo "'$TARGET' is in use; stop these containers first:" $in_use >&2
	exit 1
fi

echo "This will REPLACE all contents of $TARGET_KIND '$TARGET'"
printf "Type 'yes' to continue: "
read -r answer
if [ "$answer" != "yes" ]; then
	echo "Aborted"
	exit 1
fi

echo "Validating and staging $NAME"
STAGING="$(docker volume create)"
cleanup() {
	docker volume rm "$STAGING" >/dev/null
}
trap cleanup EXIT

if ! docker run --rm \
	-v "$STAGING":/staging \
	-v "$(dirname "$ARCHIVE")":/backup:ro \
	alpine sh -c 'gzip -t "$1" && tar xzf "$1" -C /staging' \
	sh "/backup/$(basename "$ARCHIVE")"; then
	echo "Archive validation or staging failed; target was not changed" >&2
	exit 1
fi

if [ "$TARGET_KIND" = "path" ]; then
	mkdir -p "$TARGET"
fi

docker run --rm \
	-v "$TARGET":/target \
	-v "$STAGING":/staging:ro \
	alpine sh -c 'find /target -mindepth 1 -delete && cp -a /staging/. /target/'

echo "Restored $NAME to $TARGET"
echo "Start the owning service again, e.g.: docker compose up -d"
