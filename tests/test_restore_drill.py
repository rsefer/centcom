import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "restore-drill.py"
spec = importlib.util.spec_from_file_location("restore_drill", SCRIPT)
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)


def report(**changes):
    base = {"files": 3, "bytes": 1000, "sqlite": {}, "missing": [], "error": None}
    base.update(changes)
    return base


class Problems(unittest.TestCase):
    def test_a_clean_report_passes(self):
        self.assertEqual(drill.problems_for("caddy_data", report()), [])

    def test_extract_error_missing_files_and_empty_archives_fail(self):
        self.assertEqual(drill.problems_for("x", report(error="extract failed: eof")), ["extract failed: eof"])
        self.assertEqual(drill.problems_for("karakeep_data", report(missing=["db.db"])), ["missing db.db"])
        self.assertEqual(drill.problems_for("pihole_dnsmasq", report(files=0)), [])  # legitimately empty

    def test_sqlite_integrity_failures_are_reported(self):
        sqlite = {"db.db": {"integrity": "database disk image is malformed", "tables": {}}}
        problems = drill.problems_for("karakeep_data", report(sqlite=sqlite))
        self.assertEqual(len(problems), 1)
        self.assertIn("db.db failed integrity_check", problems[0])

    def test_vaultwarden_needs_a_user_and_pihole_needs_an_adlist(self):
        empty = {"db.sqlite3": {"integrity": "ok", "tables": {"users": 0}}}
        self.assertIn("users has 0 rows", drill.problems_for("vaultwarden_data", report(sqlite=empty))[0])
        one = {"db.sqlite3": {"integrity": "ok", "tables": {"users": 1}}}
        self.assertEqual(drill.problems_for("vaultwarden_data", report(sqlite=one)), [])
        nothing = {"gravity-config.db": {"integrity": "ok", "tables": {"group": None}}}
        self.assertIn("has no adlist table", drill.problems_for("pihole_data", report(sqlite=nothing))[0])

    def test_a_corrupt_database_is_not_also_blamed_for_missing_rows(self):
        broken = {"gravity-config.db": {"integrity": "error: malformed", "tables": {}}}
        self.assertEqual(len(drill.problems_for("pihole_data", report(sqlite=broken))), 1)


