import gzip
import io
import os
import shutil
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


RESTORE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "restore.sh"


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.target = self.root / "target"
        self.target.mkdir()
        (self.target / "existing").write_text("keep me")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        docker = self.bin / "docker"
        docker.write_text(
            "#!/usr/bin/env python3\n"
            "import os, subprocess, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "with open(os.environ['DOCKER_LOG'], 'a') as log:\n"
            "    log.write(' '.join(args) + '\\n')\n"
            "root = Path(os.environ['TEST_ROOT'])\n"
            "if args[0] == 'ps':\n"
            "    print(os.environ.get('IN_USE', ''))\n"
            "    sys.exit(0)\n"
            "if args[0] == 'inspect':\n"
            "    print('/rss|' + os.environ.get('MOUNTED', ''))\n"
            "    sys.exit(0)\n"
            "stage = root / 'stage'\n"
            "if args[:2] == ['volume', 'create']:\n"
            "    stage.mkdir()\n"
            "    print('staging-volume')\n"
            "elif args[:2] == ['volume', 'rm']:\n"
            "    import shutil\n"
            "    shutil.rmtree(stage)\n"
            "elif args[0] == 'run':\n"
            "    cmd = args[args.index('-c') + 1]\n"
            "    cmd = cmd.replace('/staging', str(stage)).replace('/target', str(root / 'target'))\n"
            "    rest = args[args.index('-c') + 2:]\n"
            "    rest = [arg.replace('/backup/', str(root) + '/') for arg in rest]\n"
            "    sys.exit(subprocess.run(['sh', '-c', cmd, *rest]).returncode)\n"
            "else:\n"
            "    sys.exit(1)\n"
        )
        docker.chmod(0o755)
        self.docker_log = self.root / "docker.log"
        self.env = dict(os.environ, TEST_ROOT=str(self.root), DOCKER_LOG=str(self.docker_log),
                        PATH=f"{self.bin}:{os.environ['PATH']}")
        self.archive = self.root / "opengym_data.tar.gz"

    def restore(self, **env):
        return subprocess.run(
            ["sh", str(RESTORE_SCRIPT), str(self.archive)], input="yes\n",
            env=dict(self.env, **env), capture_output=True, text=True,
        )

    def test_valid_archive_replaces_target(self):
        with tarfile.open(self.archive, "w:gz") as archive:
            data = b"restored"
            info = tarfile.TarInfo("new")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        result = self.restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.target / "existing").exists())
        self.assertEqual((self.target / "new").read_text(), "restored")
        self.assertFalse((self.root / "stage").exists())

    def test_invalid_archive_preserves_target(self):
        for contents in (b"not gzip", gzip.compress(b"not a tar archive")):
            with self.subTest(contents=contents):
                self.archive.write_bytes(contents)
                result = self.restore()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("target was not changed", result.stderr)
                self.assertEqual((self.target / "existing").read_text(), "keep me")
                self.assertFalse((self.root / "stage").exists())

    def test_refuses_while_a_container_uses_the_target(self):
        path = str(RESTORE_SCRIPT.parents[1] / "data")
        for name, env, container in (("opengym_data", {"IN_USE": "opengym-api"}, "opengym-api"),
                                     ("freshrss_data", {"IN_USE": "x", "MOUNTED": path}, "rss")):
            with self.subTest(name):
                self.archive = self.root / f"{name}.tar.gz"
                self.archive.write_bytes(b"")
                result = self.restore(**env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"stop these containers first: {container}", result.stderr)
                self.assertNotIn("volume create", self.docker_log.read_text())

    def test_vaultwarden_archive_targets_its_named_volume(self):
        self.archive = self.root / "vaultwarden_data.tar.gz"
        with tarfile.open(self.archive, "w:gz") as archive:
            data = b"vault data"
            info = tarfile.TarInfo("db.sqlite3")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))

        result = self.restore()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("centcom_vaultwarden_data:/target", self.docker_log.read_text())

    def test_karakeep_archive_targets_its_named_volume(self):
        self.archive = self.root / "karakeep_data.tar.gz"
        with tarfile.open(self.archive, "w:gz") as archive:
            data = b"bookmarks"
            info = tarfile.TarInfo("db.db")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))

        result = self.restore()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("centcom_karakeep_data:/target", self.docker_log.read_text())

    def test_doop_archives_target_their_named_volumes(self):
        for name in ("doop_pg", "doop_data", "executor_data", "nutrition_pg", "nutrition_data"):
            with self.subTest(name=name):
                self.docker_log.write_text("")
                self.archive = self.root / f"{name}.tar.gz"
                with tarfile.open(self.archive, "w:gz") as archive:
                    data = b"x"
                    info = tarfile.TarInfo("file")
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                shutil.rmtree(self.root / "stage", ignore_errors=True)
                result = self.restore()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"centcom_{name}:/target", self.docker_log.read_text())


if __name__ == "__main__":
    unittest.main()
