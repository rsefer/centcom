import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dns-failover.py"
spec = importlib.util.spec_from_file_location("dns_failover", SCRIPT)
failover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(failover)

N, E = "100.1.1.1", "100.2.2.2"


def config(addresses, override=True):
    return {"nameservers": [{"address": a, "useWithExitNode": True} for a in addresses],
            "preferences": {"overrideLocalDNS": override, "magicDNS": True}}


class Observe(unittest.TestCase):
    def test_down_needs_consecutive_failures_and_up_needs_fewer(self):
        state = {}
        self.assertIsNone(failover.observe(state, "n", True, 3, 2))
        self.assertIsNone(failover.observe(state, "n", False, 3, 2))
        self.assertIsNone(failover.observe(state, "n", False, 3, 2))
        self.assertIsNone(failover.observe(state, "n", True, 3, 2))  # blip resets
        self.assertEqual(state["n"]["streak"], 0)
        for _ in range(2):
            self.assertIsNone(failover.observe(state, "n", False, 3, 2))
        self.assertEqual(failover.observe(state, "n", False, 3, 2), "down")
        self.assertIsNone(failover.observe(state, "n", True, 3, 2))
        self.assertEqual(failover.observe(state, "n", True, 3, 2), "up")


class Plan(unittest.TestCase):
    def test_steady_state_changes_nothing(self):
        self.assertEqual(failover.plan(config([N, E]), [N, E], {N: True, E: True}), (None, []))

    def test_removes_down_host_and_keeps_override(self):
        new, changes = failover.plan(config([N, E]), [N, E], {N: True, E: False})
        self.assertEqual([ns["address"] for ns in new["nameservers"]], [N])
        self.assertTrue(new["preferences"]["overrideLocalDNS"])
        self.assertEqual(len(changes), 1)

    def test_readds_in_placement_order(self):
        new, _ = failover.plan(config([E]), [N, E], {N: True, E: True})
        self.assertEqual([ns["address"] for ns in new["nameservers"]], [N, E])

    def test_all_down_disables_override_and_keeps_list(self):
        new, _ = failover.plan(config([N]), [N, E], {N: False, E: False})
        self.assertEqual([ns["address"] for ns in new["nameservers"]], [N])
        self.assertFalse(new["preferences"]["overrideLocalDNS"])

    def test_recovery_enables_override_again(self):
        new, _ = failover.plan(config([N], override=False), [N, E], {N: False, E: True})
        self.assertEqual([ns["address"] for ns in new["nameservers"]], [E])
        self.assertTrue(new["preferences"]["overrideLocalDNS"])

    def test_unmanaged_nameservers_are_kept_and_other_fields_preserved(self):
        dns = config(["9.9.9.9", N, E])
        dns["splitDNS"] = {"x.test": ["1.1.1.1"]}
        new, _ = failover.plan(dns, [N, E], {N: False, E: True})
        self.assertEqual([ns["address"] for ns in new["nameservers"]], [E, "9.9.9.9"])
        self.assertEqual(new["splitDNS"], dns["splitDNS"])

    def test_hold_override_keeps_it_off_but_still_updates_nameservers(self):
        new, changes = failover.plan(config([N, E], override=False), [N, E], {N: True, E: False}, hold_override=True)
        self.assertEqual([ns["address"] for ns in new["nameservers"]], [N])
        self.assertFalse(new["preferences"]["overrideLocalDNS"])
        self.assertEqual(len(changes), 1)
        self.assertEqual(failover.plan(config([N, E], override=False), [N, E], {N: True, E: True},
                                       hold_override=True), (None, []))


class ManualHold(unittest.TestCase):
    NOW, HOURS = 1_000_000.0, 6

    def hold(self, state, override, healthy=True, now=None):
        return failover.manual_hold(state, config([N], override=override), healthy, now or self.NOW, self.HOURS)

    def test_hand_made_off_is_held_for_the_window_then_released(self):
        state = {}
        hold, note = self.hold(state, False)
        self.assertTrue(hold)
        self.assertIn("turned OFF by hand", note)
        self.assertEqual(state["manual_off_until"], self.NOW + 6 * 3600)
        self.assertEqual(self.hold(state, False, now=self.NOW + 3600), (True, None))
        self.assertEqual(self.hold(state, False, now=self.NOW + 6 * 3600), (False, None))
        # Still released on the next run if turning it back on failed.
        self.assertEqual(self.hold(state, False, now=self.NOW + 6 * 3600 + 60), (False, None))
        self.assertEqual(self.hold(state, True), (False, None))
        self.assertNotIn("manual_off_until", state)

    def test_override_seen_on_forgets_that_the_script_turned_it_off(self):
        state = {"script_disabled": True}
        self.hold(state, True)
        self.assertNotIn("script_disabled", state)
        self.assertTrue(self.hold(state, False)[0])  # the next OFF was made by hand

    def test_off_set_by_the_script_is_not_held(self):
        state = {"script_disabled": True}
        self.assertEqual(self.hold(state, False), (False, None))
        self.assertNotIn("manual_off_until", state)

    def test_off_with_no_healthy_pihole_is_not_held(self):
        self.assertEqual(self.hold({}, False, healthy=False), (False, None))

    def test_turning_it_back_on_clears_the_hold(self):
        state = {"manual_off_until": self.NOW + 100}
        self.assertEqual(self.hold(state, True), (False, None))
        self.assertNotIn("manual_off_until", state)


