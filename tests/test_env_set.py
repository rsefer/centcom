import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from op_fixture import FakeOp  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HOSTS = ["eastcom", "northcom", "southcom"]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


envlib = load("envlib", "envlib.py")
env_set = load("env_set", "env-set.py")
RealRemote = envlib.Remote


class FakeHost:
    """A Remote whose ssh runs its command in a temp HOME instead of over the network."""

    def __init__(self, home, name):
        self.home, self.name = Path(home), name

    def run(self, command, stdin=None):
        return subprocess.run(["sh", "-c", command], input=stdin, capture_output=True, text=True,
                              env=dict(os.environ, HOME=str(self.home)))


class Hosts(unittest.TestCase):
    """Fake hosts in temp HOMEs; run_script drives a script's main() against them."""

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remotes = {}
        for name in HOSTS:
            home = self.root / name
            (home / "centcom").mkdir(parents=True)
            (home / "centcom" / ".env").write_text(f"HOST={name}\n")
            self.remotes[name] = FakeHost(home, name)

    def env(self, name):
        return (self.root / name / "centcom" / ".env").read_text()

    def run_script(self, main, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()

        def fake_remote(name, user):
            remote = RealRemote(name, user)
            remote.ssh = self.remotes[name].run
            return remote

        with patch.object(envlib, "hosts", return_value=HOSTS), \
                patch.object(envlib, "Remote", fake_remote), \
                patch("sys.stdin", io.StringIO(stdin)), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue(), err.getvalue()


class UpdateTests(unittest.TestCase):
    def test_adds_a_missing_key_at_the_end(self):
        text, old = envlib.update("A=1\n# NEW=sample\nB=2", "NEW", "x y")
        self.assertEqual(text, "A=1\n# NEW=sample\nB=2\nNEW=x y\n")
        self.assertEqual(old, [])

    def test_replaces_in_place_and_leaves_other_lines_alone(self):
        text, old = envlib.update("A=1\nKEY=old\n# keep\nB=KEY=2\n", "KEY", "new=1")
        self.assertEqual(text, "A=1\nKEY=new=1\n# keep\nB=KEY=2\n")
        self.assertEqual(old, ["old"])

    def test_key_prefix_is_not_a_match(self):
        text, old = envlib.update("KEY_2=a\nMYKEY=b\n", "KEY", "v")
        self.assertEqual(old, [])
        self.assertTrue(text.endswith("KEY=v\n"))

    def test_duplicates_collapse_into_the_first_position(self):
        text, old = envlib.update("KEY=a\nB=1\nKEY=b\n", "KEY", "c")
        self.assertEqual(text, "KEY=c\nB=1\n")
        self.assertEqual(old, ["a", "b"])

    def test_parse_reads_active_lines_only_and_the_last_repeat_wins(self):
        self.assertEqual(envlib.parse("# C=1\nA=1\nB=x=y\nA=2\nbad key=3\nE=\n"),
                         {"A": "2", "B": "x=y", "E": ""})

    def test_describe_masks_values_unless_asked(self):
        self.assertEqual(envlib.describe([], "v", False), ("added", True))
        self.assertEqual(envlib.describe(["v"], "v", False), ("unchanged", False))
        outcome, write = envlib.describe(["secret"], "newsecret", False)
        self.assertTrue(write and "WARNING" in outcome)
        self.assertNotIn("newsecret", outcome)
        self.assertNotIn("'secret'", outcome)
        self.assertIn("'secret' -> 'newsecret'", envlib.describe(["secret"], "newsecret", True)[0])
        self.assertIn("duplicate", envlib.describe(["a", "a"], "a", False)[0])

    def test_targets(self):
        self.assertEqual(envlib.resolve_targets("all", HOSTS), HOSTS)
        self.assertEqual(envlib.resolve_targets("local, southcom,all", HOSTS, allow_local=True),
                         ["local", "southcom", "eastcom", "northcom"])
        with self.assertRaisesRegex(SystemExit, "local has no .env"):
            envlib.resolve_targets("all,local", HOSTS)
        self.assertEqual(envlib.resolve_targets("northcom.local", HOSTS), ["northcom"])
        with self.assertRaisesRegex(SystemExit, "unknown host 'southcm'"):
            envlib.resolve_targets("southcm", HOSTS)


class DirectTests(Hosts):
    def run_cmd(self, *argv, **kwargs):
        return self.run_script(env_set.main, *argv, "--direct", **kwargs)

    def test_adds_to_every_host_from_stdin_and_sets_private_modes(self):
        code, out, _ = self.run_cmd("NEW_KEY", "--host", "all", stdin="s3cret\n")
        self.assertEqual(code, 0)
        for name in HOSTS:
            self.assertEqual(self.env(name), f"HOST={name}\nNEW_KEY=s3cret\n")
            self.assertIn(f"{name}: added", out)
            mode = stat.S_IMODE((self.root / name / "centcom" / ".env").stat().st_mode)
            self.assertEqual(mode, 0o600)
        self.assertNotIn("s3cret", out)

    def test_one_host_only(self):
        self.assertEqual(self.run_cmd("K", "--host", "northcom", "--value", "v")[0], 0)
        self.assertIn("K=v", self.env("northcom"))
        self.assertNotIn("K=", self.env("southcom"))

    def test_replace_warns_hides_values_and_keeps_a_backup_outside_the_checkout(self):
        code, out, _ = self.run_cmd("HOST", "--host", "southcom", "--value", "other-value")
        self.assertEqual(code, 0)
        self.assertIn("southcom: WARNING already set", out)
        self.assertNotIn("other-value", out)
        self.assertEqual(self.env("southcom"), "HOST=other-value\n")
        home = self.root / "southcom"
        backup = home / ".centcom-env.bak"
        self.assertEqual(backup.read_text(), "HOST=southcom\n")
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in (home / "centcom").iterdir()), [".env"])

    def test_show_prints_the_values(self):
        _, out, _ = self.run_cmd("HOST", "--host", "southcom", "--value", "new", "--show")
        self.assertIn("'southcom' -> 'new'", out)

    def test_unchanged_value_writes_nothing(self):
        code, out, _ = self.run_cmd("HOST", "--host", "southcom", "--value", "southcom")
        self.assertEqual(code, 0)
        self.assertIn("southcom: unchanged", out)
        self.assertIn("Nothing to change", out)
        self.assertFalse((self.root / "southcom" / ".centcom-env.bak").exists())

    def test_dry_run_writes_nothing(self):
        code, out, _ = self.run_cmd("NEW", "--host", "all", "--value", "v", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Dry run: 3 of 3 would change", out)
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")

    def test_unreachable_host_stops_everything_before_any_write(self):
        (self.root / "eastcom" / "centcom" / ".env").unlink()
        code, _, err = self.run_cmd("NEW", "--host", "all", "--value", "v")
        self.assertEqual(code, 1)
        self.assertIn("eastcom: SKIPPED", err)
        self.assertIn("Nothing was written", err)
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")

    def test_blank_value_from_empty_stdin_line(self):
        self.assertEqual(self.run_cmd("OPT", "--host", "northcom", stdin="\n")[0], 0)
        self.assertEqual(self.env("northcom"), "HOST=northcom\nOPT=\n")

    def test_rejects_bad_input(self):
        for argv, message in [(("bad-key", "--host", "northcom", "--value", "v"), "invalid key"),
                              (("K", "--host", "northcom", "--value", "a\nb"), "single line"),
                              (("K", "--host", "nope", "--value", "v"), "unknown host"),
                              (("K", "--host", "local", "--value", "v"), "local has no .env")]:
            with self.subTest(argv=argv):
                code, _, err = self.run_cmd(*argv)
                self.assertIn(message, str(code) + err)
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")


class OnePasswordTests(Hosts, FakeOp):
    def run_cmd(self, *argv, **kwargs):
        return self.run_script(env_set.main, *argv, **kwargs)

    def test_all_sets_the_shared_environment_then_syncs_every_host(self):
        code, out, _ = self.run_cmd("NEW_KEY", "--host", "all", stdin="s3cret\n")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.environment("CENTCOM"), {"NEW_KEY": "s3cret"})
        for name in HOSTS:
            self.assertEqual(self.env(name), f"HOST={name}\nNEW_KEY=s3cret\n")
        self.assertNotIn("s3cret", out)
        accounts = {call["account"] for call in self.op_state()["calls"]}
        self.assertEqual(accounts, {"my.1password.com"})

    def test_a_host_goes_to_its_own_environment_and_wins_over_the_shared_one(self):
        self.set_environment("CENTCOM", {"K": "shared"})
        code, out, _ = self.run_cmd("K", "--host", "southcom", "--value", "mine")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.environment("CENTCOM"), {"K": "shared"})
        self.assertEqual(self.environment("CENTCOM southcom"), {"K": "mine"})
        self.assertIn("K=mine", self.env("southcom"))
        self.assertNotIn("K=", self.env("northcom"))

    def test_the_sync_after_a_write_does_not_use_the_token(self):
        os.environ["OP_SERVICE_ACCOUNT_TOKEN"] = "ops_test"
        self.set_environment("CENTCOM", {})
        code, out, _ = self.run_cmd("K", "--host", "southcom", "--value", "v")
        self.assertEqual(code, 0, out)
        self.assertEqual({call["token"] for call in self.op_state()["calls"]}, {None})
        self.assertIn("'CENTCOM southcom' is new", out)

    def test_replacing_warns_and_a_host_override_is_called_out(self):
        self.set_environment("CENTCOM", {"K": "old"})
        self.set_environment("CENTCOM northcom", {"K": "pinned"})
        code, out, _ = self.run_cmd("K", "--host", "all", "--value", "new")
        self.assertEqual(code, 0, out)
        self.assertIn("1Password 'CENTCOM': WARNING already set", out)
        self.assertIn("'CENTCOM northcom' sets K itself", out)
        self.assertEqual(self.environment("CENTCOM"), {"K": "new"})
        self.assertIn("K=pinned", self.env("northcom"))
        self.assertIn("K=new", self.env("southcom"))

    def test_dry_run_changes_nothing_anywhere(self):
        code, out, _ = self.run_cmd("K", "--host", "all", "--value", "v", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Dry run: nothing written", out)
        self.assertEqual(self.op_state()["environments"], {})
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")

    def test_local_only_changes_its_environment_and_touches_no_file(self):
        code, out, _ = self.run_cmd("TS_API_KEY", "--host", "local", "--value", "k")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.environment("CENTCOM local"), {"TS_API_KEY": "k"})
        self.assertIn("reads 1Password directly", out)
        for name in HOSTS:
            self.assertEqual(self.env(name), f"HOST={name}\n")

    def test_local_and_hosts_together_sync_only_the_hosts(self):
        self.set_environment("CENTCOM", {})
        code, out, _ = self.run_cmd("K", "--host", "local,northcom", "--value", "v")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.environment("CENTCOM local"), {"K": "v"})
        self.assertIn("K=v", self.env("northcom"))
        self.assertNotIn("K=", self.env("southcom"))

    def test_1password_failure_stops_before_any_file_is_touched(self):
        (self.bin / "op").unlink()
        with patch.dict(os.environ, {"PATH": str(self.bin)}):
            code, _, err = self.run_cmd("K", "--host", "all", "--value", "v")
        self.assertEqual(code, 1)
        self.assertIn("1Password:", err)
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")


