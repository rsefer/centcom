import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ips = load_script("sync-tailscale-ips")
dns = load_script("sync-tailscale-dns")
check = load_script("check-tailscale-dns")
CONFIG = """hosts = ["b-host", "a-host"]
[proxy]
primary = "b-host"
standby = "a-host"
[status]
port = 18086
container = "status-agent:8080"
[services.pihole]
container = "pihole:80"
placement = [{host = "b-host"}, {host = "a-host", port = 18085}]
"""


class TailscaleSyncTests(unittest.TestCase):
    def test_host_discovery_uses_registry_without_compose_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "services.toml").write_text(CONFIG)
            with patch.object(ips, "ROOT", root):
                self.assertEqual(ips.hosts(), ["a-host", "b-host"])

    def test_dns_sync_uses_placement_order_and_shared_env_parsing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "services.toml").write_text(CONFIG)
            (root / ".env").write_text("TAILSCALE_IP_B_HOST='100.1.1.2'\n"
                                      'TAILSCALE_IP_A_HOST="100.1.1.1"\n')
            with patch.object(dns, "ROOT", root):
                self.assertEqual(dns.pihole_addresses(),
                                 [("b-host", "100.1.1.2"), ("a-host", "100.1.1.1")])
                (root / ".env").write_text("TAILSCALE_IP_B_HOST=100.1.1.2\n")
                with self.assertRaisesRegex(SystemExit, "TAILSCALE_IP_A_HOST"):
                    dns.pihole_addresses()

    def test_ip_rewrite_handles_hyphenated_hosts_without_changing_other_keys(self):
        text, changes = ips.rewrite("OTHER=keep\nTAILSCALE_IP_B_HOST=100.1.1.3\n",
                                    {"b-host": "100.1.1.2", "a-host": "100.1.1.1"})
        self.assertEqual(text, "OTHER=keep\nTAILSCALE_IP_B_HOST=100.1.1.2\n"
                              "TAILSCALE_IP_A_HOST=100.1.1.1\n")
        self.assertEqual(len(changes), 2)


class FallbackNameserverTests(unittest.TestCase):
    N, E, F = "100.1.1.1", "100.2.2.2", "9.9.9.9"
    KNOWN = {"100.1.1.1": "northcom", "100.2.2.2": "eastcom", "100.3.3.3": "southcom"}

    def cfg(self, addresses, override=True):
        return {"nameservers": [{"address": a, "useWithExitNode": True} for a in addresses],
                "preferences": {"overrideLocalDNS": override, "magicDNS": True}}

    def assess(self, addresses, fallbacks=("9.9.9.9",), **kwargs):
        return check.assess(self.cfg(addresses, **kwargs), self.KNOWN, [self.N, self.E], list(fallbacks))

    def test_sync_lists_pihole_hosts_then_fallbacks_and_keeps_exit_node_flags(self):
        old = {self.N: False}
        self.assertEqual(dns.desired_nameservers([self.N, self.E], [self.F], old), [
            {"address": self.N, "useWithExitNode": False},
            {"address": self.E, "useWithExitNode": True},
            {"address": self.F, "useWithExitNode": True}])
        self.assertEqual([ns["address"] for ns in dns.desired_nameservers([self.N], [], {})], [self.N])

    def test_expected_layout_has_no_problems(self):
        rows, _, problems = self.assess([self.N, self.E, self.F])
        self.assertEqual(problems, [])
        self.assertIn("public fallback", rows[2])

    def test_unknown_nameserver_is_still_a_problem(self):
        _, _, problems = self.assess([self.N, self.E, self.F, "8.8.8.8"])
        self.assertEqual(len(problems), 1)
        self.assertIn("8.8.8.8", problems[0])

    def test_fallback_before_a_pihole_is_a_problem(self):
        _, _, problems = self.assess([self.N, self.F, self.E])
        self.assertEqual(len(problems), 1)
        self.assertIn("skip Pi-hole", problems[0])
        self.assertIn(self.E, problems[0])

    def test_missing_fallback_is_a_problem_but_a_missing_pihole_is_only_a_note(self):
        _, _, problems = self.assess([self.N, self.E])
        self.assertEqual(len(problems), 1)
        self.assertIn("fallback 9.9.9.9", problems[0])
        _, notes, problems = self.assess([self.N, self.F])
        self.assertEqual(problems, [])
        self.assertTrue(any("eastcom" in n for n in notes))

    def test_no_fallback_configured_means_none_expected(self):
        self.assertEqual(self.assess([self.N, self.E], fallbacks=())[2], [])

    def test_override_off_is_still_reported(self):
        _, _, problems = self.assess([self.N, self.E, self.F], override=False)
        self.assertEqual(len(problems), 1)
        self.assertIn("Override", problems[0])


if __name__ == "__main__":
    unittest.main()
