"""Every named volume is either backed up and restorable, or deliberately exempt.

Applications declare their backups under `backup` in services.toml; Pi-hole, Beszel and
Caddy have bespoke code in `backup.sh` and `restore.sh`. Forgetting a backup is silent:
nothing fails until the data is needed. These tests read the files as text, so they need
neither Docker nor PyYAML.
"""
import importlib.util
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("services", ROOT / "scripts" / "services.py")
services = importlib.util.module_from_spec(spec)
spec.loader.exec_module(services)

# Volumes that hold nothing worth restoring. Each needs a reason; the last test
# fails when an entry no longer matches a declared volume, so this list cannot rot.
EXEMPT = {
    "caddy_config": "Caddy's autosaved config; rebuilt from the Caddyfile on start",
    "beszel_socket": "Unix socket shared by the hub and its local agent",
    "karakeep_meili": "Meilisearch index; derived data, rebuilt from Admin > Reindex",
    "status_data": "mounted read-only by the status agent; holds no data of its own",
    "brain_home": "clones of repositories that live on GitHub, deploy keys and two logins; "
                  "all are redone in a few minutes",
    "dev_home": "scratch clones and the Claude login for the dev container; code lives in git "
                "(push work to a branch), and signing in again takes a minute",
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
    return sorted([*ROOT.glob("docker-compose.*.yml"), *ROOT.glob("services/*/compose.yaml")])


class BackupCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.declared = set()
        for path in compose_files():
            cls.declared |= declared_volumes(path)
        cls.config = services.load()
        cls.registry = set(services.backup_volumes(cls.config))
        # Bespoke backups: archived through archive_mount or, for Beszel's pruned copy,
        # `docker run -v centcom_<name>:/source:ro`. The Compose project is centcom, so
        # volumes are named centcom_<name>. A bare mention does not count: backup.sh
        # also writes status_data without archiving it.
        backup = (ROOT / "scripts/backup.sh").read_text()
        cls.bespoke = (set(re.findall(r"^\s*archive_mount\s+\S+\s+centcom_([a-z0-9_]+)", backup, re.M))
                       | set(re.findall(r"-v centcom_([a-z0-9_]+):/source", backup)))
        cls.backed_up = cls.registry | cls.bespoke
        restore = (ROOT / "scripts/restore.sh").read_text()
        cls.bespoke_restorable = set()
        for case in re.findall(r"^\t([a-z0-9_|]+)\)\n\t\tTARGET=\"centcom_\$NAME\"", restore, re.M):
            cls.bespoke_restorable |= set(case.split("|"))
        cls.restorable = cls.registry | cls.bespoke_restorable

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

    def test_registry_backups_name_real_compose_services(self):
        # A misspelt service makes backup.sh skip the backup without any error.
        defined = set()
        for path in ROOT.glob("services/*/compose.yaml"):
            defined |= set(re.findall(r"(?m)^  ([a-z0-9][a-z0-9-]*):\n", path.read_text()))
        for backup in services.backups(self.config):
            for name in backup["services"]:
                self.assertIn(name, defined, f"backup names Compose service {name}, which no services/*/compose.yaml defines")

    def test_registry_and_bespoke_backups_do_not_overlap(self):
        self.assertEqual(sorted(self.registry & self.bespoke), [],
                         "archived by both services.toml and a hand-written block in backup.sh")

    def test_bespoke_restore_cases_are_not_also_in_the_registry(self):
        self.assertEqual(sorted(self.registry & self.bespoke_restorable), [])

    def test_nothing_is_backed_up_and_exempt(self):
        self.assertEqual(sorted(self.backed_up & set(EXEMPT)), [])

    def test_exemptions_and_backups_name_volumes_that_exist(self):
        self.assertEqual(sorted(set(EXEMPT) - self.declared), [],
                         "stale EXEMPT entries: the volume is no longer declared")
        self.assertEqual(sorted(self.backed_up - self.declared), [],
                         "backup.sh archives a volume no Compose file declares")


if __name__ == "__main__":
    unittest.main()