class UnsetTests(Hosts, FakeOp):
    def setUp(self):
        super().setUp()
        for name in ("northcom", "eastcom"):
            (self.root / name / "centcom" / ".env").write_text(
                f"HOST={name}\nDOOP_A=1\nDOOP_B=2\nKEEP=x\n")
        self.set_environment("CENTCOM", {"SHARED": "s"})
        self.set_environment("CENTCOM northcom", {"DOOP_A": "1", "DOOP_B": "2", "KEEP": "x"})
        self.set_environment("CENTCOM eastcom", {"DOOP_A": "1", "DOOP_B": "2"})
        self.set_environment("CENTCOM southcom", {"DOOP_A": "real", "DOOP_B": "real"})

    def run_cmd(self, *argv):
        return self.run_script(env_set.main, *argv, "--unset")

    def test_removes_from_1password_and_the_files_but_not_other_hosts(self):
        code, out, _ = self.run_cmd("DOOP_A,DOOP_B", "--host", "northcom,eastcom")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.environment("CENTCOM northcom"), {"KEEP": "x"})
        self.assertEqual(self.environment("CENTCOM eastcom"), {})
        self.assertEqual(self.environment("CENTCOM southcom"), {"DOOP_A": "real", "DOOP_B": "real"})
        self.assertEqual(self.env("northcom"), "HOST=northcom\nKEEP=x\nSHARED=s\n")
        self.assertEqual(self.env("eastcom"), "HOST=eastcom\nKEEP=x\nSHARED=s\n")
        self.assertEqual(self.env("southcom"), "HOST=southcom\n")
        self.assertEqual((self.root / "northcom" / ".centcom-env.bak").read_text(),
                         "HOST=northcom\nDOOP_A=1\nDOOP_B=2\nKEEP=x\n")

    def test_a_key_still_supplied_by_the_shared_environment_stays(self):
        state = self.op_state()
        next(e for e in state["environments"].values()
             if e["name"] == "CENTCOM")["secrets"]["DOOP_A"] = "shared"
        self.state.write_text(json.dumps(state))
        code, out, _ = self.run_cmd("DOOP_A", "--host", "northcom")
        self.assertEqual(code, 0, out)
        self.assertNotIn("DOOP_A", self.environment("CENTCOM northcom"))
        self.assertEqual(self.environment("CENTCOM")["DOOP_A"], "shared")
        self.assertEqual(self.env("northcom"), "HOST=northcom\nDOOP_A=shared\nDOOP_B=2\nKEEP=x\nSHARED=s\n")

    def test_dry_run_changes_nothing(self):
        code, out, _ = self.run_cmd("DOOP_A", "--host", "northcom", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Dry run: 1 of 1 would change", out)
        self.assertIn("DOOP_A", self.environment("CENTCOM northcom"))
        self.assertIn("DOOP_A=1", self.env("northcom"))

    def test_direct_edits_only_the_files(self):
        self.run_cmd("DOOP_A", "--host", "northcom", "--direct")
        self.assertNotIn("DOOP_A", self.env("northcom"))
        self.assertIn("DOOP_A", self.environment("CENTCOM northcom"))

    def test_unknown_key_reports_nothing_to_remove(self):
        code, out, _ = self.run_cmd("NOPE", "--host", "northcom")
        self.assertEqual(code, 0)
        self.assertIn("1Password 'CENTCOM northcom': nothing to remove", out)
        self.assertIn("northcom: nothing to remove", out)
        self.assertIn("DOOP_A=1", self.env("northcom"))


class MakeTests(unittest.TestCase):
    def make(self, *args):
        return subprocess.run(["make", "-C", str(ROOT), *args], capture_output=True, text=True)

    def test_make_requires_key_and_host(self):
        result = self.make("env-set", "KEY=X")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage: make env-set", result.stderr)

    def test_env_unset_requires_key_and_host(self):
        result = self.make("env-unset", "HOST=southcom")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage: make env-unset", result.stderr)

    def test_deploy_syncs_env_first_unless_skipped(self):
        first = self.make("-n", "deploy", "HOST=northcom.local").stdout.splitlines()
        self.assertIn("env-sync.py sync --host \"northcom.local\"", first[0])
        self.assertIn("remote-deploy.sh", first[1])
        skipped = self.make("-n", "deploy", "SKIP_ENV_SYNC=1").stdout
        self.assertNotIn("env-sync.py", skipped)
        self.assertIn("remote-deploy.sh", skipped)

    def test_env_sync_defaults_to_every_host(self):
        self.assertIn('--host "all"', self.make("-n", "env-sync").stdout)


if __name__ == "__main__":
    unittest.main()
