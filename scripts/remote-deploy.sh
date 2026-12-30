#!/bin/sh

set -eu

TARGET_HOST="${1:-all}"
TARGET_BRANCH="${2:-main}"

# Usage: remote-deploy.sh [host|all] [branch]
#
# Prints one line per step. The full output of every step goes to
# $DEPLOY_LOG (default: ${TMPDIR:-/tmp}/centcom-deploy.log, replaced on each run),
# and a failing step prints the end of its output. VERBOSE=1 streams everything.
# The log also records how long each step took.
#
# Hosts deploy one at a time, the standby proxy first and the rest in services.toml
# order, and the service checks run after each host so a bad deploy stops there.

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$(dirname "$SCRIPT_DIR")"

LOG="${DEPLOY_LOG:-${TMPDIR:-/tmp}/centcom-deploy.log}"
OUT="$(mktemp)"
PREFLIGHT_DIR="$(mktemp -d)"
# shellcheck source=remote-lib.sh
. "$SCRIPT_DIR/remote-lib.sh"
trap 'rm -f "$OUT" "$OUT.rc"; rm -rf "$PREFLIGHT_DIR"; ssh_mux_close' EXIT
: > "$LOG"
STARTED="$(date +%s)"

# run LABEL COMMAND...: run a step with its output captured in $OUT and $LOG,
# or streamed with VERBOSE=1. Sets RUN_STATUS; never aborts the script itself.
run() {
	label="$1"
	shift
	printf '\n== %s\n' "$label" >> "$LOG"
	run_start="$(date +%s)"
	if [ -n "${VERBOSE:-}" ]; then
		echo "== $label"
		{ rc=0; "$@" || rc=$?; echo "$rc" > "$OUT.rc"; } 2>&1 | tee "$OUT"
	else
		{ rc=0; "$@" || rc=$?; echo "$rc" > "$OUT.rc"; } > "$OUT" 2>&1
	fi
	cat "$OUT" >> "$LOG"
	printf -- '-- %s: %s\n' "$label" "$(elapsed "$run_start")" >> "$LOG"
	RUN_STATUS="$(cat "$OUT.rc")"
}

