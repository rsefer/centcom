#!/bin/sh
# Connects the Time Machine drive to a host.
#
# Usage: ./scripts/setup-timemachine.sh <disk>     format a new drive: EVERYTHING on it is erased
#        ./scripts/setup-timemachine.sh --attach   use a drive already formatted here (keeps the backups)
#        ./scripts/setup-timemachine.sh --detach   unmount it before moving it to another host
#   <disk>  the whole disk, ideally /dev/disk/by-id/usb-... (not a partition)
#
# Run on the host as the login user (uses sudo), from the repo checkout. The drive is mounted
# at /mnt/timemachine on every boot (the host still boots without it) and the shares are
# announced on the home network. See docs/timemachine.md.
set -eu

MNT=/mnt/timemachine
SERVICE=/etc/avahi/services/centcom-timemachine.service

fail() {
	echo "$*" >&2
	exit 1
}

[ "$#" -eq 1 ] || fail "Usage: $0 <disk> | --attach | --detach"
[ "$(id -u)" -ne 0 ] || fail "Run as the login user, not root."
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"

detach() {
	docker stop timemachine > /dev/null 2>&1 || true
	if findmnt -n "$MNT" > /dev/null 2>&1; then
		sudo umount "$MNT" || fail "$MNT is busy; stop whatever uses it and run this again."
	fi
	sudo sed -i "\| $MNT |d" /etc/fstab
	sudo systemctl daemon-reload
	sudo rm -f "$SERVICE"
	sudo systemctl restart avahi-daemon
	echo "Detached. The drive can be unplugged."
}

format() {
	DISK="$(readlink -f "$1")"
	[ "$(lsblk -dno TYPE "$DISK" 2> /dev/null || true)" = disk ] || fail "$1 is not a whole disk."
	ROOT_DISK="$(lsblk -nrpo PKNAME "$(findmnt -n -o SOURCE /)")"
	[ "$DISK" != "$ROOT_DISK" ] || fail "$DISK is the disk this host runs from."
	if lsblk -nro MOUNTPOINTS "$DISK" | grep -q .; then
		fail "$DISK has mounted partitions; unmount them first."
	fi

	lsblk -o NAME,SIZE,MODEL,FSTYPE,LABEL "$DISK"
	printf 'Everything on %s will be erased. Type the disk name (%s) to continue: ' "$DISK" "${DISK##*/}"
	read -r answer
	[ "$answer" = "${DISK##*/}" ] || fail "Not confirmed; nothing changed."

	sudo apt-get update -qq
	sudo apt-get install -y -qq parted e2fsprogs
	sudo wipefs -a "$DISK" > /dev/null
	sudo parted -s "$DISK" mklabel gpt mkpart timemachine ext4 1MiB 100%
	sudo partprobe "$DISK"
	sudo udevadm settle
	PART="$(lsblk -nrpo NAME "$DISK" | sed -n 2p)"
	[ -n "$PART" ] || fail "No partition appeared on $DISK."
	sudo mkfs.ext4 -q -F -m 0 -L timemachine "$PART"
}

mount_drive() {
	PART="$(sudo blkid -L timemachine)" || fail "No drive labelled timemachine is connected."
	UUID="$(sudo blkid -s UUID -o value "$PART")"
	# Containers need these on a new host; both are already there on one that has run this.
	sudo apt-get install -y -qq avahi-daemon > /dev/null
	sudo mkdir -p "$MNT"
	# Nothing can be written to the folder itself while the drive is missing.
	sudo chattr +i "$MNT"
	sudo sed -i "\| $MNT |d" /etc/fstab
	echo "UUID=$UUID $MNT ext4 defaults,noatime,nofail,x-systemd.device-timeout=10 0 2" |
		sudo tee -a /etc/fstab > /dev/null
	sudo systemctl daemon-reload
	sudo mount "$MNT"
	sudo touch "$MNT/.centcom-timemachine"
}

# Lets the shares show up in System Settings > Time Machine on the home network.
announce() {
	shares="$(sed -n 's/^TIMEMACHINE_SHARES=//p' .env 2> /dev/null | tail -n 1)"
	{
		echo '<?xml version="1.0" standalone="no"?>'
		echo '<!DOCTYPE service-group SYSTEM "avahi-service.dtd">'
		echo '<service-group>'
		echo '  <name replace-wildcards="yes">%h</name>'
		echo '  <service><type>_smb._tcp</type><port>445</port></service>'
		echo '  <service><type>_adisk._tcp</type><port>9</port>'
		echo '    <txt-record>sys=waMa=0,adVF=0x100</txt-record>'
		n=0
		for share in ${shares:-mac1 mac2}; do
			echo "    <txt-record>dk$n=adVN=$share,adVF=0x82</txt-record>"
			n=$((n + 1))
		done
		echo '  </service>'
		echo '</service-group>'
	} | sudo tee "$SERVICE" > /dev/null
	sudo systemctl restart avahi-daemon
}

case "$1" in
	--detach)
		detach
		exit 0
		;;
	--attach | /*)
		if findmnt -n "$MNT" > /dev/null 2>&1; then
			fail "$MNT is already mounted."
		fi
		[ "$1" = --attach ] || format "$1"
		;;
	*) fail "Usage: $0 <disk> | --attach | --detach" ;;
esac
mount_drive
announce
echo "Drive ready at $MNT. Next: docs/timemachine.md."
