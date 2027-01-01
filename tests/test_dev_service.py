"""The dev container stays isolated from the rest of the stack.

dev runs agent-driven code, so its safety rests on a few properties that are easy to
undo by accident: no shared network, no Docker socket or bind mounts, no root, and an
egress firewall that is installed before the container starts. These tests read the files
as text, so they need neither Docker nor PyYAML.
"""
from pathlib import Path
import re
import tomllib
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


class DevStatusTests(unittest.TestCase):
    def test_the_checked_port_is_the_one_the_host_running_dev_publishes(self):
        root = Path(__file__).resolve().parents[1]
        config = tomllib.loads((root / "services.toml").read_text())
        for host in config["hosts"]:
            published = re.search(r'TAILSCALE_IP_\w+[^"]*}:(\d+):2222"', (root / f"docker-compose.{host}.yml").read_text())
            checked = [e["port"] for e in config.get("ssh", {}).get(host, []) if e["name"] == "dev"]
            self.assertEqual(checked, [int(published[1])] if published else [], host)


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

    def test_assistants_are_filtered_and_may_reach_only_the_proxies_privately(self):
        for prefix, service in (("CLAW", "openclaw"), ("HERMES", "hermes")):
            bridge = re.search(rf"(?m)^{prefix}_BRIDGE=(\S+)$", FIREWALL).group(1)
            for path in [ROOT / f"services/{service}/compose.yaml", ROOT / "docker-compose.westcom.yml"]:
                self.assertIn(f"com.docker.network.bridge.name: {bridge}", path.read_text(), path.name)
            self.assertIn(f'"${prefix}_FORWARD_CHAIN" "${prefix}_INPUT_CHAIN" "${prefix}_BRIDGE"', FIREWALL)
        allow = FIREWALL.index('-p tcp -d "$ip" --dport 443 -j RETURN')
        self.assertLess(allow, FIREWALL.index('-A "$2" -d "$range" -j DROP', FIREWALL.index("apply_proxied() {")))
        self.assertIn('-A "$3" -j DROP', FIREWALL)
        self.assertIn("'dev|brain|openclaw|hermes'", RELOAD)

    def test_the_firewall_blocks_the_tailnet_the_lan_and_the_host(self):
        blocked = re.search(r'(?m)^BLOCKED="([^"]+)"$', FIREWALL).group(1).split()
        for cidr in ("100.64.0.0/10", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
            self.assertIn(cidr, blocked)
        # Traffic to the host itself arrives on INPUT, not FORWARD, and must be dropped.
        self.assertRegex(FIREWALL, r'-A "\$3" -j DROP')
        self.assertRegex(FIREWALL, r'-A "\$2" -j RETURN')
        self.assertIn('apply_isolated dev "$FORWARD_CHAIN" "$INPUT_CHAIN" "$DEV_BRIDGE"', FIREWALL)

    def test_the_firewall_drops_in_the_mangle_table_before_docker_starts(self):
        # An ACCEPT that Tailscale or Docker adds to filter FORWARD cannot override a mangle DROP.
        self.assertIn('as_root iptables -w 5 -t mangle "$@"', FIREWALL)
        self.assertRegex(FIREWALL, r"(?m)^Before=docker\.service$")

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

    def test_the_tools_follow_their_latest_releases_through_a_stable_image_tag(self):
        # Versions arrive as build arguments from scripts/dev-latest.py (run by reload.sh), so
        # the image rebuilds only when a release appears. A tag that carried the version
        # would differ between a reload and boot recovery, which has no such variables.
        self.assertIn("CLAUDE_CODE_VERSION: ${DEV_CLAUDE_CODE_VERSION:-latest}", COMPOSE)
        self.assertIn("REX_RELEASE: ${DEV_REX_RELEASE:-latest}", COMPOSE)
        self.assertIn("T3_VERSION: ${DEV_T3_VERSION:-latest}", COMPOSE)
        self.assertIn("image: centcom-dev:local", COMPOSE)
        self.assertNotRegex(DOCKERFILE, r"sha256:?\s*=?\s*[0-9a-f]{64}")

    def test_reload_looks_up_releases_before_building_and_does_not_upgrade_on_rollback(self):
        lookup = RELOAD.index("scripts/dev-latest.py")
        self.assertLess(lookup, RELOAD.index("docker compose build"))
        self.assertRegex(RELOAD, r'RELOAD_SKIP_PULL[^\n]*\n\s*dev_latest_args="--cached"')

    def test_a_reload_that_changes_nothing_does_not_restart_dev(self):
        # Without this, BuildKit's attestation gives every build a new image ID and Compose
        # recreates the container on each deploy.
        export = RELOAD.index("export BUILDX_NO_DEFAULT_ATTESTATIONS=1")
        self.assertLess(export, RELOAD.index("docker compose build"))

    def test_the_rex_archive_is_checked_before_it_is_installed(self):
        script = code(ROOT / "services/dev/install-rex.sh")
        self.assertIn("sha256sum -c", script)
        self.assertLess(script.index("sha256sum -c"), script.index("tar -xzf"))
        self.assertIn("https://blob.superlogical.com/*", script)  # the download host is checked
        self.assertNotRegex(script, r"\|\s*(ba)?sh\b")  # never piped into a shell

    def test_t3_is_published_only_on_the_tailscale_ip_and_logs_no_pairing_link(self):
        for path in ROOT.glob("docker-compose.*.yml"):
            service = dev_service(path.read_text())
            if service:
                ports = re.findall(r'^\s+- "([^"]+:3773)"', service, re.M)
                self.assertEqual(len(ports), 1, service)
                self.assertRegex(ports[0], r"^\$\{TAILSCALE_IP_[A-Z]+:\?[^}]+\}:18093:3773$")
        entrypoint = code(ROOT / "services/dev/entrypoint.sh")
        self.assertRegex(entrypoint, r't3 serve [^\n]* > /dev/null &')
        install = code(ROOT / "services/dev/install-t3.sh")
        self.assertLess(install.index("sha256sum -c"), install.index("tar -xzf"))

    def test_the_pm_standby_is_opt_in_and_stops_with_the_container(self):
        entrypoint = code(ROOT / "services/dev/entrypoint.sh")
        self.assertIn('if [ -n "${DEV_PM_STANDBY:-}" ]; then', entrypoint)
        self.assertIn("agent --standby", entrypoint)
        self.assertEqual(entrypoint.count('"$t3_supervisor" $pm_supervisor'), 2)
        self.assertIn("DEV_PM_STANDBY: ${DEV_PM_STANDBY:-}", COMPOSE)

    def test_rex_runs_beside_sshd_without_being_able_to_take_it_down(self):
        entrypoint = code(ROOT / "services/dev/entrypoint.sh")
        self.assertIn("rex server run", entrypoint)
        self.assertIn("rex server stop", entrypoint)          # sessions are saved on `docker stop`
        self.assertIn('wait "$sshd_pid"', entrypoint)          # sshd decides when the container ends
        self.assertNotIn("--extra-listen", entrypoint)         # no listener beyond the local socket
        self.assertNotIn("--allow-anonymous", entrypoint)
        # A tailnet node is opt-in, and only ever as tag:dev (never as a person, whose
        # login would sit in the volume for anything in the container to take).
        self.assertIn('[ -n "${DEV_REX_TAILSCALE:-}" ]', entrypoint)
        self.assertIn("--tailscale-advertise-tag tag:dev", entrypoint)
        self.assertEqual(entrypoint.count("--tailscale "), 1)
        self.assertIn("DEV_REX_TAILSCALE: ${DEV_REX_TAILSCALE:-}", COMPOSE)
        self.assertNotIn("DEV_REX_TAILSCALE=1", (ROOT / ".env.sample").read_text().replace("# DEV_REX_TAILSCALE=1", ""))

    def test_the_dev_tag_is_reachable_by_admins_and_grants_nothing(self):
        policy = (ROOT / "tailscale/policy.hujson").read_text()
        self.assertRegex(policy, r'"tag:dev":\s*\["autogroup:admin"\]')
        grants = policy.split('"grants"')[1].split('"tests"')[0]
        self.assertRegex(grants, r'"src": \["autogroup:admin"\],\s*"dst": \["tag:dev"\],\s*"ip":\s*\["tcp:443"\]')
        self.assertNotRegex(grants, r'"src":\s*\[[^\]]*tag:dev')


if __name__ == "__main__":
    unittest.main()
