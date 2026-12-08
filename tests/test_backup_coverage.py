"""Every named volume is either backed up and restorable, or deliberately exempt.

Adding an application means editing `backup.sh`, `restore.sh` and the Compose files
by hand. Forgetting the backup is silent: nothing fails until the data is needed.
These tests read the files as text, so they need neither Docker nor PyYAML.
"""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]

# Volumes that hold nothing worth restoring. Each needs a reason; the last test
# fails when an entry no longer matches a declared volume, so this list cannot rot.
EXEMPT = {
    "caddy_config": "Caddy's autosaved config; rebuilt from the Caddyfile on start",
    "beszel_socket": "Unix socket shared by the hub and its local agent",
    "karakeep_meili": "Meilisearch index; derived data, rebuilt from Admin > Reindex",
    "status_data": "mounted read-only by the status agent; holds no data of its own",
}


def declared_volumes(path):
    """Names under the file's top-level `volumes:` key."""
    names, inside = set(), False
    for line in path.read_text().splitlines():
        if re.match(r"^volumes:\s*$", line):
            inside = True
        elif inside and re.match(r"^\S", line):
            inside = False
        elif inside and (match := re.match(r"^  ([A-Za-z0-9_.-]+):", line)):
            names.add(match.group(1))
    return names


def compose_files():
    return sorted([*ROOT.glob("docker-compose.*.yml"), *ROOT.glob("services/*/compose.yaml"),
                   ROOT / "compose.single.yml"])


class BackupCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.declared = set()
        for path in compose_files():
            cls.declared |= declared_volumes(path)
        # A volume is archived either through archive_mount or, for Beszel's pruned
        # copy, a bespoke `docker run -v centcom_<name>:/source:ro`. The Compose
        # project is centcom, so volumes are named centcom_<name>. A bare mention
        # does not count: backup.sh also writes status_data without archiving it.
        backup = (ROOT / "scripts/backup.sh").read_text()
        cls.backed_up = (set(re.findall(r"^\s*archive_mount\s+\S+\s+centcom_([a-z0-9_]+)", backup, re.M))
                         | set(re.findall(r"-v centcom_([a-z0-9_]+):/source", backup)))
        restore = (ROOT / "scripts/restore.sh").read_text()
        cls.restorable = set()
        for case in re.findall(r"^\t([a-z0-9_|]+)\)\n\t\tTARGET=\"centcom_\$NAME\"", restore, re.M):
            cls.restorable |= set(case.split("|"))

    def test_the_files_were_parsed(self):
        # A guard against the patterns above silently matching nothing.
        self.assertIn("vaultwarden_data", self.declared)
        self.assertIn("vaultwarden_data", self.backed_up)
        self.assertIn("vaultwarden_data", self.restorable)

    def test_every_named_volume_is_backed_up_or_exempt(self):
        missing = sorted(self.declared - self.backed_up - set(EXEMPT))
        self.assertEqual(missing, [], (
            f"{missing} are declared but neither archived by scripts/backup.sh nor listed in "
            "EXEMPT with a reason. Add an archive_mount (see docs/registry.md, Adding an application)."))

    def test_every_backed_up_volume_can_be_restored(self):
        missing = sorted((self.declared & self.backed_up) - self.restorable)
        self.assertEqual(missing, [], (
            f"{missing} are archived by scripts/backup.sh but scripts/restore.sh has no "
            "case for them, so restore.sh would refuse the archive."))

    def test_nothing_is_backed_up_and_exempt(self):
        self.assertEqual(sorted(self.backed_up & set(EXEMPT)), [])

    def test_exemptions_and_backups_name_volumes_that_exist(self):
        self.assertEqual(sorted(set(EXEMPT) - self.declared), [],
                         "stale EXEMPT entries: the volume is no longer declared")
        self.assertEqual(sorted(self.backed_up - self.declared), [],
                         "backup.sh archives a volume no Compose file declares")


if __name__ == "__main__":
    unittest.main()
