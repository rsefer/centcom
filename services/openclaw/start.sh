#!/bin/sh
# Rewrites the connection settings on each start, then runs the gateway. Everything else in
# the volume, including settings brought from another machine, is left alone.
set -eu
umask 077
: "${OPENCLAW_PUBLIC_URL:?}"

# Userspace networking needs no privileges and gives nothing here a route into the tailnet.
tailscaled --tun=userspace-networking --statedir=/home/node/.tailscale &
# The gateway refuses to start with Serve on until this machine is signed in.
serve=off
for _ in $(seq 30); do
	case "$(tailscale status --json 2> /dev/null)" in
	*'"BackendState": "Running"'*) serve=serve; break ;;
	*'"BackendState": "NeedsLogin"'*) break ;;
	esac
	sleep 1
done
[ "$serve" = serve ] || echo "Tailscale is not signed in: see docs/applications.md#openclaw" >&2

openclaw config set --batch-json "[
	{\"path\": \"gateway.mode\", \"value\": \"local\"},
	{\"path\": \"gateway.bind\", \"value\": \"loopback\"},
	{\"path\": \"gateway.tailscale.mode\", \"value\": \"$serve\"},
	{\"path\": \"gateway.auth.allowTailscale\", \"value\": true},
	{\"path\": \"gateway.auth.mode\", \"value\": \"token\"},
	{\"path\": \"gateway.controlUi.allowedOrigins\", \"value\": [\"$OPENCLAW_PUBLIC_URL\"]},
	{\"path\": \"update.checkOnStart\", \"value\": false}
]" > /dev/null
# Serve publishes the widget sandbox itself. Fails when there is no override to remove.
openclaw config unset mcp.apps.sandboxOrigin > /dev/null 2>&1 || true
# Fails, leaving it alone, when there is a token already.
openclaw config set gateway.auth.token "$(openssl rand -hex 32)" \
	--expect-current-absent > /dev/null 2>&1 || true

exec openclaw gateway run --port 18789
