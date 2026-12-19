#!/bin/sh
# Installs the current stable Rex release (https://www.superlogical.com/rex/docs/linux/installation)
# into /usr/local/bin. The release archive holds the single `rex` binary, which is all
# `install.sh --tarball` installs, so this does that directly and checks the archive against
# the SHA-256 in the release list instead of piping install.sh to sh.
# REX_RELEASE (a build argument) only keys Docker's layer cache: scripts/dev-latest.py passes
# the current release's commit, so this layer is rebuilt when a new release appears.
set -eu

arch="$(dpkg --print-architecture)"
# A stalled connection must fail and retry rather than hang the build (one stalled for 5 minutes).
curl_opts="-fsSL --connect-timeout 20 --max-time 180 --retry 5 --retry-delay 5 --retry-all-errors"
# shellcheck disable=SC2086
curl $curl_opts -o /tmp/rex-release.json https://blob.superlogical.com/api/releases/rex/stable
python3 -I - "$arch" /tmp/rex-release.json > /tmp/rex-pick <<'PY'
import json, sys
arch, path = sys.argv[1:3]
release = json.load(open(path))
for artifact in release["artifacts"]:
    if (artifact["os"], artifact["arch"], artifact["filename"]) == ("linux", arch, f"rex-linux-{arch}.tar.gz"):
        print(artifact["downloadUrl"], artifact["sha256"])
        break
else:
    sys.exit(f"No Rex archive for {arch}")
PY
read -r url sha < /tmp/rex-pick
case "$url" in https://blob.superlogical.com/*) ;; *) echo "Unexpected Rex download URL: $url" >&2; exit 1 ;; esac

# shellcheck disable=SC2086
curl $curl_opts -o /tmp/rex.tar.gz "$url"
echo "$sha  /tmp/rex.tar.gz" | sha256sum -c -
tar -xzf /tmp/rex.tar.gz --no-same-owner -C /usr/local/bin rex
ln -sf rex /usr/local/bin/rex-open
rm -f /tmp/rex.tar.gz /tmp/rex-release.json /tmp/rex-pick
rex version
# Rex terminals claim their own terminal type once this entry and an ssh guard are in place.
rex terminfo setup --system