class MainSurvivesNetworkErrors(unittest.TestCase):
    """A TLS handshake timeout to the Tailscale API once crashed the run and lost its state."""

    def run_main(self, directory, error):
        import contextlib, io, unittest.mock as mock
        env = {"STATE_DIRECTORY": directory}
        (Path(directory) / ".env").write_text("")  # main() reads the host's .env from ROOT
        with mock.patch.dict("os.environ", env), \
                mock.patch.object(failover, "ROOT", Path(directory)), \
                mock.patch.object(failover.policy, "settings", return_value={}), \
                mock.patch.object(failover.sync, "pihole_addresses", return_value=[("northcom", N)]), \
                mock.patch.object(failover, "probe", return_value=True), \
                mock.patch.object(failover, "local_tailscale_running", return_value=True), \
                mock.patch.object(failover, "dns_api", side_effect=error), \
                mock.patch.object(failover.proxy_failover, "enabled", return_value=False), \
                mock.patch("sys.argv", ["dns-failover.py"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            return failover.main(), out.getvalue()

    def test_url_error_is_counted_not_raised_and_state_is_saved(self):
        import json, tempfile, urllib.error
        with tempfile.TemporaryDirectory() as directory:
            for error in (urllib.error.URLError("handshake timed out"), TimeoutError("timed out")):
                code, out = self.run_main(directory, error)
                self.assertEqual(code, 0)
                self.assertIn("Tailscale API problem", out)
            state = json.loads((Path(directory) / "state.json").read_text())
            self.assertEqual(state["api_failures"], 2)
            self.assertIn("northcom", state["hosts"])

    def test_a_lost_response_to_turning_override_off_is_remembered(self):
        import json, tempfile, unittest.mock as mock
        live = {"nameservers": [{"address": N}], "preferences": {"overrideLocalDNS": True}}
        post = mock.Mock(side_effect=TimeoutError("no response"))
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(failover, "tailscale_settings", return_value={}), \
             mock.patch.object(failover, "plan", return_value=(
                 {"preferences": {"overrideLocalDNS": False}}, ["override off"])):
            self.run_main(directory, lambda config: (lambda: live, post))
            state = json.loads((Path(directory) / "state.json").read_text())
        self.assertTrue(state["script_disabled"])

    def test_a_truncated_state_file_is_replaced_instead_of_crashing_every_run(self):
        import json, tempfile, urllib.error
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "state.json").write_text('{"hosts": {"north')  # a power cut mid-write
            code, out = self.run_main(directory, urllib.error.URLError("timed out"))
            self.assertEqual(code, 0)
            self.assertIn("unreadable", out)
            state = json.loads((Path(directory) / "state.json").read_text())
            self.assertIn("northcom", state["hosts"])
            self.assertFalse((Path(directory) / "state.tmp").exists())

    def test_an_email_that_fails_to_send_is_retried(self):
        import json, tempfile, urllib.error, unittest.mock as mock
        error = urllib.error.URLError("timed out")
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(failover.alerts, "configured", return_value=True):
            with mock.patch.object(failover, "send_email", return_value=False):
                for _ in range(failover.API_FAILURES_BEFORE_ALERT):
                    self.run_main(directory, error)
            state = Path(directory) / "state.json"
            self.assertEqual(len(json.loads(state.read_text())["unsent"]), 1)
            with mock.patch.object(failover, "send_email", return_value=True) as send:
                self.run_main(directory, error)
            self.assertIn("could not be reconciled", send.call_args.args[2])
            self.assertIn("delayed", send.call_args.args[1])
            self.assertNotIn("unsent", json.loads(state.read_text()))


if __name__ == "__main__":
    unittest.main()
