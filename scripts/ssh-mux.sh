# shellcheck shell=sh disable=SC2034
# Sourced by remote-deploy.sh and remote-rollback.sh (not run directly).
#
# Shares one SSH connection per host across a run's steps, so each step skips the
# handshake. Sets SSH_OPTS for `ssh $SSH_OPTS ...` and defines ssh_mux_close, which
# the caller must run on exit. Without a control socket, ssh behaves as before.
SSH_CONTROL_DIR="$(mktemp -d /tmp/centcom-ssh.XXXXXX)"
SSH_OPTS="-o ControlMaster=auto -o ControlPath=$SSH_CONTROL_DIR/%C -o ControlPersist=10m"

ssh_mux_close() {
	for socket in "$SSH_CONTROL_DIR"/*; do
		[ -S "$socket" ] && ssh -S "$socket" -O exit unused > /dev/null 2>&1
	done
	rm -rf "$SSH_CONTROL_DIR"
	return 0
}
