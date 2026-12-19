#!/bin/sh
# Egress rules for the dev container (services/dev). It runs agent-driven code, so it may
# reach the public internet and nothing else: not the tailnet (which includes the other
# hosts' apps, Vaultwarden and the Pi-holes), not the LAN, not other containers, and not
# services on the host itself.
#
# Usage (run on the host that runs dev; sudo is used when not root):
#   dev-firewall.sh install   write and start a systemd unit that applies the rules at boot
#                             and whenever Docker restarts, and apply them now
#   dev-firewall.sh apply     (re)apply the rules, replacing earlier ones
#   dev-firewall.sh remove    remove the rules and the unit
#   dev-firewall.sh status    show the rules
#
# `make reload` runs `install` before it starts the stack on a host that runs dev, and
# stops if it fails, so dev never starts without these rules. They match the dev0 bridge
# and are harmless while the bridge does not exist.
#
# Docker only creates IPv4 here: the dev network has no IPv6, so there is nothing to filter.

set -eu

# Keep in step with the dev_net bridge name in services/dev/compose.yaml (a test checks).
DEV_BRIDGE=dev0
FORWARD_CHAIN=CENTCOM-DEV-OUT
INPUT_CHAIN=CENTCOM-DEV-IN
UNIT=centcom-dev-firewall

# Everything dev must not reach: Tailscale (CGNAT), loopback-adjacent link-local, and all
# private ranges, which also covers every other Docker network and the LAN.
BLOCKED="100.64.0.0/10 169.254.0.0/16 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16"

SCRIPT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/$(basename -- "$0")"

as_root() {
	if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi
}

ipt() {
	as_root iptables -w 5 "$@"
}

# Create or empty a chain, and make sure the built-in chain jumps to it first.
fresh_chain() {
	chain="$1"; parent="$2"
	ipt -N "$chain" 2>/dev/null || ipt -F "$chain"
	while ipt -D "$parent" -i "$DEV_BRIDGE" -j "$chain" 2>/dev/null; do :; done
	ipt -I "$parent" 1 -i "$DEV_BRIDGE" -j "$chain"
}

apply() {
	command -v iptables > /dev/null || { echo "iptables not found" >&2; exit 1; }
	ipt -S DOCKER-USER > /dev/null 2>&1 || { echo "No DOCKER-USER chain: is Docker running?" >&2; exit 1; }

	# Traffic dev sends through the host (to the internet or to other hosts). Replies to
	# connections made to dev (an SSH session over Tailscale) are allowed first, since
	# their destination is a tailnet address.
	fresh_chain "$FORWARD_CHAIN" DOCKER-USER
	ipt -A "$FORWARD_CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
	for range in $BLOCKED; do
		ipt -A "$FORWARD_CHAIN" -d "$range" -j REJECT
	done
	ipt -A "$FORWARD_CHAIN" -j RETURN

	# Traffic dev sends to the host itself (its Tailscale IP, sshd, the status agent,
	# Pi-hole's admin port, Docker's bridge gateway): never delivered.
	fresh_chain "$INPUT_CHAIN" INPUT
	ipt -A "$INPUT_CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
	ipt -A "$INPUT_CHAIN" -j DROP
	echo "dev egress rules applied for $DEV_BRIDGE"
}

remove() {
	for pair in "$FORWARD_CHAIN DOCKER-USER" "$INPUT_CHAIN INPUT"; do
		# shellcheck disable=SC2086
		set -- $pair
		while ipt -D "$2" -i "$DEV_BRIDGE" -j "$1" 2>/dev/null; do :; done
		ipt -F "$1" 2>/dev/null || true
		ipt -X "$1" 2>/dev/null || true
	done
	echo "dev egress rules removed"
}

install() {
	as_root tee "/etc/systemd/system/$UNIT.service" > /dev/null <<UNITFILE
[Unit]
Description=centcom dev container egress rules
After=docker.service
Requires=docker.service
PartOf=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh $SCRIPT apply
ExecStop=/bin/sh $SCRIPT remove

[Install]
WantedBy=multi-user.target
UNITFILE
	as_root systemctl daemon-reload
	as_root systemctl enable "$UNIT.service" > /dev/null
	# restart, not start: re-run `apply` even when the unit is already active.
	as_root systemctl restart "$UNIT.service"
}

case "${1:-}" in
	apply) apply ;;
	install) install ;;
	remove)
		as_root systemctl disable --now "$UNIT.service" 2>/dev/null || true
		as_root rm -f "/etc/systemd/system/$UNIT.service"
		as_root systemctl daemon-reload
		remove
		;;
	status)
		ipt -S "$FORWARD_CHAIN"
		ipt -S "$INPUT_CHAIN"
		;;
	*) echo "Usage: $0 install|apply|remove|status" >&2; exit 1 ;;
esac
