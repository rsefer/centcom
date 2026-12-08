"""Application backups declared under `backup` in services.toml drive backup.sh,
restore.sh and the restore drill."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

from registry_fixture import copy_registry

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("services", ROOT / "scripts" / "services.py")
services = importlib.util.module_from_spec(spec)
spec.loader.exec_module(services)

BASE = textwrap.dedent('''
    hosts = ["a"]
    [proxy]
    primary = "a"
    standby = "a"
    [status]
    port = 18086
    container = "status-agent:8080"
    ''')


def registry(extra):
    """A minimal valid registry plus one service whose `backup` table is `extra`."""
    return BASE + textwrap.dedent('''
        [services.app]
        container = "app:80"
        placement = [{ host = "a", port = 18091 }]
        ''') + textwrap.dedent(extra)


def load(extra):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "services.toml"
        path.write_text(registry(extra))
        return services.load(path)


class RegistryTests(unittest.TestCase):
    def test_plan_lists_stop_flag_services_volumes_and_excludes(self):
        config = load('''
            [services.app.backup]
            services = ["app", "app-db"]
            stop = false
            [[services.app.backup.volumes]]
            name = "app_pg"
            [[services.app.backup.volumes]]
            name = "app_data"
            exclude = ["./cache", "./tmp/*"]
            ''')
        self.assertEqual(services.backup_lines(config),
                         ["0\tapp app-db\tapp_pg app_data=./cache,./tmp/*"])
        self.assertEqual(services.backup_volumes(config), ["app_pg", "app_data"])

    def test_stop_defaults_to_true(self):
        config = load('''
            [services.app.backup]
            services = ["app"]
            [[services.app.backup.volumes]]
            name = "app_data"
            ''')
        self.assertTrue(services.backup_lines(config)[0].startswith("1\t"))

    def test_drill_expectations_come_from_the_registry(self):
        config = load('''
            [services.app.backup]
            services = ["app"]
            [[services.app.backup.volumes]]
            name = "app_data"
            expect_files = ["db.sqlite3"]
            expect_rows = { "db.sqlite3" = ["users", 1] }
            [[services.app.backup.volumes]]
            name = "app_cache"
            ''')
        self.assertEqual(services.backup_expect(config),
                         {"app_data": {"files": ["db.sqlite3"], "rows": {"db.sqlite3": ("users", 1)}}})

    def test_bad_backup_tables_are_rejected(self):
        volume = '[[services.app.backup.volumes]]\nname = "app_data"\n'
        cases = {
            "unknown key": '[services.app.backup]\nservices = ["app"]\nbogus = 1\n' + volume,
            "no services": '[services.app.backup]\n' + volume,
            "bad service name": '[services.app.backup]\nservices = ["App"]\n' + volume,
            "stop not a bool": '[services.app.backup]\nservices = ["app"]\nstop = "yes"\n' + volume,
            "no volumes": '[services.app.backup]\nservices = ["app"]\n',
            "volume name": '[services.app.backup]\nservices = ["app"]\n'
                           '[[services.app.backup.volumes]]\nname = "App-Data"\n',
            "exclude with a space": '[services.app.backup]\nservices = ["app"]\n'
                                    '[[services.app.backup.volumes]]\nname = "app_data"\nexclude = ["a b"]\n',
            "exclude with shell syntax": '[services.app.backup]\nservices = ["app"]\n'
                                         '[[services.app.backup.volumes]]\nname = "app_data"\nexclude = ["$(x)"]\n',
            "expect_rows shape": '[services.app.backup]\nservices = ["app"]\n'
                                 '[[services.app.backup.volumes]]\nname = "app_data"\n'
                                 'expect_rows = { "db" = ["t"] }\n',
        }
        for label, extra in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                load(extra)

    def test_a_volume_cannot_be_backed_up_twice(self):
        with self.assertRaisesRegex(ValueError, "already backed up"):
            load('''
                [services.app.backup]
                services = ["app"]
                [[services.app.backup.volumes]]
                name = "dup"
                [services.other]
                container = "other:80"
                placement = [{ host = "a", port = 18092 }]
                [services.other.backup]
                services = ["other"]
                [[services.other.backup.volumes]]
                name = "dup"
                ''')

    def test_backup_needs_a_container(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "services.toml"
            path.write_text(BASE + textwrap.dedent('''
                [services.ha]
                tailnet = "home-assistant"
                [services.ha.backup]
                services = ["ha"]
                [[services.ha.backup.volumes]]
                name = "ha_data"
                '''))
            with self.assertRaisesRegex(ValueError, "only applies to containers"):
                services.load(path)


class BackupScriptTests(unittest.TestCase):
    def run_backup(self, compose_services, toml=None, uploads=False, missing_volume=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "scripts").mkdir()
        shutil.copy(ROOT / "scripts" / "backup.sh", root / "scripts" / "backup.sh")
        copy_registry(root / "scripts")
        if toml is not None:
            (root / "services.toml").write_text(toml)
        if uploads:
            # A pattern like ./uploads/* would expand to this if the shell got to it.
            (root / "uploads").mkdir()
            (root / "uploads" / "photo.jpg").write_text("x")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        self.log = root / "docker.log"
        docker = bin_dir / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$*" >> "$DOCKER_LOG"\n'
            'if [ "$1 $2 $3" = "compose config --services" ]; then\n'
            f'  printf "{compose_services}\\n"\n'
            'elif [ "$1 $2" = "compose ps" ]; then\n'
            '  printf "running\\n"\n'
            'elif [ "$1 $2" = "volume inspect" ]; then\n'
            f'  exit {1 if missing_volume else 0}\n'
            "fi\n"
            "exit 0\n")
        docker.chmod(0o755)
        env = dict(os.environ, HOME=temp.name, BACKUP_ROOT=str(root / "backups"),
                   DOCKER_LOG=str(self.log), PATH=f"{bin_dir}:{os.environ['PATH']}")
        env.pop("SERVICES_FILE", None)
        result = subprocess.run(["sh", str(root / "scripts" / "backup.sh")], env=env,
                                capture_output=True, text=True)
        self.calls = self.log.read_text().splitlines()
        return result

    def position(self, fragment):
        return next(i for i, call in enumerate(self.calls) if fragment in call)

    def test_exclude_patterns_reach_tar_unexpanded(self):
        result = self.run_backup("opengym-api", uploads=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = next(call for call in self.calls if "centcom_opengym_data:/source:ro" in call)
        self.assertIn("--exclude ./uploads --exclude ./uploads/* ", archive)
        self.assertNotIn("photo.jpg", archive)

    def test_services_stop_before_archiving_and_start_after(self):
        result = self.run_backup("doop\ndoop-db")
        self.assertEqual(result.returncode, 0, result.stderr)
        order = [self.position(f) for f in (
            "compose stop doop", "compose stop doop-db",
            "centcom_doop_pg:/source:ro", "centcom_doop_data:/source:ro",
            "compose start doop")]
        self.assertEqual(order, sorted(order))
        self.assertIn("compose start doop-db", self.calls)

    def test_an_application_not_on_this_host_is_skipped(self):
        result = self.run_backup("caddy")
        self.assertEqual(result.returncode, 0, result.stderr)
        for volume in services.backup_volumes(services.load()):
            self.assertNotIn(f"Backing up {volume}", result.stdout)
        self.assertFalse([c for c in self.calls if c.startswith("compose stop")])

    def test_stop_false_archives_a_running_service(self):
        result = self.run_backup("app", toml=registry('''
            [services.app.backup]
            services = ["app"]
            stop = false
            [[services.app.backup.volumes]]
            name = "app_data"
            '''))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Backing up app_data", result.stdout)
        self.assertTrue([c for c in self.calls if "centcom_app_data:/source:ro" in c])
        self.assertFalse([c for c in self.calls if c.startswith("compose stop")])

    def test_unreadable_registry_fails_the_run_instead_of_skipping_backups(self):
        result = self.run_backup("vaultwarden", toml="not [valid toml")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not read the backup plan", result.stderr)
        self.assertFalse([c for c in self.calls if "centcom_vaultwarden_data" in c])

    def test_a_missing_volume_fails_the_run_but_still_restarts_the_service(self):
        result = self.run_backup("vaultwarden", missing_volume=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing or inaccessible volume for vaultwarden_data", result.stderr)
        self.assertLess(self.position("compose stop vaultwarden"),
                        self.position("compose start vaultwarden"))


class RestoreScriptTests(unittest.TestCase):
    def attempt(self, name, toml=None):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / f"{name}.tar.gz"
            archive.write_bytes(b"")
            env = dict(os.environ)
            env.pop("SERVICES_FILE", None)
            if toml is not None:
                (root / "services.toml").write_text(toml)
                env["SERVICES_FILE"] = str(root / "services.toml")
            return subprocess.run(["sh", str(ROOT / "scripts" / "restore.sh"), str(archive)],
                                  input="no\n", env=env, capture_output=True, text=True)

    def test_a_registry_volume_is_accepted_without_being_named_in_restore_sh(self):
        result = self.attempt("app_data", registry('''
            [services.app.backup]
            services = ["app"]
            [[services.app.backup.volumes]]
            name = "app_data"
            '''))
        self.assertIn("REPLACE all contents of volume 'centcom_app_data'", result.stdout)

    def test_an_unknown_archive_is_still_refused(self):
        result = self.attempt("mystery_data")
        self.assertIn("Unknown archive 'mystery_data'", result.stdout)
        self.assertNotEqual(result.returncode, 0)

    def test_the_real_registry_volumes_are_all_accepted(self):
        for volume in services.backup_volumes(services.load()):
            with self.subTest(volume):
                self.assertIn(f"volume 'centcom_{volume}'", self.attempt(volume).stdout)


if __name__ == "__main__":
    unittest.main()
