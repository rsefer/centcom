import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from op_fixture import FakeOp  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


registry = load("ws_services", "services.py")
policy = load("ws_policy", "tailscale-policy.py")
dns_sync = load("ws_dns_sync", "sync-tailscale-dns.py")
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


class WorkstationEnvTests(FakeOp):
    """A computer with no .env reads the CENTCOM and CENTCOM local Environments instead."""

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.set_environment("CENTCOM", {"VPN_DOMAIN": "vpn.example.com", "BOTH": "shared"})
        self.set_environment("CENTCOM local", {"TS_API_KEY": "key", "BOTH": "local"})

    def calls(self):
        return self.op_state().get("calls", [])

    def test_no_file_and_fallback_reads_1password_with_local_on_top(self):
        values = registry.read_env(self.dir / ".env", environment={}, fallback=True)
        self.assertEqual(values, {"VPN_DOMAIN": "vpn.example.com", "BOTH": "local", "TS_API_KEY": "key"})

    def test_without_fallback_a_missing_file_is_just_empty(self):
        self.assertEqual(registry.read_env(self.dir / ".env", environment={}), {})
        self.assertEqual(self.calls(), [])

    def test_a_file_wins_and_1password_is_never_asked(self):
        (self.dir / ".env").write_text("VPN_DOMAIN=from-file\n")
        values = registry.read_env(self.dir / ".env", environment={}, fallback=True)
        self.assertEqual(values, {"VPN_DOMAIN": "from-file"})
        self.assertEqual(self.calls(), [])

    def test_unreadable_1password_gives_empty_values_and_says_why(self):
        self.state.write_text(json.dumps({"environments": {}}))
        err = io.StringIO()
        with redirect_stderr(err):
            values = registry.read_env(self.dir / ".env", environment={}, fallback=True)
        self.assertEqual(values, {})
        self.assertIn("1Password could not be read", err.getvalue())

    def test_policy_credentials_come_from_1password_on_a_computer_without_a_file(self):
        with patch.object(policy, "ROOT", self.dir):
            self.assertEqual(policy.settings(environ={})["TS_API_KEY"], "key")
            self.assertEqual(policy.settings(environ={"TS_API_KEY": "from-shell"})["TS_API_KEY"],
                             "from-shell")

    def test_policy_with_an_explicit_missing_file_does_not_ask_1password(self):
        self.assertEqual(policy.settings(environ={}, env_file=self.dir / "nope"), {})
        self.assertEqual(self.calls(), [])

    def test_pihole_addresses_for_dns_sync_come_from_1password(self):
        (self.dir / "services.toml").write_text(CONFIG)
        state = self.op_state()
        shared = next(e for e in state["environments"].values() if e["name"] == "CENTCOM")
        shared["secrets"].update({"TAILSCALE_IP_B_HOST": "100.1.1.2", "TAILSCALE_IP_A_HOST": "100.1.1.1"})
        self.state.write_text(json.dumps(state))
        with patch.object(dns_sync, "ROOT", self.dir):
            self.assertEqual(dns_sync.pihole_addresses(),
                             [("b-host", "100.1.1.2"), ("a-host", "100.1.1.1")])


if __name__ == "__main__":
    unittest.main()
