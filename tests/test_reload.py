import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ReloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "scripts").mkdir()
        for name in ("reload.sh", "services.py", "setup-cron.sh", "boot-recover.sh",
                     "sync-beszel-monitors.py"):
            shutil.copy(ROOT / "scripts" / name, self.root / "scripts" / name)
        shutil.copy(ROOT / "services.toml", self.root / "services.toml")
        (self.root / "services/caddy/www/src").mkdir(parents=True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        commands = {
            "tailscale": 'printf "100.1.1.1\\n"\n',
            "crontab": (
                'printf "%s\\n" '
                '"~/centcom/scripts/boot-recover.sh >> ~/centcom/boot-recover.log 2>&1" '
                '"~/centcom/scripts/backup.sh >> ~/centcom/backup.log 2>&1" '
                '"*/5 * * * * python3 ~/centcom/scripts/alert-watch.py >> ~/centcom/alert-watch.log 2>&1" '
                '"0 5 1 * * python3 ~/centcom/scripts/restore-drill.py >> ~/centcom/restore-drill.log 2>&1" '
                '"0 14 * * 5 python3 ~/centcom/scripts/check-images.py --local >> ~/centcom/check-images.log 2>&1\n0 15 * * 5 python3 ~/centcom/scripts/check-images.py --digest --email >> ~/centcom/check-images.log 2>&1"\n'
            ),
            "docker": (
                'if [ "$1" = compose ]; then\n'
                '  test -f services/caddy/generated/routes.caddy || exit 1\n'
                '  test -f services/caddy/generated/northcom.env || exit 1\n'
                '  test -f services/caddy/generated/northcom.compose.yaml || exit 1\n'
                '  test -f services/caddy/generated/status.env || exit 1\n'
                '  test -f services/caddy/www/src/services.json || exit 1\n'
                'fi\n'
                'printf "%s\\n" "$*" >> "$TEST_LOG"\n'
                'case "$*" in\n'
                '  "compose config --services") printf "%b\\n" "${TEST_SERVICES:-caddy}";;\n'
                '  "compose config --format json") printf "%s\\n" "${TEST_CONFIG-\\"build\\":}";;\n'
                '  "compose ps -q "*) printf "service-id\\n";;\n'
                '  "compose ps -q") printf "%b\\n" "${TEST_CONTAINERS:-}";;\n'
                '  "inspect --format {{.Config.Image}} "*) printf "example/app:1\\n";;\n'
                '  "inspect --format {{.Image}} "*) printf "sha256:${TEST_RUNNING_IMAGE:-same}\\n";;\n'
                '  "inspect --format {{index"*) printf "db\\n";;\n'
                '  "image inspect "*) printf "sha256:${TEST_TAG_IMAGE:-same}\\n";;\n'
                '  inspect*) printf "healthy\\n";;\n'
                'esac\n'
            ),
        }
        for name, body in commands.items():
            command = self.bin / name
            command.write_text("#!/bin/sh\nset -eu\n" + body)
            command.chmod(0o755)
        self.log = self.root / "docker.log"
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                        TEST_LOG=str(self.log))
        self.env.pop("SERVICES_FILE", None)

    def reload(self):
        return subprocess.run(["sh", str(self.root / "scripts/reload.sh")],
                              env=self.env, capture_output=True, text=True)

    def test_cron_setup_generates_before_reading_compose(self):
        result = subprocess.run(["bash", str(self.root / "scripts/setup-cron.sh")],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["compose config --services"])

    def test_boot_recovery_generates_before_starting_compose(self):
        result = subprocess.run(["sh", str(self.root / "scripts/boot-recover.sh")],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines()[-1],
                         "compose up -d --remove-orphans")

    def test_generates_before_docker_and_recreates_caddy(self):
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.log.read_text().splitlines()
        self.assertEqual(commands[:5], ["compose config --services",
                                       "compose pull --ignore-buildable",
                                       "compose config --format json",
                                       "compose build", "compose up -d --remove-orphans"])
        self.assertIn("compose up -d --no-deps --force-recreate caddy", commands)
        routes = (self.root / "services/caddy/generated/routes.caddy").read_text()
        self.assertIn("gym.{$VPN_DOMAIN}", routes)
        self.assertNotIn("gym-mcp", routes)

    def test_checks_the_dev_firewall_before_building_or_starting_anything(self):
        self.env["TEST_SERVICES"] = "caddy\ndev"
        # A stand-in that logs to the same file, so the order is visible.
        (self.root / "scripts/dev-firewall.sh").write_text('echo "firewall $*" >> "$TEST_LOG"\n')
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.log.read_text().splitlines()
        self.assertLess(commands.index("firewall check"), commands.index("compose build"))
        self.assertLess(commands.index("firewall check"),
                        commands.index("compose up -d --remove-orphans"))

    def test_a_failed_dev_firewall_stops_the_reload_before_dev_can_start(self):
        self.env["TEST_SERVICES"] = "caddy\ndev"
        (self.root / "scripts/dev-firewall.sh").write_text("exit 1\n")
        result = self.reload()
        self.assertNotEqual(result.returncode, 0)
        commands = self.log.read_text().splitlines()
        self.assertNotIn("compose build", commands)
        self.assertNotIn("compose up -d --remove-orphans", commands)

    def test_does_not_touch_the_firewall_on_a_host_without_dev(self):
        (self.root / "scripts/dev-firewall.sh").write_text('echo "firewall $*" >> "$TEST_LOG"\n')
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("firewall check", self.log.read_text().splitlines())

    def test_skips_the_build_on_a_host_with_nothing_to_build(self):
        self.env["TEST_CONFIG"] = "{}"
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("compose build", self.log.read_text().splitlines())

    def test_waits_for_openclaw_to_be_healthy_before_finishing(self):
        self.env["TEST_SERVICES"] = "openclaw"
        (self.root / "scripts/dev-firewall.sh").write_text('echo "firewall $*" >> "$TEST_LOG"\n')
        result = self.reload()
        self.assertIn("Service 'openclaw' is ready (healthy)", result.stdout)
        commands = self.log.read_text().splitlines()
        self.assertLess(commands.index("firewall check"), commands.index("compose up -d --remove-orphans"))

    def test_waits_for_executor_to_be_healthy_before_finishing(self):
        self.env["TEST_SERVICES"] = "caddy\nexecutor"
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Service 'executor' is ready (healthy)", result.stdout)
        commands = self.log.read_text().splitlines()
        self.assertIn("compose ps -q executor", commands)

    def test_syncs_beszel_monitors_only_where_the_hub_runs(self):
        self.env["TEST_SERVICES"] = "caddy\nbeszel"
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Beszel sync skipped", result.stdout)
        self.assertIn("compose ps -q beszel", self.log.read_text().splitlines())
        del self.env["TEST_SERVICES"]
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Beszel sync", result.stdout)

    def test_rollback_skips_image_pull(self):
        self.env["RELOAD_SKIP_PULL"] = "1"
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.log.read_text().splitlines()
        self.assertEqual(commands[:4], ["compose config --services", "compose config --format json",
                                       "compose build", "compose up -d --remove-orphans"])
        self.assertNotIn("compose pull --ignore-buildable", commands)
        self.assertFalse([c for c in commands if "prune" in c])

    def test_recreates_a_container_left_on_an_older_image(self):
        self.env.update(TEST_CONTAINERS="c1", TEST_RUNNING_IMAGE="old", TEST_TAG_IMAGE="new")
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Recreating containers still on an older image: db", result.stdout)
        self.assertIn("compose up -d --no-deps --force-recreate db",
                      self.log.read_text().splitlines())

    def test_rollback_keeps_the_images_containers_have(self):
        self.env.update(TEST_CONTAINERS="c1", TEST_RUNNING_IMAGE="old", TEST_TAG_IMAGE="new",
                        RELOAD_SKIP_PULL="1")
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Recreating", result.stdout)

    def test_leaves_containers_on_their_tags_image_alone(self):
        self.env["TEST_CONTAINERS"] = "c1"
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Recreating", result.stdout)
        self.assertNotIn("compose up -d --no-deps --force-recreate db",
                         self.log.read_text().splitlines())

    def test_prunes_untagged_images_and_old_build_cache(self):
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.log.read_text().splitlines()
        self.assertEqual(commands[-2:], ["image prune -f",
                                         "builder prune --filter until=168h -f"])
        self.assertNotIn("image prune -a", "\n".join(commands))

    def test_a_failed_prune_only_warns(self):
        docker = self.bin / "docker"
        docker.write_text(docker.read_text().replace(
            'printf "%s\\n" "$*" >> "$TEST_LOG"',
            'printf "%s\\n" "$*" >> "$TEST_LOG"\ncase "$*" in *prune*) exit 1;; esac'))
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Warning: image prune failed", result.stdout)
        self.assertIn("Warning: build cache prune failed", result.stdout)

    def test_generation_failure_stops_before_docker(self):
        (self.root / "services.toml").write_text('hosts = []\n')
        result = self.reload()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hosts must be", result.stderr)
        self.assertFalse(self.log.exists())

    def test_cron_setup_generation_failure_stops_before_compose(self):
        (self.root / "services.toml").write_text('hosts = []\n')
        result = subprocess.run(["bash", str(self.root / "scripts/setup-cron.sh")],
                                env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hosts must be", result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
