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
Pi-hole and Vaultwarden retain their image-provided health checks. Health status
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

An application touches several files that nothing generates. The compose side is
checked by tests; the backup side is checked only for volumes (below), so work
through the whole list. Examples are Vaultwarden (one container, one SQLite
volume) and Karakeep (several containers, derived data).

1. **Choose a host and a port.** Prefer a service with an arm64 image, SQLite or
   a single container, a pinned version tag, and state in one volume. Check the
   host's headroom in Beszel first. Published ports run 18081 to 18090, so the
   next free one is 18091. An app that runs on another machine on the tailnet
   skips steps 2 to 5 and 7: set `tailnet = "<machine>"` in the registry instead
   of `container`. It then gets a card, DNS and a Beszel monitor, but no backup,
   restore drill or self-heal from this repo.
2. **`services/<app>/compose.yaml`.** Extend `networked-service`, pin the image,
   set `container_name`, add a health check (self-heal restarts only containers
   that report unhealthy), and declare the app's own `volumes:` and the external
   `caddy_net`.
3. **`services.toml`.** Add the service: `title`, `icon`, `dashboard`, `container`,
   `placement` with its port, and `checks`. Put the icon in
   `services/caddy/www/public/images/`; a test fails if it is missing. Routes,
   upstreams, port bindings, the dashboard card and Beszel monitor all come from
   this entry.
4. **Host Compose file.** In each `docker-compose.<host>.yml` that runs it, extend
   `services/caddy/generated/<host>.compose.yaml` for the service that publishes
   a port and `services/<app>/compose.yaml` for the rest, and repeat its volumes
   under that file's top-level `volumes:` (`extends` does not import them).
5. **`compose.single.yml`.** Add the `services/<app>/compose.yaml` include.
6. **Backups.** The test below fails until this is done.
   - `scripts/backup.sh`: an `archive_mount <volume> centcom_<volume>` inside an
     `if has_service <service>` block, preceded by `stop_service <service>` and
     followed by `restart_services` when the data is a database that needs a
     consistent copy.
   - `scripts/restore.sh`: add the volume to the named-volume `case` list.
   - `scripts/restore-drill.py`: add what the archive must contain to `EXPECT`.
   - `docs/backups.md`: add it to the Included list, and note anything excluded.
   - A volume that holds only derived or regenerable data goes in `EXEMPT` in
     `tests/test_backup_coverage.py` with a reason instead.
7. **Secrets.** Add each variable to `.env.sample`. Use `${VAR:?message}` in the
   Compose file for any the service cannot start without. `.env` is backed up, so
   a secret you cannot regenerate is covered, but keep a copy off the host too.
8. **Docs.** Add a section to [Applications](applications.md) and a row to the
   host table in [Hosts](hosts.md).
9. **Verify.** `make generate`, `make test` and `make dashboard-test`, then
   `make deploy` and `make check-services`. `make backup` followed by
   `make restore-drill` on the host proves the new archive restores.

`tests/test_backup_coverage.py` reads the Compose files, `backup.sh` and
`restore.sh` and fails when a named volume is neither archived nor exempt, when an
archived volume has no `restore.sh` case, or when an exemption names a volume
that no longer exists.
