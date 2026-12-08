import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

from registry_fixture import copy_registry


BACKUP_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backup.sh"
HOST = subprocess.check_output(["hostname", "-s"], text=True).strip()


class BackupReplicaTests(unittest.TestCase):
    def run_backup(self, ssh_fails=False, seed=None, **settings):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "scripts").mkdir()
        shutil.copy(BACKUP_SCRIPT, root / "scripts" / "backup.sh")
        copy_registry(root / "scripts")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        self.log = root / "calls.log"
        self.replica_home = root / "replica-home"
        self.replica_home.mkdir()
        if seed:
            seed(self.replica_home)
        # The fake ssh runs the remote command locally with the replica's home, so the
        # real remote script (staging, move, prune) is exercised.
        stubs = {
            "docker": 'if [ "$1 $2 $3" = "compose config --services" ]; then exit 0; fi\nexit 0',
            "python3": 'printf "python3 %s\\n%s\\n" "$*" "$(cat)" >> "$CALL_LOG"',
            "ssh": 'printf "ssh %s\\n" "$*" >> "$CALL_LOG"\n'
                   + ('cat > /dev/null; exit 255\n' if ssh_fails else "")
                   + 'while [ "$1" = -o ]; do shift 2; done\nshift\n'
                     'HOME="$REPLICA_HOME" sh -c "$1"',
        }
        for name, body in stubs.items():
            stub = bin_dir / name
            stub.write_text("#!/bin/sh\n" + body + "\n")
            stub.chmod(0o755)
        self.backups = root / "backups"
        env = dict(os.environ, HOME=temp.name, BACKUP_ROOT=str(self.backups),
                   CALL_LOG=str(self.log), REPLICA_HOME=str(self.replica_home),
                   PATH=f"{bin_dir}:{os.environ['PATH']}", **settings)
        result = subprocess.run(["sh", str(root / "scripts" / "backup.sh")], env=env,
                                capture_output=True, text=True)
        self.calls = self.log.read_text() if self.log.exists() else ""
        return result

    def copies(self, directory=None):
        base = self.replica_home / (directory or f"centcom-backups-replica/{HOST}")
        return sorted(p.name for p in base.glob("[0-9]*-[0-9]*")) if base.exists() else []

    def test_nothing_is_copied_unless_a_replica_host_is_set(self):
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ssh ", self.calls)

    def test_new_backup_is_copied_to_the_replica_host(self):
        result = self.run_backup(BACKUP_REPLICA_HOST="northcom.local")
        self.assertEqual(result.returncode, 0, result.stderr)
        local = sorted(p.name for p in self.backups.glob("[0-9]*-[0-9]*"))
        self.assertEqual(len(local), 1)
        self.assertEqual(self.copies(), local)
        self.assertIn("BatchMode=yes", self.calls)
        self.assertIn("northcom.local", self.calls)
        self.assertFalse((self.replica_home / f"centcom-backups-replica/{HOST}/.incoming").exists())
        self.assertEqual((self.replica_home / f"centcom-backups-replica/{HOST}").stat().st_mode & 0o777, 0o700)

    def test_custom_directory_and_pruning_of_old_replica_copies(self):
        def seed(home):
            old = home / "vault/20200101-030000"
            old.mkdir(parents=True)
            long_ago = time.time() - 101 * 86400
            os.utime(old, (long_ago, long_ago))
            (home / "vault/20991231-030000").mkdir()

        result = self.run_backup(BACKUP_REPLICA_HOST="northcom.local", BACKUP_REPLICA_DIR="vault", seed=seed)
        self.assertEqual(result.returncode, 0, result.stderr)
        copies = self.copies("vault")
        self.assertNotIn("20200101-030000", copies)
        self.assertIn("20991231-030000", copies)
        self.assertEqual(len(copies), 2)

    def test_failed_copy_fails_the_backup_and_emails(self):
        result = self.run_backup(ssh_fails=True, BACKUP_REPLICA_HOST="northcom.local")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.backups / ".last-success").exists())
        self.assertIn("Copy to northcom.local failed", result.stderr)
        self.assertIn("Failed parts: replica", self.calls)
        self.assertEqual(self.copies(), [])

    def test_unsafe_host_or_directory_is_rejected_without_running_ssh(self):
        for settings in ({"BACKUP_REPLICA_HOST": "-oProxyCommand=x"},
                         {"BACKUP_REPLICA_HOST": "host", "BACKUP_REPLICA_DIR": "a b; rm -rf /"}):
            with self.subTest(settings=settings):
                result = self.run_backup(**settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("ssh ", self.calls)


if __name__ == "__main__":
    unittest.main()
