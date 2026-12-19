# Hosts and services registry

Service Compose definitions inherit logging rotation and `restart: unless-stopped`
from `services/common/compose.yaml`. Its `networked-service` base also attaches
`caddy_net`; host-networked services use only `service-defaults`. These bases
are referenced with `extends`, not included as running services. Keep top-level
network and volume declarations in the consuming Compose files, since `extends`
does not import those resources. Health checks and application-specific settings
remain explicit.

The status agent probes its lightweight `/healthz` endpoint, independent of DNS,
backup and application checks. Karakeep's Chrome probes `/json/version` using
Bash's TCP support (the image has no curl/wget); Meilisearch probes `/health`.
Both dependency checks allow 60 seconds for startup. Excalidraw, OpenGym API,
OpenNutrition, Pi-hole and Vaultwarden retain their image-provided health checks. Health status
alone does not trigger Docker restarts; the existing self-heal timer restarts
containers that stay unhealthy for five minutes.

`services.toml` is the one place that lists hosts, services, where each runs,
and its published port. Commit changes to this registry, not generated files.
All output below is gitignored and generated during deployment. Run
`make generate` before using Compose directly in a fresh checkout:

- `services/caddy/generated/routes.caddy` defines the dashboard, each host's
  status endpoint, and all service subdomains. The handwritten
  `services/caddy/Caddyfile` imports it and keeps shared TLS and logging settings.
- `services/caddy/generated/<host>.env` and `single.env` give each Caddy its
  upstream addresses: container names for services on its own host, the
  owning host's Tailscale IP and published port otherwise. Host Compose files
  load their file with `env_file`; the single-host stack uses `single.env`.
  Tailscale IPs are still read from `TAILSCALE_IP_<HOST>` in `.env`.
- `services/caddy/generated/<host>.compose.yaml` supplies host port bindings
  derived from service placements, plus Caddy, status and Pi-hole DNS bindings.
  Host Compose files extend these small definitions, which in turn extend the
  handwritten service files. Images, volumes, dependencies and application
  settings remain handwritten. Set `compose` to the base directory under
  `services` when it differs from the container name (for example `freshrss`).
- `services/caddy/generated/status.env` supplies DNS resolver addresses from
  Pi-hole placement order and proxy addresses from `proxy.primary`/`standby`.
  Resolver hosts need not be the proxy hosts. `TAILSCALE_IP` remains a legacy
  fallback for the primary proxy's named address.
- `services/caddy/generated/pihole-sync.env` supplies Pi-hole sync URLs and
  password-variable references from the same placements and published ports.
  Generated files contain references, not resolved private addresses or passwords.
- `services/caddy/www/src/services.json` drives the dashboard's service cards
  and host list. It is gitignored: `make generate`, `make dashboard-build`,
  `make dashboard-test`, and `make reload` all write it, because the Caddy image
  builds the dashboard and needs it present.
- The status agent and `make check-services` read `services.toml` directly
  (mounted into the agent container), as does `make check-proxy`.
- `make dns-records [PROXY=primary|standby]` prints the A records the proxy
  needs; add `BATCH=1` for a Route 53 change batch to pass to
  `aws route53 change-resource-record-sets --change-batch file://...`.

A new container-backed service also needs its base Compose definition and a
host Compose entry extending the generated binding when it publishes a port.
Set that published port in its registry placement; no manual Caddy site block
or duplicate host port binding is needed.
`path` is only the dashboard/health-probe path. Set `proxy_path` to restrict
proxying to an exact path (for example `/mcp`); all other paths then return 404.
Omit it to proxy the entire site, including Pi-hole outside `/admin/`.
`make test` verifies generation and routing without requiring committed output.
The Caddyfile has no upstream defaults, so a missing variable fails loudly.
`make deploy` generates routes, upstreams and dashboard data on each host before
cron setup reads Compose configuration, then `scripts/reload.sh` regenerates
them before building or starting services. Boot recovery also generates them
before starting the stack. Generation errors stop these operations. Reloading
recreates Caddy and the status agent so they load changed files.

## Adding an application

Choose first. Prefer a service with an arm64 image, SQLite or a single container, a
pinned version tag, and state in one volume. Check the host's headroom in Beszel. An
app that runs on another machine on the tailnet needs only a registry entry with
`tailnet = "<machine>"` instead of `container`: it gets a card, DNS and a Beszel
monitor, but no backup, restore drill or self-heal from this repo.

Then scaffold it:

```sh
make new-service NAME=notes IMAGE=ghcr.io/org/notes:1.2.3 HOST=southcom PORT=3000
```

