#!/bin/sh
# Prepares the dev user's home (a volume) and runs sshd in the foreground.
# Everything derived from .env is rewritten on each start, so .env stays the source
# of truth; everything the user creates (clones, Claude login, shell history) is kept.
set -eu
umask 077

home=/home/dev
: "${DEV_SSH_PUBLIC_KEYS:?Set DEV_SSH_PUBLIC_KEYS}"

mkdir -p "$home/.ssh" "$home/.ssh-host" "$home/work"

# Stable host key, so the client's known_hosts entry survives recreating the container
# and moving the service to another host with its volume.
if [ ! -f "$home/.ssh-host/ssh_host_ed25519_key" ]; then
	ssh-keygen -q -t ed25519 -N '' -C "dev@centcom" -f "$home/.ssh-host/ssh_host_ed25519_key"
fi

# One key per `|`-separated entry, so several can sit on one .env line.
printf '%s\n' "$DEV_SSH_PUBLIC_KEYS" | tr '|' '\n' | sed -e 's/^[[:space:]]*//' -e '/^$/d' \
	> "$home/.ssh/authorized_keys"
if [ ! -s "$home/.ssh/authorized_keys" ]; then
	echo "DEV_SSH_PUBLIC_KEYS contains no keys" >&2
	exit 1
fi

# sshd gives login sessions a minimal environment, not the container's. The pinned CLI
# must not try to update itself in place; change DEV_CLAUDE_CODE_VERSION and reload.
{
	echo "DISABLE_AUTOUPDATER=1"
	if [ -n "${GH_TOKEN:-}" ]; then
		echo "GH_TOKEN=$GH_TOKEN"
	fi
} > "$home/.ssh/environment"

exec /usr/sbin/sshd -D -e -f /etc/dev/sshd_config
