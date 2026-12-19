import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bump-image.py"
spec = importlib.util.spec_from_file_location("bump_image", SCRIPT)
bump = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bump)

VAULTWARDEN = """services:
  vaultwarden:
    image: vaultwarden/server:1.37.5  # pinned
    restart: unless-stopped
"""
EXECUTOR = "services:\n  executor:\n    image: ghcr.io/usefulsoftwareco/executor-selfhost:${EXECUTOR_VERSION:-2.0.0-beta.94}\n"
MEILI = "services:\n  search:\n    image: getmeili/meilisearch:v1.60.2\n"
FLOATING = "services:\n  rss:\n    image: freshrss/freshrss:latest\n  db:\n    image: postgres:17-alpine\n"


class BumpImageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, text in (("vaultwarden", VAULTWARDEN), ("executor", EXECUTOR), ("karakeep", MEILI),
                           ("rss", FLOATING)):
            (self.root / "services" / name).mkdir(parents=True)
            (self.root / "services" / name / "compose.yaml").write_text(text)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "applications.md").write_text("Pinned to `1.37.5`.\nOther text.\n")
        patch = mock.patch.object(bump, "ROOT", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bump.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def text(self, name):
        return (self.root / "services" / name / "compose.yaml").read_text()

    def test_bumps_a_literal_tag_and_keeps_the_rest_of_the_line(self):
        code, out, _ = self.run_main("vaultwarden/server", "--to", "1.38.0")
        self.assertEqual(code, 0)
        self.assertEqual(self.text("vaultwarden"), VAULTWARDEN.replace("1.37.5", "1.38.0"))
        self.assertIn("services/vaultwarden/compose.yaml:3", out)
        self.assertIn("Still mentions 1.37.5: docs/applications.md:1", out)
        self.assertIn("Nothing was deployed", out)

    def test_dry_run_changes_nothing(self):
        code, out, _ = self.run_main("vaultwarden/server", "--to", "1.38.0", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(self.text("vaultwarden"), VAULTWARDEN)
        self.assertIn("Would change", out)
        self.assertNotIn("Nothing was deployed", out)

    def test_edits_the_default_of_an_env_tag_and_warns_about_overrides(self):
        code, out, _ = self.run_main("ghcr.io/usefulsoftwareco/executor-selfhost", "--to", "2.0.0-beta.95")
        self.assertEqual(code, 0)
        self.assertIn("${EXECUTOR_VERSION:-2.0.0-beta.95}", self.text("executor"))
        self.assertIn("EXECUTOR_VERSION keeps that value", out)

    def test_keeps_a_v_prefix_whether_or_not_the_target_has_one(self):
        self.run_main("getmeili/meilisearch", "--to", "1.61.0")
        self.assertIn("meilisearch:v1.61.0", self.text("karakeep"))
        self.run_main("getmeili/meilisearch", "--to", "v1.62.0")
        self.assertIn("meilisearch:v1.62.0", self.text("karakeep"))

    def test_defaults_to_the_newest_upstream_release(self):
        releases = [{"tag_name": "1.39.0"}, {"tag_name": "1.38.0"}]
        with mock.patch.object(bump.images, "fetch_releases", return_value=releases) as fetch:
            code, out, _ = self.run_main("vaultwarden/server")
        self.assertEqual(code, 0)
        fetch.assert_called_once_with("dani-garcia/vaultwarden")
        self.assertIn("vaultwarden/server:1.39.0", self.text("vaultwarden"))
        self.assertIn("github.com/dani-garcia/vaultwarden/releases", out)

    def test_already_current_changes_nothing(self):
        code, out, _ = self.run_main("vaultwarden/server", "--to", "v1.37.5")
        self.assertEqual(code, 0)
        self.assertIn("already at 1.37.5", out)
        self.assertEqual(self.text("vaultwarden"), VAULTWARDEN)

    def test_refuses_floating_unknown_and_postgres_images(self):
        for image, message in (("freshrss/freshrss", "floating tag latest"),
                               ("nobody/nothing", "No Compose file pins"),
                               ("postgres", "dump and restore")):
            code, _, err = self.run_main(image, "--to", "9")
            self.assertEqual(code, 1, image)
            self.assertIn(message, err)
        self.assertEqual(self.text("rss"), FLOATING)

    def test_without_to_an_image_outside_upstream_or_an_unreachable_github_fails(self):
        (self.root / "services" / "other").mkdir()
        (self.root / "services" / "other" / "compose.yaml").write_text("services:\n  a:\n    image: acme/app:1.2.3\n")
        code, _, err = self.run_main("acme/app")
        self.assertEqual(code, 1)
        self.assertIn("pass --to", err)
        with mock.patch.object(bump.images, "fetch_releases", side_effect=OSError("offline")):
            code, _, err = self.run_main("vaultwarden/server")
        self.assertEqual(code, 1)
        self.assertIn("offline", err)
        self.assertEqual(self.text("vaultwarden"), VAULTWARDEN)

    def test_every_upstream_image_is_bumpable_in_the_real_compose_files(self):
        real = SCRIPT.parents[1]
        for name in bump.images.UPSTREAM:
            if name.startswith("centcom/"):
                continue
            pins = bump.find_pins(name, real)
            self.assertTrue(pins, name)
            self.assertTrue(all(bump.images.VERSION.search(pin[3]) for pin in pins), name)


if __name__ == "__main__":
    unittest.main()
