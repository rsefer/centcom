"""scripts/check-nas.sh with stand-ins for the commands that need a real disk."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-nas.sh"

# Each stand-in answers from environment variables, so a test changes one fact at a time.
STUBS = {
    "mountpoint": 'exit "${STUB_MOUNTED:-0}"',
    "findmnt": 'case "$*" in *SOURCE*) echo /dev/sdb1;; *FSTYPE*) echo "${STUB_FSTYPE:-ext4}";; '
               '*OPTIONS*) echo "${STUB_OPTIONS:-rw,noatime}";; esac',
    "df": 'printf "Filesystem 1K-blocks Used Available Use%% Mounted\\n/dev/sdb1 100 50 50 %s%% /mnt\\n" "${STUB_USED:-40}"',
    "lsblk": "echo sdb",
    "id": "echo 0",
    "smartctl": 'echo "SMART overall-health self-assessment test result: ${STUB_SMART:-PASSED}"',
    "docker": 'echo "${STUB_HEALTH-healthy}"',
}
FSTAB = "UUID=1234 /mnt/nas ext4 defaults,noatime,nofail,errors=remount-ro 0 2\n"


class CheckNasTests(unittest.TestCase):
    def run_check(self, marker=True, fstab=FSTAB, **env):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            bin_dir = temp / "bin"
            bin_dir.mkdir()
            for name, body in STUBS.items():
                (bin_dir / name).write_text("#!/bin/sh\n" + body + "\n")
                (bin_dir / name).chmod(0o755)
            disk = temp / "nas"
            disk.mkdir()
            if marker:
                (disk / ".centcom-nas").touch()
            (temp / "fstab").write_text(fstab.replace("/mnt/nas", str(disk)))
            result = subprocess.run(
                ["sh", str(SCRIPT)], capture_output=True, text=True,
                env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                     "NAS_DISK_DIR": str(disk), "NAS_FSTAB": str(temp / "fstab"), **env})
            return result.returncode, result.stdout

    def test_a_healthy_nas_passes_every_check(self):
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("WARN", out)
        self.assertIn("SMART health of /dev/sdb passed", out)
        self.assertIn("nas container is healthy", out)

    def test_an_unmounted_disk_fails(self):
        code, out = self.run_check(STUB_MOUNTED="1")
        self.assertEqual(code, 1)
        self.assertIn("is not a mount point", out)

    def test_a_missing_marker_fails(self):
        code, out = self.run_check(marker=False)
        self.assertEqual(code, 1)
        self.assertIn("marker file", out)

    def test_filesystems_that_corrupt_sparsebundles_fail(self):
        for fstype in ("exfat", "ntfs", "fuseblk", "vfat"):
            with self.subTest(fstype=fstype):
                code, out = self.run_check(STUB_FSTYPE=fstype)
                self.assertEqual(code, 1)
                self.assertIn(f"filesystem is {fstype}", out)

    def test_a_disk_the_kernel_made_read_only_fails(self):
        code, out = self.run_check(STUB_OPTIONS="ro,noatime")
        self.assertEqual(code, 1)
        self.assertIn("mounted read-only", out)

    def test_a_failing_disk_fails(self):
        code, out = self.run_check(STUB_SMART="FAILED!")
        self.assertEqual(code, 1)
        self.assertIn("is failing", out)

    def test_a_nearly_full_disk_warns_then_fails(self):
        code, out = self.run_check(STUB_USED="92")
        self.assertEqual((code, "WARN  disk is 92% full" in out), (0, True))
        code, out = self.run_check(STUB_USED="97")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  disk is 97% full", out)

    def test_an_fstab_line_without_nofail_warns(self):
        code, out = self.run_check(fstab="UUID=1234 /mnt/nas ext4 defaults 0 2\n")
        self.assertEqual(code, 0, out)
        self.assertIn("lacks nofail", out)

    def test_a_missing_fstab_line_warns(self):
        code, out = self.run_check(fstab="")
        self.assertEqual(code, 0, out)
        self.assertIn("no fstab line", out)

    def test_an_unhealthy_or_missing_container_fails(self):
        for health, text in (("unhealthy", "nas container is unhealthy"), ("", "does not exist")):
            with self.subTest(health=health):
                code, out = self.run_check(STUB_HEALTH=health)
                self.assertEqual(code, 1)
                self.assertIn(text, out)


if __name__ == "__main__":
    unittest.main()
