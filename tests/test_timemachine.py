"""Extra drives and the Time Machine share (docs/timemachine.md)."""
import copy
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import re
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


registry = load("centcom_services", "services.py")
agent = load("status_agent", "status-agent.py")
watch = load("alert_watch", "alert-watch.py")
DISK = {"name": "backups", "label": "Backup drive", "path": "/mnt/backups"}


class ExtraDiskTests(unittest.TestCase):
    def config(self, **disk):
        config = copy.deepcopy(registry.load(ROOT / "services.toml"))
        config["disks"] = {"westcom": [{**DISK, **disk}]}
        return config

    def test_only_that_hosts_status_agent_mounts_the_drive_read_only(self):
        config = self.config()
        registry.validate(config)
        self.assertIn('"/mnt/backups:/disks/backups:ro,rslave"',
                      registry.compose_bindings(config, "westcom"))
        self.assertNotIn("/disks/", registry.compose_bindings(config, "northcom"))

    def test_a_bad_disk_entry_is_refused(self):
        for disk in ({"path": "relative"}, {"name": "Bad Name"}, {"label": ""}, {"extra": 1}):
            with self.subTest(disk=disk), self.assertRaises(ValueError):
                registry.validate(self.config(**disk))

    def test_a_drive_on_the_same_device_as_the_system_disk_is_not_mounted(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(agent, "DISKS_DIR", Path(temp)), \
                patch.object(agent, "SELFHEAL_DIR", Path(temp)):
            (Path(temp) / "backups").mkdir()
            self.assertEqual(agent.extra_disks([DISK]),
                             [{"name": "backups", "label": "Backup drive", "mounted": False}])

    def test_a_missing_drive_raises_an_alert(self):
        row, = watch.mount_rows([DISK], "westcom", mounted=lambda path: False)
        self.assertTrue(row["active"])
        self.assertEqual(row["label"], "Backup drive not mounted")
        self.assertFalse(watch.mount_rows([DISK], "westcom", mounted=lambda path: True)[0]["active"])

    def test_a_drive_that_fills_is_not_checked_for_space(self):
        seen = []
        with patch.object(watch, "disk_rows", lambda paths, *rest: seen.extend(paths) or []), \
                tempfile.TemporaryDirectory() as temp:
            watch.local_rows({"BACKUP_ROOT": temp}, {}, 0, "westcom", selfheal_path=Path(temp) / "none",
                             disk_paths=[], extra_disks=[{**DISK, "fills": True}])
        self.assertEqual(seen, [])


class BeszelAndMoveTests(unittest.TestCase):
    def test_the_agent_gets_the_drive_and_smart_access_only_where_listed(self):
        config = registry.load(ROOT / "services.toml")
        config["disks"], config["smart"] = {"eastcom": [DISK]}, {"westcom": ["/dev/nvme0"]}
        east = registry.compose_bindings(config, "eastcom")
        west = registry.compose_bindings(config, "westcom")
        self.assertIn('"/mnt/backups:/extra-filesystems/backups__Backup drive:ro,rslave"', east)
        self.assertNotIn("SYS_ADMIN", east)
        self.assertIn("file: ../../beszel/agent-alpine.yaml", west)
        plain, alpine = (re.search(r"image: henrygd/beszel-agent:(\S+)",
                                   (ROOT / f"services/beszel/{name}.yaml").read_text())[1]
                         for name in ("compose", "agent-alpine"))
        self.assertEqual(alpine, f"{plain}-alpine")
        self.assertIn('"/dev/nvme0:/dev/nvme0"', west)
        self.assertNotIn("extra-filesystems", west)

    def test_moving_the_share_updates_both_compose_files_and_the_registry(self):
        move = load("move_timemachine", "move-timemachine.py")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "services.toml").write_text(
                'hosts = ["a", "b"]\n\n[[disks.a]]\nname = "timemachine"\n')
            (root / "docker-compose.a.yml").write_text("services:\n" + move.BLOCK + "volumes:\n")
            (root / "docker-compose.b.yml").write_text("services:\n  x:\n    y: 1\n\nvolumes:\n")
            changes = {p.name: text for p, text in move.plan("b", root).items()}
            self.assertNotIn("timemachine:", changes["docker-compose.a.yml"])
            self.assertIn("    y: 1\n\n  # Time Machine", changes["docker-compose.b.yml"])
            self.assertIn("service: timemachine\n\nvolumes:", changes["docker-compose.b.yml"])
            self.assertIn("[[disks.b]]", changes["services.toml"])
            with self.assertRaises(ValueError):
                move.plan("a", root)


class ShareTests(unittest.TestCase):
    def run_entrypoint(self, marker, **env):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "disk").mkdir()
        if marker:
            (root / "disk" / ".centcom-timemachine").touch()
        for name in ("smbd", "smbpasswd", "chown", "sleep"):
            (root / name).write_text("#!/bin/sh\ncat > /dev/null 2>&1 < /dev/stdin || true\n")
            (root / name).chmod(0o755)
        result = subprocess.run(
            ["sh", str(ROOT / "services/timemachine/entrypoint.sh")], input="", text=True,
            capture_output=True, env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}",
                                      "TIMEMACHINE_PASSWORD": "test", "TIMEMACHINE_DISK": str(root / "disk"),
                                      "TIMEMACHINE_CONF": str(root / "smb.conf"), **env})
        return result, root

    def test_nothing_is_shared_without_the_drive(self):
        result, root = self.run_entrypoint(marker=False)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((root / "smb.conf").exists())
        self.assertEqual(list((root / "disk").iterdir()), [])

    def test_each_name_gets_a_time_machine_share(self):
        result, root = self.run_entrypoint(marker=True, TIMEMACHINE_SHARES="one two")
        self.assertEqual(result.returncode, 0, result.stderr)
        conf = (root / "smb.conf").read_text()
        self.assertEqual(conf.count("fruit:time machine = yes"), 2)
        self.assertNotIn("max size", conf)
        self.assertTrue((root / "disk" / "two").is_dir())

    def test_scripts_parse(self):
        for script in ("scripts/setup-timemachine.sh", "services/timemachine/entrypoint.sh"):
            subprocess.run(["sh", "-n", str(ROOT / script)], check=True)


if __name__ == "__main__":
    unittest.main()
