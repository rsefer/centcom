# Dev environment

`dev` is a persistent shell for running Claude Code and everyday dev CLIs away from
your laptop. It is one container with SSH, tmux, git, gh, Node, Python and the Claude
Code CLI, and a home directory kept in the `dev_home` volume. Start work from the
laptop, detach, and Claude keeps running.

It runs on westcom. It is not tied to a host: see [Moving it](#moving-it-to-another-host).
It is not a web app, so it has no Caddy route, dashboard card or registry entry in
`services.toml`; it is reached on the host's Tailscale IP, by SSH (port 18092), by [T3 Code](#t3-code) (18093)
and, if turned on, by [OpenClaw](#openclaw) (18094).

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
- Only admins on the tailnet can reach ports 18092 (SSH, key only), 18093 ([T3 Code](#t3-code),
  pairing required) and 18094 ([OpenClaw](#openclaw), token and approval required), and not the other
  hosts ([policy](networking.md)).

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
2. `make policy-apply` to open ports 18092 to 18094 to admins.
3. Install the firewall once, on the host that runs `dev` (it asks for the sudo password):
   `ssh -t westcom 'cd ~/centcom && sh scripts/dev-firewall.sh install'`. Run it again if
   a later deploy says the rules changed.
4. `make deploy HOST=westcom`. The first run builds the image, which takes several
   minutes.
5. Add this to `~/.ssh/config` on your laptop (use the host's Tailscale name or IP):

   ```
   Host dev
     HostName westcom
     Port 18092
     User dev
     IdentityFile ~/.ssh/id_ed25519
     IdentitiesOnly yes
     ServerAliveInterval 30

   Host devt
     HostName westcom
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

- **Claude Code, Rex, T3 Code and OpenClaw follow their latest releases.** Each `make deploy` looks up the
  current versions (`scripts/dev-latest.py`) and passes them to the image build, which
  rebuilds only the layer for whichever changed; a deploy with nothing new leaves the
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
- **Limits.** 2 CPUs and 8 GB by default (`DEV_CPUS`, `DEV_MEM_LIMIT`). Size them to the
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

## T3 Code

The container runs a [T3 Code](https://github.com/pingdotgg/t3code/blob/main/docs/user/remote-access.md) server from boot, on port 18093 of the host's Tailscale IP, admins only. Pairing is required.

- **Use it from the app.** Over SSH, open **Settings > Environments > Add environment > SSH** and enter `dev`; it adopts the running server.
- **Link it** (so your Mac's agents can delegate to `dev` and move threads there). First give the app a tailnet route: make a code with `ssh dev t3 pair`, then on `dev` in **Settings > Environments** choose **Add route** and enter `http://westcom.<tailnet>.ts.net:18093` and the code. Then use **Linked environments > Link**. Without that route the app only knows the container's internal address, which T3 Code refuses over plain HTTP. Use the full `.ts.net` name, not a short name or a `100.x` address. Leave **Also link dev back** off, since the firewall blocks the tailnet. The link is saved in `dev_home` and survives restarts, but expires after 30 days unused.
- **Versions.** The server follows the latest release like Claude Code and Rex; set `DEV_T3_VERSION` in `.env` to pin it. Update it by deploying, not from the app.
- **Restarts.** Recreating `dev` (a new release or a changed limit) stops running threads.
- **Logs.** `~/.t3/userdata/logs` in the container. Its stdout is discarded because it prints a pairing link.

## OpenClaw

An optional [OpenClaw](https://docs.openclaw.ai) assistant, running in the same container as an alternative to Claude Code. It is off by default: it takes about 1 GB of the container's memory just idling, so raise `DEV_MEM_LIMIT` if builds start running out.

1. `make policy-apply` to open port 18094 to admins.
2. To use the Claude login from [Setting it up](#setting-it-up), run this in `dev` while OpenClaw is still off (it refuses once the gateway is running): `openclaw models auth login --provider anthropic --method cli --set-default`.
3. `make env-set KEY=DEV_OPENCLAW_URL HOST=all`, giving the address you will open: `http://westcom.<tailnet>.ts.net:18094`. It refuses any other address. Only the host running `dev` uses the setting.
4. `make deploy HOST=westcom`.
5. `ssh -t dev openclaw gateway auth-token --show` prints the token. Open the address and enter it.
6. The page asks for approval, once per browser: run the `openclaw devices approve ...` command it shows in `dev`.

Other model providers can be connected at any time in **Settings > Models**.

- **Same isolation as the rest of `dev`.** It reaches the internet, not the tailnet or LAN, and its agents can read everything in `dev_home`, including your Claude login.
- **Plain HTTP**, carried over Tailscale's encryption, like T3 Code.
- **State** (config, token, memory) is in `~/.openclaw` in the volume, which is not backed up.
- **Versions.** Set `DEV_OPENCLAW_VERSION` to pin it. Update it by deploying, not from the app.
- **Off again.** Remove `DEV_OPENCLAW_URL` and deploy. Its state is kept.

## pm standby agent

The container can be [pm](https://github.com/SeferDesign/pm)'s standby agent: it takes
research, design, planning and AI questions while the Mac's agent is offline. It is off by
default. `pm agent install` needs systemd, so the entrypoint runs the agent instead.

1. In `dev`, with `claude` signed in, install Rust with [rustup](https://rustup.rs), then:

   ```sh
   git clone https://github.com/SeferDesign/pm.git ~/pm
   ~/.cargo/bin/cargo install --path ~/pm/cli --locked
   ~/.cargo/bin/pm login --device --url <pm API address>
   ```

2. `make env-set KEY=DEV_PM_STANDBY HOST=all`, entering `1`. Only the host running `dev` uses it.
3. `make deploy HOST=westcom`.

- **Check it.** `tail ~/.pm/agent.log` and `pgrep -af 'pm agent'`.
- **Update it.** `git -C ~/pm pull`, the `cargo install` line with `--force`, then
  `pkill -f 'pm agent --standby'`; it is back within 30 seconds.
- **Restarts.** Recreating `dev` stops work the standby is running.
- **Off again.** Remove `DEV_PM_STANDBY` and deploy.
- **Same isolation as the rest of `dev`.** The pm login is in `~/.pm`, which anything running
  in `dev` can read.

## Moving it to another host

1. On the new host, move the `dev` service, `dev_home` volume and `dev_net` network from
   `docker-compose.<old>.yml` to `docker-compose.<new>.yml`, using that host's
   `TAILSCALE_IP_<NEW>` in the port lines, and set `DEV_SSH_PUBLIC_KEYS` in its `.env`.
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
