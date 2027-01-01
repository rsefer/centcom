#!/bin/sh
# Egress rules for the containers that run agents: dev (services/dev), brain
# (services/brain), OpenClaw (services/openclaw) and Hermes (services/hermes). Each may reach the public internet and nothing else: not the tailnet
# (which includes the other hosts' apps, Vaultwarden and the Pi-holes), not the LAN, not
# other containers, and not services on the host itself. OpenClaw and Hermes have one exception:
# the proxy hosts on port 443, since their MCP servers are behind them.
#
# The rules live in the mangle table, which every packet passes before the filter table. Tailscale
# and Docker both put ACCEPT rules at the top of filter FORWARD (Tailscale's lets anything out to
# the tailnet), in whatever order they last started, and an ACCEPT there cannot undo a DROP here.
#
# Usage (run on a host that runs either; sudo is used when not root):
#   dev-firewall.sh install   write and start a systemd unit that applies the rules at boot
#                             before Docker starts, and apply them now (needs sudo;
#                             run it once by hand on that host, and again whenever this
#                             script's rules or a proxy's Tailscale IP change)
#   dev-firewall.sh check     succeed only if that unit is active and was installed from
#                             this version of the rules; needs no sudo
#   dev-firewall.sh apply     (re)apply the rules, replacing earlier ones (the unit runs this)
#   dev-firewall.sh remove    remove the rules and the unit
#   dev-firewall.sh unapply   remove only the rules (the unit's ExecStop; `remove` would
#                             wait on the unit it is stopping)
#   dev-firewall.sh status    show the rules
#
# `make reload` runs `check` before it starts the stack on a host that runs either, and
# stops if it fails, so a deploy never starts them without these rules. Deploys run without
# a terminal and cannot use sudo, which is why installing is a separate manual step. The
# rules match the dev0, brain0, claw0 and hermes0 bridges and are harmless while a bridge does not exist.
#
# Docker only creates IPv4 here: these networks have no IPv6, so there is nothing to filter.

set -eu

# Keep in step with the dev_net bridge name in services/dev/compose.yaml (a test checks).
DEV_BRIDGE=dev0
FORWARD_CHAIN=CENTCOM-DEV-OUT
INPUT_CHAIN=CENTCOM-DEV-IN
# Likewise brain_net in services/brain.
BRAIN_BRIDGE=brain0
BRAIN_FORWARD_CHAIN=CENTCOM-BRAIN-OUT
BRAIN_INPUT_CHAIN=CENTCOM-BRAIN-IN
# Likewise claw_net in services/openclaw and the host's Compose file.
CLAW_BRIDGE=claw0
CLAW_FORWARD_CHAIN=CENTCOM-CLAW-OUT
CLAW_INPUT_CHAIN=CENTCOM-CLAW-IN
# Likewise hermes_net in services/hermes.
HERMES_BRIDGE=hermes0
HERMES_FORWARD_CHAIN=CENTCOM-HERMES-OUT
HERMES_INPUT_CHAIN=CENTCOM-HERMES-IN
UNIT=centcom-dev-firewall

# Everything these containers must not reach: Tailscale (CGNAT), loopback-adjacent link-local, and all
# private ranges, which also covers every other Docker network and the LAN.
BLOCKED="100.64.0.0/10 169.254.0.0/16 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16"

SCRIPT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/$(basename -- "$0")"
ROOT="$(dirname -- "$(dirname -- "$SCRIPT")")"

# The Tailscale IPs of the hosts running Caddy (services.toml [proxy]), from .env. Empty
# when unknown, which leaves OpenClaw and Hermes without the exception rather than with a wider one.
proxy_ips() {
	for role in primary standby; do
		host="$(sed -n "s/^$role = \"\([a-z]*\)\".*/\1/p" "$ROOT/services.toml" 2>/dev/null | head -n 1)"
		[ -n "$host" ] || continue
		key="TAILSCALE_IP_$(printf '%s' "$host" | tr '[:lower:]' '[:upper:]')"
		sed -n "s/^$key=[\"']\{0,1\}\([0-9.]*\).*/\1/p" "$ROOT/.env" 2>/dev/null | tail -n 1
	done
}
PROXY_IPS="$(proxy_ips)"

