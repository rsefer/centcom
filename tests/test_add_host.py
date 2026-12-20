"""`make add-host` writes a host that the repo's own tests accept."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
IGNORE = shutil.ignore_patterns(".git", "node_modules", "generated", "__pycache__", "dist",
                                "services.json", ".env")


class AddHostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        shutil.copytree(ROOT, self.root, ignore=IGNORE)

    def add(self, host="midcom", *extra):
        return subprocess.run([sys.executable, str(self.root / "scripts" / "add-host.py"), host, *extra],
                              capture_output=True, text=True)

    def test_the_host_is_added_everywhere_it_is_listed(self):
        result = self.add()
        self.assertEqual(result.returncode, 0, result.stderr)
        hosts = tomllib.loads((self.root / "services.toml").read_text())["hosts"]
        self.assertEqual(hosts[-1], "midcom")
        compose = (self.root / "docker-compose.midcom.yml").read_text()
        self.assertIn("file: services/caddy/generated/midcom.compose.yaml", compose)
        self.assertIn('LISTEN: "${TAILSCALE_IP_MIDCOM:?Set TAILSCALE_IP_MIDCOM}:45876"', compose)
        self.assertIn("TAILSCALE_IP_MIDCOM=\n", (self.root / ".env.sample").read_text())
        self.assertIn("| midcom | `docker-compose.midcom.yml` |", (self.root / "docs/hosts.md").read_text())
        self.assertIn("MIDCOM", (self.root / "README.md").read_text())

    def test_the_new_host_passes_the_registry_host_and_diagram_tests(self):
        self.assertEqual(self.add().returncode, 0)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        for pattern in ("test_services.py", "test_host_files.py", "test_diagram.py"):
            result = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern],
                                    cwd=self.root, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{pattern}\n{result.stderr[-2000:]}")
        check = subprocess.run([sys.executable, "scripts/diagram.py", "--check"], cwd=self.root,
                               capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_a_key_already_in_env_sample_is_kept_once(self):
        self.assertEqual(self.add("westcom").returncode, 0)
        self.assertEqual((self.root / ".env.sample").read_text().count("TAILSCALE_IP_WESTCOM="), 1)

    def test_a_dry_run_and_a_refusal_write_nothing(self):
        before = (self.root / "services.toml").read_text()
        self.assertEqual(self.add("midcom", "--dry-run").returncode, 0)
        self.assertFalse((self.root / "docker-compose.midcom.yml").exists())
        for host in ("southcom", "Bad_Name"):
            result = self.add(host)
            self.assertEqual(result.returncode, 1)
            self.assertIn("add-host:", result.stderr)
        self.assertEqual((self.root / "services.toml").read_text(), before)


if __name__ == "__main__":
    unittest.main()
