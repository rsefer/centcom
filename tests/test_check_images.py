import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-images.py"
spec = importlib.util.spec_from_file_location("check_images", SCRIPT)
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)

OUTPUT = """image|postgres:17-alpine|postgres@sha256:old,|sha256:new
image|henrygd/beszel:latest|henrygd/beszel@sha256:same,|sha256:same
image|centcom/caddy-route53:local||
image|ghcr.io/usefulsoftwareco/executor-selfhost:2.0.0-beta.80|ghcr.io/x@sha256:e,|sha256:e
image|vaultwarden/server:1.37.5|vaultwarden/server@sha256:v,|
"""

EXECUTOR = [
    {"tag_name": "executor@2.0.0-beta.94", "prerelease": True},
    {"tag_name": "executor@2.0.0-beta.93", "prerelease": True},
    {"tag_name": "executor@1.6.11", "prerelease": False},
]
VAULTWARDEN = [{"tag_name": "1.37.5", "prerelease": False}]


class CheckImagesTests(unittest.TestCase):
    def test_parse_reads_digests_and_skips_noise(self):
        parsed = images.parse(OUTPUT + "error|oops\nnonsense\n")
        self.assertEqual(parsed["images"]["postgres:17-alpine"],
                         {"local": {"sha256:old"}, "remote": "sha256:new"})
        self.assertEqual(parsed["images"]["centcom/caddy-route53:local"],
                         {"local": set(), "remote": ""})
        self.assertEqual(parsed["errors"], ["oops"])

    def test_split_ref_and_pinned_version(self):
        self.assertEqual(images.split_ref("localhost:5000/app"), ("localhost:5000/app", ""))
        self.assertEqual(images.split_ref("ghcr.io/a/b:v1.2.3"), ("ghcr.io/a/b", "v1.2.3"))
        self.assertEqual(images.pinned_version("getmeili/meilisearch:v1.60.2"),
                         ("getmeili/meilisearch", "1.60.2"))
        self.assertEqual(images.pinned_version("ghcr.io/usefulsoftwareco/executor-selfhost:2.0.0-beta.94"),
                         ("ghcr.io/usefulsoftwareco/executor-selfhost", "2.0.0-beta.94"))
        self.assertEqual(images.pinned_version("pihole/pihole:latest"), ("pihole/pihole", None))

    def test_latest_release_skips_drafts_prereleases_and_other_tags(self):
        releases = [{"tag_name": "desktop-v0.17.1"}, {"tag_name": "v0.20.0", "draft": True},
                    {"tag_name": "v0.20.0-rc.1", "prerelease": True},
                    {"tag_name": "v0.19.0"}]
        self.assertEqual(images.latest_release(releases, r"^v(\d.*)$", False), "0.19.0")
        self.assertEqual(images.latest_release(releases, r"^v(\d.*)$", True), "0.20.0-rc.1")
        self.assertIsNone(images.latest_release(releases, r"^nothing(.+)$", False))

    def test_floating_tag_with_a_newer_build_is_reported_per_host(self):
        reports = {"southcom": images.parse(OUTPUT)}
        builds, behind, unchecked = images.analyze(reports, {})
        self.assertEqual(builds, ["southcom: postgres:17-alpine has a newer build in its registry"])
        self.assertEqual(behind, [])

    def test_locally_built_images_have_no_registry_check(self):
        reports = {"southcom": images.parse(
            "image|centcom/caddy-route53:local|centcom/caddy-route53@sha256:self,|\n"
            "image|centcom-doop:v0.19.0|centcom-doop@sha256:self,|\n")}
        doop = {"doop-design/doop": [{"tag_name": "desktop-v0.17.1"}, {"tag_name": "v0.19.0"}]}
        self.assertEqual(images.analyze(reports, doop), ([], [], []))

    def test_pinned_version_behind_upstream(self):
        reports = {"southcom": images.parse(OUTPUT)}
        releases = {"usefulsoftwareco/executor": EXECUTOR, "dani-garcia/vaultwarden": VAULTWARDEN}
        _, behind, unchecked = images.analyze(reports, releases)
        self.assertEqual(behind, ["ghcr.io/usefulsoftwareco/executor-selfhost: pinned "
                                  "2.0.0-beta.80, upstream has 2.0.0-beta.94 "
                                  "(github.com/usefulsoftwareco/executor/releases)"])
        self.assertEqual(unchecked, ["southcom: vaultwarden/server:1.37.5 (registry did not answer)"])

    def test_current_pinned_version_is_not_reported(self):
        reports = {"southcom": images.parse("image|vaultwarden/server:1.37.5|a@sha256:v,|sha256:v\n")}
        self.assertEqual(images.analyze(reports, {"dani-garcia/vaultwarden": VAULTWARDEN}),
                         ([], [], []))

    def test_pinned_version_is_reported_once_across_hosts(self):
        line = "image|ghcr.io/usefulsoftwareco/executor-selfhost:2.0.0-beta.80||\n"
        reports = {"a": images.parse(line), "b": images.parse(line)}
        _, behind, _ = images.analyze(reports, {"usefulsoftwareco/executor": EXECUTOR})
        self.assertEqual(len(behind), 1)

    def test_unavailable_github_and_unreachable_host_are_not_problems(self):
        line = "image|ghcr.io/usefulsoftwareco/executor-selfhost:2.0.0-beta.80||\n"
        reports = {"a": images.parse(line), "b": {"unreachable": "timed out"}}
        builds, behind, unchecked = images.analyze(reports, {"usefulsoftwareco/executor": None})
        self.assertEqual((builds, behind), ([], []))
        self.assertEqual(len(unchecked), 2)
        self.assertTrue(any("unreachable" in u for u in unchecked))

    def test_every_pinned_image_in_use_is_tracked_or_floating(self):
        # Guards UPSTREAM against drifting from the Compose files: each name it
        # lists must still be used by some service.
        text = "".join(p.read_text() for p in
                       (SCRIPT.parents[1] / "services").glob("*/compose.yaml"))
        text += (SCRIPT.parents[1] / "docker-compose.northcom.yml").read_text()
        for name in images.UPSTREAM:
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
