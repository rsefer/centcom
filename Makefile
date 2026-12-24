.DEFAULT_GOAL := help

ENV_SYNC_HOSTS := all

.PHONY: diagram add-host move-timemachine new-host provision policy-diff policy-check policy-apply help harden clone-disk setup-cron reload deploy rollback check-hosts check-images bump check-services sync-tailscale-ips env-set env-unset env-sync env-import check-tailscale-dns sync-tailscale-dns install-dns-failover check-proxy generate new-service dns-records boot-recover freshrss-categories beszel-monitors backup backup-vaultwarden backup-infra restore-drill restore-host test dashboard-test dashboard-build

help: ## Show available targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

add-host: ## Add a host to the repo: its Compose file, services.toml entry, .env.sample key and docs: make add-host HOST=westcom [DRY_RUN=1]
	@test -n "$(HOST)" || { echo "Usage: make add-host HOST=<name> [DRY_RUN=1]" >&2; exit 2; }
	python3 scripts/add-host.py "$(HOST)" $(if $(DRY_RUN),--dry-run)

new-host: ## Provision a fresh Pi as a centcom host over SSH: make new-host HOST=eastcom [ADDR=raspberrypi.local] [SSH_USER=pi]
	SSH_USER="$(SSH_USER)" ./scripts/new-host.sh "$(HOST)" $(ADDR)

provision: ## Turn this Pi into a centcom host (run on the Pi): make provision HOST=eastcom [REBOOT=1]
	./scripts/provision-host.sh "$(HOST)" $(if $(REBOOT),--reboot)

harden: ## Enable NTP, watchdog, log2ram and the self-heal timer (run on the Pi, then reboot)
	./scripts/harden-host.sh

clone-disk: ## Clone this Pi onto an external boot disk, erasing it (run on the Pi): make clone-disk DISK=/dev/disk/by-id/usb-... [YES=1]
	./scripts/clone-to-disk.sh "$(DISK)" $(if $(YES),--yes)

setup-cron: ## Install or verify the cron jobs
	./scripts/setup-cron.sh

reload: ## Pull, build, and restart the full stack (run on the Pi)
	./scripts/reload.sh

deploy: ## Sync .env from 1Password, then deploy published GitHub changes: make deploy [HOST=host] [BRANCH=main] [BACKUP=1] [SKIP_ENV_SYNC=1] [ASK_AFTER=20]
	$(if $(SKIP_ENV_SYNC),@echo "Skipping the 1Password .env sync",python3 scripts/env-sync.py sync --host "$(or $(HOST),all)" --ask-after "$(or $(ASK_AFTER),20)")
	DEPLOY_BACKUP="$(BACKUP)" ./scripts/remote-deploy.sh "$(or $(HOST),all)" "$(or $(BRANCH),main)"

rollback: ## Return hosts to their previous deploy (or a commit) without pulling images: make rollback [HOST=host] [BRANCH=main] [TO=commit]
	./scripts/remote-rollback.sh "$(or $(HOST),all)" "$(or $(BRANCH),main)" "$(TO)"

check-hosts: ## Report drift between hosts (read-only): make check-hosts [HOST=host] [BRANCH=main]
	python3 scripts/check-hosts.py "$(or $(HOST),all)" "$(or $(BRANCH),main)"

check-images: ## Report images behind their registry tag or upstream release (read-only): make check-images [HOST=host]
	python3 scripts/check-images.py "$(or $(HOST),all)"

bump: ## Move a pinned image to a newer version in the Compose files, never deploying: make bump IMAGE=vaultwarden/server [TO=1.38.0] [DRY_RUN=1]
	@test -n "$(IMAGE)" || { echo "Usage: make bump IMAGE=<image name> [TO=<version>] [DRY_RUN=1]" >&2; exit 2; }
	python3 scripts/bump-image.py "$(IMAGE)" $(if $(TO),--to "$(TO)") $(if $(DRY_RUN),--dry-run)

sync-tailscale-ips: ## Update TAILSCALE_IP_* in 1Password and every .env from tailscale (dry run unless APPLY=1)
	python3 scripts/sync-tailscale-ips.py $(if $(APPLY),--apply)

env-set: ## Set one .env entry in 1Password and sync it, warning when it replaces one: make env-set KEY=NAME HOST=all|local|<host>[,<host>] [VALUE=x] [DRY_RUN=1] [DIRECT=1]
	@test -n "$(KEY)" -a -n "$(HOST)" || { echo "Usage: make env-set KEY=NAME HOST=all|local|<host>[,<host>] [VALUE=x] [DRY_RUN=1] [DIRECT=1]" >&2; exit 2; }
	python3 scripts/env-set.py "$(KEY)" --host "$(HOST)" $(if $(filter-out undefined,$(origin VALUE)),--value "$(VALUE)") $(if $(DRY_RUN),--dry-run) $(if $(SHOW),--show) $(if $(DIRECT),--direct)

env-unset: ## Remove .env entries from 1Password and the files: make env-unset KEY=NAME[,NAME] HOST=all|local|<host>[,<host>] [DRY_RUN=1] [DIRECT=1]
	@test -n "$(KEY)" -a -n "$(HOST)" || { echo "Usage: make env-unset KEY=NAME[,NAME] HOST=all|local|<host>[,<host>] [DRY_RUN=1] [DIRECT=1]" >&2; exit 2; }
	python3 scripts/env-set.py "$(KEY)" --host "$(HOST)" --unset $(if $(DRY_RUN),--dry-run) $(if $(DIRECT),--direct)

