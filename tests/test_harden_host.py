from pathlib import Path
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "harden-host.sh"


class HardenHostTests(unittest.TestCase):
    def test_syntax_is_valid_posix_sh(self):
        subprocess.run(["sh", "-n", str(SCRIPT)], check=True)

    def test_sets_watchdog_ntp_and_log2ram(self):
        text = SCRIPT.read_text()
        for expected in ("10-watchdog.conf", "90-centcom-watchdog.conf", "timedatectl set-ntp true", "install -y log2ram"):
            self.assertIn(expected, text)

    def test_installs_self_heal_timer_and_panic_reboot(self):
        text = SCRIPT.read_text()
        for expected in ("centcom-self-heal.timer", "self-heal.sh", "kernel.panic = 10"):
            self.assertIn(expected, text)


if __name__ == "__main__":
    unittest.main()
