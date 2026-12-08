"""`make new-service` writes a complete application that the repo's own tests accept."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "new-service.py"
IGNORE = shutil.ignore_patterns(".git", "node_modules", "generated", "__pycache__", "dist",
                                "services.json", ".env")


class NewServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        shutil.copytree(ROOT, self.root, ignore=IGNORE)

    def scaffold(self, *extra, name="notes", image="ghcr.io/example/notes:1.2.3", host="southcom"):
        return subprocess.run(
            [sys.executable, str(self.root / "scripts" / "new-service.py"), name,
             "--image", image, "--host", host, "--port", "3000", *extra],
            capture_output=True, text=True)

    def run_repo_tests(self, *patterns):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        for pattern in patterns:
            result = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern],
                cwd=self.root, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{pattern}\n{result.stderr[-2000:]}")

    def test_a_scaffolded_app_passes_the_registry_and_backup_tests(self):
        result = self.scaffold()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("tests/test_host_files.py", result.stdout)
        self.run_repo_tests("test_services.py", "test_backup_coverage.py", "test_backup_registry.py",
                            "test_host_files.py")

    def test_the_registry_entry_has_the_next_free_port_and_a_backup(self):
        before = tomllib.loads((self.root / "services.toml").read_text())
        highest = max(p["port"] for s in before["services"].values()
                      for p in s.get("placement", []) if "port" in p)
        self.assertEqual(self.scaffold().returncode, 0)
        service = tomllib.loads((self.root / "services.toml").read_text())["services"]["notes"]
        self.assertEqual(service["placement"], [{"host": "southcom", "port": highest + 1}])
        self.assertEqual(service["container"], "notes:3000")
        self.assertEqual(service["title"], "Notes")
        self.assertEqual(service["backup"], {"services": ["notes"],
                                             "volumes": [{"name": "notes_data"}]})

    def test_compose_files_are_wired_up(self):
        self.assertEqual(self.scaffold().returncode, 0)
        compose = (self.root / "services/notes/compose.yaml").read_text()
        self.assertIn("image: ghcr.io/example/notes:1.2.3", compose)
        self.assertIn("      - notes_data:/data", compose)
        self.assertRegex(compose, r"(?m)^  notes_data:$")
        host = (self.root / "docker-compose.southcom.yml").read_text()
        self.assertRegex(host, r"(?m)^  notes:\n    extends:\n      file: services/caddy/generated/"
                               r"southcom\.compose\.yaml\n      service: notes\n")
        volumes = host.split("\nvolumes:\n")[1].split("\nnetworks:")[0]
        self.assertIn("  notes_data:", volumes)
        self.assertIn("  - services/notes/compose.yaml", (self.root / "compose.single.yml").read_text())
        self.assertTrue((self.root / "services/caddy/www/public/images/notes.svg").is_file())
        self.assertIn("## Notes", (self.root / "docs/applications.md").read_text())
        self.assertRegex((self.root / "docs/hosts.md").read_text(), r"(?m)^\| southcom \|.*, Notes \|$")

    def test_a_stateless_app_has_no_volume_and_no_backup(self):
        self.assertEqual(self.scaffold("--stateless").returncode, 0)
        service = tomllib.loads((self.root / "services.toml").read_text())["services"]["notes"]
        self.assertNotIn("backup", service)
        self.assertNotIn("volumes:", (self.root / "services/notes/compose.yaml").read_text())
        self.assertNotIn("notes_data", (self.root / "docker-compose.southcom.yml").read_text())
        self.run_repo_tests("test_services.py", "test_backup_coverage.py", "test_host_files.py")

    def test_dry_run_writes_nothing(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.scaffold("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would write services.toml", result.stdout)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_refusals_leave_the_repo_untouched(self):
        refusals = {
            "floating tag": dict(image="ghcr.io/example/notes:latest"),
            "no tag": dict(image="ghcr.io/example/notes"),
            "unknown host": dict(host="westcom"),
            "existing service": dict(name="vault"),
            "bad name": dict(name="Notes_App"),
        }
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        for label, kwargs in refusals.items():
            with self.subTest(label):
                result = self.scaffold(**kwargs)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("new-service:", result.stderr)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_a_digest_pin_is_accepted(self):
        digest = "ghcr.io/example/notes@sha256:" + "a" * 64
        self.assertEqual(self.scaffold(image=digest).returncode, 0)

    def test_a_second_app_gets_the_following_port(self):
        self.assertEqual(self.scaffold().returncode, 0)
        self.assertEqual(self.scaffold(name="wiki", image="ghcr.io/example/wiki:2.0.0").returncode, 0)
        ports = [s["placement"][0]["port"] for n, s in
                 tomllib.loads((self.root / "services.toml").read_text())["services"].items()
                 if n in ("notes", "wiki")]
        self.assertEqual(ports[1], ports[0] + 1)


if __name__ == "__main__":
    unittest.main()