env-sync: ## Write the 1Password Environments into every host's .env: make env-sync [HOST=all] [DRY_RUN=1]
	python3 scripts/env-sync.py sync --host "$(or $(HOST),$(ENV_SYNC_HOSTS))" $(if $(DRY_RUN),--dry-run) $(if $(SHOW),--show)

env-import: ## Fill the 1Password Environments from the current .env files (dry run unless APPLY=1)
	python3 scripts/env-sync.py import $(if $(APPLY),--apply)

check-tailscale-dns: ## Check Tailscale DNS nameservers and override setting via the API (read-only)
	python3 scripts/check-tailscale-dns.py $(if $(OVERRIDE),--override $(OVERRIDE))

sync-tailscale-dns: ## Point Tailscale DNS nameservers at the Pi-hole hosts, then the public fallbacks (APPLY=1 to write)
	python3 scripts/sync-tailscale-dns.py $(if $(APPLY),--apply)

beszel-monitors: ## Add missing Beszel network monitors for services.toml (run on the hub host; DRY_RUN=1 to preview)
	python3 scripts/sync-beszel-monitors.py $(if $(DRY_RUN),--dry-run)

check-services: ## Check DNS and service URLs without changing the stack
	python3 scripts/check-services.py

policy-diff: ## Show how the live Tailscale policy differs from tailscale/policy.hujson (read-only)
	python3 scripts/tailscale-policy.py diff

policy-check: ## Validate tailscale/policy.hujson and run its tests server-side (read-only)
	python3 scripts/tailscale-policy.py validate

policy-apply: ## Replace the live Tailscale policy with tailscale/policy.hujson (shows diff, asks first)
	python3 scripts/tailscale-policy.py apply

move-timemachine: ## Move the Time Machine share to another host in the repo: make move-timemachine HOST=eastcom
	@test -n "$(HOST)" || { echo "Usage: make move-timemachine HOST=<host>" >&2; exit 2; }
	python3 scripts/move-timemachine.py "$(HOST)"

diagram: ## Redraw the host diagram in README.md from services.toml and the Compose files (CHECK=1 only verifies)
	python3 scripts/diagram.py $(if $(CHECK),--check)

generate: ## Regenerate routes, Compose bindings, environment files and dashboard services
	python3 scripts/services.py generate

new-service: ## Scaffold an application: make new-service NAME=notes IMAGE=ghcr.io/org/notes:1.2.3 HOST=southcom PORT=3000 [TITLE=Notes] [GROUP=tools] [DATA=/data] [STATELESS=1] [DRY_RUN=1]
	python3 scripts/new-service.py "$(NAME)" --image "$(IMAGE)" --host "$(HOST)" --port "$(PORT)" $(if $(TITLE),--title "$(TITLE)") $(if $(GROUP),--group "$(GROUP)") $(if $(DATA),--data "$(DATA)") $(if $(STATELESS),--stateless) $(if $(DRY_RUN),--dry-run)

dns-records: ## Print the proxy DNS records: make dns-records [PROXY=primary|standby] [BATCH=1]
	python3 scripts/services.py dns $(or $(PROXY),primary) $(if $(BATCH),--change-batch)

check-proxy: ## Check a proxy directly: make check-proxy VPN_DOMAIN=example.com PROXY_IP=100.x.x.x
	sh scripts/check-proxy.sh "$(VPN_DOMAIN)" "$(PROXY_IP)"

install-dns-failover: ## Install the Pi-hole to Tailscale DNS failover timer (run on southcom)
	./scripts/install-dns-failover.sh

test: ## Run the Python test suite, modules in parallel: make test [JOBS=4] [MODULES="test_services ..."]
	python3 tests/run_parallel.py $(or $(JOBS),4) $(MODULES)

dashboard-test: generate ## Run dashboard unit tests
	node --test services/caddy/www/src/*.test.js

dashboard-build: generate ## Build the dashboard with installed npm dependencies
	npm --prefix services/caddy/www run build

boot-recover: ## Run the boot recovery routine manually (run on the Pi)
	./scripts/boot-recover.sh

freshrss-categories: ## Mark identical titles/GUIDs read in every FreshRSS category (run on the Pi): make freshrss-categories [DRY_RUN=1] [CATEGORY_DEDUP_N=100]
	DRY_RUN="$(DRY_RUN)" CATEGORY_DEDUP_N="$(or $(CATEGORY_DEDUP_N),100)" ./scripts/freshrss-category-defaults.sh

backup: ## Back up all persistent data now (run on the Pi)
	./scripts/backup.sh

backup-vaultwarden: ## Make an encrypted Vaultwarden backup now (run on the Pi; needs VAULTWARDEN_AGE_RECIPIENT)
	./scripts/backup-vaultwarden.sh

restore-drill: ## Prove the newest backup restores, without touching live data (run on the Pi): make restore-drill [SOURCE=local|s3]
	python3 scripts/restore-drill.py $(if $(SOURCE),--source $(SOURCE))

restore-host: ## Rebuild this host's data from a backup, service by service (run on the Pi): make restore-host [SOURCE=local|replica|s3] [AT=timestamp] [ONLY=svc,svc] [CHECK=1] [LIST=1] [YES=1]
	python3 scripts/restore-host.py $(if $(SOURCE),--source $(SOURCE)) $(if $(AT),--at $(AT)) $(if $(ONLY),--only $(ONLY)) $(if $(CHECK),--check) $(if $(LIST),--list) $(if $(YES),--yes)

backup-infra: ## Deploy S3 backup bucket + IAM policy: make backup-infra BUCKET=name IAM_USER=name [DAYS=100] (admin AWS creds)
	./scripts/backup-infra.sh $(BUCKET) $(IAM_USER) $(or $(DAYS),100)