class Helpers(unittest.TestCase):
    def test_latest_timestamp_ignores_other_entries(self):
        self.assertEqual(drill.latest_timestamp(
            ["20261101-031500", "vaultwarden", ".drill-x", "20261201-031500"]), "20261201-031500")
        self.assertIsNone(drill.latest_timestamp(["vaultwarden"]))

    def test_s3_prefix_always_ends_with_the_host(self):
        self.assertEqual(drill.s3_prefix({}, "southcom"), "centcom/southcom")
        self.assertEqual(drill.s3_prefix({"BACKUP_S3_PREFIX": "b/"}, "southcom"), "b/southcom")
        self.assertEqual(drill.s3_prefix({"BACKUP_S3_PREFIX": "b"}, "southcom"), "b/southcom")

    def test_s3_listing_keeps_only_timestamps_and_download_takes_a_chosen_one(self):
        listing = completed(stdout="                           PRE 20261101-031500/\n"
                                   "                           PRE vaultwarden/\n"
                                   "                           PRE 20261201-031500/\n")
        env = {"BACKUP_S3_BUCKET": "b"}
        with mock.patch.object(drill, "docker", return_value=listing) as docker, \
             mock.patch.object(drill.socket, "gethostname", return_value="southcom"):
            self.assertEqual(drill.list_s3_stamps(env), ["20261101-031500", "20261201-031500"])
            self.assertEqual(drill.download_from_s3(env, "/x"), "20261201-031500")
            self.assertEqual(drill.download_from_s3(env, "/x", "20261101-031500"), "20261101-031500")
        self.assertIn("s3://b/centcom/southcom/20261101-031500/", docker.call_args.args)
        with self.assertRaises(RuntimeError):
            drill.list_s3_stamps({})

    def test_age_backup_must_be_a_nonempty_age_file(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(drill.check_vaultwarden_age(temp), [])  # none configured
            vault = Path(temp, "vaultwarden")
            vault.mkdir()
            (vault / "vaultwarden-a-20261101.tar.gz.age").write_bytes(drill.AGE_HEADER + b"\n...")
            self.assertEqual(drill.check_vaultwarden_age(temp), [])
            (vault / "vaultwarden-a-20261201.tar.gz.age").write_bytes(b"not encrypted")
            self.assertIn("not a valid age file", drill.check_vaultwarden_age(temp)[0])


class ContainerCheck(unittest.TestCase):
    """Run the checker that normally runs in the container, against a temp directory."""

    def run_check(self, archive, expect):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as scratch:
            done = subprocess.run([sys.executable, "-c", drill.CONTAINER_CHECK, str(archive), json.dumps(expect)],
                                  env=dict(os.environ, SCRATCH=scratch), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def make_archive(self, temp, files):
        import tarfile
        archive = Path(temp) / "a.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name, path in files.items():
                tar.add(path, arcname=name)
        return archive

    def test_a_wal_database_with_leftover_shm_does_not_break_the_check(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as temp:
            live = Path(temp, "live")
            live.mkdir()
            db = sqlite3.connect(live / "auxiliary.db")
            db.execute("pragma journal_mode=wal")
            db.execute("create table users(id)")
            db.execute("insert into users values (1)")
            db.commit()
            # Copy while open, so the -wal and -shm files come along as in a live backup.
            copies = {}
            for suffix in ("", "-wal", "-shm"):
                source = live / f"auxiliary.db{suffix}"
                if source.exists():
                    target = Path(temp, f"copy{suffix}")
                    target.write_bytes(source.read_bytes())
                    copies[f"auxiliary.db{suffix}"] = target
            db.close()
            self.assertIn("auxiliary.db-shm", copies)
            result = self.run_check(self.make_archive(temp, copies), {"files": ["auxiliary.db"]})
        self.assertIsNone(result["error"])
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["sqlite"]["auxiliary.db"]["integrity"], "ok")
        self.assertEqual(result["files"], len(copies))

    def test_an_empty_archive_and_a_garbage_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            empty = self.run_check(self.make_archive(temp, {}), {})
            self.assertEqual((empty["files"], empty["error"]), (0, None))
            bad = Path(temp, "bad.tar.gz")
            bad.write_bytes(b"not a tarball")
            self.assertIn("extract failed", self.run_check(bad, {})["error"])


def completed(returncode=0, stdout="", stderr=""):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)


class CheckBackup(unittest.TestCase):
    def test_archives_are_checked_in_throwaway_containers_with_the_backup_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "caddy_data.tar.gz").write_bytes(b"x")
            with mock.patch.object(drill, "docker", return_value=completed(stdout=json.dumps(report()))) as run:
                results, extra = drill.check_backup(temp)
        args = run.call_args.args
        self.assertEqual(args[:5], ("run", "--rm", "-v", f"{temp}:/backup:ro", "-v"))
        self.assertIn("/backup/caddy_data.tar.gz", args)
        self.assertEqual([(name, problems) for name, _, problems in results], [("caddy_data", [])])
        self.assertEqual(extra, [])

    def test_empty_backup_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            results, extra = drill.check_backup(temp)
        self.assertEqual(results, [])
        self.assertEqual(len(extra), 1)

    def test_an_incomplete_backup_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "a.tar.gz").write_bytes(b"x")
            (Path(temp) / "INCOMPLETE").write_text("failed parts: vaultwarden_data\n")
            with mock.patch.object(drill, "docker", return_value=completed(stdout=json.dumps(report()))):
                extra = drill.check_backup(temp)[1]
        self.assertEqual(extra, ["INCOMPLETE: failed parts: vaultwarden_data"])

    def test_archives_this_host_should_have_are_required(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "caddy_data.tar.gz").write_bytes(b"x")
            with mock.patch.object(drill, "docker", return_value=completed(stdout="caddy\nvaultwarden\n")):
                self.assertEqual(drill.missing_archives(temp), ["missing archive vaultwarden_data.tar.gz"])
            with mock.patch.object(drill, "docker", return_value=completed(1, stderr="no compose")):
                self.assertIn("could not list", drill.missing_archives(temp)[0])

    def test_a_failing_or_garbled_checker_is_a_failure_not_a_crash(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "a.tar.gz").write_bytes(b"x")
            with mock.patch.object(drill, "docker", return_value=completed(1, stderr="no such image")):
                self.assertIn("checker failed", drill.check_backup(temp)[0][0][2][0])
            with mock.patch.object(drill, "docker", return_value=completed(0, stdout="oops")):
                self.assertIn("unreadable checker output", drill.check_backup(temp)[0][0][2][0])