# Stamps the unit, so `check` notices rules that changed after it was installed.
RULES_ID="$( { cat "$SCRIPT"; echo "$PROXY_IPS"; } | cksum | cut -d' ' -f1)"

as_root() {
	if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi
}

ipt() {
	as_root iptables -w 5 -t mangle "$@"
}

# Create or empty a chain, and make sure the built-in chain jumps to it first.
fresh_chain() {
	chain="$1"; parent="$2"; bridge="$3"
	ipt -N "$chain" 2>/dev/null || ipt -F "$chain"
	while ipt -D "$parent" -i "$bridge" -j "$chain" 2>/dev/null; do :; done
	ipt -I "$parent" 1 -i "$bridge" -j "$chain"
}

# The same, plus the proxy hosts on port 443.
# apply_proxied NAME FORWARD_CHAIN INPUT_CHAIN BRIDGE
apply_proxied() {
	fresh_chain "$2" FORWARD "$4"
	ipt -A "$2" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
	for ip in $PROXY_IPS; do
		ipt -A "$2" -p tcp -d "$ip" --dport 443 -j RETURN
	done
	for range in $BLOCKED; do
		ipt -A "$2" -d "$range" -j DROP
	done
	ipt -A "$2" -j RETURN

	fresh_chain "$3" INPUT "$4"
	ipt -A "$3" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
	ipt -A "$3" -j DROP
	[ -n "$PROXY_IPS" ] || echo "Warning: no proxy IPs in .env, so $1 cannot reach the proxies" >&2
	echo "$1 egress rules applied for $4"
}

# The public internet and nothing else: not the tailnet, the LAN, other containers or the host.
# apply_isolated NAME FORWARD_CHAIN INPUT_CHAIN BRIDGE
apply_isolated() {
	# Traffic the container sends through the host (to the internet or to other hosts). Replies
	# to connections made to it (an SSH session over Tailscale) are allowed first, since
	# their destination is a tailnet address.
	fresh_chain "$2" FORWARD "$4"
	ipt -A "$2" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
	for range in $BLOCKED; do
		ipt -A "$2" -d "$range" -j DROP
	done
	ipt -A "$2" -j RETURN

	# Traffic it sends to the host itself (its Tailscale IP, sshd, the status agent,
	# Pi-hole's admin port, Docker's bridge gateway): never delivered.
	fresh_chain "$3" INPUT "$4"
	ipt -A "$3" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
	ipt -A "$3" -j DROP
	echo "$1 egress rules applied for $4"
}

# Earlier versions put these chains in the filter table, where they stay until a reboot and would
# keep rejecting a proxy whose address has since changed.
remove_filter_rules() {
	for rule in "$FORWARD_CHAIN DOCKER-USER $DEV_BRIDGE" "$INPUT_CHAIN INPUT $DEV_BRIDGE" \
		"$CLAW_FORWARD_CHAIN DOCKER-USER $CLAW_BRIDGE" "$CLAW_INPUT_CHAIN INPUT $CLAW_BRIDGE" \
		"$BRAIN_FORWARD_CHAIN DOCKER-USER $BRAIN_BRIDGE" "$BRAIN_INPUT_CHAIN INPUT $BRAIN_BRIDGE"; do
		# shellcheck disable=SC2086
		set -- $rule
		while as_root iptables -w 5 -D "$2" -i "$3" -j "$1" 2>/dev/null; do :; done
		as_root iptables -w 5 -F "$1" 2>/dev/null || true
		as_root iptables -w 5 -X "$1" 2>/dev/null || true
	done
}

