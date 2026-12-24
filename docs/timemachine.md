# Time Machine

An external drive on westcom that Macs back up to with Time Machine, at home or over
Tailscale. It is **not** in the centcom backups. The code is in place but switched off
until the drive is connected.

## Switching it on

1. Plug the drive into a USB 3 port and find it: `ls -l /dev/disk/by-id/ | grep -v part`.
2. **This erases it.** On westcom, from `~/centcom`:
   `./scripts/setup-timemachine.sh /dev/disk/by-id/<drive>`
3. Set the password: `make env-set KEY=TIMEMACHINE_PASSWORD HOST=all`.
4. In `docker-compose.westcom.yml`, add under `services:`

   ```yaml
     timemachine:
       extends:
         file: services/timemachine/compose.yaml
         service: timemachine
   ```

5. In `services.toml`, add the drive and extend westcom's `[hardware]` line:

   ```toml
   [[disks.westcom]]
   name = "timemachine"
   label = "Time Machine drive"
   path = "/mnt/timemachine"
   ```

6. Remove `timemachine` from `waiting` in `tests/test_host_files.py`, run `make diagram`
   and `make test`, then commit, push, `make policy-apply` and `make deploy`.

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
