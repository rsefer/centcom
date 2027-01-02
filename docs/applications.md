# Applications

Notes for individual applications. To add a new one, follow [Adding an application](registry.md#adding-an-application).

## Vaultwarden

Vaultwarden runs only on southcom and is reached at `https://vault.${VPN_DOMAIN}`.
Northcom's primary Caddy proxies to it over Tailscale; southcom's standby Caddy
uses the local container. This keeps Vaultwarden available through the standby
proxy during a northcom outage after the documented
[manual failover](resilience.md#manual-proxy-failover), but there
is no data replication: a southcom outage takes Vaultwarden offline. The host
backup includes the complete `vaultwarden_data` volume, and a separate [encrypted
backup](backups.md#vaultwarden-encrypted-backup) of the vault runs daily; stop Vaultwarden before
restoring it with `scripts/restore.sh`. For initial account creation only, set
`VAULTWARDEN_SIGNUPS_ALLOWED=true` (`make env-set KEY=VAULTWARDEN_SIGNUPS_ALLOWED HOST=southcom`), deploy, create the account, then
set it back to `false` and deploy again. Keep signups closed.

## Doop

[Doop](https://github.com/doop-design/doop) is a multiplayer design canvas where people and AI agents work together (AGPL-3.0). It runs only on southcom, at `https://doop.${VPN_DOMAIN}`, as two containers: `doop` (the app) and `doop-db` (Postgres 16).

- Upstream publishes no container image, so `docker compose build` builds it from source on southcom (`services/doop/compose.yaml` uses Docker's git build context). The first build compiles the client and downloads Chromium, which the app uses for frame screenshots and PDF export, so expect several minutes and a few hundred MB of disk. Later reloads reuse the cache until the pinned tag changes.
- The build is pinned to a release tag in `services/doop/compose.yaml`. To upgrade, run `make env-set KEY=DOOP_REF HOST=southcom` (or change the default in the compose file) and deploy; database migrations run when the new container starts. Take a backup first, since there is no downgrade path.
- Set `DOOP_POSTGRES_PASSWORD`, `DOOP_AUTH_SECRET` and `DOOP_SECRETS_ENCRYPTION_KEYS` with `make env-set KEY=<name> HOST=southcom` before the first deploy (`.env.sample` has the generation commands). Without the first two Doop does not start; without the third it starts but stores credentials unencrypted. `DOOP_SECRETS_ENCRYPTION_KEYS` encrypts model keys and integration tokens that users connect; keep a copy outside the host, because losing it means users must reconnect them.
- Changing `VPN_DOMAIN` changes the origin Doop builds sign-in and OAuth URLs from; deploy after changing it.
- Without SMTP settings signups are open to anyone who can reach the site and auth emails (verification, password reset) are printed to `docker compose logs doop` rather than sent. The site is reachable only over Tailscale; set `DOOP_SIGNUP_EMAIL_DOMAINS` to limit signups, or create the accounts you need and turn signups off in the admin area. Email, OIDC and other sign-in options are not wired up here; add the variables to the `doop` service environment from upstream's `.env.example`.
- Realtime collaboration uses a WebSocket at `/ws`, and agents connect to `/mcp`. Caddy proxies the whole site, so both work with no extra route. Hosted MCP clients cannot reach the tailnet; use a client on a tailnet device (see openGym's remote MCP notes).
- Backups stop `doop` and `doop-db` briefly each night, then archive the `doop_pg` and `doop_data` volumes. Restore with `docker compose stop doop doop-db`, `./scripts/restore.sh doop_pg.tar.gz`, `./scripts/restore.sh doop_data.tar.gz`, then `docker compose up -d`.

## Executor

[Executor](https://executor.sh) is an MCP and integrations hub. It runs only on southcom, at `https://executor.${VPN_DOMAIN}`, from upstream's published single-container image (`ghcr.io/usefulsoftwareco/executor-selfhost`, amd64 and arm64). The container runs the API, MCP endpoint, auth, dashboard and an embedded PGlite database, so there is no Postgres sidecar.

- The image is pinned to the 2.x beta line in `services/executor/compose.yaml` (upstream publishes no floating `2` tag). To upgrade, run `make env-set KEY=EXECUTOR_VERSION HOST=southcom` and deploy. Back up first; it is a beta and there is no downgrade path.
- No secrets go in `.env`. Executor generates its auth secret, encryption key and install id into the `executor_data` volume (`/app/data`) on first start. Those keys are required to open the database, so restore the whole volume together, never the database alone. Keep a copy of a backup off the host.
- After the first deploy, open the site and finish **Set up Executor**: the first successful setup creates the organization and its owner. The site is reachable only over Tailscale, but do it before sharing the link.
- First boot can take a minute or more on a slow disk; `/health` answers 503 until the database is ready, and the image's own health check allows a 120 second start period. `scripts/reload.sh` waits up to 180 seconds for it to report healthy, so the post-deploy `make check-services` does not catch it mid-start. The container is limited to 1 GB; upstream publishes no minimum, so watch it in Beszel.
- Update checks and usage analytics are switched off (`EXECUTOR_NO_UPDATE_CHECK`, `DO_NOT_TRACK`).
- `EXECUTOR_URL_ALLOW_HTTP_ORIGINS` is a JSON list of exact origins exempt from Executor's outbound URL checks; **Connect a service** only reaches a tailnet-only MCP URL once its origin is listed (currently `https://gym.${VPN_DOMAIN}` and `https://ha.${VPN_DOMAIN}`, for the Home Assistant MCP at `/api/mcp` and its OAuth endpoints). Add an origin there for each further one, then recreate Executor.
- `EXECUTOR_APPS_ALLOW_PRIVATE_FETCH=true` lets Executor connect to tailnet and private addresses. Without it connecting another service here, such as openGym's MCP at `https://gym.${VPN_DOMAIN}/mcp`, fails with "Could not reach this MCP server" and `connecting to ... is not allowed` in `docker compose logs executor`. The trade-off: anything installed in Executor can then reach other tailnet services, so install only apps you trust. In the dashboard use **Connect a service** with the MCP URL; for openGym, link an API token (Settings > Integrations > API tokens in the gym app) through Executor's secure account link, never in chat.
- Executor's app web pages need a wildcard hostname and certificate (`EXECUTOR_APP_UI_BASE_URL`) and are not set up here. Hosted MCP clients and public OAuth callbacks cannot reach the tailnet; use a client on a tailnet device (see openGym's remote MCP notes). `EXECUTOR_TRUSTED_PROXIES` is not set, so its rate limits see Caddy rather than each client, which is fine for a tailnet-only site.
- Backups stop `executor` briefly each night, then archive the `executor_data` volume. Restore with `docker compose stop executor`, `./scripts/restore.sh executor_data.tar.gz`, then `docker compose up -d`.

## Host monitoring (Beszel)
- The Beszel hub is available at `https://beszel.${VPN_DOMAIN}`; its data is stored in the `beszel_data` volume. In the split deployment, the hub and its local agent run on southcom, and northcom and eastcom run separate agents.
- Agents use host networking and the read-only Docker socket for host and container metrics. The southcom agent connects over a shared Unix socket. The northcom and eastcom agents listen for authenticated SSH on their Tailscale IPs, port 45876, using the hub's public key; they do not use WebSocket tokens.
- Set `BESZEL_AGENT_KEY` and `BESZEL_AGENT_TOKEN` (`make env-set KEY=<name> HOST=all`) using the values provided by the hub for its local agent. In the hub, add or rename the local system to `southcom` with Host / IP `/beszel_socket/beszel.sock`. Add `northcom` and `eastcom` systems with their respective Tailscale IPs and port `45876`. For additional hosts, run an agent on each; the sync below adds the system.

### Systems and network monitors

- `scripts/sync-beszel-monitors.py` (`make beszel-monitors`, also run by `scripts/reload.sh` on the hub host) adds what the repo implies and the hub lacks. A system is added for each other host whose Compose file runs `beszel-agent` (its Tailscale IP, port 45876), unless one already has that name or address. It also adds network monitors: an HTTP monitor every 60 seconds for the dashboard and for each service (`https://<name>.${VPN_DOMAIN}<path>`), and a TCP port 53 monitor every 30 seconds for each Pi-hole host's Tailscale IP. They all run from the hub host's own Beszel system.
- It only adds. A monitor already present for the same system, protocol, target and port is left alone, so interval changes and other hand edits survive, and a service removed from the registry keeps its monitor until you delete it in the hub. To keep a service unmonitored, set `monitor = false` on it in `services.toml`; otherwise a monitor you delete by hand comes back on the next deploy.
- It needs a Beszel login (set with [`make env-set`](environment.md)): `BESZEL_HUB_EMAIL` and `BESZEL_HUB_PASSWORD` for a user that is not read-only and can see the hub host's system. Without them it prints "skipped" and the deploy carries on. `BESZEL_HUB_URL` (default `http://127.0.0.1:8090`) and `BESZEL_MONITOR_SYSTEM` (default the host's short hostname, which must match the system's name in the hub) are optional. A failure only prints a warning and never fails the deploy.
- Beszel does not document an API for monitors. The script writes to the hub's `systems` and `network_monitors` collections, which Beszel may change in a minor release; if it starts failing after a Beszel upgrade, add the monitor in the hub UI (Network Monitors) and check the script against the new schema.
- Preview with `make beszel-monitors DRY_RUN=1`. Monitors need agent version 0.20.0 or later.

## FreshRSS extensions
- Extensions are declared in `services/freshrss/extensions.conf` as `<repo URL> <latest | full commit SHA> <directory in repo>`. `scripts/reload.sh` runs `scripts/install-freshrss-extensions.sh` on hosts that run FreshRSS, which fetches each extension into `extensions/`, skipping any already at the wanted commit. `latest` installs the repository's current default-branch commit on every reload, so extensions update whenever you deploy or reload. Extensions run as PHP inside FreshRSS, so to freeze one, replace `latest` with a full commit SHA.
- Removing a line uninstalls that extension on the next reload. Only extensions the installer put there (marked by `.centcom-ref`) are removed; manually installed ones are left alone. Disable an extension in FreshRSS (Settings > Extensions) before removing it from the manifest. The manifest is currently empty.
- Newly installed extensions must be enabled once under Settings > Extensions. Enabled state and extension settings live in `data/`, which the backup includes. `extensions/` is also archived, so manually installed extensions survive a restore, and the next reload re-applies the manifest.
- To drop duplicate articles, use FreshRSS's built-in category setting (category gear > Filter actions > "Mark an article as read if an identical title already exists in the top n newest articles of the category") instead of an extension. `scripts/freshrss-category-defaults.sh` (`make freshrss-categories`, run on the host) enables the identical-title and identical-GUID rules, comparing against the newest 100 articles (`CATEGORY_DEDUP_N` changes this), on **every category of every user**. It only fills in categories that don't have the setting, so values you set by hand are kept; turning a rule off in the UI will be undone on the next run. `scripts/reload.sh` runs it after FreshRSS is healthy, so categories you add later are covered by the next deploy or reload. `make freshrss-categories DRY_RUN=1` lists what it would change. The rule marks the newer copy read and only applies to articles arriving after it is set; it compares feeds within one category, not across categories.

## Excalidraw
- Excalidraw is available at `https://draw.${VPN_DOMAIN}` through Caddy.
- Drawings autosave in the browser, not in a server volume. Export `.excalidraw` files to back them up or move them between devices.

## openGym
- [openGym](https://github.com/DuarteSantos8/openGym) is available at `https://gym.${VPN_DOMAIN}`.
- `opengym-app` uses the upstream `opengym-web` image to serve the browser app and proxy `/api/` to `opengym-api:3000`. In the split deployment, the web app also publishes a port on southcom's Tailscale IP for Caddy; the API does not publish a host port.
- Deploy with `docker compose pull opengym-api opengym-app && docker compose up -d opengym-api opengym-app`, then `docker compose up -d --no-deps --force-recreate caddy` to load the new route. Recreating Caddy refreshes its file bind mount if Git replaced the Caddyfile; a reload alone can still read the old file. Initial certificate issuance can take a few minutes.
- With Tailscale connected, open the gym URL in Safari and create your profile using a passkey. The first profile on a fresh instance becomes the admin; create yours before sharing access. Sign up as a profile rather than continuing as a guest: guest data stays in the browser.
- Install the [iPhone app](https://apps.apple.com/app/id6822275400). In the signed-in browser, open Settings > Account > **Pair the mobile app** and confirm your identity. In the iPhone app, choose **Connect to my server** and enter the gym URL (not `/api`) and the pairing code within five minutes.
- Keep Tailscale connected on the iPhone for pairing and sync. Workouts can be logged offline and sync when the server is reachable again. The browser app is useful for setup and administration even if you train almost exclusively in the iPhone app.
- The API handles mobile CORS and bearer-token authentication; do not add proxy authentication or CORS headers to this route.
- Accounts, passkeys, session secrets, workouts, and uploaded media persist in the `opengym_data` Docker volume. Back up the entire volume; stop `opengym-api` while taking a consistent backup. Changing `VPN_DOMAIN` changes the passkey hostname and requires new passkeys.

### Remote MCP (optional)
- `opengym-mcp` is upstream's official MCP-over-HTTPS container (`ghcr.io/duartesantos8/opengym-mcp`). It is stateless: no data volume and no secrets, and it reads and writes through `opengym-api` using each request's own scoped token. `opengym-app` proxies `https://gym.${VPN_DOMAIN}/mcp` to it, so there is no separate hostname, Caddy route or host port.
- Enable it by setting `COMPOSE_PROFILES=mcp` (starts the container) and `MCP=on` (enables it in the app) with [`make env-set`](environment.md), then deploy. Without both, `/mcp` answers with a JSON 503. Use `COMPOSE_PROFILES` so normal updates and boot recovery include the service.
- In the gym app, open Settings > Integrations > API tokens > New token. Tick only the categories the client may see, and "Change directly" only where it may write. The token is shown once. Revoking it stops access immediately.
- Configure a client with URL `https://gym.${VPN_DOMAIN}/mcp` and header `Authorization: Bearer ogt_...`. For Claude Code: `claude mcp add --transport http opengym https://gym.${VPN_DOMAIN}/mcp --header "Authorization: Bearer ogt_..."`.
- The gym host is reachable only over Tailscale. Hosted connectors (claude.ai, ChatGPT) and upstream's OAuth sign-in call from the vendor's servers, so they cannot reach it and are unsupported here. Use a client on a tailnet device, such as Claude Code or Claude Desktop with a local connection. Read results can be sent to the client's AI provider.
- Check `docker compose ps opengym-mcp` and `docker compose logs opengym-mcp` if a client cannot connect. To verify the route, `curl -i -X POST -H 'Content-Type: application/json' -d '{}' https://gym.${VPN_DOMAIN}/mcp` should return `401` with a JSON error asking for an `ogt_` token. `/mcp/health` is not proxied by `opengym-app` (it only forwards the exact path `/mcp`), so it redirects to the app instead.

## OpenNutrition

[openNutrition](https://github.com/DuarteSantos8/openNutrition) is openGym's sister app: a food, supplement and body-weight tracker with a barcode scanner and a built-in food database (AGPL-3.0). It runs only on southcom, at `https://nutrition.${VPN_DOMAIN}`, from upstream's published images (amd64 and arm64), as two containers: `nutrition` (the app) and `nutrition-db` (Postgres 17).

- The image is pinned to a release in `services/nutrition/compose.yaml`. To upgrade, read upstream's changelog, take a backup, run `make env-set KEY=NUTRITION_VERSION HOST=southcom` (tags have no leading `v`), then deploy. Migrations run when the new container starts. Postgres is on 17; do not change its major version without a dump and restore.
- Set `NUTRITION_POSTGRES_PASSWORD` with `make env-set KEY=NUTRITION_POSTGRES_PASSWORD HOST=southcom` before the first deploy (`.env.sample` has the generation command; use hex, because it goes into a connection URL). Without it neither container starts, and the rest of the stack is unaffected.
- Open the site over Tailscale and create the first account: it is always allowed and becomes the admin. After that `REGISTRATION_OPEN` is `false`, so anyone else needs an invite code (Settings > Account > Invites). Set `NUTRITION_REGISTRATION_OPEN=true` only if you want open sign-up. Accounts use passkeys bound to `https://nutrition.${VPN_DOMAIN}`, so changing `VPN_DOMAIN` needs new ones. `LOGIN_REQUIRED` is left on.
- Load the bundled foods once, after the first start. The app image has no seed tooling, so run upstream's tools image (the same version as the app; it supports arm64) on the stack's network, from the repo directory:

  ```sh
  docker run --rm --network caddy_net \
    -e DATABASE_URL="postgres://opennutrition:$(grep '^NUTRITION_POSTGRES_PASSWORD=' .env | cut -d= -f2-)@nutrition-db:5432/opennutrition" \
    ghcr.io/duartesantos8/opennutrition-tools:<pinned version> npm run db:seed
  ```

  The seed is small (363 USDA foods and 14 supplement labels). Upstream's [guide to more foods](https://github.com/DuarteSantos8/openNutrition/blob/main/docs/SELF_HOSTING.md#more-foods) (USDA, Swiss tables, Open Food Facts) uses the same image with the same `DATABASE_URL`, plus a mount for the downloaded files. Packaged products come from Open Food Facts on the first scan.
- Barcode scans query Open Food Facts live, and supplement search queries NIH's DSLD, so the container needs outbound internet. Set `NUTRITION_OFF_USER_AGENT` to a string with your contact, as Open Food Facts asks. The camera and push reminders need HTTPS, which Caddy provides.
- Meal photo analysis is off (`AI_PROVIDER=none`); the admin can enable a provider in Settings > Photo analysis. Photos are deleted right after analysis unless users choose to keep them.
- Linking openGym: `OPENGYM_URL` points at `https://gym.${VPN_DOMAIN}`. In openNutrition, Settings > Your data > Connected apps > **Link openGym** shows a code to enter in openGym (Settings > Integrations > Sister apps), which then reads daily totals and body weight. Settings > Your data > openGym does the reverse and reads weigh-ins from openGym with a pairing code from its **Pair the mobile app**. Both are read-only and need the other server to be reachable from the browser or server making the call; both are on the tailnet.
- The container is limited to 1 GB and Postgres to 512 MB; upstream publishes no minimum, so watch them in Beszel on first use.
- Backups stop `nutrition` and `nutrition-db` briefly each night, then archive the `nutrition_pg` (everything: accounts, diary, weights) and `nutrition_data` (only meal photos users chose to keep) volumes. Restore with `docker compose stop nutrition nutrition-db`, `./scripts/restore.sh nutrition_pg.tar.gz`, `./scripts/restore.sh nutrition_data.tar.gz`, then `docker compose up -d`. Each user can also export their own data as JSON (Settings).

## OpenClaw

[OpenClaw](https://docs.openclaw.ai) runs on westcom at `https://openclaw.<VPN domain>`, so it is there when no laptop is. It holds your service logins, so treat its token like a password.

Its container reaches the public internet and, on the tailnet, only the proxy hosts on port 443: not the LAN, other containers, or anything else on the tailnet. Give it services by their `https://<name>.<VPN domain>` address.

1. `make policy-apply`. Install the firewall once on westcom (it asks for the sudo password): `ssh -t westcom 'cd ~/centcom && sh scripts/dev-firewall.sh install'`. Then `make deploy`, which stops if the rules are missing or out of date.
2. Sign Claude in once on westcom: `docker exec -it openclaw claude auth login`.
3. Get the token: `docker exec -it openclaw openclaw gateway auth-token --show`.
4. Open the address and enter it. Approve each new browser with the code it shows: `docker exec -it openclaw openclaw pair <code>`. For an app, run the `openclaw devices approve ...` command it shows through `docker exec openclaw`.

Widgets and MCP Apps load from `https://openclaw-apps.<VPN domain>`, which proxies OpenClaw's sandbox port (18790). OpenClaw requires it to be a different origin from the app.

Its settings, memory, sessions and logins are in the `openclaw_home` volume. To restore it: `docker compose stop openclaw`, `./scripts/restore.sh openclaw_home.tar.gz`, then `docker compose up -d`. The container is limited to 3 GB (`OPENCLAW_MEM_LIMIT`). Startup can take a minute or more, so `scripts/reload.sh` waits up to 180 seconds for it to report healthy before the post-deploy checks.

The image (`services/openclaw/Dockerfile`) pins OpenClaw and Claude Code. Update them there, not from the app. It is backed up, logins included: set `BACKUP_AGE_RECIPIENT` for westcom so the off-site copy is [encrypted](backups.md#encrypting-off-site-copies).

## Hermes

[Hermes Agent](https://hermes-agent.nousresearch.com/docs) is on trial beside OpenClaw, on westcom at `https://hermes.<VPN domain>`. It has the same limits: the public internet and, on the tailnet, only the proxy hosts on port 443.

1. `make policy-apply`. Reinstall the firewall on westcom (sudo): `ssh -t westcom 'cd ~/centcom && sh scripts/dev-firewall.sh install'`. Then `make deploy`.
2. Sign Claude in once: `docker exec -it hermes claude auth login`.
3. Choose the model: `docker exec -it hermes hermes model`, then **Claude Code (subscription)**.
4. Get the password: `docker exec hermes cat /opt/data/webapp-password`. Open the address and sign in as `admin`.

The Claude subscription plugin is experimental and installs on first start, as do Hermes' default plugins.

To preview what OpenClaw would hand over, run this on westcom. Hermes cannot read OpenClaw's files, so the first command copies them into its volume.

```sh
docker run --rm -v centcom_openclaw_home:/from:ro -v centcom_hermes_data:/to alpine:3 \
  sh -c 'cp -R /from/.openclaw /to/openclaw-import && chown -R 10000:10000 /to/openclaw-import'
docker exec hermes hermes plugins install agent-importers
docker exec hermes hermes plugins enable agent-importers
docker exec hermes hermes import-agent openclaw --source /opt/data/openclaw-import --dry-run --yes
```

To import, run `docker exec -it hermes hermes import-agent openclaw --source /opt/data/openclaw-import`. Chat history, automations and OpenClaw's plugins do not come across. The copy holds OpenClaw's logins, so delete it afterwards: `docker exec hermes rm -rf /opt/data/openclaw-import`.

Everything is in the `hermes_data` volume. To restore it: `docker compose stop hermes`, `./scripts/restore.sh hermes_data.tar.gz`, then `docker compose up -d`. The container is limited to 5 GB (`HERMES_MEM_LIMIT`); the screen will not start with less than 1.5 GB of it free. Update the pins in `services/hermes/Dockerfile`, not from the app.

To end the trial, remove `services/hermes`, its entries in `services.toml`, `docker-compose.westcom.yml`, `scripts/` and `tailscale/policy.hujson`, then the `centcom_hermes_data` volume.
