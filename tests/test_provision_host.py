from pathlib import Path
import subprocess
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PROVISION = SCRIPTS / "provision-host.sh"
NEW_HOST = SCRIPTS / "new-host.sh"
PREFLIGHT = SCRIPTS / "preflight-host.sh"


def run(script, *args):
    return subprocess.run(["sh", str(script), *args], capture_output=True, text=True)


class ProvisionHostTests(unittest.TestCase):
    def test_syntax_is_valid_posix_sh(self):
        for script in (PROVISION, NEW_HOST, PREFLIGHT):
            subprocess.run(["sh", "-n", str(script)], check=True)

    def test_provision_requires_a_host(self):
        result = run(PROVISION)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Usage:", result.stderr)

    def test_provision_rejects_unknown_option_and_bad_host(self):
        self.assertIn("Usage:", run(PROVISION, "eastcom", "--bogus").stderr)
        result = run(PROVISION, "East_Com")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid host", result.stderr)

    def test_new_host_rejects_bad_arguments_before_any_network_access(self):
        self.assertIn("Usage:", run(NEW_HOST).stderr)
        result = run(NEW_HOST, "../x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid host", result.stderr)

    def test_new_host_refuses_a_host_without_a_compose_file(self):
        result = run(NEW_HOST, "nowhere")
        self.assertNotEqual(result.returncode, 0)

    def test_provision_covers_every_setup_step(self):
        text = PROVISION.read_text()
        for expected in (
            "hostnamectl set-hostname",
            "ln -sfn",
            "setup.sh --bootstrap-only",
            "--advertise-tags=tag:centcom",
            "configure-routing.sh",
            "harden-host.sh",
            "setup-cron.sh",
            "reload.sh",
        ):
            self.assertIn(expected, text)

    def test_preflight_runs_before_anything_changes(self):
        provision = PROVISION.read_text()
        self.assertLess(provision.index("preflight-host.sh"), provision.index("hostnamectl set-hostname"))
        new_host = NEW_HOST.read_text()
        self.assertLess(new_host.index("preflight-host.sh"), new_host.index('remote "git clone'))

    def test_provision_installs_cron_for_minimal_debian(self):
        self.assertRegex(PROVISION.read_text(), r"apt-get install -y [^\n]*\bcron\b")

    def test_preflight_rejects_what_the_scripts_cannot_handle(self):
        text = PREFLIGHT.read_text()
        for expected in ("debian | raspbian", "amd64 | arm64 | armhf", "sudo is not installed", "systemd", "running as root"):
            self.assertIn(expected, text)

    def test_preflight_reports_this_machine_without_changing_it(self):
        result = run(PREFLIGHT)
        self.assertIn("architecture:", result.stdout)
        self.assertIn("hardware:", result.stdout)
        # Fails on a non-Debian or non-systemd machine, passes on a ready one; either way it ends with a verdict.
        self.assertTrue("can become a centcom host" in result.stdout or "problem(s) to fix" in result.stderr)


if __name__ == "__main__":
    unittest.main()
