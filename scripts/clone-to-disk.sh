#!/bin/sh
# Clones this Pi's running system onto an external disk (USB SSD or NVMe) so it
# can boot from it. EVERYTHING on the target disk is erased.
#
# Usage: ./scripts/clone-to-disk.sh <disk> [--yes]
#   <disk>  the whole disk, ideally by a stable ID such as
#           /dev/disk/by-id/usb-Samsung_PSSD_T7_<serial>-0:0 (not a partition)
#   --yes   skip the confirmation prompt
#
# Run on the Pi as the login user (uses sudo), from the repo checkout. The stack
# is stopped for the copy and started again afterwards, even on failure, so the
# host keeps running from its current disk until you change the boot order and
# reboot. See docs/hosts.md#booting-from-an-external-disk.
#
# Environment: CLONE_MOUNT overrides the temporary mount point
# (default /mnt/centcom-clone).

set -eu

MNT="${CLONE_MOUNT:-/mnt/centcom-clone}"

usage() {
	echo "Usage: $0 <disk> [--yes]" >&2
	exit 1
}

fail() {
	echo "$*" >&2
	exit 1
}

DISK_ARG=""
ASSUME_YES=false
for arg in "$@"; do
	case "$arg" in
		--yes) ASSUME_YES=true ;;
		-*) usage ;;
		*) [ -z "$DISK_ARG" ] || usage; DISK_ARG="$arg" ;;
	esac
done
[ -n "$DISK_ARG" ] || usage

if [ "$(id -u)" -eq 0 ]; then
	fail "Run as the login user, not root."
fi

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$(dirname "$SCRIPT_DIR")"

# --- Checks (nothing is changed until the confirmation below) ----------------
DISK="$(readlink -f "$DISK_ARG")"
[ "$(lsblk -dno TYPE "$DISK" 2>/dev/null || true)" = disk ] ||
	fail "$DISK_ARG is not a whole disk."

ROOT_PART="$(findmnt -n -o SOURCE /)"
findmnt -n -o SOURCE /boot/firmware >/dev/null 2>&1 ||
	fail "/boot/firmware is not mounted; this script expects Raspberry Pi OS (Bookworm or later)."
ROOT_DISK="$(lsblk -nrpo PKNAME "$ROOT_PART")"
[ "$DISK" != "$ROOT_DISK" ] || fail "$DISK is the disk this Pi is running from."

if lsblk -nro MOUNTPOINTS "$DISK" | grep -q .; then
	fail "$DISK has mounted partitions; unmount them first."
fi
if findmnt -n "$MNT" >/dev/null 2>&1; then
	fail "$MNT is already mounted; unmount it first."
fi

for tool in parted wipefs partprobe blkid mkfs.vfat mkfs.ext4 rsync; do
	sudo sh -c "command -v $tool" >/dev/null 2>&1 ||
		fail "$tool is missing; install it (sudo apt install parted dosfstools e2fsprogs rsync util-linux)."
done

used_kb="$(df -Pk / | awk 'NR==2 { print $3 }')"
disk_kb=$(($(lsblk -bdno SIZE "$DISK") / 1024))
# The copy needs everything in use plus the 512 MiB boot partition and headroom.
[ "$disk_kb" -gt $((used_kb + 2097152)) ] ||
	fail "$DISK is too small for the ${used_kb} KiB in use on this Pi."

# Partitions are sda1/sda2 on SATA and USB disks, nvme0n1p1/nvme0n1p2 on NVMe.
case "$DISK" in
	*[0-9]) P="${DISK}p" ;;
	*) P="$DISK" ;;
esac
BOOT_NEW="${P}1"
ROOT_NEW="${P}2"

echo "This ERASES everything on $DISK:"
lsblk -o NAME,SIZE,FSTYPE,LABEL,MODEL "$DISK"
if [ "$ASSUME_YES" = false ]; then
	name="$(basename "$DISK")"
	printf "Type the disk name (%s) to erase it: " "$name"
	read -r answer || answer=""
	[ "$answer" = "$name" ] || fail "Aborted"
fi

# --- Stop the stack; always start it again ------------------------------------
stack_stopped=false

