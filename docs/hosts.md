# Hosts

How the hosts are laid out, how to provision or replace one, and the single-host install.

## Multiple hosts

`compose.single.yml` is the stack for a single host (see
[Single-host installation](#single-host-installation)). For the
split deployment, use the same repository, a private `.env` per host (generated from 1Password), and `centcom`
project name on each host. Create a host-specific `compose.yaml` symlink. Keep no
`docker-compose.yml` beside it, or `docker compose` warns about multiple config files:
Each host file extends the shared service definitions under `services/`.

| Host | Symlink target | Services |
| --- | --- | --- |
| northcom | `docker-compose.northcom.yml` | Caddy, Pi-hole, Pi-hole sync, Beszel agent, status agent |
| southcom | `docker-compose.southcom.yml` | Standby Caddy, Beszel, Excalidraw, FreshRSS, GoLink, openGym, Doop, Executor, Vaultwarden, OpenNutrition, status agent |
| eastcom | `docker-compose.eastcom.yml` | Secondary Pi-hole, Beszel agent, status agent, dev |

For example, on northcom run `ln -s docker-compose.northcom.yml compose.yaml`
from the repository root; use each host's matching target on the other hosts.
Leave `COMPOSE_FILE` unset. Set `TAILSCALE_IP_NORTHCOM`,
`TAILSCALE_IP_SOUTHCOM`, and `TAILSCALE_IP_EASTCOM` to the respective hosts'
Tailscale IPv4 addresses (`make sync-tailscale-ips` keeps them current).
Northcom's Caddy uses southcom's app ports; southcom's standby Caddy uses the
local app containers and eastcom's Pi-hole. Both serve the same hostnames
using separate certificate storage. These app ports are reachable directly
by devices allowed to connect to southcom over Tailscale, bypassing Caddy.
Pi-hole DNS is bound to the corresponding host's Tailscale IP. Point the existing
service DNS records at northcom after verifying the split.

Container stdout/stderr
logs rotate at 10 MiB and keep three files; Caddy access logs also rotate.

With a `compose.yaml` symlink, backups append the host's short hostname to
the shared `BACKUP_S3_PREFIX` (default `centcom`), producing paths such as
`centcom/northcom`, `centcom/southcom`, and `centcom/eastcom`. Each host backs up only services in
its Compose selection. The existing S3 policy must allow both prefixes. Install cron only after the
host's `.env` is configured, using `make setup-cron`. Future hosts can use
additional Compose selections and hostnames.

## Adding or replacing a host

`make new-host HOST=<name>` turns a freshly flashed Pi into a working host from
your workstation. It is also how you replace a dead Pi (for example after SD card
or disk failure); a replacement needs no data restore for hosts whose state is
rebuilt from the repo (eastcom's Pi-hole is refilled by northcom's `pihole-sync`). A host that
holds data, southcom above all, then needs `make restore-host` on it
([Rebuilding a host from a backup](backups.md#rebuilding-a-host-from-a-backup)).

Before running it:

1. A new host needs `docker-compose.<name>.yml` and an entry in `hosts` in
   `services.toml`; commit and push to `main`. A replacement already has both.
2. Flash Raspberry Pi OS Lite with Raspberry Pi Imager, setting a login user,
   your SSH key (or a password) and Wi-Fi/Ethernet. The hostname does not
   matter; the script sets it.
3. When replacing a host, delete the old machine in the Tailscale admin
   console first, or the new one registers as `<name>-1`.
4. Optional: a reusable auth key tagged `tag:centcom` as `TS_AUTHKEY` skips the
   browser login, and `LAN_SUBNET` overrides the advertised subnet (default
   `192.168.4.0/22`). Set them in the `CENTCOM local` 1Password Environment
   (`make env-set KEY=TS_AUTHKEY HOST=local`); they are used once and `TS_AUTHKEY`
   is removed from the Pi afterwards. A host with settings of its own gets a
   `CENTCOM <name>` Environment ([Environment and secrets](environment.md)).
5. The Pi must be able to clone and fetch this repository, as the other hosts do.

Then run `make new-host HOST=eastcom` (add `ADDR=raspberrypi.local` while the Pi
still has its default name, and `SSH_USER=<login>` if it differs from yours). It:

- clones the repo to `~/centcom` and writes its `.env` (mode 600) from the 1Password
  Environments, so `make new-host` needs `op` signed in;
- runs `scripts/provision-host.sh` on the Pi, which sets the hostname, selects
  the `compose.yaml` symlink, installs Docker and Tailscale, joins the tailnet as
  `tag:centcom` with the exit node and subnet route, records the node's Tailscale
  IP as `TAILSCALE_IP_<HOST>` in `.env`, runs `make harden`, creates `caddy_net`,
  installs cron and starts the stack, and on the DNS failover host (see
  [DNS failover](networking.md#dns-failover)) installs the `centcom-dns-failover` timer;
- reboots the Pi, waits for it, and runs `make check-services` from it. The reboot
  proves that log2ram and the `@reboot` recovery job work.

Each step is idempotent, so a failed run can simply be repeated. If the new
Tailscale IP differs from the one in 1Password, the script updates it there and in
the hosts' `.env` files, redeploys, and tells you to run `make deploy` so Caddy and
`pihole-sync` pick it up. Anything configured by IP outside the repo (Tailscale
DNS nameservers, client DNS, the Beszel hub's system entry) stays manual. To run
the on-Pi half alone, use `make provision HOST=<name> [REBOOT=1]` after cloning the
repo and writing its `.env` yourself (`python3 scripts/env-sync.py render <name> --bootstrap`
prints it).

To advertise the same subnet and an exit node from each Pi, run
`sh scripts/configure-routing.sh 192.168.4.0/22` on each host and approve both
devices' routes and exit nodes in the Tailscale admin console. Subnet routers
can provide failover; clients select exit nodes separately.

For manual control, `./scripts/setup.sh --bootstrap-only` installs only Docker and
Tailscale on a fresh Pi, without deploying services, configuring subnet routes or
adding the single-host cron jobs. Run it as the intended login user (not root).

## Booting from an external disk

A microSD card wears out under constant database writes (Vaultwarden, Karakeep,
Doop's Postgres), so a host that runs applications is better off on an SSD. This
covers a Pi 5; a Pi 4 works the same once its bootloader is current
(`sudo rpi-eeprom-update -a`). Pi 3 and older need different steps and are not
covered. Capacity is rarely the reason: the Docker volumes are small, and images
plus build cache are the bulk of the disk.

**Hardware.** Use a USB 3 SSD in a blue USB-A port, or an NVMe drive on an M.2 HAT.
Prefer a UASP-capable drive (`lsusb -t` shows `Driver=uas`); some cheap USB-SATA
bridges do not boot reliably. Power the Pi from the official 27 W supply; with
another supply, add `usb_max_current_enable=1` to `/boot/firmware/config.txt`.

**A new Pi.** Flash Raspberry Pi OS Lite to the disk with Raspberry Pi Imager
(instead of an SD card), then follow [Adding or replacing a host](#adding-or-replacing-a-host)
unchanged. The default boot order (`BOOT_ORDER=0xf461`, shown by
`vcgencmd bootloader_config`) tries the SD slot, then NVMe, then USB, so a Pi with no
card inserted already boots from the disk.

**An existing Pi (clone it).** Cloning keeps everything: Docker volumes, the Tailscale
identity, `.env`, cron and the paths the other scripts use. Nothing in the repo changes.

1. Plug the disk in and identify it by its serial, not `/dev/sda`, which can change:
   `ls -l /dev/disk/by-id/ | grep -v part`. **The disk is erased.** If it came from a Mac
   it holds an APFS volume; copy off anything you need first.
2. Take a backup (`make backup`) so a bad clone costs nothing.
3. Pick a quiet time and avoid the backup times (3:15 and 4:30). Every application on
   the host is down while it copies (about 20 to 40 minutes for 25 GB), so the other
   hosts' alert watchers will probably email that the host is down once it passes
   15 minutes. That is expected; see [Alerts](resilience.md#alerts).
4. On the Pi, from `~/centcom`:
   ```sh
   make clone-disk DISK=/dev/disk/by-id/usb-Samsung_PSSD_T7_<serial>-0:0
   ```
   It refuses the disk the Pi is running from, a partition, a disk with mounted
   partitions and a disk too small for what is in use, then asks you to type the disk
   name. Add `YES=1` to skip that prompt. It stops the stack and Docker, partitions the
   disk like the SD card (512 MiB boot, the rest ext4), copies `/` and `/boot/firmware`,
   points the copy's `fstab` and `cmdline.txt` at the disk's new partition IDs, then
   starts Docker and the stack again. It does this even when something fails, and
   it checks the copy's boot configuration before declaring success. The Pi keeps
   running from the SD card.
5. Put the disk ahead of the SD card: `sudo raspi-config`, Advanced Options, Boot Order,
   **NVMe/USB Boot** (NVMe, then USB, then the SD card as a fallback), then `sudo reboot`.
   Afterwards `vcgencmd bootloader_config | grep BOOT_ORDER` shows `0xf146` (NVMe, then
   USB, then SD) on a Pi 5, even with only a USB disk; models without NVMe show `0xf14`. If `raspi-config` asks
   to "Install latest local pieeprom-<date>.bin anyway?" because the installed
   bootloader is older than the `rpi-eeprom` package, answer Yes: it applies the
   package's current bootloader together with the new order at the next reboot
   (the same update `sudo rpi-eeprom-update -a` offers). No cancels the change.
6. Verify: `findmnt /` shows the disk's second partition (`/dev/sda2` or
   `/dev/nvme0n1p2`), and `make check-services` and `make check-hosts` pass.

If the disk does not boot, the Pi falls back to the SD card, which is untouched, and
runs as before. `journalctl -b` and the bootloader's own output on a monitor show why.

**Afterwards.** The SD card is now a stale copy of the host from clone day. If it ever
boots again (disk unplugged or failing), Vaultwarden, Doop and the rest would serve old
data. Take it out, or erase it with Raspberry Pi Imager before reusing it. The
disk does not replace [backups](backups.md): `~/centcom-backups` sits on the same
disk, so keep the S3 upload configured. TRIM already runs weekly (`fstrim.timer`).
log2ram still applies; it saves writes on any disk. To go back to the SD card,
set the boot order back to **SD Card Boot** and reboot.

## Single-host installation
1. Boot Raspberry PI using default Raspian image
2. Install git: `sudo apt install git`
3. Clone this repository or run `git clone https://github.com/rsefer/centcom.git && cd centcom`
4. Run `./scripts/setup.sh` or [install docker manually](https://docs.docker.com/engine/install/raspberry-pi-os/)
5. [Install Tailscale on-device](https://login.tailscale.com/admin/machines/new-linux)
	- run with the following flags but NOT with --accept-routes
	- --advertise-routes=192.168.0.0/24 --advertise-exit-node
6. Generate a Tailscale auth key for GoLinks from [Tailscale settings](https://login.tailscale.com/admin/settings/keys)
7. Fill in `.env`
	- `TAILSCALE_IP` is the host's Tailscale IPv4 address, available from `tailscale ip -4`
	- `GO_LINK_TS_AUTHKEY` is the GoLinks auth key
8. Select the single-host stack with `ln -s compose.single.yml compose.yaml`, then run `docker compose up -d --remove-orphans` to remove any previously deployed TSDProxy container.
