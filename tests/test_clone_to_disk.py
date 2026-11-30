import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "clone-to-disk.sh"

# Tools that only record how they were called. rsync, cp and the like never
# touch a real disk or filesystem in these tests.
RECORDING = ("docker", "systemctl", "wipefs", "parted", "partprobe", "udevadm",
             "mkfs.vfat", "mkfs.ext4", "cp", "sync")

STUBS = {
    "sudo": '#!/bin/sh\nexec "$@"\n',
    "id": '#!/bin/sh\n[ "$1" = -u ] && echo "${STUB_UID:-1000}"\n',
    "df": '#!/bin/sh\nprintf "Filesystem 1K-blocks Used Available Use%% Mounted\\n"\n'
          'printf "/dev/mmcblk0p2 100000000 ${STUB_USED_KB:-25000000} 1 1%% /\\n"\n',
    "lsblk": r"""#!/bin/sh
case "$*" in
  "-dno TYPE "*) echo "${STUB_TYPE:-disk}" ;;
  "-nrpo PKNAME "*) echo "${STUB_ROOT_DISK:-/dev/mmcblk0}" ;;
  "-nro MOUNTPOINTS "*) echo "${STUB_MOUNTED:-}" ;;
  "-bdno SIZE "*) echo "${STUB_SIZE:-1000204886016}" ;;
  "-nrpo NAME "*) echo "$3"; echo "${3}1"; echo "${3}2" ;;
  *) echo "NAME SIZE FSTYPE LABEL MODEL"; echo "$3 931.5G apfs  PSSD T7" ;;
esac
""",
    "findmnt": r"""#!/bin/sh
case "$*" in
  "-n -o SOURCE /") echo /dev/mmcblk0p2 ;;
  "-n -o SOURCE /boot/firmware") [ "${STUB_NO_BOOT:-}" != 1 ] && echo /dev/mmcblk0p1 ;;
  "-n "*) m="$STATE/mounted.$(printf %s "$2" | tr / _)"; [ -e "$m" ] ;;
esac
""",
    "mount": '#!/bin/sh\nprintf "mount %s\\n" "$*" >> "$CALL_LOG"\n'
             'for last; do :; done\ntouch "$STATE/mounted.$(printf %s "$last" | tr / _)"\n',
    "blkid": r"""#!/bin/sh
case "$*" in
  *mmcblk0p2*) echo "${STUB_OLD_ID:-7f028941}-02" ;;
  *) echo "${STUB_NEW_ID:-b1b2b3b4}-02" ;;
esac
""",
    "umount": '#!/bin/sh\nprintf "umount %s\\n" "$*" >> "$CALL_LOG"\n'
              'rm -f "$STATE/mounted.$(printf %s "$1" | tr / _)"\n',
    # The Pi has GNU sed; BSD sed (macOS) takes -i differently.
    "sed": '#!/bin/sh\n[ "$1" = -i ] || exec /usr/bin/sed "$@"\nshift; expr=$1; shift\n'
           'for f; do /usr/bin/sed "$expr" "$f" > "$f.tmp" && mv "$f.tmp" "$f"; done\n',
    "rsync": '#!/bin/sh\nprintf "rsync %s\\n" "$*" >> "$CALL_LOG"\n[ "${STUB_RSYNC_FAIL:-}" != 1 ]\n',
}


class CloneToDiskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "scripts").mkdir()
        shutil.copy(SCRIPT, self.root / "scripts" / "clone-to-disk.sh")
        (self.root / "compose.yaml").write_text("services: {}\n")
        self.dev = self.root / "dev"
        self.dev.mkdir()
        self.mnt = self.root / "mnt"
        self.state = self.root / "state"
        self.state.mkdir()
        self.log = self.root / "calls.log"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name in RECORDING:
            self.stub(bin_dir, name, '#!/bin/sh\nprintf "%s %s\\n" "$(basename "$0")" "$*" >> "$CALL_LOG"\n'
                      )
        for name, body in STUBS.items():
            self.stub(bin_dir, name, body)
        self.env = dict(os.environ, CALL_LOG=str(self.log), STATE=str(self.state),
                        CLONE_MOUNT=str(self.mnt), PATH=f"{bin_dir}:{os.environ['PATH']}")
        for key in list(self.env):
            if key.startswith("STUB_"):
                del self.env[key]

    def stub(self, bin_dir, name, body):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)

    def prepare_target(self):
        """The files the script edits on the copy (the real copy is stubbed out)."""
        (self.mnt / "etc").mkdir(parents=True)
        (self.mnt / "boot" / "firmware").mkdir(parents=True)
        (self.mnt / "etc" / "fstab").write_text(
            "PARTUUID=7f028941-01  /boot/firmware  vfat  defaults  0  2\n"
            "PARTUUID=7f028941-02  /  ext4  defaults,noatime  0  1\n")
        (self.mnt / "boot" / "firmware" / "cmdline.txt").write_text(
            "console=tty1 root=PARTUUID=7f028941-02 rootfstype=ext4 rootwait\n")

    def clone(self, disk="sda", answer=None, args=(), **env):
        self.disk = self.dev / disk
        answer = disk if answer is None else answer
        result = subprocess.run(
            ["sh", str(self.root / "scripts" / "clone-to-disk.sh"), str(self.disk), *args],
            env=dict(self.env, **env), input=f"{answer}\n", capture_output=True, text=True,
            cwd=self.root)
        self.calls = self.log.read_text() if self.log.exists() else ""
        return result

    def assertUntouched(self):
        for tool in ("wipefs", "parted", "mkfs.ext4", "rsync", "systemctl", "docker"):
            self.assertNotIn(f"{tool} ", self.calls, tool)

    def test_clones_fixes_partition_ids_and_restarts_the_stack(self):
        self.prepare_target()
        result = self.clone()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.splitlines()
        order = ["docker compose stop", "systemctl stop docker.socket docker", "wipefs", "parted",
                 "mkfs.vfat", "mkfs.ext4", "rsync", "cp -rT /boot/firmware",
                 "systemctl start docker", "docker compose up -d"]
        positions = [next(i for i, c in enumerate(calls) if c.startswith(o) or o in c) for o in order]
        self.assertEqual(positions, sorted(positions), self.calls)
        self.assertIn(f"parted -s {self.disk} mklabel msdos mkpart primary fat32 4MiB 516MiB "
                      "mkpart primary ext4 516MiB 100%", self.calls)
        self.assertIn(f"mkfs.vfat -F 32 -n bootdisk {self.disk}1", self.calls)
        self.assertIn(f"mkfs.ext4 -q -L rootdisk {self.disk}2", self.calls)
        self.assertIn(f"--exclude={self.mnt} / {self.mnt}/", self.calls)
        self.assertIn(f"umount {self.mnt}/boot/firmware", self.calls)
        fstab = (self.mnt / "etc" / "fstab").read_text()
        cmdline = (self.mnt / "boot" / "firmware" / "cmdline.txt").read_text()
        self.assertIn("PARTUUID=b1b2b3b4-01", fstab)
        self.assertIn("PARTUUID=b1b2b3b4-02", fstab)
        self.assertNotIn("7f028941", fstab + cmdline)
        self.assertIn("root=PARTUUID=b1b2b3b4-02", cmdline)
        self.assertIn("raspi-config", result.stdout)
        self.assertIn(f"{self.disk}2", result.stdout)

    def test_nvme_disks_use_p_partition_names(self):
        self.prepare_target()
        result = self.clone(disk="nvme0n1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"mkfs.vfat -F 32 -n bootdisk {self.disk}p1", self.calls)
        self.assertIn(f"mkfs.ext4 -q -L rootdisk {self.disk}p2", self.calls)

    def test_yes_flag_skips_the_prompt(self):
        self.prepare_target()
        result = self.clone(answer="", args=("--yes",))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wrong_confirmation_changes_nothing(self):
        result = self.clone(answer="yes")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Aborted", result.stderr)
        self.assertUntouched()

    def test_refuses_the_disk_it_is_running_from(self):
        result = self.clone(disk="mmcblk0", STUB_ROOT_DISK=str(self.dev / "mmcblk0"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("running from", result.stderr)
        self.assertUntouched()

    def test_refuses_a_partition(self):
        result = self.clone(STUB_TYPE="part")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a whole disk", result.stderr)
        self.assertUntouched()

    def test_refuses_a_disk_with_mounted_partitions(self):
        result = self.clone(STUB_MOUNTED="/media/rsefer/Backup")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mounted partitions", result.stderr)
        self.assertUntouched()

    def test_refuses_a_disk_that_is_too_small(self):
        result = self.clone(STUB_SIZE="26000000000")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("too small", result.stderr)
        self.assertUntouched()

    def test_refuses_to_run_as_root(self):
        result = self.clone(STUB_UID="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not root", result.stderr)
        self.assertUntouched()

    def test_failed_copy_unmounts_and_restarts_the_stack(self):
        self.prepare_target()
        result = self.clone(STUB_RSYNC_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"umount {self.mnt}", self.calls)
        self.assertIn("systemctl start docker", self.calls)
        self.assertIn("docker compose up -d", self.calls)
        self.assertIn("root=PARTUUID=7f028941-02",
                      (self.mnt / "boot" / "firmware" / "cmdline.txt").read_text())

    def test_unexpected_boot_config_fails_and_restarts_the_stack(self):
        self.prepare_target()
        (self.mnt / "boot" / "firmware" / "cmdline.txt").write_text(
            "console=tty1 root=UUID=1234 rootwait\n")
        result = self.clone()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("would not boot", result.stderr)
        self.assertNotIn("raspi-config", result.stdout)
        self.assertIn("docker compose up -d", self.calls)


if __name__ == "__main__":
    unittest.main()
