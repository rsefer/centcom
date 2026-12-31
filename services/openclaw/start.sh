#!/bin/sh
# Rewrites the connection settings on each start, then runs the gateway. Everything else in
# the volume, including settings brought from another machine, is left alone.
set -eu
umask 077
: "${OPENCLAW_PUBLIC_URL:?}"
: "${OPENCLAW_APPS_URL:?}"

openclaw config set --batch-json "[
	{\"path\": \"gateway.mode\", \"value\": \"local\"},
	{\"path\": \"gateway.bind\", \"value\": \"lan\"},
	{\"path\": \"gateway.auth.mode\", \"value\": \"token\"},
	{\"path\": \"gateway.controlUi.allowedOrigins\", \"value\": [\"$OPENCLAW_PUBLIC_URL\"]},
	{\"path\": \"mcp.apps.sandboxOrigin\", \"value\": \"$OPENCLAW_APPS_URL\"},
	{\"path\": \"update.checkOnStart\", \"value\": false}
]" > /dev/null
# Fails, leaving it alone, when there is a token already.
openclaw config set gateway.auth.token "$(openssl rand -hex 32)" \
	--expect-current-absent > /dev/null 2>&1 || true

exec openclaw gateway run --port 18789
