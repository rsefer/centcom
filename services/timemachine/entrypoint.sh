#!/bin/sh
# Writes smb.conf from the environment and runs smbd, one share per Mac, but only while
# the external drive is mounted at /disk.
set -eu

: "${TIMEMACHINE_PASSWORD:?Set TIMEMACHINE_PASSWORD}"
shares="${TIMEMACHINE_SHARES:-mac1 mac2}"
max="${TIMEMACHINE_MAX:-1500G}"
disk="${TIMEMACHINE_DISK:-/disk}"
conf="${TIMEMACHINE_CONF:-/etc/samba/smb.conf}"

# setup-timemachine.sh leaves this file on the drive. Without it /disk is the empty folder
# under the mount point, and backups would fill the system disk.
if [ ! -e "$disk/.centcom-timemachine" ]; then
	echo "The Time Machine drive is not mounted; waiting." >&2
	sleep 30
	exit 1
fi

cat > "$conf" <<CONF
[global]
   server role = standalone server
   server min protocol = SMB3
   disable netbios = yes
   smb ports = 445
   map to guest = never
   load printers = no
   disable spoolss = yes
   vfs objects = catia fruit streams_xattr
   fruit:aapl = yes
   fruit:model = TimeCapsule
   fruit:metadata = stream
   fruit:posix_rename = yes
   fruit:veto_appledouble = no
   fruit:nfs_aces = no
   fruit:wipe_intentionally_left_blank_rfork = yes
   fruit:delete_empty_adfiles = yes
CONF

for share in $shares; do
	case "$share" in
		*[!A-Za-z0-9_-]*) echo "Invalid share name: $share" >&2; exit 1 ;;
	esac
	mkdir -p "$disk/$share"
	chown timemachine:timemachine "$disk/$share"
	cat >> "$conf" <<CONF

[$share]
   path = $disk/$share
   valid users = timemachine
   read only = no
   fruit:time machine = yes
   fruit:time machine max size = $max
CONF
done

printf '%s\n%s\n' "$TIMEMACHINE_PASSWORD" "$TIMEMACHINE_PASSWORD" | smbpasswd -s -a timemachine > /dev/null
exec smbd --foreground --no-process-group --debug-stdout
