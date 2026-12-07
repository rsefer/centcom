#!/bin/sh

set -eu

TARGET_HOST="${1:-all}"
TARGET_BRANCH="${2:-main}"

# Usage: remote-deploy.sh [host|all] [branch]
#
# Prints one line per step. The full output of every step goes to
# $DEPLOY_LOG (default: ${TMPDIR:-/tmp}/centcom-deploy.log, replaced on each run),
# and a failing step prints the end of its output. VERBOSE=1 streams everything.

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$(dirname "$SCRIPT_DIR")"

LOG="${DEPLOY_LOG:-${TMPDIR:-/tmp}/centcom-deploy.log}"
OUT="$(mktemp)"
PREFLIGHT_DIR="$(mktemp -d)"
. "$SCRIPT_DIR/ssh-mux.sh"
trap 'rm -f "$OUT" "$OUT.rc"; rm -rf "$PREFLIGHT_DIR"; ssh_mux_close' EXIT
: > "$LOG"
STARTED="$(date +%s)"

# run LABEL COMMAND...: run a step with its output captured in $OUT and $LOG,
# or streamed with VERBOSE=1. Sets RUN_STATUS; never aborts the script itself.
run() {
	label="$1"
	shift
	printf '\n== %s\n' "$label" >> "$LOG"
	if [ -n "${VERBOSE:-}" ]; then
		echo "== $label"
		{ rc=0; "$@" || rc=$?; echo "$rc" > "$OUT.rc"; } 2>&1 | tee "$OUT"
	else
		{ rc=0; "$@" || rc=$?; echo "$rc" > "$OUT.rc"; } > "$OUT" 2>&1
	fi
	cat "$OUT" >> "$LOG"
	RUN_STATUS="$(cat "$OUT.rc")"
}

# fail LABEL: report a failed step (the end of its output, unless it was already
# streamed) and stop with that step's status.
fail() {
	printf '\n✗ %s failed\n' "$1" >&2
	[ -n "${VERBOSE:-}" ] || grep -v '^centcom-deployed ' "$OUT" | tail -n 40 >&2
	echo "Full output: $LOG" >&2
	exit "$RUN_STATUS"
}

elapsed() {
	seconds=$(( $(date +%s) - $1 ))
	if [ "$seconds" -ge 60 ]; then
		printf '%dm%02ds' $((seconds / 60)) $((seconds % 60))
	else
		printf '%ds' "$seconds"
	fi
}

case "$TARGET_BRANCH" in
	''|*[!a-zA-Z0-9._/-]*|-*)
		echo "Invalid branch: $TARGET_BRANCH" >&2
		exit 1
		;;
esac
git check-ref-format --branch "$TARGET_BRANCH" >/dev/null
git fetch --quiet origin "$TARGET_BRANCH"
TARGET_COMMIT="$(git rev-parse --verify 'FETCH_HEAD^{commit}')"

if [ "$(git branch --show-current)" = "$TARGET_BRANCH" ] &&
	! git merge-base --is-ancestor HEAD "$TARGET_COMMIT"; then
	echo "Local $TARGET_BRANCH has commits not on GitHub; push them before deploying." >&2
	exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=normal)" ]; then
	echo "Local uncommitted changes will not be deployed."
fi

if [ "$TARGET_HOST" = all ]; then
	HOSTS="$(git ls-tree --name-only "$TARGET_COMMIT" |
		sed -n 's/^docker-compose\.\([a-z0-9][a-z0-9-]*\)\.yml$/\1/p')"
	if [ -z "$HOSTS" ]; then
		echo "No host Compose files found in the published commit." >&2
		exit 1
	fi
else
	case "$TARGET_HOST" in
		''|*[!a-zA-Z0-9.-]*|-*)
			echo "Invalid host: $TARGET_HOST" >&2
			exit 1
			;;
	esac
	HOSTS="$TARGET_HOST"
fi

connect() {
	host="$1"
	shift
	if [ "$TARGET_HOST" = all ]; then
		ssh $SSH_OPTS -o BatchMode=yes -o ConnectTimeout=10 \
			-o "HostName=$host" -o "HostKeyAlias=$host.local" "$host.local" "$@"
	else
		ssh $SSH_OPTS -o BatchMode=yes -o ConnectTimeout=10 "$host" "$@"
	fi
}

