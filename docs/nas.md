# NAS (Time Machine)

`nas` is a Time Machine destination for the Macs on the network. It runs on **westcom**, a
Lenovo ThinkCentre M920q Tiny (i5-8500T, 16 GB, 256 GB NVMe) with a 4 TB external HDD, as one
container (`mbentley/timemachine`: Samba with Apple's `fruit` extensions, plus Avahi so Macs find
it). It is a plain SMB share, not a web application, so it has no dashboard card, Caddy route or
DNS name; Macs reach it by Bonjour on the LAN or by `smb://westcom/TimeMachine`.

westcom is a general host. Anything else that should run on it goes in `docker-compose.westcom.yml`
like the other hosts, and `services.toml` placements can name it.

## What makes it reliable

Most failed home NAS setups die the same few ways, and each has a specific defence here.

| Failure | Defence |
| --- | --- |
| The disk is not mounted (loose USB cable, slow spin-up at boot) and backups fill the NVMe | The mount point is made immutable while unmounted, the container bind-mounts it with `create_host_path: false`, and its entrypoint refuses to start without the marker file `.centcom-nas` on the disk. Docker keeps retrying, so it starts by itself once the disk appears. |
| The disk drops mid-backup and ext4 remounts itself read-only | The health check fails when `/nas` is not `rw` or the marker is gone. Self-heal restarts a container that stays unhealthy for five minutes, and the entrypoint refuses a read-only disk. |
| A missing disk stops the host booting | The fstab line has `nofail`, so the host boots and Docker, Tailscale and the other services run without the NAS. |
| exFAT/NTFS/HFS+ disks corrupt Time Machine sparsebundles | Format ext4 (instructions below); `check-nas.sh` fails for any other filesystem. |
| The disk fills and the filesystem fragments | The share is capped at `NAS_SIZE_LIMIT` (default 3 TB on a 4 TB disk). Time Machine thins old backups to stay under it. |
| An image update changes SMB behaviour under a working backup | The image is pinned to a dated tag; upgrades are deliberate. |
| Samba or Avahi dies inside the container | The health check requires `smbd`, `avahi-daemon` and port 445 to answer. |
| A dying disk | `make check-nas` reads SMART. Nothing emails about it yet (see Not done yet). |

## Hardware and operating system

- Install **Debian** (12 or 13, amd64), not Ubuntu, following
  [A host that is not a Raspberry Pi](hosts.md#a-host-that-is-not-a-raspberry-pi) (installer choices,
  BIOS power-on setting, watchdog).
- Give westcom a DHCP reservation on the router. Time Machine finds it by Bonjour, but a fixed
  address makes `ssh` and troubleshooting simpler.
- Use a **self-powered** drive or an enclosure with its own supply, and a UASP-capable USB 3
  enclosure (`lsusb -t` shows `Driver=uas`). Bus-powered drives on a Tiny PC are a common cause of
  dropouts. Keep the NVMe for the OS and Docker; the HDD holds only backups.
- The host must not run its own Samba or Avahi, because the container uses ports 445 and 5353:
  `sudo systemctl disable --now smbd nmbd avahi-daemon avahi-daemon.socket` (ignore "not found").

## Setting it up

