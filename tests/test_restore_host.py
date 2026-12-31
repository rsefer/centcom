import importlib.util
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "restore-host.py"
spec = importlib.util.spec_from_file_location("restore_host", SCRIPT)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
host.SETTLE = 0

SOUTHCOM = {"caddy", "beszel", "beszel-agent", "golink", "opengym-api", "karakeep", "doop", "doop-db",
            "nutrition", "nutrition-db", "executor", "vaultwarden", "rss"}
IMAGES = {name: "" for name in SOUTHCOM} | {"doop-db": "postgres:16-alpine", "nutrition-db": "postgres:17-alpine"}


def completed(returncode=0, stdout="", stderr=""):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)


class FakeRun:
    """Stands in for restore-host's run(): records commands, fails the ones `fail` matches."""

    def __init__(self, fail=None, stdout=None):
        self.calls, self.fail, self.stdout = [], fail or (lambda args: False), stdout or (lambda args: "")

    def __call__(self, args, timeout=0, input=None):
        self.calls.append(list(args))
        if args[:4] == ["docker", "compose", "ps", "-q"]:
            return completed(stdout="abc123\n")
        if self.fail(args):
            return completed(1, stderr="boom")
        return completed(stdout=self.stdout(args))

    def commands(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]


class Components(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = host.registry.load()

    def test_southcom_restores_every_backed_up_application_and_the_bespoke_ones(self):
        names = [item["name"] for item in host.components(self.config, SOUTHCOM)]
        for name in ("gym", "nutrition", "keep", "doop", "executor", "vault",
                     "beszel", "beszel-agent", "caddy", "freshrss", "golink"):
            self.assertIn(name, names)
        self.assertNotIn("pihole", names)  # southcom runs no Pi-hole

    def test_a_host_restores_only_what_it_runs(self):
        names = [item["name"] for item in host.components(self.config, {"beszel-agent", "pihole"})]
        self.assertEqual(sorted(names), ["beszel-agent", "pihole"])

    def test_components_carry_the_registry_services_and_archives(self):
        doop = next(i for i in host.components(self.config, SOUTHCOM) if i["name"] == "doop")
        self.assertEqual(doop["services"], ["doop", "doop-db"])
        self.assertEqual(doop["archives"], ["doop_pg", "doop_data"])


class Coverage(unittest.TestCase):
    def test_every_archive_backup_sh_writes_is_restored_by_a_component(self):
        # A backup nothing restores is found out only during a rebuild.
        import re
        backup = (SCRIPT.parent / "backup.sh").read_text()
        written = set(re.findall(r"^\s*archive_mount\s+([a-z0-9_]+)\s", backup, re.M))
        written |= set(re.findall(r'echo "Backing up ([a-z0-9_]+)"', backup))
        # The registry's archives come from the same table backup.sh reads; the hand-written ones must be listed.
        restored = {archive for item in host.BESPOKE for archive in item["archives"]}
        written -= set(host.registry.backup_volumes(host.registry.load()))
        self.assertEqual(sorted(written - restored), [], "add the archive to BESPOKE in scripts/restore-drill.py")
        self.assertEqual(sorted(restored - written), [], "restore-host.py restores an archive backup.sh never writes")


class Choosing(unittest.TestCase):
    def test_the_newest_backup_wins_and_ties_prefer_local_then_replica(self):
        found = {"local": ["20261101-031500"], "replica": ["20261101-031500", "20261201-031500"],
                 "s3": ["20261201-031500", "20261210-031500"]}
        self.assertEqual(host.choose(found, None), ("s3", "20261210-031500"))
        self.assertEqual(host.choose(found, "20261201-031500"), ("replica", "20261201-031500"))
        self.assertEqual(host.choose(found, "20261101-031500"), ("local", "20261101-031500"))
        self.assertIsNone(host.choose(found, "20250101-000000"))
        self.assertIsNone(host.choose({}, None))

    def test_a_new_hosts_own_backups_are_skipped_while_older_ones_exist(self):
        found = {"local": ["20261220-031500"], "s3": ["20261210-031500", "20261220-031500"]}
        older = host.before_provisioning(found, "20261219-180000")
        self.assertEqual(host.choose(older, None), ("s3", "20261210-031500"))
        self.assertEqual(host.before_provisioning(found, "20261201-000000"), found)

    def test_replica_location_defaults_validates_and_resolves_home(self):
        self.assertIsNone(host.replica_location({}))
        with mock.patch.object(host.socket, "gethostname", return_value="southcom.local"):
            self.assertEqual(host.replica_location({"BACKUP_REPLICA_HOST": "northcom.local"}),
                             ("northcom.local", "$HOME/centcom-backups-replica/southcom"))
        self.assertEqual(host.replica_location({"BACKUP_REPLICA_HOST": "n", "BACKUP_REPLICA_DIR": "/srv/b"}),
                         ("n", "/srv/b"))
        for bad in ({"BACKUP_REPLICA_HOST": "-oProxyCommand=x"}, {"BACKUP_REPLICA_HOST": "n;rm", "BACKUP_REPLICA_DIR": "b"},
                    {"BACKUP_REPLICA_HOST": "n", "BACKUP_REPLICA_DIR": "a b"}):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                host.replica_location(bad)

    def test_unavailable_sources_are_reported_not_fatal(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "20261201-031500").mkdir()
            (Path(temp) / "vaultwarden").mkdir()
            found, unavailable = host.list_sources({}, Path(temp), "auto")
        self.assertEqual(found["local"], ["20261201-031500"])
        self.assertIn("BACKUP_REPLICA_HOST", unavailable["replica"])
        self.assertIn("BACKUP_S3_BUCKET", unavailable["s3"])


class Preflight(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.doop = {"name": "doop", "services": ["doop", "doop-db"], "archives": ["doop_pg", "doop_data"]}

    def preflight(self, item, problems=None, pg_version="16\n", images=IMAGES):
        fake = FakeRun(stdout=lambda args: pg_version)
        with mock.patch.object(host, "run", fake), \
             mock.patch.object(host.drill, "check_archive",
                               side_effect=lambda d, a: (a.name, {}, (problems or {}).get(a.name, []))) as check:
            return host.preflight(item, self.dir, images), check, fake

    def test_a_complete_verified_backup_is_ready(self):
        for name in ("doop_pg", "doop_data"):
            (self.dir / f"{name}.tar.gz").write_bytes(b"x")
        problems, check, _ = self.preflight(self.doop)
        self.assertEqual(problems, [])
        self.assertEqual(check.call_count, 2)  # the restore drill's checks run on each archive

    def test_a_missing_archive_and_a_failed_drill_check_block_the_service(self):
        (self.dir / "doop_pg.tar.gz").write_bytes(b"x")
        problems, _, _ = self.preflight(self.doop, {"doop_pg.tar.gz": ["missing PG_VERSION"]})
        self.assertEqual(problems, ["doop_pg: missing PG_VERSION", "doop_data.tar.gz is not in the backup"])

    def test_a_postgres_archive_from_another_major_version_blocks_the_service(self):
        for name in ("doop_pg", "doop_data"):
            (self.dir / f"{name}.tar.gz").write_bytes(b"x")
        problems, _, _ = self.preflight(self.doop, pg_version="15\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("doop_pg is Postgres 15 but this host runs 16", problems[0])

    def test_an_unknown_image_version_does_not_block(self):
        for name in ("doop_pg", "doop_data"):
            (self.dir / f"{name}.tar.gz").write_bytes(b"x")
        problems, _, fake = self.preflight(self.doop, images={"doop-db": "centcom-pg:latest"})
        self.assertEqual(problems, [])
        self.assertEqual(fake.commands("docker", "run"), [])


class Restoring(unittest.TestCase):
    def restore(self, item, fake):
        with mock.patch.object(host, "run", fake), mock.patch("builtins.print"):
            return host.restore_component(item, Path("/backups/20261201-031500"))

    def test_stops_restores_each_archive_starts_then_checks_it_stays_up(self):
        fake = FakeRun()
        item = {"name": "doop", "services": ["doop", "doop-db"], "archives": ["doop_pg", "doop_data"]}
        self.assertEqual(self.restore(item, fake), [])
        order = [" ".join(c[:3]) for c in fake.calls if c[:4] != ["docker", "compose", "ps", "-q"]]
        self.assertEqual(order, ["docker compose stop", "sh " + str(host.SCRIPTS / "restore.sh") + " /backups/20261201-031500/doop_pg.tar.gz",
                                 "sh " + str(host.SCRIPTS / "restore.sh") + " /backups/20261201-031500/doop_data.tar.gz",
                                 "docker compose up"])
        self.assertEqual(fake.calls[0], ["docker", "compose", "stop", "doop", "doop-db"])

    def test_pihole_rebuilds_gravity_after_it_starts(self):
        fake = FakeRun()
        item = next(b for b in host.BESPOKE if b["name"] == "pihole")
        self.assertEqual(self.restore(item, fake), [])
        last = fake.calls[-1]
        self.assertEqual(last[:5], ["docker", "compose", "exec", "-T", "pihole"])
        self.assertIn("pihole -g", last[-1])
        self.assertIn("gravity-config.db", last[-1])

    def test_freshrss_imports_subscriptions_then_reapplies_category_rules(self):
        fake = FakeRun()
        self.assertEqual(self.restore(next(b for b in host.BESPOKE if b["name"] == "freshrss"), fake), [])
        self.assertEqual(fake.calls[-2:], [["sh", "scripts/restore-freshrss-subscriptions.sh"],
                                           ["sh", "scripts/freshrss-category-defaults.sh"]])

    def test_a_failed_post_step_fails_the_service(self):
        fake = FakeRun(fail=lambda a: a[:3] == ["docker", "compose", "exec"])
        problems = self.restore(next(b for b in host.BESPOKE if b["name"] == "pihole"), fake)
        self.assertEqual(len(problems), 1)
        self.assertIn("post-restore step failed", problems[0])

    def test_a_failed_restore_leaves_the_service_stopped(self):
        fake = FakeRun(fail=lambda a: a[0] == "sh")
        problems = self.restore({"name": "vault", "services": ["vaultwarden"], "archives": ["vaultwarden_data"]}, fake)
        self.assertIn("left stopped", problems[0])
        self.assertEqual(fake.commands("docker", "compose", "up"), [])

    def test_a_restore_that_changed_nothing_starts_the_service_again(self):
        def refuse(args, timeout=0, input=None):
            if args[0] == "sh":
                return completed(1, stderr="Archive validation or staging failed; target was not changed")
            return FakeRun()(args)
        with mock.patch.object(host, "run", side_effect=refuse) as run, mock.patch("builtins.print"):
            problems = host.restore_component(
                {"name": "vault", "services": ["vaultwarden"], "archives": ["vaultwarden_data"]}, Path("/b"))
        self.assertIn("started again with its old data", problems[0])
        self.assertTrue(any(c.args[0][:3] == ["docker", "compose", "up"] for c in run.call_args_list))

    def test_a_service_that_does_not_stay_up_fails(self):
        with mock.patch.object(host, "running", return_value=False), mock.patch.object(host, "START_TIMEOUT", -1):
            problems = self.restore({"name": "caddy", "services": ["caddy"], "archives": ["caddy_data"]}, FakeRun())
        self.assertIn("did not stay running", problems[0])

    def test_report_lists_each_service_and_the_manual_steps(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            status = host.report([("vault", []), ("doop", ["doop_pg: boom"])], ["Karakeep: reindex"])
        text = out.getvalue()
        self.assertEqual(status, 1)
        self.assertIn("vault", text)
        self.assertIn("FAIL", text)
        self.assertIn("1 of 2 services restored: FAILED (doop)", text)
        self.assertIn("Karakeep: reindex", text)
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(host.report([("vault", [])], []), 0)


class Main(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stamp = "20261201-031500"
        backup = self.root / self.stamp
        backup.mkdir()
        for name in ("vaultwarden_data", "karakeep_data", "doop_pg", "doop_data"):
            (backup / f"{name}.tar.gz").write_bytes(b"x")
        self.fake = FakeRun(stdout=lambda a: '{"services": {"vaultwarden": {}, "karakeep": {}, "doop": {}, '
                                             '"doop-db": {"image": "postgres:16-alpine"}}}'
                            if a[:4] == ["docker", "compose", "config", "--format"] else "16\n")
        patches = [mock.patch.object(host, "run", self.fake),
                   mock.patch.dict(os.environ, {"BACKUP_ROOT": str(self.root)}),
                   mock.patch.object(host.drill, "check_archive",
                                     side_effect=lambda d, a: (a.name, {}, ["missing x"] if a.name == "doop_data.tar.gz" else [])),
                   mock.patch("builtins.print")]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_main(self, *args):
        return host.main(["--source", "local", *args])

    def test_check_verifies_everything_and_changes_nothing(self):
        self.assertEqual(self.run_main("--check"), 1)  # doop is not restorable
        self.assertEqual(self.fake.commands("docker", "compose", "stop"), [])

    def test_a_service_that_fails_the_checks_is_untouched_while_the_rest_are_restored(self):
        self.assertEqual(self.run_main("--yes"), 1)
        stopped = [c[3:] for c in self.fake.commands("docker", "compose", "stop")]
        self.assertEqual(stopped, [["karakeep"], ["vaultwarden"]])
        restored = [Path(c[2]).name for c in self.fake.calls if c[0] == "sh" and c[1].endswith("restore.sh")]
        self.assertEqual(restored, ["karakeep_data.tar.gz", "vaultwarden_data.tar.gz"])

    def test_only_limits_the_services_and_rejects_unknown_ones(self):
        self.assertEqual(self.run_main("--yes", "--only", "vault"), 0)
        self.assertEqual([c[3:] for c in self.fake.commands("docker", "compose", "stop")], [["vaultwarden"]])
        self.assertEqual(self.run_main("--only", "pihole"), 1)

    def test_declining_the_confirmation_changes_nothing(self):
        with mock.patch("builtins.input", return_value="no"):
            self.assertEqual(self.run_main("--only", "vault"), 1)
        self.assertEqual(self.fake.commands("docker", "compose", "stop"), [])

    def test_no_backup_at_the_requested_timestamp_fails(self):
        self.assertEqual(self.run_main("--at", "20250101-000000", "--yes"), 1)
        self.assertEqual(self.fake.commands("docker", "compose", "stop"), [])

    def test_list_prints_the_sources_and_changes_nothing(self):
        self.assertEqual(self.run_main("--list"), 0)
        self.assertEqual(self.fake.commands("docker", "compose", "stop"), [])


if __name__ == "__main__":
    unittest.main()
