import os
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from op_fixture import FakeOp  # noqa: E402
from test_env_set import HOSTS, Hosts, envlib, load  # noqa: E402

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

    def tokens_used(self):
        return {call["token"] for call in self.op_state()["calls"]}

    def test_sync_reads_with_the_service_account_token_and_writes_without_it(self):
        self.set_environment("CENTCOM", {"K": "v"})
        os.environ["OP_SERVICE_ACCOUNT_TOKEN"] = "ops_test"
        self.assertEqual(self.sync("--host", "southcom")[0], 0)
        self.assertEqual(self.tokens_used(), {"ops_test"})
        writer = envlib.OnePassword()
        self.assertNotIn("OP_SERVICE_ACCOUNT_TOKEN", writer.environ)

    def test_warns_when_the_token_sees_no_environment_for_a_host(self):
        self.set_environment("CENTCOM", {"K": "v"})
        self.set_environment("CENTCOM northcom", {})
        os.environ["OP_SERVICE_ACCOUNT_TOKEN"] = "ops_test"
        err = self.sync("--host", "northcom,southcom")[2]
        self.assertIn("southcom: the service account token sees no 'CENTCOM southcom'", err)
        self.assertNotIn("northcom:", err)

    def test_a_missing_token_falls_back_to_the_desktop_app(self):
        self.set_environment("CENTCOM", {"K": "v"})
        self.assertEqual(self.sync("--host", "southcom")[0], 0)
        self.assertEqual(self.tokens_used(), {None})

    def test_token_comes_from_the_keychain_item_on_macos(self):
        found = unittest.mock.Mock(returncode=0, stdout="ops_keychain\n")
        with patch.dict(os.environ, {"CENTCOM_OP_TOKEN_SERVICE": "svc"}), \
             patch.object(envlib.sys, "platform", "darwin"), \
             patch.object(envlib.subprocess, "run", return_value=found) as run:
            self.assertEqual(envlib.service_account_token(), "ops_keychain")
        self.assertEqual(run.call_args.args[0][:4], ["security", "find-generic-password", "-s", "svc"])
        with patch.dict(os.environ, {"CENTCOM_OP_TOKEN_SERVICE": "svc"}), \
             patch.object(envlib.sys, "platform", "darwin"), \
             patch.object(envlib.subprocess, "run", return_value=unittest.mock.Mock(returncode=44, stdout="")):
            self.assertIsNone(envlib.service_account_token())

    def slow_sync(self, answers, *extra, delay="0.6"):
        """A sync whose `op` takes `delay` seconds, run at a terminal that types `answers`."""
        self.set_environment("CENTCOM", {"K": "v"})
        os.environ["FAKE_OP_DELAY"] = delay
        with patch.object(env_sync, "interactive", return_value=True):
            return self.sync("--host", "southcom", "--ask-after", "0.1", *extra, stdin=answers)

    def test_a_slow_1password_asks_and_skipping_carries_on_untouched(self):
        code, out, err = self.slow_sync("s\n")
        self.assertEqual(code, 0)
        self.assertIn("1Password has not answered", out)
        self.assertIn("Skipped the .env sync", err)
        self.assertEqual(self.env("southcom"), "HOST=southcom\n")

    def test_a_slow_1password_can_be_waited_for_and_asks_only_once(self):
        code, out, _ = self.slow_sync("junk\nw\n")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("1Password has not answered"), 1)
        self.assertEqual(self.env("southcom"), "HOST=southcom\nK=v\n")

    def test_aborting_or_closing_the_terminal_stops_with_an_error(self):
        for answers in ("a\n", ""):
            code, _, err = self.slow_sync(answers)
            self.assertEqual(code, 1, answers)
            self.assertIn("stopped while 1Password was waiting", err)
        self.assertEqual(self.env("southcom"), "HOST=southcom\n")

    def test_never_asks_without_a_terminal_or_when_1password_is_quick(self):
        self.set_environment("CENTCOM", {"K": "v"})
        os.environ["FAKE_OP_DELAY"] = "0.4"
        code, out, _ = self.sync("--host", "southcom", "--ask-after", "0.1")
        self.assertEqual(code, 0)
        self.assertNotIn("has not answered", out)
        os.environ["FAKE_OP_DELAY"] = "0"
        with patch.object(env_sync, "interactive", return_value=True):
            code, out, _ = self.sync("--host", "northcom", "--ask-after", "30")
        self.assertEqual((code, "has not answered" in out), (0, False))

    def test_local_has_no_file_to_sync(self):
        self.set_environment("CENTCOM", {"SHARED": "s"})
        code, _, err = self.sync("--host", "local")
        self.assertIn("local has no .env", str(code) + err)

    def test_replaces_with_a_warning_keeps_unknown_keys_and_a_backup(self):
        self.set_environment("CENTCOM", {"HOST": "new-value"})
        code, out, _ = self.sync("--host", "southcom")
        self.assertEqual(code, 0)
        self.assertIn("southcom: HOST WARNING already set", out)
        self.assertNotIn("new-value", out)
        self.assertEqual(self.env("southcom"), "HOST=new-value\n")
        self.assertEqual((self.root / "southcom" / ".centcom-env.bak").read_text(), "HOST=southcom\n")
        (self.root / "southcom" / "centcom" / ".env").write_text("HOST=new-value\nA=1\n")
        _, out, _ = self.sync("--host", "southcom")
        self.assertIn("southcom: not in 1Password (left alone): A", out)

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

    def run_import(self, *argv):
        return self.run_script(env_sync.main, "import", *argv)

    def test_dry_run_shows_the_split_without_values_and_writes_nothing(self):
        code, out, _ = self.run_import()
        self.assertEqual(code, 0)
        self.assertIn("'CENTCOM': 5 keys: BLANK, SAME, TAILSCALE_IP_EASTCOM, TAILSCALE_IP_NORTHCOM, "
                      "TAILSCALE_IP_SOUTHCOM", out)
        self.assertIn("'CENTCOM southcom': 2 keys: DIFF, REPLICA", out)
        self.assertNotIn("CENTCOM local", out)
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
        before = {n: self.env(n) for n in HOSTS}
        code, out, _ = self.run_script(env_sync.main, "sync", "--host", "all")
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing to change", out)
        self.assertEqual({n: self.env(n) for n in HOSTS}, before)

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


