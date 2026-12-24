"""scripts/dev-latest.py looks up the latest Claude Code and Rex for the dev image build.

Its output is evaluated by reload.sh, so what it prints must never carry anything but a
validated version. The network is replaced by a fake throughout.
"""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dev_latest", ROOT / "scripts" / "dev-latest.py")
dev_latest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev_latest)

COMMIT = "fd6318a2a8b1aeb29f554dc25d55aaaa8febbdb0"


def fake_registry(claude="2.1.360", commit=COMMIT, t3="0.1.17", openclaw="2026.9.1"):
    def get(url):
        if url == dev_latest.NPM_URL:
            return json.dumps({"name": "@anthropic-ai/claude-code", "version": claude})
        if url == dev_latest.REX_URL:
            return json.dumps({"version": "1.0.1", "commit": commit, "artifacts": []})
        if url == dev_latest.T3_URL:
            return json.dumps({"name": "t3", "version": t3})
        if url == dev_latest.OPENCLAW_URL:
            return json.dumps({"name": "openclaw", "version": openclaw})
        raise AssertionError(f"unexpected URL {url}")
    return get


def offline(url):
    raise OSError("network is down")


class DevLatestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.cache = self.dir / "cache.env"
        self.env = self.dir / ".env"

    def resolve(self, get, **kwargs):
        return dev_latest.resolve(get, cache_path=self.cache, env_path=self.env, **kwargs)

    def test_looks_up_both_and_remembers_them(self):
        found, warnings = self.resolve(fake_registry())
        self.assertEqual(found, {"DEV_CLAUDE_CODE_VERSION": "2.1.360", "DEV_REX_RELEASE": COMMIT,
                                 "DEV_T3_VERSION": "0.1.17", "DEV_OPENCLAW_VERSION": "2026.9.1"})
        self.assertEqual(warnings, [])
        self.assertIn("DEV_CLAUDE_CODE_VERSION=2.1.360", self.cache.read_text())

    def test_falls_back_to_the_last_lookup_when_offline(self):
        self.resolve(fake_registry())
        found, warnings = self.resolve(offline)
        self.assertEqual(found, {"DEV_CLAUDE_CODE_VERSION": "2.1.360", "DEV_REX_RELEASE": COMMIT,
                                 "DEV_T3_VERSION": "0.1.17", "DEV_OPENCLAW_VERSION": "2026.9.1"})
        self.assertTrue(any("last known" in w for w in warnings))

    def test_one_failing_source_does_not_lose_the_other(self):
        self.resolve(fake_registry(claude="2.1.300"))

        def half(url):
            if url == dev_latest.REX_URL:
                raise OSError("rex is down")
            return fake_registry(claude="2.1.361")(url)
        found, _ = self.resolve(half)
        self.assertEqual(found["DEV_CLAUDE_CODE_VERSION"], "2.1.361")
        self.assertEqual(found["DEV_REX_RELEASE"], COMMIT)

    def test_offline_with_nothing_remembered_finds_nothing(self):
        found, warnings = self.resolve(offline)
        self.assertEqual(found, {})
        self.assertEqual(len(warnings), 4)

    def test_cached_only_never_touches_the_network(self):
        self.resolve(fake_registry())
        found, _ = self.resolve(offline, cached_only=True)
        self.assertEqual(found["DEV_CLAUDE_CODE_VERSION"], "2.1.360")

    def test_a_pin_in_env_wins_for_claude_code_only(self):
        self.env.write_text('DEV_CLAUDE_CODE_VERSION="2.1.353"\n')
        found, _ = self.resolve(fake_registry())
        self.assertNotIn("DEV_CLAUDE_CODE_VERSION", found)
        self.assertEqual(found["DEV_REX_RELEASE"], COMMIT)
        self.env.write_text("DEV_CLAUDE_CODE_VERSION=\n")  # blank is no pin
        found, _ = self.resolve(fake_registry())
        self.assertIn("DEV_CLAUDE_CODE_VERSION", found)

    def test_rejects_values_that_could_run_when_evaluated(self):
        for bad in ("2.1.360; rm -rf ~", "$(id)", "2.1", "latest", "", "2.1.360\nexport X=1"):
            with self.subTest(version=bad):
                with self.assertRaises(ValueError):
                    dev_latest.parse_claude(json.dumps({"version": bad}))
        for bad in ("abc", COMMIT + "; id", COMMIT[:-1], COMMIT.upper(), 5):
            with self.subTest(commit=bad):
                with self.assertRaises((ValueError, TypeError)):
                    dev_latest.parse_rex(json.dumps({"commit": bad}))

    def test_openclaw_rereleases_are_accepted_and_nothing_else_after_the_version(self):
        self.assertEqual(dev_latest.parse_openclaw('{"version": "2026.9.1-2"}'), "2026.9.1-2")
        for bad in ("2026.9.1-beta.1", "2026.9.1; id", "latest"):
            with self.subTest(version=bad), self.assertRaises(ValueError):
                dev_latest.parse_openclaw(json.dumps({"version": bad}))

    def test_a_poisoned_cache_is_ignored(self):
        self.cache.write_text("DEV_CLAUDE_CODE_VERSION=1.0.0; id\nDEV_REX_RELEASE=nope\n")
        found, _ = self.resolve(offline, cached_only=True)
        self.assertEqual(found, {})

    def test_output_is_only_export_lines(self):
        found, _ = self.resolve(fake_registry())
        for name, value in found.items():
            self.assertRegex(f"export {name}={value}", r"^export DEV_[A-Z0-9_]+=[0-9a-f.-]+$")


if __name__ == "__main__":
    unittest.main()
