import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from op_fixture import FakeOp  # noqa: E402
from test_env_set import HOSTS, Hosts, load  # noqa: E402

env_sync = load("env_sync", "env-sync.py")


class SyncTests(Hosts, FakeOp):
    def sync(self, *argv, **kwargs):
        return self.run_script(env_sync.main, "sync", *argv, **kwargs)

    def test_merges_shared_with_the_hosts_own_environment(self):
        self.set_environment("CENTCOM", {"SHARED": "s", "BOTH": "shared"})
        self.set_environment("CENTCOM southcom", {"BOTH": "mine", "ONLY": "x"})
        code, out, _ = self.sync("--host", "all")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.env("southcom"), "HOST=southcom\nBOTH=mine\nONLY=x\nSHARED=s\n")
        self.assertEqual(self.env("northcom"), "HOST=northcom\nBOTH=shared\nSHARED=s\n")
        self.assertIn("northcom: 2 added, 0 replaced, 0 unchanged; added: BOTH, SHARED", out)

    def test_default_targets_include_local_and_its_own_environment(self):
        self.set_environment("CENTCOM", {"SHARED": "s"})
        self.set_environment("CENTCOM local", {"TS_OAUTH_CLIENT_ID": "workstation-only"})
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual((self.local / ".env").read_text(),
                         "A=1\nSECRET=old\nSHARED=s\nTS_OAUTH_CLIENT_ID=workstation-only\n")
        self.assertNotIn("TS_OAUTH", self.env("southcom"))

    def test_replaces_with_a_warning_keeps_unknown_keys_and_a_backup(self):
        self.set_environment("CENTCOM", {"SECRET": "new-secret"})
        code, out, _ = self.sync("--host", "local")
        self.assertEqual(code, 0)
        self.assertIn("local: SECRET WARNING already set", out)
        self.assertNotIn("new-secret", out)
        self.assertIn("local: not in 1Password (left alone): A", out)
        self.assertEqual((self.local / ".env").read_text(), "A=1\nSECRET=new-secret\n")
        self.assertEqual((self.local / ".env.bak").read_text(), "A=1\nSECRET=old\n")

    def test_second_run_changes_nothing(self):
        self.set_environment("CENTCOM", {"K": "v"})
        self.assertEqual(self.sync("--host", "all")[0], 0)
        code, out, _ = self.sync("--host", "all")
        self.assertEqual(code, 0)
        self.assertIn("Nothing to change", out)

    def test_dry_run_writes_nothing_and_tailscale_ips_sync_like_any_key(self):
        self.set_environment("CENTCOM", {"K": "v", "TAILSCALE_IP_SOUTHCOM": "9.9.9.9"})
        (self.root / "southcom" / "centcom" / ".env").write_text("TAILSCALE_IP_SOUTHCOM=1.1.1.1\n")
        code, out, _ = self.sync("--host", "southcom", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Dry run: 1 of 1 would change", out)
        self.assertEqual(self.env("southcom"), "TAILSCALE_IP_SOUTHCOM=1.1.1.1\n")
        self.assertEqual(self.sync("--host", "southcom")[0], 0)
        self.assertEqual(self.env("southcom"), "TAILSCALE_IP_SOUTHCOM=9.9.9.9\nK=v\n")

    def test_missing_shared_environment_points_at_the_import(self):
        code, _, err = self.sync("--host", "all")
        self.assertEqual(code, 1)
        self.assertIn("make env-import", err)
        self.assertEqual(self.env("southcom"), "HOST=southcom\n")

    def test_unreachable_host_writes_nothing(self):
        self.set_environment("CENTCOM", {"K": "v"})
        (self.root / "eastcom" / "centcom" / ".env").unlink()
        code, _, err = self.sync("--host", "all")
        self.assertEqual(code, 1)
        self.assertIn("eastcom: SKIPPED", err)
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")

    def test_two_environments_with_one_name_stop_the_run(self):
        self.set_environment("CENTCOM", {})
        self.set_environment("CENTCOM", {})
        code, _, err = self.sync("--host", "all")
        self.assertEqual(code, 1)
        self.assertIn("2 Environments are named 'CENTCOM'", err)


IPS = "".join(f"TAILSCALE_IP_{n.upper()}=100.1.1.{i}\n" for i, n in enumerate(HOSTS, 1))


class ImportTests(Hosts, FakeOp):
    def setUp(self):
        super().setUp()
        for name in HOSTS:
            (self.root / name / "centcom" / ".env").write_text(
                f"SAME=1\n{IPS}DIFF={name}\nBLANK=\n")
        (self.root / "southcom" / "centcom" / ".env").write_text(
            f"SAME=1\n{IPS}DIFF=southcom\nBLANK=\nREPLICA=northcom.local\n")
        (self.local / ".env").write_text("SAME=1\nTS_OAUTH_CLIENT_ID=x\nDIFF=local\n")

    def run_import(self, *argv):
        return self.run_script(env_sync.main, "import", *argv)

    def test_dry_run_shows_the_split_without_values_and_writes_nothing(self):
        code, out, _ = self.run_import()
        self.assertEqual(code, 0)
        self.assertIn("'CENTCOM': 5 keys: BLANK, SAME, TAILSCALE_IP_EASTCOM, TAILSCALE_IP_NORTHCOM, "
                      "TAILSCALE_IP_SOUTHCOM", out)
        self.assertIn("'CENTCOM southcom': 2 keys: DIFF, REPLICA", out)
        self.assertIn("'CENTCOM local': 2 keys: DIFF, TS_OAUTH_CLIENT_ID", out)
        self.assertIn("hosts hold different values for: DIFF", out)
        self.assertNotIn("northcom.local", out)
        self.assertEqual(self.op_state()["environments"], {})

    def test_apply_fills_the_environments_and_a_sync_afterwards_changes_nothing(self):
        self.assertEqual(self.run_import("--apply")[0], 0)
        self.assertEqual(self.environment("CENTCOM"),
                         {"SAME": "1", "BLANK": "", "TAILSCALE_IP_EASTCOM": "100.1.1.1",
                          "TAILSCALE_IP_NORTHCOM": "100.1.1.2", "TAILSCALE_IP_SOUTHCOM": "100.1.1.3"})
        self.assertEqual(self.environment("CENTCOM southcom"),
                         {"DIFF": "southcom", "REPLICA": "northcom.local"})
        self.assertEqual(self.environment("CENTCOM northcom"), {"DIFF": "northcom"})
        self.assertEqual(self.environment("CENTCOM local"),
                         {"DIFF": "local", "TS_OAUTH_CLIENT_ID": "x"})
        before = {n: self.env(n) for n in HOSTS}
        code, out, _ = self.run_script(env_sync.main, "sync", "--host", "all")
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing to change", out)
        self.assertEqual({n: self.env(n) for n in HOSTS}, before)
        # local only gains the shared keys it did not have (BLANK, the IPs), never loses its own
        code, out, _ = self.run_script(env_sync.main, "sync", "--host", "local")
        self.assertIn("added: BLANK", out)
        self.assertEqual((self.local / ".env").read_text(),
                         "SAME=1\nTS_OAUTH_CLIENT_ID=x\nDIFF=local\nBLANK=\n" + IPS)

    def test_existing_1password_values_win_and_a_rerun_creates_nothing(self):
        self.set_environment("CENTCOM", {"SAME": "from-1password"})
        code, out, _ = self.run_import("--apply")
        self.assertEqual(code, 0)
        self.assertIn("SAME differs from the file; keeping the 1Password value", out)
        self.assertEqual(self.environment("CENTCOM")["SAME"], "from-1password")
        _, again, _ = self.run_import("--apply")
        self.assertIn("'CENTCOM': 0 created", again)

    def test_unreadable_host_stops_before_anything_is_decided(self):
        (self.root / "eastcom" / "centcom" / ".env").unlink()
        code, _, err = self.run_import("--apply")
        self.assertEqual(code, 1)
        self.assertIn("every host must be readable", err)
        self.assertEqual(self.op_state()["environments"], {})

    def test_a_missing_local_env_is_skipped(self):
        (self.local / ".env").unlink()
        code, out, _ = self.run_import()
        self.assertEqual(code, 0)
        self.assertNotIn("CENTCOM local", out)


if __name__ == "__main__":
    unittest.main()
