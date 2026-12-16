# Bringing up a new host from scratch

Everything between an unboxed machine and the point where `make new-host` can take over, then
what to check afterwards. westcom (a Lenovo ThinkCentre M920q Tiny) is the worked example;
Raspberry Pi differences are marked. What `make new-host` itself does is in
[Hosts](hosts.md#adding-or-replacing-a-host).

Replacing a dead host is the same playbook from step 3: the repo side (step 1) already exists.

## 1. Decide and change the repo

On your workstation, on a branch:

1. Pick a lowercase name (`westcom`). It becomes the hostname, the Tailscale name, the SSH name and
   the `TAILSCALE_IP_<NAME>` key.
2. `docker-compose.<name>.yml`: copy `docker-compose.westcom.yml` and keep what the host needs. The
   minimum is `status-agent` and `beszel-agent` (the dashboard and monitoring), plus its
   volumes and the external `caddy_net` network. Add the services it will run.
3. List the host in `hosts` in `services.toml`. Keep `eastcom` last (it is the alert watcher).
4. Add `TAILSCALE_IP_<NAME>=` to `.env.sample`.
5. Add the host to the table in [Hosts](hosts.md#multiple-hosts) and to
   [Resilience](resilience.md) if its outage matters.
6. If it serves something over a new port, add a grant to `tailscale/policy.hujson` and policy
   tests, then `make policy-check` and `make policy-apply`.
7. `make generate && make test`, commit, and **push to `main`**: `new-host` refuses a host whose
   compose file is not on `origin/main`, and the machine clones from there.

## 2. Workstation prerequisites

- Tailscale running on the workstation, logged in to the same tailnet (it resolves `<name>` by
  MagicDNS once the host joins, and `make deploy` relies on that).
- An SSH key (`ls ~/.ssh/id_ed25519.pub`; otherwise `ssh-keygen -t ed25519`).
- The shared `.env` in this checkout, filled in (it is copied to the host). Optional keys:
  `TS_AUTHKEY` (a reusable auth key tagged `tag:centcom`, created at Tailscale admin, Settings, Keys,
  so enrolment needs no browser) and `LAN_SUBNET` (default `192.168.4.0/22`).
- `ssh`, `scp`, `git`, `python3` and `make`. The repo is public, so the host needs no credentials to
  clone it.
- When replacing a host, delete the old machine in the Tailscale admin console first, or the new one
  joins as `<name>-1`.

## 3. Hardware

| | Raspberry Pi | PC (westcom) |
| --- | --- | --- |
| Power | official 27 W supply (Pi 5) | the supplied brick |
| Storage | SSD or NVMe preferred over microSD, see [Booting from an external disk](hosts.md#booting-from-an-external-disk) | internal NVMe or SSD for the OS |
| Network | Ethernet | Ethernet; Wi-Fi is not reliable enough for a server |
| BIOS | none | set *After Power Loss* to *Power On* (so it returns after an outage); leave any watchdog or TCO timer enabled |

Data disks (westcom's 4 TB HDD) are not part of this playbook; the service's own doc covers them
([NAS](nas.md#setting-it-up)). Leave them unplugged or unformatted until the host is provisioned.

## 4. Install the operating system

**Raspberry Pi.** Use Raspberry Pi Imager with Raspberry Pi OS Lite (64-bit): choose a login
user, your SSH public key (or a password) and the network, then boot. The Pi answers to
`raspberrypi.local` (or the hostname you chose) via mDNS.

**PC.** Debian 12 or 13, amd64. Not Ubuntu: the scripts add Debian's Docker and log2ram repositories
and `new-host` refuses it.

1. Download the Debian *netinst* ISO, write it to a USB stick (Balena Etcher or `dd`) and boot from
   it. On a ThinkCentre press F12 for the boot menu.
2. Choose the plain **Install** (text installer). Hostname: your name (the script sets it again).
   Domain: blank.
3. **Leave the root password blank.** The installer then installs `sudo` and puts your user in
   the `sudo` group. With a root password it installs no `sudo`, and everything after fails.
4. Create your login user. Use the same name on every host if you can; it is `SSH_USER` later.
5. Partitioning: *Guided, use entire disk*, all files in one partition. Select only the NVMe/SSD;
   do **not** select the data disk.
6. Software selection: untick every desktop environment and the print server. Keep only
   **SSH server** and **standard system utilities**.
7. Install GRUB to the NVMe/SSD, remove the USB stick, reboot.
8. Log in on the console and note the address: `ip -4 addr show scope global`.

## 5. Make it reachable

1. **Reserve the address** on the router (DHCP reservation by MAC), then renew or reboot so the
   machine takes it. A fixed address makes every later step predictable.
2. **Copy your key:** `ssh-copy-id <login>@<address>`. Without it `new-host` asks for the password
   at every step and `make deploy` (which is non-interactive) cannot reach the host.
3. **Tell SSH how to find it.** A plain Debian install has no Avahi, so it does not answer to `<name>.local`, but the deploy, drift
   check and Tailscale IP sync scripts connect to `<name>.local`. Add to `~/.ssh/config` on the
   workstation (and on any other machine that runs them):

   ```
   Host westcom.local
       HostName westcom
       User <login>
   ```

   `westcom` resolves over Tailscale once the host has joined. Until then, use `ADDR` below. A Pi
   whose hostname answers over mDNS needs none of this unless its login differs from yours.
4. **Do not install Avahi, Samba or `systemd-resolved`'s mDNS on a host that will run the NAS**: its
   container needs ports 445 and 5353.

## 6. Check, then provision

```sh
ssh <login>@<address> sh -s < scripts/preflight-host.sh      # read-only; fix any FAIL
make new-host HOST=westcom ADDR=<address> SSH_USER=<login>
```

`new-host` repeats the preflight, so the first command only saves a round trip. Have a browser ready
unless `TS_AUTHKEY` is set: Tailscale prints a login URL partway through, and `sudo` may prompt for
your password. The run ends with the machine rebooted and `make check-services` run from it. A failed
run is safe to repeat.

## 7. Verify

On your workstation:

```sh
make check-hosts        # no drift; the new host is listed and clean
make check-tailscale-dns
```

On the host (`ssh <login>@westcom`):

- `docker ps` lists the services from its compose file, all healthy; `tailscale status` shows
  `tag:centcom`.
- `systemctl list-timers | grep centcom` shows the self-heal timer; `crontab -l` shows the jobs;
  `ls /dev/watchdog` exists (a PC without it needs the BIOS watchdog enabled).
- `cd ~/centcom && git status` is clean on `main`.
- Pull the power cable, plug it back in, and confirm it returns on its own within a few minutes. This
  is the test that matters for a host that must be reliable.

## 8. Finish by hand

- Approve the node's subnet route and exit node in the Tailscale admin console if the tag is missing.
- Add it to the Beszel hub as a system (its Tailscale IP, port `45876`); the agent uses the shared
  `BESZEL_AGENT_KEY` already in `.env` ([Applications](applications.md#host-monitoring-beszel)).
- `make deploy` once, so every host agrees on the commit and `.env` IPs.
- Anything else configured by IP outside the repo (client DNS, router).
- Then the service's own setup (for westcom, the disk: [NAS](nas.md#setting-it-up)).

## When something fails

| Symptom | Cause and fix |
| --- | --- |
| `Cannot SSH to ...` | wrong `ADDR`, SSH server not installed, or `.local` does not resolve: use the IP |
| Preflight: `sudo is not installed` | a root password was set at install. As root: `apt-get install sudo && usermod -aG sudo <login>`, log in again |
| Preflight: OS is Ubuntu or another | reinstall Debian; the repositories are Debian's |
| `docker-compose.<name>.yml is not on origin/main` | push the repo changes from step 1 |
| `<name> cannot clone` | the machine has no internet or DNS; fix the network and rerun |
| Joined as `<name>-1` | a stale machine named `<name>` exists; delete it in the Tailscale console, then `sudo tailscale set --hostname=<name>` |
| `make deploy` cannot reach it | key not copied, or the `~/.ssh/config` entry from step 5 is missing |
| Self-heal reboots it repeatedly | `journalctl -u centcom-self-heal` and `/var/lib/centcom-selfheal/events.log` say which check failed |
