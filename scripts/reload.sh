#!/bin/sh

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$ROOT_DIR"

if [ -z "$(tailscale ip -4)" ]; then
	echo "Could not determine the host's Tailscale IPv4 address"
	exit 1
fi

wait_for_service() {
	service="$1"
	timeout_seconds="${2:-60}"
	start_time="$(date +%s)"

	container_id="$(docker compose ps -q "$service")"
	if [ -z "$container_id" ]; then
		echo "Service '$service' has no running container"
		return 1
	fi

	while true; do
		health_status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}no-healthcheck{{end}}' "$container_id")"
		if [ "$health_status" = "healthy" ] || [ "$health_status" = "no-healthcheck" ]; then
			echo "Service '$service' is ready ($health_status)"
			return 0
		fi

		now="$(date +%s)"
		if [ $((now - start_time)) -ge "$timeout_seconds" ]; then
			echo "Service '$service' did not become ready in ${timeout_seconds}s (status: $health_status)"
			return 1
		fi

		sleep 2
	done
}

# BuildKit's default provenance attestation embeds a timestamp, so every build, even one that
# is entirely cached, gives the image a new ID and `up` then recreates the container. dev must
# not restart, and lose its tmux sessions, on a deploy that changed nothing for it.
export BUILDX_NO_DEFAULT_ATTESTATIONS=1

# Generate Caddy routes/upstreams and dashboard data before building or starting services.
python3 scripts/services.py generate
# dev, brain, OpenClaw and Hermes run agent-driven code, so their egress is filtered. The rules are
# installed once by hand (they need sudo, which a deploy does not have); this stops the
# reload before anything starts if they are missing or out of date, rather than leaving
# any of them unfiltered.
services="$(docker compose config --services)"
if printf '%s\n' "$services" | grep -Exq 'dev|brain|openclaw|hermes'; then
	sh scripts/dev-firewall.sh check
fi
if printf '%s\n' "$services" | grep -Exq 'dev|brain'; then
	# dev follows the latest Claude Code and Rex. The versions go in as build arguments, so
	# the image rebuilds only when a release appeared (and then restarts dev's sessions); a
	# rollback reuses the last lookup. A failed lookup is not fatal: the build then takes
	# whatever is latest, or fails if the network is down, like any other build.
	if [ -n "${RELOAD_SKIP_PULL:-}" ]; then
		dev_latest_args="--cached"
	else
		dev_latest_args=""
	fi
	# shellcheck disable=SC2086
	if dev_latest="$(python3 scripts/dev-latest.py $dev_latest_args)"; then
		eval "$dev_latest"
	else
		echo "Warning: could not look up the latest Claude Code, Rex and T3 Code releases for dev"
	fi
fi
# A rollback sets RELOAD_SKIP_PULL so it restores configuration without
# fetching newer images.
if [ -z "${RELOAD_SKIP_PULL:-}" ]; then
	docker compose pull --ignore-buildable
fi
# A host with nothing to build (eastcom) would otherwise say so on every deploy.
if docker compose config --format json | grep -q '"build":'; then
	docker compose build
fi
docker compose up -d --remove-orphans

# Compose does not always recreate a container whose image changed behind an
# unchanged tag (seen on southcom after a pull: the Postgres containers kept
# running the old build), so recreate any container not on its tag's image. A
# rollback keeps whatever images the containers have.
stale=""
for container_id in $( [ -z "${RELOAD_SKIP_PULL:-}" ] && docker compose ps -q ); do
	image_ref="$(docker inspect --format '{{.Config.Image}}' "$container_id")"
	running_id="$(docker inspect --format '{{.Image}}' "$container_id")"
	tag_id="$(docker image inspect --format '{{.Id}}' "$image_ref" 2>/dev/null || true)"
	if [ -n "$tag_id" ] && [ "$running_id" != "$tag_id" ]; then
		stale="$stale $(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$container_id")"
	fi
done
if [ -n "$stale" ]; then
	echo "Recreating containers still on an older image:$stale"
	# shellcheck disable=SC2086
	docker compose up -d --no-deps --force-recreate $stale
fi

if printf '%s\n' "$services" | grep -Fxq status-agent; then
	docker compose up -d --no-deps --force-recreate status-agent
fi
if printf '%s\n' "$services" | grep -Fxq caddy; then
	docker compose up -d --no-deps --force-recreate caddy
fi
# FreshRSS reads ./extensions on every request, so no restart is needed. A
# failed install (e.g. GitHub unreachable) must not abort the rest of the reload.
if printf '%s\n' "$services" | grep -Fxq rss; then
	sh scripts/install-freshrss-extensions.sh || echo "Warning: FreshRSS extension install failed"
fi
# Executor initializes its embedded database on start, and OpenClaw answers 502 through
# Caddy until its gateway is up. Both health checks allow 120s, so give them longer.
for service in caddy rss pihole executor openclaw hermes beszel; do
	if printf '%s\n' "$services" | grep -Fxq "$service"; then
		case "$service" in
			executor | openclaw | hermes) wait_for_service "$service" 180 ;;
			*) wait_for_service "$service" 90 ;;
		esac
	fi
done
# Add the Beszel systems and network monitors the hub lacks. Add-only and
# non-fatal: it skips itself until the hub login is in .env.
if printf '%s\n' "$services" | grep -Fxq beszel; then
	python3 scripts/sync-beszel-monitors.py || echo "Warning: Beszel sync failed"
fi
# Give new FreshRSS categories the duplicate-title filter. Non-fatal.
if printf '%s\n' "$services" | grep -Fxq rss; then
	sh scripts/freshrss-category-defaults.sh || echo "Warning: FreshRSS category defaults failed"
fi
# Reclaim disk: images this reload's pull or build left untagged, and build cache
# not used for a week. Tagged images stay (the backup job's aws-cli and alpine
# images, and pinned versions a rollback may need). A rollback prunes nothing.
if [ -z "${RELOAD_SKIP_PULL:-}" ]; then
	docker image prune -f || echo "Warning: image prune failed"
	docker builder prune --filter until=168h -f || echo "Warning: build cache prune failed"
fi