apply() {
	command -v iptables > /dev/null || { echo "iptables not found" >&2; exit 1; }

	apply_isolated dev "$FORWARD_CHAIN" "$INPUT_CHAIN" "$DEV_BRIDGE"
	apply_isolated brain "$BRAIN_FORWARD_CHAIN" "$BRAIN_INPUT_CHAIN" "$BRAIN_BRIDGE"
	apply_proxied OpenClaw "$CLAW_FORWARD_CHAIN" "$CLAW_INPUT_CHAIN" "$CLAW_BRIDGE"
	apply_proxied Hermes "$HERMES_FORWARD_CHAIN" "$HERMES_INPUT_CHAIN" "$HERMES_BRIDGE"
	remove_filter_rules
}

remove() {
	remove_filter_rules
	for rule in "$FORWARD_CHAIN FORWARD $DEV_BRIDGE" "$INPUT_CHAIN INPUT $DEV_BRIDGE" \
		"$CLAW_FORWARD_CHAIN FORWARD $CLAW_BRIDGE" "$CLAW_INPUT_CHAIN INPUT $CLAW_BRIDGE" \
		"$BRAIN_FORWARD_CHAIN FORWARD $BRAIN_BRIDGE" "$BRAIN_INPUT_CHAIN INPUT $BRAIN_BRIDGE" \
		"$HERMES_FORWARD_CHAIN FORWARD $HERMES_BRIDGE" "$HERMES_INPUT_CHAIN INPUT $HERMES_BRIDGE"; do
		# shellcheck disable=SC2086
		set -- $rule
		while ipt -D "$2" -i "$3" -j "$1" 2>/dev/null; do :; done
		ipt -F "$1" 2>/dev/null || true
		ipt -X "$1" 2>/dev/null || true
	done
	echo "egress rules removed"
}

install() {
	as_root tee "/etc/systemd/system/$UNIT.service" > /dev/null <<UNITFILE
[Unit]
Description=centcom agent container egress rules (rules $RULES_ID)
# In place before any container can run; mangle rules need nothing from Docker.
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh $SCRIPT apply
ExecStop=/bin/sh $SCRIPT unapply

[Install]
WantedBy=multi-user.target
UNITFILE
	as_root systemctl daemon-reload
	as_root systemctl enable "$UNIT.service" > /dev/null
	# restart, not start: re-run `apply` even when the unit is already active.
	as_root systemctl restart "$UNIT.service"
}

check() {
	if ! systemctl is-active --quiet "$UNIT.service"; then
		echo "The agent egress firewall is not active on this host. Install it once (needs sudo):" >&2
		echo "  ssh -t $(hostname) 'cd ~/centcom && sh scripts/dev-firewall.sh install'" >&2
		return 1
	fi
	if ! systemctl show -p Description --value "$UNIT.service" | grep -Fq "(rules $RULES_ID)"; then
		echo "The agent egress firewall was installed from different rules. Re-run (needs sudo):" >&2
		echo "  ssh -t $(hostname) 'cd ~/centcom && sh scripts/dev-firewall.sh install'" >&2
		return 1
	fi
}

case "${1:-}" in
	apply) apply ;;
	check) check ;;
	install) install ;;
	unapply) remove ;;
	remove)
		as_root systemctl disable --now "$UNIT.service" 2>/dev/null || true
		as_root rm -f "/etc/systemd/system/$UNIT.service"
		as_root systemctl daemon-reload
		remove
		;;
	status)
		ipt -S "$FORWARD_CHAIN"
		ipt -S "$INPUT_CHAIN"
		ipt -S "$CLAW_FORWARD_CHAIN"
		ipt -S "$CLAW_INPUT_CHAIN"
		ipt -S "$HERMES_FORWARD_CHAIN"
		ipt -S "$HERMES_INPUT_CHAIN"
		ipt -S "$BRAIN_FORWARD_CHAIN"
		ipt -S "$BRAIN_INPUT_CHAIN"
		;;
	*) echo "Usage: $0 install|check|apply|unapply|remove|status" >&2; exit 1 ;;
esac
