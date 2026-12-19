"""The dev container stays isolated from the rest of the stack.

dev runs agent-driven code, so its safety rests on a few properties that are easy to
undo by accident: no shared network, no Docker socket or bind mounts, no root, and an
egress firewall that is installed before the container starts. These tests read the files
as text, so they need neither Docker nor PyYAML.
"""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
def code(path):
    """A file's text without whole-line comments, which explain what is forbidden."""
    return "\n".join(line for line in path.read_text().splitlines()
                     if not line.lstrip().startswith("#"))


COMPOSE = code(ROOT / "services/dev/compose.yaml")
FIREWALL = (ROOT / "scripts/dev-firewall.sh").read_text()
RELOAD = (ROOT / "scripts/reload.sh").read_text()
DOCKERFILE = code(ROOT / "services/dev/Dockerfile")
SSHD = (ROOT / "services/dev/sshd_config").read_text()


def dev_service(text):
    """The lines of the `dev:` service in a Compose file, without comment lines."""
    lines, inside = [], False
    for line in text.splitlines():
        if re.match(r"^  dev:\s*$", line):
            inside = True
        elif inside and re.match(r"^\S|^  \S", line):
            inside = False
        elif inside and not line.lstrip().startswith("#"):
            lines.append(line)
    return "\n".join(lines)


class DevIsolationTests(unittest.TestCase):
    def test_the_service_was_parsed(self):
        self.assertIn("dev_home:/home/dev", dev_service(COMPOSE))

    def test_dev_is_not_on_the_shared_proxy_network(self):
        # caddy_net would let it reach Vaultwarden, the databases and every app by name.
        self.assertNotIn("caddy_net", COMPOSE)
        self.assertNotIn("networked-service", COMPOSE)
        self.assertIn("- dev_net", dev_service(COMPOSE))

    def test_dev_has_no_host_access(self):
        service = dev_service(COMPOSE)
        for forbidden in ("docker.sock", "privileged", "network_mode", "pid:", "cap_add"):
            self.assertNotIn(forbidden, service)
        # Only the named volume: no bind mount of the checkout, .env or anything else.
        mounts = re.findall(r"^\s+- (\S+:/\S+)", service, re.M)
        self.assertEqual(mounts, ["dev_home:/home/dev"])

    def test_dev_drops_privileges(self):
        service = dev_service(COMPOSE)
        self.assertRegex(service, r'user: "1000:1000"')
        self.assertRegex(service, r"cap_drop:\s*\n\s+- ALL")
        self.assertIn("no-new-privileges:true", service)
        self.assertRegex(service, r"mem_limit:")
        self.assertRegex(service, r"pids_limit:")
        self.assertIn("USER dev", DOCKERFILE)
        self.assertNotIn("sudo", DOCKERFILE)

    def test_sshd_accepts_only_keys_for_dev(self):
        self.assertRegex(SSHD, r"(?m)^PasswordAuthentication no$")
        self.assertRegex(SSHD, r"(?m)^PermitRootLogin no$")
        self.assertRegex(SSHD, r"(?m)^AllowUsers dev$")

    def test_every_host_publishes_ssh_only_on_its_tailscale_ip(self):
        for path in ROOT.glob("docker-compose.*.yml"):
            service = dev_service(path.read_text())
            if not service:
                continue
            with self.subTest(host=path.name):
                ports = re.findall(r'^\s+- "([^"]+:\d+:2222)"', service, re.M)
                self.assertEqual(len(ports), 1, service)
                self.assertRegex(ports[0], r"^\$\{TAILSCALE_IP_[A-Z]+:\?[^}]+\}:\d+:2222$")

    def test_the_firewall_matches_the_composes_bridge(self):
        bridge = re.search(r"(?m)^DEV_BRIDGE=(\S+)$", FIREWALL).group(1)
        for path in [ROOT / "services/dev/compose.yaml", *ROOT.glob("docker-compose.*.yml")]:
            text = path.read_text()
            if "dev_net:" in text:
                with self.subTest(file=path.name):
                    self.assertIn(f"com.docker.network.bridge.name: {bridge}", text)

    def test_the_firewall_blocks_the_tailnet_the_lan_and_the_host(self):
        blocked = re.search(r'(?m)^BLOCKED="([^"]+)"$', FIREWALL).group(1).split()
        for cidr in ("100.64.0.0/10", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
            self.assertIn(cidr, blocked)
        # Traffic to the host itself arrives on INPUT, not FORWARD, and must be dropped.
        self.assertRegex(FIREWALL, r'-A "\$INPUT_CHAIN" -j DROP')
        self.assertRegex(FIREWALL, r'-A "\$FORWARD_CHAIN" -j RETURN')

    def test_the_firewall_unit_stops_without_waiting_on_itself(self):
        # `remove` runs `systemctl disable --now` on the unit; as its ExecStop it would wait
        # for the stop job it is part of, until systemd killed it and left the unit failed.
        self.assertRegex(FIREWALL, r"(?m)^ExecStop=/bin/sh \$SCRIPT unapply$")
        self.assertRegex(FIREWALL, r"(?m)^\tunapply\) remove ;;$")

    def test_deploys_check_the_firewall_but_never_need_sudo(self):
        self.assertIn("scripts/dev-firewall.sh check", RELOAD)
        self.assertNotIn("dev-firewall.sh install", RELOAD)

    def test_reload_checks_the_firewall_before_starting_the_stack(self):
        install = RELOAD.index("scripts/dev-firewall.sh check")
        self.assertLess(install, RELOAD.index("docker compose build"))
        self.assertLess(install, RELOAD.index("docker compose up -d"))
        self.assertIn("set -eu", RELOAD)  # a failed check must stop the reload

    def test_the_cli_version_is_pinned(self):
        self.assertRegex(COMPOSE, r"DEV_CLAUDE_CODE_VERSION:-\d+\.\d+\.\d+")
        self.assertNotIn("latest", COMPOSE)


if __name__ == "__main__":
    unittest.main()