class RenderTests(Hosts, FakeOp):
    def render(self, *argv):
        return self.run_script(env_sync.main, "render", *argv)

    def test_prints_shared_plus_the_hosts_own_values_sorted(self):
        self.set_environment("CENTCOM", {"SHARED": "s", "BOTH": "shared"})
        self.set_environment("CENTCOM southcom", {"BOTH": "mine", "ONLY": "x"})
        self.set_environment("CENTCOM local", {"TS_AUTHKEY": "tskey", "LAN_SUBNET": "10.0.0.0/24",
                                               "TS_API_KEY": "stays-on-the-workstation"})
        code, out, _ = self.render("southcom")
        self.assertEqual(code, 0)
        self.assertEqual(out, "BOTH=mine\nONLY=x\nSHARED=s\n")

    def test_bootstrap_adds_only_the_provisioning_keys(self):
        self.set_environment("CENTCOM", {"SHARED": "s"})
        self.set_environment("CENTCOM local", {"TS_AUTHKEY": "tskey", "LAN_SUBNET": "10.0.0.0/24",
                                               "TS_API_KEY": "stays-on-the-workstation"})
        code, out, _ = self.render("eastcom", "--bootstrap")
        self.assertEqual(code, 0)
        self.assertEqual(out, "LAN_SUBNET=10.0.0.0/24\nSHARED=s\nTS_AUTHKEY=tskey\n")

    def test_a_missing_shared_environment_fails_with_nothing_on_stdout(self):
        code, out, err = self.render("southcom")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("make env-import", err)


if __name__ == "__main__":
    unittest.main()
