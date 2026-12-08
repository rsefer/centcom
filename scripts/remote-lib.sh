# shellcheck shell=sh disable=SC2034
# Shared by remote-deploy.sh and remote-rollback.sh (sourced, not run directly).
#
# Expects the caller to set TARGET_HOST ("all" or one SSH host) and to have run
# `cd` to the repository root. Defines:
#   SSH_OPTS, ssh_mux_close   one shared SSH connection per host for the run; the
#                             caller must run ssh_mux_close on exit
#   require_valid_branch B    exit unless B is a safe branch name
#   resolve_hosts TARGET REF  set HOSTS: every host with a docker-compose.<host>.yml
#                             at REF when TARGET is "all", else the validated TARGET
#   connect HOST CMD...       run CMD on HOST over SSH (<host>.local when TARGET_HOST
#                             is "all", otherwise HOST is the SSH name as given)
SSH_CONTROL_DIR="$(mktemp -d /tmp/centcom-ssh.XXXXXX)"
SSH_OPTS="-o ControlMaster=auto -o ControlPath=$SSH_CONTROL_DIR/%C -o ControlPersist=10m"

ssh_mux_close() {
	for socket in "$SSH_CONTROL_DIR"/*; do
		[ -S "$socket" ] && ssh -S "$socket" -O exit unused > /dev/null 2>&1
	done
	rm -rf "$SSH_CONTROL_DIR"
	return 0
}

require_valid_branch() {
	case "$1" in
		''|*[!a-zA-Z0-9._/-]*|-*)
			echo "Invalid branch: $1" >&2
			exit 1
			;;
	esac
	git check-ref-format --branch "$1" >/dev/null
}

resolve_hosts() {
	if [ "$1" = all ]; then
		HOSTS="$(git ls-tree --name-only "$2" |
			sed -n 's/^docker-compose\.\([a-z0-9][a-z0-9-]*\)\.yml$/\1/p')"
		if [ -z "$HOSTS" ]; then
			echo "No host Compose files found in the published commit." >&2
			exit 1
		fi
	else
		case "$1" in
			''|*[!a-zA-Z0-9.-]*|-*)
				echo "Invalid host: $1" >&2
				exit 1
				;;
		esac
		HOSTS="$1"
	fi
}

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
