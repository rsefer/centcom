#!/bin/sh
# Read-only health check for the NAS (run on westcom): is the data disk mounted and sound,
# and is the nas container healthy? Prints ok / WARN / FAIL lines; exits 1 on any FAIL.
# SMART needs root, so run it as `sudo ./scripts/check-nas.sh` (or `make check-nas`) to include it.
#
# Overrides, for tests: NAS_DISK_DIR (default from .env, else /mnt/nas), NAS_FSTAB.

set -u

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
ENV_FILE="$(dirname "$SCRIPT_DIR")/.env"
DIR="${NAS_DISK_DIR:-}"
if [ -z "$DIR" ] && [ -f "$ENV_FILE" ]; then
  DIR="$(sed -n 's/^NAS_DISK_DIR=//p' "$ENV_FILE" | tail -n 1)"
fi
DIR="${DIR:-/mnt/nas}"
FSTAB="${NAS_FSTAB:-/etc/fstab}"
FAILED=0

ok() { printf 'ok    %s\n' "$*"; }
warn() { printf 'WARN  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; FAILED=1; }

# The disk: mounted at all (not just a directory on the system disk), the right kind of
# filesystem, writable, and carrying the marker the container checks before it starts.
if mountpoint -q "$DIR" 2> /dev/null; then
  ok "$DIR is a mount point"
else
  fail "$DIR is not a mount point: the disk is not mounted (see docs/nas.md)"
fi

SOURCE="$(findmnt -no SOURCE "$DIR" 2> /dev/null)"
FSTYPE="$(findmnt -no FSTYPE "$DIR" 2> /dev/null)"
OPTIONS="$(findmnt -no OPTIONS "$DIR" 2> /dev/null)"
if [ -n "$FSTYPE" ]; then
  case "$FSTYPE" in
    ext4|xfs|btrfs) ok "filesystem is $FSTYPE" ;;
    *) fail "filesystem is $FSTYPE; Time Machine needs ext4, xfs or btrfs (exFAT, NTFS and FAT corrupt sparsebundles)" ;;
  esac
  case ",$OPTIONS," in
    *,rw,*) ok "mounted read-write" ;;
    *) fail "mounted read-only (the kernel does this after disk errors): check dmesg, then fsck and remount" ;;
  esac
fi

if [ -f "$DIR/.centcom-nas" ]; then
  ok "marker file $DIR/.centcom-nas is present"
else
  fail "marker file $DIR/.centcom-nas is missing, so the nas container will not start"
fi

# The mount line in fstab: without nofail a missing disk stops the whole host booting.
LINE=""
[ -f "$FSTAB" ] && LINE="$(grep -E "^[^#]*[[:space:]]${DIR}[[:space:]]" "$FSTAB" 2> /dev/null)"
if [ -z "$LINE" ]; then
  warn "no fstab line for $DIR: the disk will not be mounted after a reboot"
elif printf '%s\n' "$LINE" | grep -q 'nofail'; then
  ok "fstab mounts it with nofail"
else
  warn "the fstab line for $DIR lacks nofail: a missing disk would stop the host booting"
fi

# Space. Time Machine is capped by NAS_SIZE_LIMIT, but a full disk is still worth knowing.
USED="$(df -P "$DIR" 2> /dev/null | awk 'NR == 2 { gsub("%", "", $5); print $5 }')"
if [ -n "$USED" ]; then
  if [ "$USED" -ge 95 ]; then
    fail "disk is ${USED}% full: lower NAS_SIZE_LIMIT or add disk"
  elif [ "$USED" -ge 90 ]; then
    warn "disk is ${USED}% full"
  else
    ok "disk is ${USED}% full"
  fi
fi

# SMART: the earliest warning that the disk is dying.
if command -v smartctl > /dev/null 2>&1 && [ -n "$SOURCE" ]; then
  PARENT="$(lsblk -no PKNAME "$SOURCE" 2> /dev/null | head -n 1)"
  DEVICE="${PARENT:+/dev/$PARENT}"
  DEVICE="${DEVICE:-$SOURCE}"
  if [ "$(id -u)" -ne 0 ]; then
    warn "SMART skipped: run with sudo to read it"
  else
    SMART="$(smartctl -H "$DEVICE" 2> /dev/null || smartctl -H -d sat "$DEVICE" 2> /dev/null)"
    if printf '%s\n' "$SMART" | grep -Eq 'PASSED|: OK'; then
      ok "SMART health of $DEVICE passed"
    elif printf '%s\n' "$SMART" | grep -q 'FAILED'; then
      fail "SMART reports $DEVICE is failing: copy anything you need and replace the disk"
    else
      warn "could not read SMART health of $DEVICE (some USB enclosures hide it)"
    fi
  fi
else
  warn "smartctl not found: install smartmontools to check the disk's health"
fi

# The container: healthy means smbd, Avahi and port 445 answer and the disk checks pass.
HEALTH="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' nas 2> /dev/null)"
case "$HEALTH" in
  healthy) ok "nas container is healthy" ;;
  "") fail "nas container does not exist: run make reload" ;;
  *) fail "nas container is $HEALTH: docker logs nas" ;;
esac

exit "$FAILED"