class PublishStatus(unittest.TestCase):
    RECORD = {"time": "2026-12-01T05:00:40Z", "ok": False, "ok_time": "2026-11-01T05:00:10Z",
              "failures": ["secret detail"], "backup": "20261201-031500"}

    def test_only_the_summary_goes_into_the_status_volume(self):
        with mock.patch.object(drill, "docker", return_value=completed()) as docker:
            drill.publish_status(self.RECORD)
        args = docker.call_args
        self.assertIn("centcom_status_data:/status", args.args)
        self.assertEqual(json.loads(args.kwargs["input"]), {
            "time": "2026-12-01T05:00:40Z", "ok": False, "ok_time": "2026-11-01T05:00:10Z"})

    def test_a_failed_publish_warns_and_does_not_raise(self):
        with mock.patch.object(drill, "docker", return_value=completed(1, stderr="no docker")), \
             mock.patch("sys.stderr") as stderr:
            drill.publish_status(self.RECORD)
        self.assertIn("no docker", "".join(c.args[0] for c in stderr.write.call_args_list))
        with mock.patch.object(drill, "docker", side_effect=OSError("missing")):
            drill.publish_status(self.RECORD)


class Main(unittest.TestCase):
    def run_main(self, root, argv, env=None, checks=None):
        env = dict({"BACKUP_ROOT": str(root)}, **(env or {}))
        with mock.patch.dict(os.environ, {"BACKUP_ROOT": str(root), "BACKUP_S3_BUCKET": env.get("BACKUP_S3_BUCKET", "")}), \
             mock.patch.object(drill, "check_backup", side_effect=checks), \
             mock.patch.object(drill, "publish_status") as publish, \
             mock.patch.object(drill, "missing_archives", return_value=[]), \
             mock.patch.object(drill.socket, "gethostname", return_value="southcom.local"):
            alerts = mock.Mock()
            alerts.settings.return_value = env
            with mock.patch.object(drill.importlib.util, "spec_from_file_location") as spec_from, \
                 mock.patch.object(drill.importlib.util, "module_from_spec", return_value=alerts):
                spec_from.return_value = mock.Mock()
                code = drill.main(argv)
        self.publish = publish
        return code, alerts

    def make_backup(self, root, name="20261201-031500"):
        (root / name).mkdir(parents=True)
        return root / name

    def test_pass_records_the_marker_and_sends_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_backup(root)
            code, alerts = self.run_main(root, ["--source", "local"],
                                         checks=[([("caddy_data", report(), [])], [])])
            marker = json.loads((root / ".last-drill").read_text())
        self.assertEqual(code, 0)
        self.assertTrue(marker["ok"])
        self.assertEqual(marker["backup"], "20261201-031500")
        self.assertTrue(marker["ok_time"])
        alerts.send_email.assert_not_called()
        self.publish.assert_called_once()
        self.assertEqual(self.publish.call_args.args[0]["ok_time"], marker["ok_time"])

    def test_failure_emails_and_keeps_the_previous_pass_time(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_backup(root)
            (root / ".last-drill").write_text(json.dumps({"ok": True, "ok_time": "2026-11-01T05:00:10Z"}))
            code, alerts = self.run_main(root, ["--source", "local"],
                                         checks=[([("karakeep_data", report(missing=["db.db"]),
                                                    ["missing db.db"])], [])])
            marker = json.loads((root / ".last-drill").read_text())
        self.assertEqual(code, 1)
        self.assertFalse(marker["ok"])
        self.assertEqual(marker["ok_time"], "2026-11-01T05:00:10Z")
        subject, body = alerts.send_email.call_args.args[1:]
        self.assertEqual(subject, "[centcom] restore drill FAILED on southcom")
        self.assertIn("karakeep_data: missing db.db", body)

    def test_no_alert_flag_and_no_local_backups(self):
        with tempfile.TemporaryDirectory() as temp:
            code, alerts = self.run_main(Path(temp), ["--source", "local", "--no-alert"], checks=[])
            marker = json.loads((Path(temp) / ".last-drill").read_text())
        self.assertEqual(code, 1)
        self.assertIn("no backups under", marker["failures"][0])
        alerts.send_email.assert_not_called()

    def test_s3_download_is_verified_and_deleted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seen = {}

            def fake_download(env, destination):
                seen["dir"] = Path(destination)
                return "20261205-031500"

            def fake_check(directory):
                seen["existed"] = Path(directory).is_dir()
                return [("caddy_data", report(), [])], []

            with mock.patch.object(drill, "download_from_s3", side_effect=fake_download):
                code, _ = self.run_main(root, [], env={"BACKUP_S3_BUCKET": "bucket"}, checks=fake_check)
            marker = json.loads((root / ".last-drill").read_text())
            self.assertEqual(code, 0)
            self.assertTrue(seen["existed"])
            self.assertFalse(seen["dir"].exists())  # scratch download removed
            self.assertEqual((marker["source"], marker["backup"]), ("s3", "20261205-031500"))


class Decrypt(unittest.TestCase):
    def test_plain_backup_needs_no_key_and_runs_nothing(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(drill, "docker") as docker:
            (Path(temp) / "caddy_data.tar.gz").touch()
            drill.decrypt_backup({}, temp)
        docker.assert_not_called()

    def test_encrypted_backup_without_a_key_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "caddy_data.tar.gz.age").touch()
            with self.assertRaisesRegex(RuntimeError, "BACKUP_AGE_IDENTITY"):
                drill.decrypt_backup({}, temp)

    def test_key_is_passed_in_the_environment_not_the_command_line(self):
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch.object(drill, "docker", return_value=completed()) as docker:
            (Path(temp) / "caddy_data.tar.gz.age").touch()
            drill.decrypt_backup({"BACKUP_AGE_IDENTITY": "AGE-SECRET-KEY-1TEST"}, temp)
        self.assertNotIn("AGE-SECRET-KEY-1TEST", " ".join(docker.call_args.args))
        self.assertEqual(docker.call_args.kwargs["env"]["BACKUP_AGE_IDENTITY"], "AGE-SECRET-KEY-1TEST")


class S3(unittest.TestCase):
    def test_downloads_the_newest_timestamp_for_this_host(self):
        listing = completed(stdout="                           PRE 20261101-031500/\n"
                                   "                           PRE 20261203-031500/\n"
                                   "                           PRE vaultwarden/\n")
        calls = []

        def fake(*args, **kw):
            calls.append(args)
            return listing if "ls" in args else completed()

        with mock.patch.object(drill, "docker", side_effect=fake), \
             mock.patch.object(drill.socket, "gethostname", return_value="southcom.local"):
            stamp = drill.download_from_s3({"BACKUP_S3_BUCKET": "bkt"}, "/scratch/x")
        self.assertEqual(stamp, "20261203-031500")
        self.assertIn("s3://bkt/centcom/southcom/", calls[0])
        self.assertIn("s3://bkt/centcom/southcom/20261203-031500/", calls[1])

    def test_listing_failure_and_empty_bucket_raise(self):
        with mock.patch.object(drill, "docker", return_value=completed(1, stderr="denied")):
            with self.assertRaisesRegex(RuntimeError, "could not list"):
                drill.download_from_s3({"BACKUP_S3_BUCKET": "bkt"}, "/x")
        with mock.patch.object(drill, "docker", return_value=completed(0, stdout="")):
            with self.assertRaisesRegex(RuntimeError, "no timestamped backups"):
                drill.download_from_s3({"BACKUP_S3_BUCKET": "bkt"}, "/x")
        with self.assertRaisesRegex(RuntimeError, "BACKUP_S3_BUCKET"):
            drill.download_from_s3({}, "/x")


if __name__ == "__main__":
    unittest.main()
