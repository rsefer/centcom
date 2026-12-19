# Dev environment

`dev` is a persistent shell for running Claude Code and everyday dev CLIs away from
your laptop. It is one container with SSH, tmux, git, gh, Node, Python and the Claude
Code CLI, and a home directory kept in the `dev_home` volume. Start work from the
laptop, detach, and Claude keeps running.

It runs on eastcom for now. It is not tied to a host: see [Moving it](#moving-it-to-another-host).
It is not a web app, so it has no Caddy route, dashboard card or registry entry in
`services.toml`; it is reached by SSH on the host's Tailscale IP, port 18092.

## Isolation

`dev` runs code an agent chooses, often with Claude's permission prompts off, so it is
cut off from everything else here:

- It is **not on `caddy_net`**. It has its own bridge, `dev0`, and cannot reach other containers.
- `scripts/dev-firewall.sh` limits that bridge's egress to the **public internet**. The
  tailnet (`100.64.0.0/10`, which includes Vaultwarden, Executor, Doop and the Pi-holes),
  the LAN, other Docker networks and the host itself are all blocked. DNS goes to
  `9.9.9.9` (`DEV_DNS`) because the Pi-holes are tailnet addresses.
- It runs as an unprivileged user, with **no capabilities, no sudo, no Docker socket and no bind
  mounts**. It cannot see this repository or `.env`. sshd runs as that user too, so it can
  log in as nobody else.
- Only admins on the tailnet can reach port 18092, and not the other hosts
  ([policy](networking.md)). Login is by key only.

The firewall is a systemd unit that reapplies the rules at boot and when Docker restarts.
You install it once by hand (it needs sudo, which a deploy does not have). `make reload`
then checks it before it starts the stack and stops if it is missing or was installed from
older rules, so a deploy never starts `dev` unfiltered. `tests/test_dev_service.py` fails if any of this is weakened.

What `dev` can still do: read and write its own volume, use your Claude login and GitHub
token (below) and reach the internet. Give it only credentials you could lose.

## Setting it up

1. Put your SSH public key in `.env` as `DEV_SSH_PUBLIC_KEYS` on the host that runs
   it: the whole line of the key you use from your laptop (`cat ~/.ssh/id_ed25519.pub`), in
   double quotes, and `|` between several keys. Optionally `DEV_GH_TOKEN`, a fine-grained GitHub token
   limited to the repositories it needs (contents read/write; leave `main` protected so it
   can only push branches). Limits and an optional Claude Code pin are in `.env.sample`.
2. `make policy-apply` to open port 18092 to admins.
3. Install the firewall once, on the host that runs `dev` (it asks for the sudo password):
   `ssh -t eastcom 'cd ~/centcom && sh scripts/dev-firewall.sh install'`. Run it again if
   a later deploy says the rules changed.
4. `make deploy HOST=eastcom`. The first run builds the image, which takes several
   minutes on a Pi.
5. Add this to `~/.ssh/config` on your laptop (use the host's Tailscale name or IP):

   ```
   Host dev
     HostName eastcom
     Port 18092
     User dev
     IdentityFile ~/.ssh/id_ed25519
     IdentitiesOnly yes
     ServerAliveInterval 30

   Host devt
     HostName eastcom
     Port 18092
     User dev
     IdentityFile ~/.ssh/id_ed25519
     IdentitiesOnly yes
     ServerAliveInterval 30
     RequestTTY yes
     RemoteCommand tmux new -A -s main
   ```

   `ssh devt` attaches to a tmux session that survives disconnects; `dev` is a plain
   shell and is the one to use for `scp`, `rsync` and port forwarding (`ssh -L 3000:localhost:3000 dev`).
6. Run `claude` once and sign in with your subscription: it prints a URL to open on
   your laptop and asks for the code back. The login stays in `dev_home`.
7. Git access: `DEV_GH_TOKEN` makes `gh` and git over HTTPS work immediately. For SSH
   instead, run `ssh-keygen -t ed25519` in `dev` and add the public key as a deploy
   key on each repository.

Clones go under `~/work`. Run `git config --global user.name` and `user.email` once.

## Operating it

- **Claude Code and Rex follow their latest releases.** Each `make deploy` looks up the
  current versions (`scripts/dev-latest.py`) and passes them to the image build, which
  rebuilds only the layer for whichever one changed; a deploy with nothing new leaves the
  running container alone. The last lookup is kept in `.dev-latest.env` on the host, so a
  deploy while the registry is unreachable builds the same versions again, and a rollback
  reuses it. If a release breaks something, set `DEV_CLAUDE_CODE_VERSION=<version>` in `.env`
  to pin Claude Code (remove it to follow latest again). Claude Code's own auto-update is off,
  since the install is read-only for the `dev` user.
- **A new release restarts `dev`.** The image is recreated, which ends tmux sessions. Rex's
  sessions are saved and come back (see [Rex](#rex)). Claude Code ships often, so expect a
  restart on most deploys that happen days apart; use `claude --resume` to pick a
  conversation back up.
- **Unpushed work is not backed up.** `dev_home` is exempt in `tests/test_backup_coverage.py`:
  push a branch, and sign in again after a loss. It is also written constantly by installs and
  builds, so run it from an SSD, not an SD card (see
  [Booting from an external disk](hosts.md#booting-from-an-external-disk)).
- **Limits.** 2 CPUs and 3 GB by default (`DEV_CPUS`, `DEV_MEM_LIMIT`). Size them to the
  host in Beszel; a Pi that also runs DNS should not be starved by a build.
- **Tools.** The image has no sudo and no Docker. Install per-user tools into `~/.local`, or add them to
  `services/dev/Dockerfile` and redeploy. Running containers inside `dev` is not supported.
- **Logs.** `docker compose logs dev` shows sshd logins. `docker exec -it dev bash` gets a
  shell from the host if SSH is broken.
- **Firewall.** `scripts/dev-firewall.sh status` shows the rules and `check` says whether deploys
  will accept them; `remove` takes them off, and the next deploy refuses to start `dev` until
  they are installed again.

## Rex

The container also runs a [Rex](https://www.superlogical.com/rex/docs/linux/installation)
server, so the Rex app on your Mac or iPhone can use `dev` as a remote host, with sessions
that outlive your connection. It is optional: SSH and tmux work without it.

- **Over SSH (the default).** With the `dev` alias from [Setting it up](#setting-it-up),
  `rex -S ssh://dev ls` lists sessions, and in Rex for Mac choose **Add Remote Host…** and
  enter `ssh://dev`. The server then listens only on a Unix socket inside the container, so
  there is no new port, and SSH's key login is what lets you in. A phone has no alias, so
  give it the full address: `ssh://dev@<tailscale ip>:18092`, with a key made in Rex's
  Settings > Remote Hosts and added to `DEV_SSH_PUBLIC_KEYS`.
- **On the tailnet (optional), for the Rex apps' own pairing.** Set `DEV_REX_TAILSCALE=1` in
  `.env` and the server joins the tailnet as `rex-dev`, at `https://rex-dev.<tailnet>.ts.net`.
  Rex has no sign-in of its own, so anyone who reaches that node gets a shell in `dev`, and
  the node's login is saved in the volume where anything running in `dev` can read it. So it
  must enrol as `tag:dev`, which the policy lets only admins reach (tcp 443) and gives no
  access of its own. A node enrolled as a person, which is what the apps' pairing creates by
  default, would hand its owner's whole tailnet access to whatever runs in the container.
  To enrol: apply the policy, remove any old `rex-dev` machine in the Tailscale admin
  console, run `docker compose exec dev rm -rf /home/dev/.local/state/rex/tsnet`, deploy, and
  open the sign-in link in `rex server status` (`docker compose exec dev rex server status`).
  The tag applies only at first enrolment. Tailscale's `rex server tailscale on` (what the
  apps call) lasts only until the server restarts, so rely on the setting, not the apps.
- **Sessions survive restarts, processes do not.** On `docker stop` Rex saves its sessions
  and restores their windows and terminals on the next start; the programs in them start again.
- **Install and upgrades.** `services/dev/install-rex.sh` installs the current stable release
  at build time, checking the archive against the checksum Rex publishes, instead of piping
  the install script to a shell. It also installs Rex's terminal type system-wide.
- The server's logs are in `docker compose logs dev`; its state and saved sessions are under
  `~/.local/state/rex` in the volume. Keep the Rex app on your devices up to date: a client and
  server a few releases apart may not agree on the protocol.

## Moving it to another host

1. On the new host, move the `dev` service, `dev_home` volume and `dev_net` network from
   `docker-compose.<old>.yml` to `docker-compose.<new>.yml`, using that host's
   `TAILSCALE_IP_<NEW>` in the port line, and set `DEV_SSH_PUBLIC_KEYS` in its `.env`.
2. To keep the login, clones and host key, stop `dev` on the old host and copy the volume:
   `docker run --rm -v centcom_dev_home:/v alpine tar -C /v -c . | ssh <new> 'docker run --rm -i -v centcom_dev_home:/v alpine tar -C /v -x'`.
   Skipping this starts clean: sign in again and re-clone.
3. Install the firewall there as above, then `make deploy HOST=<new>`, then point `HostName` in
   your SSH config at the new host. Remove `dev` and its volume from the old host.

The image builds for amd64 and arm64, so any host works.

## Not built yet

- **Handing a session from the laptop.** Claude keeps conversations as local files per
  working directory. The plan is a script that commits work to a branch, copies the
  conversation across, and runs `claude --resume` here. This needs a spike to check
  that resume works across machines and paths.
- **T3 Code.** A T3 Code server in this container, linked as an environment, would give handoff
  natively. The container's isolation would carry over unchanged.
- **Single-host stack.** `compose.single.yml` includes `dev` but publishes no port, so it is
  reachable only through `docker exec`, and `DEV_SSH_PUBLIC_KEYS` must be set there too.