# preflight HOST: the checks that must pass before any host changes.
preflight() {
	host="$1"
	expected_host="-"
	if [ "$TARGET_HOST" = all ]; then
		expected_host="$host"
	fi
	connect "$host" sh -s -- "$TARGET_BRANCH" "$TARGET_COMMIT" "$expected_host" "${SKIP_ENV_CHECK:-}" <<'REMOTE'
	set -eu
	cd ~/centcom
	if [ "$3" != "-" ] &&
		{ [ ! -L compose.yaml ] || [ "$(readlink compose.yaml)" != "docker-compose.$3.yml" ]; }; then
		echo "Refusing deploy: compose.yaml does not select $3" >&2
		exit 1
	fi
	if [ "$(git branch --show-current)" != "$1" ]; then
		echo "Refusing deploy: expected branch $1" >&2
		exit 1
	fi
	if [ -n "$(git status --porcelain --untracked-files=normal)" ]; then
		echo "Refusing deploy: remote working tree has uncommitted changes" >&2
		exit 1
	fi
	git fetch --quiet origin "$1"
	if [ "$(git rev-parse 'FETCH_HEAD^{commit}')" != "$2" ]; then
		echo "Refusing deploy: GitHub branch changed during preflight" >&2
		exit 1
	fi
	if ! git merge-base --is-ancestor HEAD "$2"; then
		echo "Refusing deploy: remote branch cannot fast-forward" >&2
		exit 1
	fi
	if ! systemctl is-active --quiet cron; then
		echo "Refusing deploy: cron service is not active" >&2
		exit 1
	fi
	# A key the new commit adds to .env.sample (including a renamed one) must
	# exist in this host's .env; a blank value is enough for optional settings.
	# Checking now stops the deploy before any host changes.
	# ssh joins its arguments into one string, so an empty $4 arrives unset.
	if [ -z "${4:-}" ]; then
		keys='s/^\([A-Z][A-Z0-9_]*\)=.*/\1/p'
		old_keys="$(git show HEAD:.env.sample 2>/dev/null | sed -n "$keys")"
		missing=""
		for key in $(git show "$2:.env.sample" 2>/dev/null | sed -n "$keys"); do
			printf '%s\n' "$old_keys" | grep -qx "$key" && continue
			grep -q "^$key=" .env 2>/dev/null || missing="$missing $key"
		done
		if [ -n "$missing" ]; then
			echo "Refusing deploy: ~/centcom/.env is missing keys this commit adds to .env.sample:$missing" >&2
			echo "Add them (blank is fine for optional settings), or set SKIP_ENV_CHECK=1." >&2
			exit 1
		fi
	fi
REMOTE
}

echo "Deploying $(git log -1 --format='%h %s' "$TARGET_COMMIT") to $(echo $HOSTS | sed 's/ /, /g')"
# Preflight is read-only, so every host is checked at once; results are then
# reported in host order and the first failure stops the deploy.
for host in $HOSTS; do
	{ rc=0; preflight "$host" > "$PREFLIGHT_DIR/$host.out" 2>&1 || rc=$?; echo "$rc" > "$PREFLIGHT_DIR/$host.rc"; } &
done
wait
for host in $HOSTS; do
	printf '\n== preflight %s\n' "$host" >> "$LOG"
	cat "$PREFLIGHT_DIR/$host.out" >> "$LOG"
	[ -z "${VERBOSE:-}" ] || { echo "== preflight $host"; cat "$PREFLIGHT_DIR/$host.out"; }
	RUN_STATUS="$(cat "$PREFLIGHT_DIR/$host.rc")"
	if [ "$RUN_STATUS" -ne 0 ]; then
		cp "$PREFLIGHT_DIR/$host.out" "$OUT"
		fail "Preflight on $host"
	fi
done
echo "  preflight  ✓ all hosts ready"

backup_host() {
	connect "$1" sh -s <<'REMOTE'
	set -eu
	cd ~/centcom
	./scripts/backup.sh
REMOTE
}

# Optional snapshot of every host before any of them changes (make deploy BACKUP=1).
# A failed backup stops the deploy while all hosts are still untouched.
if [ -n "${DEPLOY_BACKUP:-}" ]; then
	for host in $HOSTS; do
		printf '  %-10s ' "backup $host"
		step_start="$(date +%s)"
		run "backup $host" backup_host "$host"
		[ "$RUN_STATUS" -eq 0 ] || fail "Backup of $host"
		echo "✓ ($(elapsed "$step_start"))"
	done
fi

deploy_host() {
	connect "$1" sh -s -- "$TARGET_COMMIT" <<'REMOTE'
	set -eu
	cd ~/centcom
	if [ -n "$(git status --porcelain --untracked-files=normal)" ]; then
		echo "Refusing deploy: remote working tree changed after preflight" >&2
		exit 1
	fi
	# Remember where this host was so `make rollback` can return to it. A ref
	# keeps the working tree clean and is only moved when HEAD changes.
	before="$(git rev-parse HEAD)"
	git merge --ff-only "$1"
	if [ "$(git rev-parse HEAD)" != "$before" ]; then
		git update-ref refs/centcom/previous-deploy "$before"
	fi
	echo "centcom-deployed $(git rev-parse --short "$before") $(git rev-parse --short HEAD)"
	./scripts/setup-cron.sh
	./scripts/reload.sh
REMOTE
}

for host in $HOSTS; do
	printf '  %-10s ' "$host"
	step_start="$(date +%s)"
	run "deploy $host" deploy_host "$host"
	[ "$RUN_STATUS" -eq 0 ] || fail "Deploy of $host"
	versions="$(sed -n 's/^centcom-deployed //p' "$OUT")"
	before="${versions% *}"
	after="${versions#* }"
	if [ "$before" = "$after" ]; then
		note="at $after, services refreshed"
	else
		note="$before → $after"
	fi
	echo "✓ $note ($(elapsed "$step_start"))"
	# Warnings do not fail a deploy but should not be buried in the log.
	grep -i '^warning:' "$OUT" | sed 's/^/             ! /' || true
done

check_services() {
	connect "$host" sh -s <<'REMOTE'
	set -eu
	cd ~/centcom
	python3 scripts/check-services.py
REMOTE
}

printf '  %-10s ' "checks"
run "check services from $host" check_services
if [ "$RUN_STATUS" -ne 0 ]; then
	if [ -z "${VERBOSE:-}" ]; then
		echo
		cat "$OUT" >&2
	fi
	echo "Full output: $LOG" >&2
	exit "$RUN_STATUS"
fi
echo "✓ DNS and $(grep -c '^https://' "$OUT") service URLs reachable (from $host)"
echo "Deployed in $(elapsed "$STARTED"). Full output: $LOG"
