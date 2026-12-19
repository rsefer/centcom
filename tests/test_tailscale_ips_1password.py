import sys
from pathlib import Path
import unittest
from contextlib import redirect_stderr, redirect_stdout
import io
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from op_fixture import FakeOp  # noqa: E402
from test_env_set import HOSTS, Hosts, envlib, load  # noqa: E402

ips = load("sync_tailscale_ips", "sync-tailscale-ips.py")
TAILSCALE = {"eastcom": "100.0.0.1", "northcom": "100.0.0.2", "southcom": "100.0.0.3"}


class TailscaleIpsTests(Hosts, FakeOp):
    def setUp(self):
        super().setUp()
        self.old = {"TAILSCALE_IP_EASTCOM": "100.0.0.1", "TAILSCALE_IP_NORTHCOM": "100.0.0.9",
                    "TAILSCALE_IP_SOUTHCOM": "100.0.0.3"}
        self.set_environment("CENTCOM", self.old)
        for name in HOSTS:
            self.write_env(self.root / name / "centcom" / ".env", f"HOST={name}\n")
        self.write_env(self.local / ".env", "A=1\n")

    def write_env(self, path, extra):
        path.write_text(extra + "".join(f"{k}={v}\n" for k, v in self.old.items()))

    def run_ips(self, *argv):
        def ssh(user, host, command, stdin=None):
            return self.remotes[host].run(command, stdin)

        def main(args):
            with patch("sys.argv", ["sync-tailscale-ips", *args]), \
                    patch.object(ips, "tailscale_ips", return_value=TAILSCALE), \
                    patch.object(ips, "hosts", return_value=HOSTS), \
                    patch.object(ips, "ROOT", self.local), \
                    patch.object(ips, "ssh", ssh):
                return ips.main()

        return self.run_script(main, *argv)

    def test_dry_run_reports_but_writes_nothing(self):
        code, out, _ = self.run_ips()
        self.assertFalse(code)
        self.assertIn("1Password CENTCOM: TAILSCALE_IP_NORTHCOM: 100.0.0.9 -> 100.0.0.2", out)
        self.assertIn("Dry run", out)
        self.assertEqual(self.environment("CENTCOM"), self.old)
        self.assertIn("100.0.0.9", self.env("southcom"))

    def test_apply_updates_1password_first_and_the_files_follow(self):
        code, out, err = self.run_ips("--apply")
        self.assertFalse(code, err)
        self.assertEqual(self.environment("CENTCOM")["TAILSCALE_IP_NORTHCOM"], "100.0.0.2")
        for name in HOSTS:
            self.assertIn("TAILSCALE_IP_NORTHCOM=100.0.0.2", self.env(name))
            self.assertNotIn("100.0.0.9", self.env(name))
        self.assertIn("TAILSCALE_IP_NORTHCOM=100.0.0.2", (self.local / ".env").read_text())
        self.assertIn("Redeploy: make deploy HOST=eastcom", out)

    def test_a_second_run_has_nothing_to_do(self):
        self.run_ips("--apply")
        code, out, _ = self.run_ips("--apply")
        self.assertFalse(code)
        self.assertIn("Nothing to change", out)

    def test_missing_1password_environment_stops_before_writing_files(self):
        self.state.write_text('{"environments": {}}')
        code, _, err = self.run_ips("--apply")
        self.assertEqual(code, 1)
        self.assertIn("make env-import", err)
        self.assertIn("100.0.0.9", self.env("southcom"))


if __name__ == "__main__":
    unittest.main()
