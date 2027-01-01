import contextlib
import datetime
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest import mock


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
# The route53 release matching the pin in the Caddy Dockerfile.
ROUTE53 = [{"tag_name": "v" + images.dockerfile_pins(["centcom/caddy-route53:local"])[0][1]}]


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
        doop = {"doop-design/doop": [{"tag_name": "desktop-v0.17.1"}, {"tag_name": "v0.19.0"}],
                "caddy-dns/route53": ROUTE53}
        self.assertEqual(images.analyze(reports, doop), ([], [], []))

    def test_pinned_version_behind_upstream(self):
        reports = {"southcom": images.parse(OUTPUT)}
        releases = {"usefulsoftwareco/executor": EXECUTOR, "dani-garcia/vaultwarden": VAULTWARDEN,
                    "caddy-dns/route53": ROUTE53}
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

    def test_a_digest_pinned_tag_says_the_digest_needs_editing(self):
        reports = {"a": images.parse("image|x/golink:main@sha256:old|x/golink@sha256:old,|sha256:new\n")}
        builds, _, _ = images.analyze(reports, {})
        self.assertEqual(builds, ["a: x/golink:main has a newer build in its registry "
                                  "(pinned by digest: edit it)"])

    def test_versions_pinned_in_dockerfiles_are_checked(self):
        line = "image|centcom-openclaw:local||\nimage|centcom-hermes:local||\nimage|centcom/caddy-route53:local||\n"
        releases = {repo: [{"tag_name": "v9999.1.1"}] for _, _, _, _, repo, _ in images.PINS}
        _, behind, unchecked = images.analyze({"a": images.parse(line)}, releases)
        self.assertEqual(unchecked, [])
        self.assertEqual([line.split(":")[0] for line in behind],
                         ["openclaw", "claude-code (OpenClaw)", "hermes", "claude-code (Hermes)", "caddy-dns/route53"])
        self.assertTrue(all("upstream has 9999.1.1" in line for line in behind))

    def test_every_pinned_image_in_use_is_tracked_or_floating(self):
        # Guards UPSTREAM against drifting from the Compose files: each name it
        # lists must still be used by some service.
        text = "".join(p.read_text() for p in
                       (SCRIPT.parents[1] / "services").glob("*/compose.yaml"))
        text += (SCRIPT.parents[1] / "docker-compose.northcom.yml").read_text()
        for name in images.UPSTREAM:
            self.assertIn(name, text)

    def test_render_lists_only_non_empty_sections(self):
        text = images.render(3, 1, ["a: x has a newer build in its registry"], [], [])
        self.assertIn("Checked 3 images on 1 host(s).", text)
        self.assertIn("Newer build of the same tag (make deploy pulls it):\n  - a: x has", text)
        self.assertNotIn("Newer upstream release", text)
        self.assertNotIn("up to date", text)
        self.assertIn("Everything is up to date.", images.render(1, 1, [], [], []))
        self.assertIn("Nothing is known to be behind.", images.render(1, 1, [], [], ["a: down"]))


class DigestTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 21, 14, tzinfo=datetime.timezone.utc)

    def result(self, behind, time="2026-12-21T13:00:00Z"):
        return {"time": time, "checked": 3, "behind": behind}

    def test_one_line_per_image_names_every_host(self):
        line = "pihole/pihole:latest has a newer build in its registry"
        count, text = images.digest({"northcom": self.result([line]), "southcom": self.result([]),
                                     "eastcom": self.result([line])}, self.NOW)
        self.assertEqual(count, 1)
        self.assertEqual(text.count(line), 1)
        self.assertIn(f"{line} [northcom, eastcom]", text)

    def test_hosts_without_a_current_result_are_listed(self):
        count, text = images.digest({"northcom": "status agent unreachable (timed out)",
                                     "southcom": self.result(["x"], "2026-12-14T13:00:00Z"),
                                     "eastcom": {"time": None}}, self.NOW)
        self.assertEqual(count, 0)
        self.assertIn("northcom: status agent unreachable", text)
        self.assertIn("southcom: last checked 2026-12-14", text)
        self.assertIn("eastcom: no image check is recorded", text)


class LocalEmailTests(unittest.TestCase):
    def run_main(self, argv, report, sent=True):
        alerts = mock.Mock()
        alerts.send_email.return_value = sent
        alerts.settings.return_value = {"DNS_ALERT_TO": "me@example.com"}
        real_load = images.load_script
        self.publish = mock.Mock()
        with mock.patch.object(images, "collect_local", return_value=report), \
                mock.patch.object(images, "publish_status", self.publish), \
                mock.patch.object(images, "fetch_releases", return_value=EXECUTOR), \
                mock.patch.object(images, "load_script",
                                  side_effect=lambda n, f: alerts if n == "alerts" else real_load(n, f)), \
                mock.patch.object(images.socket, "gethostname", return_value="southcom.local"), \
                contextlib.redirect_stdout(io.StringIO()):
            return images.main(["check-images.py"] + argv), alerts

    def test_emails_the_behind_list_and_exits_zero(self):
        code, alerts = self.run_main(["--local", "--email"], images.parse(OUTPUT))
        self.assertEqual(code, 0)
        subject, body = alerts.send_email.call_args.args[1:]
        self.assertEqual(subject, "centcom: 2 image(s) behind on southcom")
        self.assertIn("postgres:17-alpine has a newer build", body)
        self.assertIn("pinned 2.0.0-beta.80, upstream has 2.0.0-beta.94", body)
        self.assertIn("Nothing was changed", body)
        self.assertIn("make bump IMAGE=", body)

    def test_local_run_publishes_the_result_for_live_status(self):
        self.run_main(["--local"], images.parse(OUTPUT))
        count, builds, behind, _ = self.publish.call_args.args
        self.assertEqual(count, 5)
        self.assertEqual(len(builds), 1)
        self.assertEqual(len(behind), 1)

    def test_an_unreachable_docker_publishes_nothing(self):
        self.run_main(["--local"], {"unreachable": "docker down"})
        self.publish.assert_not_called()

    def test_published_lines_drop_the_host_and_the_link(self):
        with mock.patch.object(images.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0)
            images.publish_status(
                3, ["southcom: postgres:17-alpine has a newer build in its registry"],
                ["vaultwarden/server: pinned 1.37.5, upstream has 1.38.0 (github.com/dani-garcia/vaultwarden/releases)"])
        record = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(record["checked"], 3)
        self.assertEqual(record["behind"], ["postgres:17-alpine has a newer build in its registry",
                                            "vaultwarden/server: pinned 1.37.5, upstream has 1.38.0"])
        self.assertRegex(record["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_nothing_behind_sends_nothing(self):
        report = images.parse("image|henrygd/beszel:latest|b@sha256:s,|sha256:s\n")
        code, alerts = self.run_main(["--local", "--email"], report)
        self.assertEqual(code, 0)
        alerts.send_email.assert_not_called()

    def test_failed_email_exits_nonzero(self):
        code, _ = self.run_main(["--local", "--email"], images.parse(OUTPUT), sent=False)
        self.assertEqual(code, 1)

    def test_without_email_flag_behind_exits_one_and_sends_nothing(self):
        code, alerts = self.run_main(["--local"], images.parse(OUTPUT))
        self.assertEqual(code, 1)
        alerts.send_email.assert_not_called()

    def test_local_rejects_a_host(self):
        code, _ = self.run_main(["--local", "northcom"], images.parse(OUTPUT))
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
