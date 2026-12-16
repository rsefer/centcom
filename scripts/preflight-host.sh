#!/bin/sh
# Checks that a machine can become a centcom host, before anything is changed.
# Read-only. Works on a Raspberry Pi or any other Debian machine (an x86 mini PC).
# new-host.sh runs it over SSH before cloning anything:
#   ssh <login>@<address> sh -s < scripts/preflight-host.sh
# or run it on the machine: make preflight
# Exit 1 when the machine cannot be provisioned; warnings do not fail.

fails=0
ok() { printf '  ok    %s\n' "$*"; }
warn() { printf '  WARN  %s\n' "$*"; }
fail() { printf '  FAIL  %s\n' "$*"; fails=$((fails + 1)); }

# shellcheck disable=SC1091
os_field() { (. /etc/os-release 2> /dev/null && eval "printf '%s' \"\${$1:-}\""); }
OS_ID="$(os_field ID)"
OS_NAME="$(os_field PRETTY_NAME)"
case "$OS_ID" in
  debian | raspbian) ok "OS: $OS_NAME" ;;
  *) fail "OS: ${OS_NAME:-unknown}. Install Debian (or Raspberry Pi OS): the Docker and log2ram apt repositories used by setup.sh and harden-host.sh are Debian's." ;;
esac

ARCH="$(dpkg --print-architecture 2> /dev/null || uname -m)"
case "$ARCH" in
  amd64 | arm64 | armhf) ok "architecture: $ARCH" ;;
  *) fail "architecture: $ARCH. Docker's apt repository only has amd64, arm64 and armhf." ;;
esac

if [ "$(id -u)" -eq 0 ]; then
  fail "running as root. Use the login user: scripts run sudo themselves and the stack lives in that user's home."
elif sudo -n true 2> /dev/null; then
  ok "sudo without a password"
elif command -v sudo > /dev/null 2>&1; then
  ok "sudo (will ask for a password)"
else
  fail "sudo is not installed. As root: apt-get install sudo && usermod -aG sudo $(id -un), then log in again."
fi

if [ -d /run/systemd/system ]; then
  ok "systemd"
else
  fail "systemd is not the init system; the self-heal and failover timers need it."
fi

if [ -r /proc/device-tree/model ] && grep -aq 'Raspberry Pi' /proc/device-tree/model; then
  ok "hardware: $(tr -d '\0' < /proc/device-tree/model)"
else
  MODEL="$(cat /sys/class/dmi/id/product_name 2> /dev/null)"
  ok "hardware: ${MODEL:-generic machine} (not a Raspberry Pi)"
fi

ROOT_DEV="$(findmnt -n -o SOURCE / 2> /dev/null)"
ROOT_FREE_GB="$(df -Pk / | awk 'NR == 2 { printf "%d", $4 / 1048576 }')"
if [ "${ROOT_FREE_GB:-0}" -lt 10 ]; then
  fail "root filesystem ${ROOT_DEV:-/} has ${ROOT_FREE_GB:-0} GB free; Docker images need about 10 GB."
else
  ok "root filesystem ${ROOT_DEV:-/}: ${ROOT_FREE_GB} GB free"
fi

MEM_MB="$(awk '/^MemTotal:/ { printf "%d", $2 / 1024 }' /proc/meminfo 2> /dev/null)"
if [ "${MEM_MB:-0}" -lt 900 ]; then
  warn "memory: ${MEM_MB} MB; the services will be tight"
else
  ok "memory: ${MEM_MB} MB"
fi

if [ -e /dev/watchdog ]; then
  ok "hardware watchdog: /dev/watchdog"
elif [ -r /proc/device-tree/model ]; then
  warn "no /dev/watchdog; a hung Pi will not reset itself"
else
  warn "no /dev/watchdog yet; harden-host.sh tries to load iTCO_wdt. If it is still missing, enable the watchdog or TCO timer in the BIOS."
fi

for tool in git curl; do
  command -v "$tool" > /dev/null 2>&1 || ok "$tool will be installed"
done
command -v crontab > /dev/null 2>&1 || ok "cron will be installed (minimal Debian installs have none)"

if getent hosts deb.debian.org > /dev/null 2>&1 || getent hosts archive.raspberrypi.com > /dev/null 2>&1; then
  ok "DNS resolves package mirrors"
else
  warn "cannot resolve a package mirror; check the network and DNS before provisioning"
fi

if [ "$fails" -gt 0 ]; then
  printf '\n%s problem(s) to fix before provisioning.\n' "$fails" >&2
  exit 1
fi
printf '\nThis machine can become a centcom host.\n'