# fail LABEL: report a failed step (the end of its output, unless it was already
# streamed) and stop with that step's status.
fail() {
	printf '\n✗ %s failed\n' "$1" >&2
	[ -n "${VERBOSE:-}" ] || grep -v '^centcom-deployed ' "$OUT" | tail -n 40 >&2
	[ -z "${FAIL_NOTE:-}" ] || echo "$FAIL_NOTE" >&2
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

require_valid_branch "$TARGET_BRANCH"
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

resolve_hosts "$TARGET_HOST" "$TARGET_COMMIT"
if [ "$TARGET_HOST" = all ]; then
	# Deploy the standby proxy first, then the rest in services.toml order, so the
	# primary keeps serving while the first host proves the release. Hosts that
	# services.toml does not list follow, alphabetically.
	ordered="$(git show "$TARGET_COMMIT:services.toml" 2>/dev/null | python3 -c '
import sys, tomllib
found = sys.argv[1:]
try:
    config = tomllib.loads(sys.stdin.read())
    wanted = [config["proxy"]["standby"], *config["hosts"]]
except (KeyError, tomllib.TOMLDecodeError):
    wanted = []
ordered = [host for host in dict.fromkeys(wanted) if host in found]
print(*ordered, *[host for host in found if host not in ordered])
' $HOSTS)" && [ -n "$ordered" ] && HOSTS="$ordered"
fi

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
preflight_start="$(date +%s)"
for host in $HOSTS; do
	{ rc=0; preflight "$host" > "$PREFLIGHT_DIR/$host.out" 2>&1 || rc=$?; echo "$rc" > "$PREFLIGHT_DIR/$host.rc"; } &
done
wait
printf '\n-- preflight, all hosts in parallel: %s\n' "$(elapsed "$preflight_start")" >> "$LOG"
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

check_services() {
	connect "$1" sh -s <<'REMOTE'
	set -eu
	cd ~/centcom
	python3 scripts/check-services.py
REMOTE
}

# Each host is deployed and then checked from that host before the next one is
# touched, so a release that breaks something stops after a single host.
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
	# Warnings do not fail a deploy but should not be buried in the log.
	warnings="$(grep -i '^warning:' "$OUT" | sed 's/^/             ! /' || true)"
	deploy_time="$(elapsed "$step_start")"
	check_start="$(date +%s)"
	run "check services from $host" check_services "$host"
	if [ "$RUN_STATUS" -ne 0 ]; then
		echo "✓ $note ($deploy_time)"
		FAIL_NOTE="Checks failed after deploying $host; the remaining hosts were not deployed."
		fail "Service checks from $host"
	fi
	echo "✓ $note ($deploy_time), checks ✓ $(grep -c '^https://' "$OUT") URLs ($(elapsed "$check_start"))"
	[ -z "$warnings" ] || echo "$warnings"
done

# Give dev this computer's git settings, filtered (scripts/dev-gitconfig.py), and its gh
# token. Both go in on stdin over ssh, so dev needs no mount and the token is never in a
# file here, an argument or the log. Only the host running dev takes them. As below, the
# release is already out, so a failure only warns.
# into_dev HOST SCRIPT: run SCRIPT (no single quotes) inside dev with this stdin.
into_dev() {
	connect "$1" "cd ~/centcom && if docker compose config --services | grep -qx dev; then
		docker compose exec -T dev sh -c '$2'
	else
		cat > /dev/null
	fi"
}
copy_gitconfig() {
	into_dev "$1" 'umask 077; cat > ~/.gitconfig.deployed.new && mv ~/.gitconfig.deployed.new ~/.gitconfig.deployed' \
		< "$PREFLIGHT_DIR/gitconfig"
}
# git reads the file (services/dev/entrypoint.sh); gh keeps its own copy. gh refuses to
# store a token while GH_TOKEN (DEV_GH_TOKEN) is set, hence the env -u.
copy_github_token() {
	printf '%s\n' "$github_token" | into_dev "$1" 'umask 077; cat > ~/.github-token.new && mv ~/.github-token.new ~/.github-token && env -u GH_TOKEN gh auth login --hostname github.com --with-token < ~/.github-token'
}
if ! python3 scripts/dev-gitconfig.py > "$PREFLIGHT_DIR/gitconfig" 2>> "$LOG"; then
	echo "  ! could not read this computer's git settings for dev (see $LOG)"
elif [ -s "$PREFLIGHT_DIR/gitconfig" ]; then
	for host in $HOSTS; do
		run "git settings for dev on $host" copy_gitconfig "$host"
		[ "$RUN_STATUS" -eq 0 ] || echo "  ! could not copy git settings to dev on $host (see $LOG)"
	done
fi
# Not signed in here: dev keeps the token it was last given.
if github_token="$(gh auth token --hostname github.com 2>> "$LOG")" && [ -n "$github_token" ]; then
	for host in $HOSTS; do
		run "GitHub token for dev on $host" copy_github_token "$host"
		[ "$RUN_STATUS" -eq 0 ] || echo "  ! could not give dev on $host the GitHub token (see $LOG)"
	done
else
	echo "  ! gh is not signed in here; dev keeps its GitHub token"
fi
unset github_token

# Refresh each host's "Images" row on Live status, which would otherwise show what the weekly
# check found before this deploy. The release is already out, so nothing here can fail it;
# the check exits 1 when an image is behind, and an ssh problem just leaves the old row.
check_images() {
	connect "$1" sh -s <<'REMOTE'
	cd ~/centcom
	python3 scripts/check-images.py --local
REMOTE
}
images_start="$(date +%s)"
for host in $HOSTS; do
	check_images "$host" > "$PREFLIGHT_DIR/$host.images" 2>&1 &
done
wait
for host in $HOSTS; do
	printf '\n== image check %s\n' "$host" >> "$LOG"
	cat "$PREFLIGHT_DIR/$host.images" >> "$LOG"
done
echo "  images     checked ($(elapsed "$images_start"))"

echo "Deployed in $(elapsed "$STARTED"). Full output: $LOG"
