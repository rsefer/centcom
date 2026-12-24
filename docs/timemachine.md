# Time Machine

An external 4 TB drive on westcom that Macs back up to with Time Machine, at home or over
Tailscale. It is **not** in the centcom backups.

## Setting up a drive

1. Plug it into a USB 3 port and find it: `ls -l /dev/disk/by-id/ | grep -v part`.
2. **This erases it.** On westcom, from `~/centcom`:
   `./scripts/setup-timemachine.sh /dev/disk/by-id/<drive>`
3. The share needs `TIMEMACHINE_PASSWORD` (`make env-set KEY=TIMEMACHINE_PASSWORD HOST=all`).

## Adding it to a Mac

At home: System Settings > General > Time Machine > Add Backup Disk, pick the share, sign
in as `timemachine`. Give each Mac its own share (`mac1`, `mac2`). Turn on encryption.

To back up away from home as well, add it by address instead, so one setup works in both
places: in Finder, Go > Connect to Server, `smb://westcom/mac1` (Tailscale on), then choose
it in Time Machine. Do the first backup at home on a cable.

## Limits

Each share is capped at `TIMEMACHINE_MAX` (default 1500G; Samba's G is 1024³ bytes), so two Macs stay under the 85%
disk alert on a 4 TB drive. With one Mac, `TIMEMACHINE_SHARES=mac1` and `TIMEMACHINE_MAX=2800G`.
If you change the shares after setup, also edit
`/etc/avahi/services/centcom-timemachine.service` on westcom to match, then deploy.

## If the drive drops out

The share refuses to run without the drive (it never writes to the system disk), the live
status page shows **Not mounted** and `alert-watch.py` emails. Reconnect it, then
`sudo mount /mnt/timemachine` on westcom.

## Monitoring

The drive is listed under `[[disks.<host>]]` in `services.toml`. From that the live status
page shows its use, `alert-watch.py` emails when it is full or missing, Beszel charts its
space and the README diagram lists it. Its USB bridge passes no SMART data, so nothing
reports the drive's health.

## Moving it to another host

The backups stay on the drive. Wait for any running backup to finish.

1. On the old host, from `~/centcom`: `./scripts/setup-timemachine.sh --detach`
2. Move the drive, then on the new host: `./scripts/setup-timemachine.sh --attach`
3. Here: `make move-timemachine HOST=<new>`, then `make test`, commit, push and `make deploy`.
4. On each Mac, add the disk again as `smb://<new>/<share>` and choose to use the existing backup.