unmount_target() {
	for dir in "$MNT/boot/firmware" "$MNT"; do
		if findmnt -n "$dir" >/dev/null 2>&1; then
			sudo umount "$dir" || echo "Warning: could not unmount $dir" >&2
		fi
	done
}

cleanup() {
	status=$?
	unmount_target
	if [ "$stack_stopped" = true ]; then
		echo "==> Starting Docker and the stack again"
		sudo systemctl start docker || echo "Warning: could not start Docker" >&2
		if [ -e compose.yaml ]; then
			docker compose up -d --remove-orphans ||
				echo "Warning: the stack did not start; run 'docker compose up -d'" >&2
		fi
	fi
	exit "$status"
}
trap cleanup EXIT

echo "==> Stopping the stack and Docker"
stack_stopped=true
if [ -e compose.yaml ] && docker info >/dev/null 2>&1; then
	docker compose stop
fi
sudo systemctl stop docker.socket docker

# --- Partition and format -----------------------------------------------------
echo "==> Partitioning $DISK (512 MiB boot, the rest ext4 root)"
# Partitions first, then the disk itself, so no old signature survives.
# shellcheck disable=SC2046
sudo wipefs -a $(lsblk -nrpo NAME "$DISK" | sort -r)
sudo parted -s "$DISK" mklabel msdos \
	mkpart primary fat32 4MiB 516MiB mkpart primary ext4 516MiB 100%
sudo partprobe "$DISK"
sudo udevadm settle
sudo mkfs.vfat -F 32 -n bootdisk "$BOOT_NEW"
sudo mkfs.ext4 -q -L rootdisk "$ROOT_NEW"

# --- Copy ---------------------------------------------------------------------
echo "==> Copying the root filesystem"
sudo mkdir -p "$MNT"
sudo mount "$ROOT_NEW" "$MNT"
# -x stays on the root filesystem, so /proc, /sys, /dev, tmpfs mounts, log2ram's
# /var/log and /boot/firmware are not copied; the boot partition follows below.
sudo rsync -aHAXx --numeric-ids --info=progress2 --exclude="$MNT" / "$MNT/"
sudo mkdir -p "$MNT/boot/firmware"
sudo mount "$BOOT_NEW" "$MNT/boot/firmware"
echo "==> Copying the boot partition"
sudo cp -rT /boot/firmware "$MNT/boot/firmware"

# --- Point the copy at the new disk -------------------------------------------
# Both partitions share a disk ID (PARTUUID is <diskid>-01 / -02), so replacing
# the old ID prefix fixes /etc/fstab and the kernel's root= in one go.
OLD_ID="$(sudo blkid -s PARTUUID -o value "$ROOT_PART" | cut -d- -f1)"
NEW_ID="$(sudo blkid -s PARTUUID -o value "$ROOT_NEW" | cut -d- -f1)"
if [ -z "$OLD_ID" ] || [ -z "$NEW_ID" ] || [ "$OLD_ID" = "$NEW_ID" ]; then
	fail "Could not read distinct partition IDs ($OLD_ID, $NEW_ID); the copy was not made bootable."
fi
sudo sed -i "s/$OLD_ID/$NEW_ID/g" "$MNT/etc/fstab" "$MNT/boot/firmware/cmdline.txt"
if ! sudo grep -q "root=PARTUUID=$NEW_ID-02" "$MNT/boot/firmware/cmdline.txt" ||
	sudo grep -q "$OLD_ID" "$MNT/etc/fstab" "$MNT/boot/firmware/cmdline.txt"; then
	fail "cmdline.txt or fstab does not reference the root partition by PARTUUID as expected; the copy would not boot. Nothing else was changed."
fi

sudo sync
unmount_target

cat <<EOF

Cloned to $DISK. This Pi is still running from its current disk.

Next:
  1. sudo raspi-config  > Advanced Options > Boot Order > NVMe/USB Boot
  2. sudo reboot
  3. After it comes back: findmnt /   (should show ${ROOT_NEW})
The old disk keeps a stale copy; see docs/hosts.md#booting-from-an-external-disk.
EOF
