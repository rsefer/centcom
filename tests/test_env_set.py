import importlib.util
import io
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("env_set", ROOT / "scripts" / "env-set.py")
env_set = importlib.util.module_from_spec(spec)
spec.loader.exec_module(env_set)

HOSTS = ["eastcom", "northcom", "southcom"]
RealRemote = env_set.Remote


class FakeHost:
    """A Remote whose ssh runs its command in a temp HOME instead of over the network."""

    def __init__(self, home, name):
        self.home, self.name = Path(home), name

    def run(self, command, stdin=None):
        return subprocess.run(["sh", "-c", command], input=stdin, capture_output=True, text=True,
                              env=dict(os.environ, HOME=str(self.home)))


def run_main(*argv, hosts=HOSTS, remotes=None, local=None, stdin=""):
    """Run main() with the host list, remotes and local .env replaced."""
    out, err = io.StringIO(), io.StringIO()

    def fake_remote(name, user):
        remote = RealRemote(name, user)
        remote.ssh = remotes[name].run
        return remote

    with patch.object(env_set, "hosts", return_value=hosts), \
            patch.object(env_set, "Remote", fake_remote), \
            patch.object(env_set, "ROOT", local or ROOT), \
            patch("sys.stdin", io.StringIO(stdin)), \
            redirect_stdout(out), redirect_stderr(err):
        try:
            code = env_set.main(list(argv))
        except SystemExit as exit_:
            code = exit_.code
    return code, out.getvalue(), err.getvalue()


class UpdateTests(unittest.TestCase):
    def test_adds_a_missing_key_at_the_end(self):
        text, old = env_set.update("A=1\n# NEW=sample\nB=2", "NEW", "x y")
        self.assertEqual(text, "A=1\n# NEW=sample\nB=2\nNEW=x y\n")
        self.assertEqual(old, [])

    def test_replaces_in_place_and_leaves_other_lines_alone(self):
        text, old = env_set.update("A=1\nKEY=old\n# keep\nB=KEY=2\n", "KEY", "new=1")
        self.assertEqual(text, "A=1\nKEY=new=1\n# keep\nB=KEY=2\n")
        self.assertEqual(old, ["old"])

    def test_key_prefix_is_not_a_match(self):
        text, old = env_set.update("KEY_2=a\nMYKEY=b\n", "KEY", "v")
        self.assertEqual(old, [])
        self.assertTrue(text.endswith("KEY=v\n"))

    def test_duplicates_collapse_into_the_first_position(self):
        text, old = env_set.update("KEY=a\nB=1\nKEY=b\n", "KEY", "c")
        self.assertEqual(text, "KEY=c\nB=1\n")
        self.assertEqual(old, ["a", "b"])

    def test_describe_masks_values_unless_asked(self):
        self.assertEqual(env_set.describe([], "v", False), ("added", True))
        self.assertEqual(env_set.describe(["v"], "v", False), ("unchanged", False))
        outcome, write = env_set.describe(["secret"], "newsecret", False)
        self.assertTrue(write and "WARNING" in outcome and "secret" not in outcome.replace("newsecret", ""))
        self.assertNotIn("newsecret", outcome)
        self.assertIn("'secret' -> 'newsecret'", env_set.describe(["secret"], "newsecret", True)[0])
        self.assertIn("duplicate", env_set.describe(["a", "a"], "a", False)[0])

    def test_targets(self):
        self.assertEqual(env_set.resolve_targets("all", HOSTS), HOSTS)
        self.assertEqual(env_set.resolve_targets("local, southcom,all", HOSTS),
                         ["local", "southcom", "eastcom", "northcom"])
        with self.assertRaisesRegex(SystemExit, "unknown host 'southcm'"):
            env_set.resolve_targets("southcm", HOSTS)


class CommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.local = self.root / "local"
        self.local.mkdir()
        (self.local / ".env").write_text("A=1\nSECRET=old\n")
        self.remotes = {}
        for name in HOSTS:
            home = self.root / name
            (home / "centcom").mkdir(parents=True)
            (home / "centcom" / ".env").write_text(f"HOST={name}\n")
            self.remotes[name] = FakeHost(home, name)

    def env(self, name):
        return (self.root / name / "centcom" / ".env").read_text()

    def run_cmd(self, *argv, **kwargs):
        return run_main(*argv, remotes=self.remotes, local=self.local, **kwargs)

    def test_adds_to_every_host_from_stdin_and_sets_private_modes(self):
        code, out, _ = self.run_cmd("NEW_KEY", "--host", "all", stdin="s3cret\n")
        self.assertEqual(code, 0)
        for name in HOSTS:
            self.assertEqual(self.env(name), f"HOST={name}\nNEW_KEY=s3cret\n")
            self.assertIn(f"{name}: added", out)
            mode = stat.S_IMODE((self.root / name / "centcom" / ".env").stat().st_mode)
            self.assertEqual(mode, 0o600)
        self.assertNotIn("s3cret", out)
        self.assertEqual((self.local / ".env").read_text(), "A=1\nSECRET=old\n")

    def test_one_host_only(self):
        self.assertEqual(self.run_cmd("K", "--host", "northcom", "--value", "v")[0], 0)
        self.assertIn("K=v", self.env("northcom"))
        self.assertNotIn("K=", self.env("southcom"))

    def test_replace_warns_hides_values_and_keeps_a_backup(self):
        code, out, _ = self.run_cmd("SECRET", "--host", "local", "--value", "brand-new")
        self.assertEqual(code, 0)
        self.assertIn("local: WARNING already set", out)
        self.assertNotIn("brand-new", out)
        self.assertNotIn("old", out.replace("old value", ""))
        self.assertEqual((self.local / ".env").read_text(), "A=1\nSECRET=brand-new\n")
        backup = self.local / ".env.bak"
        self.assertEqual(backup.read_text(), "A=1\nSECRET=old\n")
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)

    def test_remote_replace_keeps_backup_outside_the_checkout(self):
        self.run_cmd("HOST", "--host", "southcom", "--value", "other", "--show")
        self.assertEqual(self.env("southcom"), "HOST=other\n")
        home = self.root / "southcom"
        self.assertEqual((home / ".centcom-env.bak").read_text(), "HOST=southcom\n")
        self.assertEqual(sorted(p.name for p in (home / "centcom").iterdir()), [".env"])

    def test_show_prints_the_values(self):
        _, out, _ = self.run_cmd("SECRET", "--host", "local", "--value", "new", "--show")
        self.assertIn("'old' -> 'new'", out)

    def test_unchanged_value_writes_nothing(self):
        code, out, _ = self.run_cmd("SECRET", "--host", "local", "--value", "old")
        self.assertEqual(code, 0)
        self.assertIn("local: unchanged", out)
        self.assertIn("Nothing to change", out)
        self.assertFalse((self.local / ".env.bak").exists())

    def test_dry_run_writes_nothing(self):
        code, out, _ = self.run_cmd("NEW", "--host", "all,local", "--value", "v", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Dry run: 4 of 4 would change", out)
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")
        self.assertEqual((self.local / ".env").read_text(), "A=1\nSECRET=old\n")

    def test_unreachable_host_stops_everything_before_any_write(self):
        (self.root / "eastcom" / "centcom" / ".env").unlink()
        code, out, err = self.run_cmd("NEW", "--host", "all", "--value", "v")
        self.assertEqual(code, 1)
        self.assertIn("eastcom: SKIPPED", err)
        self.assertIn("Nothing was written", err)
        self.assertEqual(self.env("northcom"), "HOST=northcom\n")

    def test_blank_value_from_empty_stdin_line(self):
        self.assertEqual(self.run_cmd("OPT", "--host", "local", stdin="\n")[0], 0)
        self.assertEqual((self.local / ".env").read_text(), "A=1\nSECRET=old\nOPT=\n")

    def test_rejects_bad_input(self):
        for argv, message in [(("bad-key", "--host", "local", "--value", "v"), "invalid key"),
                              (("K", "--host", "local", "--value", "a\nb"), "single line"),
                              (("K", "--host", "nope", "--value", "v"), "unknown host")]:
            with self.subTest(argv=argv):
                code, _, err = self.run_cmd(*argv)
                self.assertIn(message, str(code) + err)
        self.assertEqual((self.local / ".env").read_text(), "A=1\nSECRET=old\n")


class MakeTests(unittest.TestCase):
    def test_make_requires_key_and_host(self):
        result = subprocess.run(["make", "-C", str(ROOT), "env-set", "KEY=X"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage: make env-set", result.stderr)

    def test_registry_hosts_are_read_from_services_toml(self):
        self.assertEqual(env_set.hosts(), sorted(env_set.registry.load(ROOT / "services.toml")["hosts"]))


if __name__ == "__main__":
    unittest.main()
