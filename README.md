# CENTCOM

Central Command for my local network.

Services are reached through Caddy on the host's Tailscale IP.

Operational scripts live in `scripts/`, and the FreshRSS updater lives in
`services/freshrss/`. A `Makefile` wraps them: run `make help` to list targets,
e.g. `make deploy`, `make reload`, or `make setup`.

Each application is organized under `services/` with its own `compose.yaml`.
The root `compose.single.yml` includes those files for a single-host install: select
it with `ln -s compose.single.yml compose.yaml` and the usual `docker compose`
commands manage the full stack. This uses Docker Compose v2.20+;
eastcom's host configuration requires v2.24.4+.
To operate on one application directly, run
`docker compose --env-file .env -p centcom -f services/<app>/compose.yaml up -d`;
keep the project name `centcom` so named volumes are shared with the full stack.

## Documentation

| Topic | Covers |
| --- | --- |
| [Hosts](docs/hosts.md) | The northcom/southcom/eastcom split, adding or replacing a Pi, booting from an external disk, single-host install |
| [Deploying and rolling back](docs/deploying.md) | `make deploy`, `make check-hosts`, `make rollback` |
| [Environment and secrets](docs/environment.md) | Each host's `.env`, 1Password Environments as the source, `make env-set`, `make env-sync` |
| [Hosts and services registry](docs/registry.md) | `services.toml`, the files generated from it, and the checklist for adding an application |
| [Dashboard](docs/dashboard.md) | The landing page, Live status and the status agents |
| [Networking, DNS and TLS](docs/networking.md) | Pi-hole sync, Tailscale policy, DNS failover, DNS records, certificates |
| [Resilience and recovery](docs/resilience.md) | Break glass, host hardening, self-healing, email alerts, power outages, proxy failover, outage drills |
| [Backups](docs/backups.md) | What is backed up, S3 setup, restoring |
| [Dev environment](docs/dev.md) | The `dev` service: Claude Code and dev CLIs over SSH, its isolation, setup, moving it to another host |
| [Applications](docs/applications.md) | Vaultwarden, Doop, Executor, Beszel, Excalidraw, openGym, openNutrition |

## Break glass

Phones or laptops cannot connect to anything? The Tailscale clients reconnect on
demand, so fix it on the tailnet, not the device:

1. Tailscale admin console, DNS: turn **Override DNS servers** OFF. The failover timer
   leaves a hand-made change alone for 6 hours (and emails you).
2. If you use a Pi as an exit node, disable it there or pick no exit node.
3. Check the three Pis are Connected; on the LAN, `ssh <host>.local` needs no DNS.
4. To hold DNS off longer: `ssh southcom.local sudo touch /var/lib/centcom-dns-failover/paused`.
   Remove it and turn Override back ON when fixed.

Details: [Break glass](docs/resilience.md#break-glass-clients-cannot-connect).

## Development checks

Run `make test` for the Python tests, which runs the test modules in parallel in
about 25 seconds (`JOBS=1` runs them one at a time, `MODULES="test_services"` picks
modules; Docker Compose is needed for the Compose configuration checks) and `make dashboard-test` for the Node.js dashboard
tests. Run `npm ci --prefix services/caddy/www` once, then `make dashboard-build`
to build the dashboard.

## Common commands

Run `make help` for every target.

```sh
# update all builds
make reload

# recreate caddy after Caddyfile changes to refresh its file bind mount
docker compose up -d --no-deps --force-recreate caddy

# rebuild caddy after dashboard changes (dashboard is baked into the image)
docker compose build caddy && docker compose up -d --no-deps caddy

# force boot recovery routine manually
make boot-recover
```
