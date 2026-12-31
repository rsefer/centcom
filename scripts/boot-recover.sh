#!/bin/sh

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$ROOT_DIR"

wait_for_docker() {
	timeout_seconds="${1:-120}"
	start_time="$(date +%s)"

	while true; do
		if docker info >/dev/null 2>&1; then
			echo "Docker daemon is ready"
			return 0
		fi

		now="$(date +%s)"
		if [ $((now - start_time)) -ge "$timeout_seconds" ]; then
			echo "Docker daemon did not become ready in ${timeout_seconds}s"
			return 1
		fi

		sleep 3
	done
}

wait_for_docker 180

# No deadline: every published port binds to the Tailscale IP, and nothing else starts the stack
# later, so giving up would leave it down until someone noticed (a router slow after a power cut).
wait_for_tailscale() {
	waited=0
	until tailscale_ip="$(tailscale ip -4 2>/dev/null)" && [ -n "$tailscale_ip" ]; do
		if [ $((waited % 300)) -eq 0 ]; then
			echo "Waiting for Tailscale"
		fi
		sleep 3
		waited=$((waited + 3))
	done
	echo "Tailscale is ready at $tailscale_ip"
}

wait_for_tailscale

python3 scripts/services.py generate

if ! docker network inspect caddy_net >/dev/null 2>&1; then
	echo "Creating missing network: caddy_net"
	docker network create caddy_net >/dev/null
fi

docker compose up -d --remove-orphans
