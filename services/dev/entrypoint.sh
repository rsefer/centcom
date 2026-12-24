#!/bin/bash
# Prepares the dev user's home (a volume), then runs sshd, the Rex server, the T3 Code server
# and, when DEV_OPENCLAW_URL is set, the OpenClaw gateway, and, when DEV_PM_STANDBY is set,
# the pm standby agent.
# Everything derived from .env is rewritten on each start, so .env stays the source
# of truth; everything the user creates (clones, Claude login, shell history, Rex's saved
# sessions) is kept.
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
# XDG_RUNTIME_DIR must match the server's, or `rex` in an SSH session (and so every
# Rex client over SSH) would look for the server's socket in the wrong place.
# The OpenClaw install is read-only for dev, and there is no network to announce it on.
export OPENCLAW_NO_AUTO_UPDATE=1 OPENCLAW_NO_RESPAWN=1 OPENCLAW_DISABLE_BONJOUR=1
{
	echo "DISABLE_AUTOUPDATER=1"
	echo "OPENCLAW_NO_AUTO_UPDATE=1"
	echo "XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR"
	if [ -n "${GH_TOKEN:-}" ]; then
		echo "GH_TOKEN=$GH_TOKEN"
	fi
} > "$home/.ssh/environment"

# A socket left by a previous run of this container would look like a live server.
rm -rf "${XDG_RUNTIME_DIR:?}/rex"

# The Rex server (https://www.superlogical.com/rex/docs/linux/server-modes.md) is a
# convenience on top of SSH, so it must never take sshd down with it: it is restarted
# if it exits, and sshd is what the container lives and dies by. By default its only
# listener is the local socket, reached through SSH (`rex -S ssh://...`).
#
# DEV_REX_TAILSCALE=1 also gives it its own tailnet node (for the Rex apps' pairing). The node
# must enrol as tag:dev, which the tailnet policy lets only admins reach and lets reach
# nothing. A node enrolled as a person would hand anything running here that person's access,
# because its login is saved in the volume. tag:dev is applied only when the node first
# enrols, so to change it, delete ~/.local/state/rex/tsnet and enrol again.
rex_args=""
if [ -n "${DEV_REX_TAILSCALE:-}" ]; then
	rex_args="--tailscale --tailscale-hostname rex-dev --tailscale-advertise-tag tag:dev --tailscale-allow-tailnet-members"
fi
(
	while :; do
		# shellcheck disable=SC2086
		rex server run $rex_args || true
		echo "rex server exited; restarting in 5s" >&2
		sleep 5
	done
) &
rex_supervisor=$!

# The T3 Code server, which the desktop and mobile apps and linked environments reach on the
# port the host file publishes (pairing required). The SSH environment adopts this server
# rather than starting another. Its stdout is dropped because it prints an admin pairing link
# there, which would end up in `docker logs`; its own logs are in ~/.t3/userdata/logs.
(
	umask 022
	child=""
	trap 'kill "$child" 2>/dev/null; wait; exit 0' TERM
	while :; do
		t3 serve --host 0.0.0.0 --port 3773 "$home/work" > /dev/null &
		child=$!
		wait "$child" || true
		echo "t3 server exited; restarting in 5s" >&2
		sleep 5 &
		child=$!
		wait "$child"
	done
) &
t3_supervisor=$!

# The OpenClaw gateway, off unless DEV_OPENCLAW_URL says where browsers will open it (it takes
# about 1 GB of memory). Every client needs the gateway token, and a new browser must also be
# approved here (`openclaw devices approve`). The connection settings are rewritten on each
# start; the token is made once and, with everything else, kept in ~/.openclaw.
openclaw_supervisor=""
if [ -n "${DEV_OPENCLAW_URL:-}" ]; then
	(
		umask 077
		child=""
		trap 'kill "$child" 2>/dev/null; wait; exit 0' TERM
		settings="$(jq -cn --arg url "${DEV_OPENCLAW_URL%/}" '[
			{path: "gateway.mode", value: "local"},
			{path: "gateway.bind", value: "lan"},
			{path: "gateway.auth.mode", value: "token"},
			{path: "gateway.controlUi.allowedOrigins",
			 value: [$url, "http://localhost:18789", "http://127.0.0.1:18789"]},
			{path: "update.checkOnStart", value: false}]')"
		while :; do
			if openclaw config set --batch-json "$settings" > /dev/null; then
				# Fails, leaving it alone, when there is a token already.
				openclaw config set gateway.auth.token "$(openssl rand -hex 32)" \
					--expect-current-absent > /dev/null 2>&1 || true
				openclaw gateway run --port 18789 > /dev/null &
				child=$!
				wait "$child" || true
			fi
			echo "openclaw gateway exited; restarting in 5s" >&2
			sleep 5 &
			child=$!
			wait "$child"
		done
	) &
	openclaw_supervisor=$!
fi

# The pm standby agent, off unless DEV_PM_STANDBY is set. It does AI work for pm while the
# Mac is offline. `pm agent install` needs systemd, which this container lacks, so it is run
# here. pm itself is not in the image: it is built and signed in from inside dev, and both
# stay in the volume (docs/dev.md). Until then this only waits.
pm_supervisor=""
if [ -n "${DEV_PM_STANDBY:-}" ]; then
	(
		umask 077
		child=""
		trap 'kill "$child" 2>/dev/null; wait; exit 0' TERM
		while :; do
			if [ -x "$home/.cargo/bin/pm" ]; then
				mkdir -p "$home/.pm"
				"$home/.cargo/bin/pm" agent --standby >> "$home/.pm/agent.log" 2>&1 &
				child=$!
				wait "$child" || true
				echo "pm standby agent exited; restarting in 30s" >&2
			fi
			sleep 30 &
			child=$!
			wait "$child"
		done
	) &
	pm_supervisor=$!
fi

/usr/sbin/sshd -D -e -f /etc/dev/sshd_config &
sshd_pid=$!

# On `docker stop`, stop T3 Code and OpenClaw cleanly and let Rex save its sessions (they come back on the next start) before
# everything goes. The supervisor is killed first so it does not restart the server.
stop() {
	trap '' TERM INT
	# shellcheck disable=SC2086
	kill "$rex_supervisor" "$t3_supervisor" $openclaw_supervisor $pm_supervisor 2>/dev/null || true
	rex server stop > /dev/null 2>&1 || true
	kill "$sshd_pid" 2>/dev/null || true
	wait
	exit 0
}
trap stop TERM INT

wait "$sshd_pid"
status=$?
# shellcheck disable=SC2086
kill "$rex_supervisor" "$t3_supervisor" $openclaw_supervisor $pm_supervisor 2>/dev/null || true
exit "$status"
