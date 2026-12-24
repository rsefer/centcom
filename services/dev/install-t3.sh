#!/bin/sh
# Installs the T3 Code server release named by $1 (or "latest") into /usr/local/lib/t3. The
# release archive is checked against the release's SHA256SUMS instead of piping T3's install
# script to sh. scripts/dev-latest.py passes the current version, which keys Docker's layer
# cache, so this layer is rebuilt when a new release appears.
set -eu

version="${1:-latest}"
case "$(dpkg --print-architecture)" in
	amd64) platform=linux-x64 ;;
	arm64) platform=linux-arm64 ;;
	*) echo "No T3 Code build for this architecture" >&2; exit 1 ;;
esac
# A stalled connection must fail and retry rather than hang the build.
curl_opts="-fsSL --connect-timeout 20 --max-time 600 --retry 5 --retry-delay 5 --retry-all-errors"
if [ "$version" = latest ]; then
	# shellcheck disable=SC2086
	version="$(curl $curl_opts https://registry.npmjs.org/t3/latest | jq -er .version)"
fi

base="https://github.com/pingdotgg/t3code/releases/download/v$version"
archive="t3-$version-$platform.tar.gz"
cd /tmp
# shellcheck disable=SC2086
curl $curl_opts -o SHA256SUMS "$base/SHA256SUMS"
# shellcheck disable=SC2086
curl $curl_opts -o "$archive" "$base/$archive"
grep -E "^[0-9a-f]{64} [ *]?$archive\$" SHA256SUMS | sha256sum -c -
mkdir -p /usr/local/lib/t3
tar -xzf "$archive" --no-same-owner -C /usr/local/lib/t3 --strip-components=1
ln -sf ../lib/t3/t3 /usr/local/bin/t3
rm -f "$archive" SHA256SUMS
t3 --version