1. **Provision westcom** like any host: add its Tailscale IP to `.env` as `TAILSCALE_IP_WESTCOM`
   (done for you by the script), then from your workstation
   `make new-host HOST=westcom ADDR=<address> SSH_USER=<login>` (see
   [Adding or replacing a host](hosts.md#adding-or-replacing-a-host)), which runs the preflight
   check first. The Raspberry Pi parts (boot order, `make clone-disk`) do not apply. Until the disk below exists, the `nas` container
   restarts every few seconds with "NAS disk is not mounted"; everything else works.
2. **Format the disk.** This erases it. Identify it by serial, never `/dev/sdX`, which can change:
   ```sh
   ls -l /dev/disk/by-id/ | grep -v part
   DISK=/dev/disk/by-id/usb-<your-disk>
   sudo wipefs -a "$DISK"
   sudo parted -s "$DISK" mklabel gpt mkpart centcom-nas ext4 1MiB 100%
   sudo mkfs.ext4 -L centcom-nas -m 1 "${DISK}-part1"
   ```
3. **Mount it** so that a missing disk can never leave backups on the NVMe:
   ```sh
   sudo mkdir -p /mnt/nas
   sudo chattr +i /mnt/nas        # while nothing is mounted: nothing can be written to the bare directory
   echo "UUID=$(sudo blkid -s UUID -o value "${DISK}-part1") /mnt/nas ext4 defaults,noatime,nofail,errors=remount-ro,x-systemd.device-timeout=60s 0 2" | sudo tee -a /etc/fstab
   sudo systemctl daemon-reload && sudo mount /mnt/nas
   sudo touch /mnt/nas/.centcom-nas
   sudo apt-get install -y smartmontools
   ```
   Use another directory with `NAS_DISK_DIR` in `.env` if you prefer.
4. **Set the password** the Macs will use. In `.env` on westcom (and your shared copy), set
   `NAS_PASSWORD` to a long random value (`openssl rand -base64 24`), the password of the
   `timemachine` account. Optionally set `NAS_SIZE_LIMIT`, `NAS_UID` and `NAS_GID`
   (see `.env.sample`).
5. **Deploy** with `make deploy HOST=westcom`, then on westcom run `sudo make check-nas`. Every
   line should say `ok`.
6. **Add westcom to Beszel** (Add System, westcom's Tailscale IP, port `45876`), like the other
   hosts in [Applications](applications.md#host-monitoring-beszel).
7. **Apply the Tailscale policy** (`make policy-check`, `make policy-apply`): it adds a grant for
   tcp 445 to members so Macs away from home can reach the share.

## Using it from a Mac

System Settings, General, Time Machine, **Add Backup Disk**, choose **TimeMachine on westcom**,
sign in as `timemachine` with `NAS_PASSWORD`, and turn on **Encrypt Backup**. The encryption
password is separate and lives only on the Mac and in your password manager: without it a restore
is impossible, and the NAS cannot help.

Away from home, over Tailscale, Bonjour does not cross the tailnet, so connect first with
Finder, Go, Connect to Server, `smb://westcom/TimeMachine` (or westcom's Tailscale IP). The first
backup of a Mac takes many hours; leave it plugged in. It continues automatically if interrupted.

Each Mac gets its own `<name>.sparsebundle` in the share. To retire a Mac's backups, delete its
sparsebundle from westcom (`/mnt/nas/timemachine`).

## Operating it

- `sudo make check-nas` (on westcom) checks the mount, filesystem, read-write state, marker,
  fstab, free space, SMART and the container. Run it after any outage and now and then anyway.
- `docker logs nas` shows Samba and Avahi. A Mac that cannot see the NAS usually means Avahi is
  not answering (is another Avahi or systemd-resolved mDNS on westcom holding port 5353?) or the
  Mac is on another VLAN or subnet.
- `docker compose ps nas` says `healthy` once the disk checks and both daemons pass.
- **A Mac says its backup is damaged or "could not be mounted"**: let Time Machine start a new
  backup, or on the Mac run `diskutil verifyVolume` on the mounted sparsebundle. Damage is almost
  always from the disk dropping mid-backup, so look at `dmesg` on westcom for USB resets.
- **Replacing the disk**: stop `nas` (`docker compose stop nas`), format and mount the new disk as
  above, start `nas`. The Macs then make fresh full backups. Data on a failed disk is gone.
- **Upgrading** the image: read the upstream release notes, change the tag in
  `services/nas/compose.yaml`, `make deploy HOST=westcom`, confirm a Mac still backs up, and
  check `make check-nas`. To go back, restore the old tag.

## Not backed up

The data is itself a backup of other machines, and 4 TB is too large for the S3 backup, so
`backup.sh` does not copy it and `nas` is not in the registry's `backup` tables. The share's only
copy of a Mac's history lives on one disk. Treat it as a convenience copy of the Macs, not an
archive; keep anything irreplaceable somewhere else too.

## Not done yet

This is a first version. Known gaps, in rough order of value:

- Email alerts for the disk (SMART, filling up, read-only) and for a Mac that has not backed up for
  days. `make check-nas` reports them but nothing runs it on a schedule yet.
- Registry support for services that are not HTTP sites, so `nas` could appear in `services.toml`
  with a TCP probe and a dashboard card. Until then it is a host-level service in
  `docker-compose.westcom.yml`.
- A second copy of the data (a second disk or another host).
- A provisioning script for the disk. Formatting is manual on purpose; one wrong device name wipes
  the wrong disk.