`NAME` is the subdomain, registry key and container name; `PORT` is the port the
container listens on. Optional: `TITLE`, `GROUP` (`tools`, `home` or `system`), `DATA`
(where the image keeps its data, default `/data`), `STATELESS=1` for no volume and no
backup, `DRY_RUN=1` to list the files without writing. It refuses an image without a
version tag or with a floating one (`latest`, `release`), an unknown host, and a name
that is already used, and writes nothing unless every change can be made. It creates:

- `services/<name>/compose.yaml`: the container on `networked-service`, a `<name>_data`
  volume, and `caddy_net`. Extend it with environment and settings.
- the `services.toml` entry, with the next free published port (the highest in use plus
  one) and, for an app with data, its `backup` table.
- the service and its volume in `docker-compose.<host>.yml` (`extends` does not import
  volumes, so each host file declares them), and the include in `compose.single.yml`.
- a placeholder icon, a stub in [Applications](applications.md) and the host's row in
  [Hosts](hosts.md).

What is left is the part only you can know, each marked `TODO`:

1. **Any other containers** the app needs, such as a database or worker: define each in
   `services/<name>/compose.yaml` and add it to `docker-compose.<host>.yml` the same way,
   with its volumes. The scaffold writes only the main one, and
   `tests/test_host_files.py` fails until the rest are on every host that runs the app.
2. **A health check** in the compose file. Self-heal restarts only containers that
   report unhealthy, so an app without one is never restarted. Use a command the image
   really has: a wrong one restarts the container forever. The scaffold leaves an example
   commented out.
3. **Secrets and settings.** Add environment to the compose file; list each secret in
   `.env.sample`, with `${VAR:?message}` in the compose file for any the service cannot
   start without. `.env` is backed up, but keep a copy of anything you cannot regenerate
   off the host too.
4. **The backup table**, described below: what the restore drill must find, and what to
   exclude.
5. **The icon** in `services/caddy/www/public/images/` (a test fails if it is missing)
   and the stub in `docs/applications.md`.
6. **Verify.** `make generate` and `make test`, then `make deploy` and
   `make check-services`. `make backup` followed by `make restore-drill` on the host
   proves the new archive restores.

### The backup table

An application's data is backed up by a `backup` table on its registry entry, not by
code in `scripts/backup.sh`:

```toml
[services.keep.backup]
services = ["karakeep"]          # Compose services that own the data
[[services.keep.backup.volumes]]
name = "karakeep_data"           # the volume, without the centcom_ prefix
exclude = ["./queue.db"]         # tar patterns for what to leave out
expect_files = ["db.db"]         # globs the restore drill must find in the archive
```

- `services` lists the Compose services that use the data. The backup runs only on a host
  that runs the first one, so a typo there skips the backup without any error; a test
  checks that every name is defined in a `services/*/compose.yaml`.
- `stop` (default `true`) stops those services while the volume is archived, then
  starts them. It is needed for a SQLite or Postgres volume, which must be copied
  consistently. Set `stop = false` only for data that is safe to copy while running.
- `expect_rows = { "db.sqlite3" = ["users", 1] }` also requires at least that many rows
  in a table, which catches an archive of an empty database.
- Exclude patterns may use only letters, digits and `_ . / * -`, because they reach
  `tar` through the shell.

`backup.sh` reads these tables through `scripts/services.py backups`, `restore.sh`
accepts each volume, `restore-drill.py` takes its checks from the same place and
`restore-host.py` restores each entry's `services` and volumes (stopping, restoring and
starting them), so one entry covers all four. If the registry cannot be read, the backup fails and emails
instead of quietly skipping applications.

Pi-hole, Beszel, FreshRSS, GoLink and Caddy need more than an archive (a database
export, pruned metrics, OPML), so their code stays in `backup.sh`. Add a backup like
that only when a plain archive will not do: write the `archive_mount` block there, add
the volume to the bespoke list in `restore.sh`, its checks to `EXPECT` in
`restore-drill.py`, and a component (with any post-restore step) to `BESPOKE` in
`restore-host.py`. A volume that holds only derived or regenerable data goes in
`EXEMPT` in `tests/test_backup_coverage.py` with a reason instead.

`tests/test_host_files.py` keeps the hand-written Compose files in step with the
registry. It fails when `compose.single.yml` omits a `services/*/compose.yaml`, when a
host runs a registry service the registry places elsewhere, when an app's other
containers are missing from a host that runs it, when a defined service runs on no
host, and when a host does not declare a volume its services mount.

`tests/test_backup_coverage.py` fails when a named volume is neither backed up nor
exempt, when a bespoke backup has no `restore.sh` case, when the registry and
`backup.sh` both back up the same volume, or when an exemption names a volume that no
longer exists. `tests/test_restore_host.py` fails when `backup.sh` writes a bespoke archive
that `restore-host.py` has no `BESPOKE` entry for.
