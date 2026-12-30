import subprocess
import unittest

from pathlib import Path

from remote_fixture import COMMIT_MESSAGE, RemoteHostsFixture


class RemoteDeployTests(RemoteHostsFixture):
    def previous(self, host):
        return subprocess.check_output(
            ["git", "rev-parse", "refs/centcom/previous-deploy"],
            cwd=self.homes / host / "centcom", text=True).strip()

    def log_lines(self):
        # The two preflights run concurrently, as do the closing image checks, so their
        # order is not fixed. A deploy that stops early has no image checks.
        lines = self.log.read_text().splitlines()
        if lines[-2:] in (["connect southcom", "connect northcom"], ["connect northcom", "connect southcom"]):
            lines[-2:] = sorted(lines[-2:])
        return sorted(lines[:2]) + lines[2:]

    def deploy(self, **env):
        return subprocess.run(["sh", "scripts/remote-deploy.sh"], cwd=self.work,
                              env=dict(self.env, **env), capture_output=True, text=True)

    def test_discovers_hosts_and_deploys_after_all_preflights(self):
        with (self.work / "docker-compose.northcom.yml").open("a") as compose:
            compose.write("# updated\n")
        self.git("add", "docker-compose.northcom.yml")
        self.git("commit", "-m", COMMIT_MESSAGE)
        self.git("push", "origin", "main")
        expected = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                           cwd=self.work, text=True).strip()
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines(), [
            "connect northcom", "connect southcom",
            "connect northcom", "northcom setup-cron.sh", "northcom reload.sh",
            "connect northcom", "northcom check-services.py",
            "connect southcom", "southcom setup-cron.sh", "southcom reload.sh",
            "connect southcom", "southcom check-services.py",
            "connect northcom", "connect southcom",  # the image checks
        ])
        for host in ("northcom", "southcom"):
            actual = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=self.homes / host / "centcom", text=True,
            ).strip()
            self.assertEqual(actual, expected)

    def test_copies_git_settings_and_token_into_dev_only_on_the_host_that_runs_it(self):
        docker = self.bin / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            'case "$2" in\n'
            '  config) [ "$TEST_HOST" != northcom ] || echo dev ;;\n'
            # Run the in-container command with this host's fake home as dev's.
            '  exec) shift 4; "$@" ;;\n'
            "esac\n")
        docker.chmod(0o755)
        result = self.deploy(TEST_GITCONFIG="[user]\n\tname = Test\n", TEST_GH_TOKEN="fake-token")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("could not", result.stdout)
        self.assertEqual((self.homes / "northcom" / ".gitconfig.deployed").read_text(),
                         "[user]\n\tname = Test\n")
        self.assertFalse((self.homes / "southcom" / ".gitconfig.deployed").exists())
        for name in (".github-token", ".gh-login"):
            self.assertEqual((self.homes / "northcom" / name).read_text(), "fake-token\n")
            self.assertFalse((self.homes / "southcom" / name).exists())
        self.assertEqual((self.homes / "northcom" / ".github-token").stat().st_mode & 0o777, 0o600)
        for text in (result.stdout, result.stderr, (self.root / "centcom-deploy.log").read_text(),
                     Path(f"{self.log}.ssh").read_text()):
            self.assertNotIn("fake-token", text)

    NOISY_RELOAD = ('#!/bin/sh\nprintf "%s reload.sh\\n" "$TEST_HOST" >> "$TEST_LOG"\n'
                    'echo " Container caddy Recreate"\necho "Service caddy is ready (healthy)"\n'
                    '[ "$TEST_HOST" != southcom ] || echo "Warning: FreshRSS extension install failed"\n'
                    '[ "$TEST_HOST" != "${RELOAD_FAIL_HOST:-}" ] || { echo "boom: pull timed out"; exit 1; }\n')

    def noisy(self):
        self.publish_file("scripts/reload.sh", self.NOISY_RELOAD)

    def test_output_is_one_line_per_step_with_the_chatter_in_a_log(self):
        self.noisy()
        log = self.root / "deploy.log"
        result = self.deploy(DEPLOY_LOG=str(log))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Container caddy", result.stdout)
        self.assertNotIn("is ready", result.stdout)
        lines = result.stdout.splitlines()
        self.assertTrue(lines[0].startswith("Deploying "), lines[0])
        self.assertIn("northcom, southcom", lines[0])
        self.assertTrue(any("preflight" in line and "✓" in line for line in lines))
        for host in ("northcom", "southcom"):
            row = next(line for line in lines if line.strip().startswith(host))
            self.assertIn("✓", row)
            self.assertIn("→", row)  # the commit it moved from and to
        self.assertTrue(any("checks" in line and "✓" in line for line in lines))
        self.assertIn("Container caddy Recreate", log.read_text())  # nothing is lost
        self.assertIn("== deploy southcom", log.read_text())

    def test_connects_over_tailscale_when_the_local_name_fails(self):
        self.deploy(TEST_FALLBACK_IP="100.1.2.3")
        calls = Path(f"{self.log}.ssh").read_text()
        self.assertIn("HostName=100.1.2.3 -o HostKeyAlias=northcom.local northcom.local", calls)

    def test_a_host_already_at_the_commit_says_so(self):
        self.noisy()
        self.deploy()
        result = self.deploy()
        self.assertIn("services refreshed", result.stdout)
        self.assertNotIn("→", result.stdout)

    def test_warnings_are_shown_but_do_not_fail_the_deploy(self):
        self.noisy()
        result = self.deploy()
        self.assertEqual(result.returncode, 0)
        self.assertIn("! Warning: FreshRSS extension install failed", result.stdout)

    def test_a_failing_host_shows_the_end_of_its_output_and_stops(self):
        self.noisy()
        log = self.root / "deploy.log"
        result = self.deploy(RELOAD_FAIL_HOST="northcom", DEPLOY_LOG=str(log))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Deploy of northcom failed", result.stderr)
        self.assertIn("boom: pull timed out", result.stderr)
        self.assertIn(str(log), result.stderr)
        self.assertNotIn("southcom reload.sh", self.log.read_text())

    def test_verbose_streams_everything(self):
        self.noisy()
        result = self.deploy(VERBOSE="1")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Container caddy Recreate", result.stdout)
        self.assertIn("Service caddy is ready", result.stdout)

    def test_a_failed_preflight_shows_its_message_once(self):
        self.write_env("northcom", "NEW_KEY=1\n")
        self.write_env("southcom", "")
        self.publish_file(".env.sample", "NEW_KEY=\n")
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Preflight on southcom failed", result.stderr)
        self.assertEqual(result.stderr.count("missing keys"), 1)

    def test_records_previous_commit_only_when_head_moves(self):
        first = self.head("northcom")
        second = self.publish("second")
        self.assertEqual(self.deploy().returncode, 0)
        self.assertEqual(self.previous("northcom"), first)
        self.assertEqual(self.deploy().returncode, 0)
        self.assertEqual(self.previous("northcom"), first)
        self.assertEqual(self.head("northcom"), second)
        third = self.publish("third")
        self.assertEqual(self.deploy().returncode, 0)
        self.assertEqual(self.previous("southcom"), second)
        self.assertEqual(self.head("southcom"), third)

    def test_new_env_keys_must_exist_on_every_host_before_any_deploy(self):
        self.publish_file(".env.sample", "KEEP=\nVPN_DOMAIN=\n")
        self.write_env("northcom", "KEEP=1\nVPN_DOMAIN=example.test\n")
        self.write_env("southcom", "KEEP=1\n")
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing keys", result.stderr)
        self.assertIn("VPN_DOMAIN", result.stderr)
        self.assertNotIn("KEEP", result.stderr.split("adds to .env.sample:")[1].splitlines()[0])
        self.assertEqual(self.log_lines(), [
            "connect northcom", "connect southcom",
        ])

    def test_only_keys_added_by_the_commit_are_required(self):
        self.publish_file(".env.sample", "OLD=\n")
        self.write_env("northcom", "OLD=1\n")
        self.write_env("southcom", "OLD=1\n")
        self.assertEqual(self.deploy().returncode, 0)
        self.log.unlink()
        self.publish_file(".env.sample", "OLD=\nNEW=\n# COMMENTED=\n")
        for host in ("northcom", "southcom"):
            self.write_env(host, "NEW=\n")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_env_check_can_be_skipped(self):
        self.publish_file(".env.sample", "NEW=\n")
        result = self.deploy(SKIP_ENV_CHECK="1")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backup_runs_on_every_host_before_any_deploy(self):
        result = self.deploy(DEPLOY_BACKUP="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines(), [
            "connect northcom", "connect southcom",
            "connect northcom", "northcom backup.sh",
            "connect southcom", "southcom backup.sh",
            "connect northcom", "northcom setup-cron.sh", "northcom reload.sh",
            "connect northcom", "northcom check-services.py",
            "connect southcom", "southcom setup-cron.sh", "southcom reload.sh",
            "connect southcom", "southcom check-services.py",
            "connect northcom", "connect southcom",  # the image checks
        ])

    def test_failed_backup_stops_before_any_host_changes(self):
        first = self.head("northcom")
        self.publish("second")
        result = self.deploy(DEPLOY_BACKUP="1", BACKUP_FAIL_HOST="southcom")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("reload.sh", self.log.read_text())
        self.assertEqual(self.head("northcom"), first)
        self.assertEqual(self.head("southcom"), first)

    def test_no_backup_unless_requested(self):
        self.assertEqual(self.deploy().returncode, 0)
        self.assertNotIn("backup.sh", self.log.read_text())

    def test_failed_service_check_fails_deployment(self):
        result = self.deploy(CHECK_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("northcom check-services.py", self.log.read_text())

    def test_failed_check_after_a_host_stops_before_the_next_host(self):
        first = self.head("southcom")
        second = self.publish("second")
        result = self.deploy(CHECK_FAIL_HOST="northcom")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Service checks from northcom failed", result.stderr)
        self.assertIn("remaining hosts were not deployed", result.stderr)
        self.assertEqual(self.head("northcom"), second)
        self.assertEqual(self.head("southcom"), first)
        self.assertNotIn("southcom reload.sh", self.log.read_text())

    def test_standby_proxy_deploys_first_then_services_toml_order(self):
        self.publish_file("services.toml",
                          'hosts = ["northcom", "southcom"]\n[proxy]\n'
                          'primary = "northcom"\nstandby = "southcom"\n')
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        reloads = [line for line in self.log.read_text().splitlines() if "reload.sh" in line]
        self.assertEqual(reloads, ["southcom reload.sh", "northcom reload.sh"])
        self.assertLess(result.stdout.index("southcom"), result.stdout.index("northcom"))

    def test_hosts_missing_from_services_toml_still_deploy_alphabetically(self):
        self.publish_file("services.toml", "not valid toml [[[\n")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        reloads = [line for line in self.log.read_text().splitlines() if "reload.sh" in line]
        self.assertEqual(reloads, ["northcom reload.sh", "southcom reload.sh"])

    def test_the_image_check_runs_after_every_host_is_deployed(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("images     checked", result.stdout)

    def test_log_records_how_long_each_step_took(self):
        log = self.work / "deploy.log"
        result = self.deploy(DEPLOY_LOG=str(log))
        self.assertEqual(result.returncode, 0, result.stderr)
        text = log.read_text()
        for step in ("deploy northcom", "check services from northcom", "deploy southcom"):
            self.assertRegex(text, rf"-- {step}: \d+s")
        self.assertRegex(text, r"-- preflight, all hosts in parallel: \d+s")

    def test_dirty_host_prevents_all_deployments(self):
        (self.homes / "southcom" / "centcom" / "unexpected.txt").write_text("local")
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertEqual(self.log_lines(), [
            "connect northcom", "connect southcom",
        ])

    def test_unpublished_local_commit_prevents_deployment(self):
        (self.work / "new-file").write_text("not published")
        self.git("add", "new-file")
        self.git("commit", "-m", COMMIT_MESSAGE)
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not on GitHub", result.stderr)
        self.assertFalse(self.log.exists())

    def test_unreachable_host_prevents_all_deployments(self):
        result = self.deploy(FAIL_HOST="southcom")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log_lines(), [
            "connect northcom", "connect southcom",
        ])

    def test_incorrect_compose_selection_prevents_all_deployments(self):
        selection = self.homes / "southcom" / "centcom" / "compose.yaml"
        selection.unlink()
        selection.symlink_to("docker-compose.northcom.yml")
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("compose.yaml does not select southcom", result.stderr)
        self.assertEqual(self.log_lines(), [
            "connect northcom", "connect southcom",
        ])


if __name__ == "__main__":
    unittest.main()
