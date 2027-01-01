#!/bin/sh
# Rewrites the connection settings on each start, then runs the gateway, which also serves
# the Webapp. Everything else in the volume is left alone.
set -eu
umask 077
: "${HERMES_PUBLIC_URL:?}"

hermes config set webapp.enabled true > /dev/null
hermes config set webapp.host 0.0.0.0 > /dev/null
hermes config set webapp.port 9120 > /dev/null
hermes config set webapp.public_url "$HERMES_PUBLIC_URL" > /dev/null
hermes config set updates.check false > /dev/null
# Caddy arrives from a tailnet or Docker address. Trusting it makes session cookies Secure.
hermes config set dashboard.trusted_proxies '["172.16.0.0/12","100.64.0.0/10"]' > /dev/null

# The Webapp will not listen without a sign-in, so the first start makes a password.
if ! hermes config get dashboard.basic_auth.password_hash 2> /dev/null | grep -q scrypt; then
	password="$(openssl rand -hex 24)"
	printf '%s' "$password" | hermes webapp password --username admin --password-stdin > /dev/null
	printf '%s\n' "$password" > "$HERMES_HOME/webapp-password"
fi

# Uses the Claude subscription through Claude Code. A failed install (no network) is
# tried again on the next start.
if [ ! -d "$HERMES_HOME/plugins/claude-subscription-directsdk-experimental" ]; then
	hermes plugins install claude-subscription-directsdk < /dev/null ||
		echo "Warning: the Claude subscription plugin did not install"
fi

exec hermes gateway run
