import datetime
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "alert-watch.py"
spec = importlib.util.spec_from_file_location("alert_watch", SCRIPT)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)

NOW = datetime.datetime(2026, 11, 27, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
HOUR = 3600


def stamp(hours_ago):
    moment = datetime.datetime.fromtimestamp(NOW - hours_ago * HOUR, datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class Track(unittest.TestCase):
    def test_start_needs_confirmation_then_is_quiet_until_a_reminder(self):
        state = {}
        self.assertIsNone(watch.track(state, "k", True, NOW, confirm=3, remind=HOUR))
        self.assertIsNone(watch.track(state, "k", True, NOW, confirm=3, remind=HOUR))
        self.assertEqual(watch.track(state, "k", True, NOW, confirm=3, remind=HOUR), "start")
        watch.acknowledge(state, "k", "start", NOW)
        self.assertIsNone(watch.track(state, "k", True, NOW + 60, confirm=3, remind=HOUR))
        self.assertEqual(watch.track(state, "k", True, NOW + HOUR, confirm=3, remind=HOUR), "remind")

    def test_a_blip_resets_the_streak(self):
        state = {}
        for active in (True, True, False, True, True):
            self.assertIsNone(watch.track(state, "k", active, NOW, confirm=3))
        self.assertEqual(watch.track(state, "k", True, NOW, confirm=3), "start")

    def test_unsent_start_is_retried_until_acknowledged(self):
        state = {}
        self.assertEqual(watch.track(state, "k", True, NOW), "start")
        self.assertEqual(watch.track(state, "k", True, NOW + 300), "start")
        watch.acknowledge(state, "k", "start", NOW + 300)
        self.assertIsNone(watch.track(state, "k", True, NOW + 600))

    def test_end_is_sent_once_and_only_after_a_start_was_sent(self):
        state = {}
        self.assertIsNone(watch.track(state, "quiet", False, NOW))
        watch.track(state, "k", True, NOW)
        self.assertIsNone(watch.track(state, "k", False, NOW))  # start never sent
        watch.track(state, "k", True, NOW)
        watch.acknowledge(state, "k", "start", NOW)
        self.assertEqual(watch.track(state, "k", False, NOW), "end")
        self.assertEqual(watch.track(state, "k", False, NOW), "end")  # retried
        watch.acknowledge(state, "k", "end", NOW)
        self.assertIsNone(watch.track(state, "k", False, NOW))


class LocalChecks(unittest.TestCase):
    def test_backup_age_threshold_matches_the_dashboard(self):
        self.assertFalse(watch.backup_overdue(stamp(47), NOW, NOW, "h")[0])
        overdue, detail = watch.backup_overdue(stamp(49), NOW, NOW, "northcom")
        self.assertTrue(overdue)
        self.assertIn("northcom", detail)
        self.assertIn("49 hours ago", detail)

    def test_missing_or_invalid_marker_waits_for_the_watcher_to_age(self):
        for marker in (None, "garbage"):
            self.assertFalse(watch.backup_overdue(marker, NOW, NOW - 47 * HOUR, "h")[0])
            self.assertTrue(watch.backup_overdue(marker, NOW, NOW - 49 * HOUR, "h")[0])

    def test_only_the_latest_selfheal_event_counts(self):
        suppressed = "2026-11-27 11:00:00 reboot suppressed: 3 consecutive attempts"
        active, detail = watch.selfheal_attention(["a", "b", suppressed], "southcom")
        self.assertTrue(active)
        self.assertIn(suppressed, detail)
        self.assertEqual(watch.selfheal_attention([suppressed, "later event"], "h"), (False, ""))
        self.assertEqual(watch.selfheal_attention([], "h"), (False, ""))

    def test_local_rows_read_the_marker_and_event_log(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".last-success").write_text(stamp(60) + "\n")
            events = root / "events.log"
            events.write_text("2026-11-27 11:00:00 reboot suppressed: needs manual attention\n")
            rows = {r["key"]: r for r in watch.local_rows(
                {"BACKUP_ROOT": temp}, {}, NOW, "northcom", selfheal_path=events)}
            self.assertTrue(rows["backup"]["active"])
            self.assertTrue(rows["selfheal"]["active"])
            rows = {r["key"] for r in watch.local_rows(
                {"BACKUP_ROOT": temp}, {}, NOW, "northcom", selfheal_path=root / "absent", disk_paths=[])}
            self.assertEqual(rows, {"backup", "restore-drill"})


class DiskRows(unittest.TestCase):
    @staticmethod
    def usage(percent):
        return lambda path: (1000 * 10**6, percent * 10 * 10**6, (100 - percent) * 10 * 10**6)

    def rows(self, percent, tracked=None, paths=None):
        with tempfile.TemporaryDirectory() as temp:
            paths = [Path(temp)] if paths is None else paths
            return watch.disk_rows(paths, tracked or {}, "southcom", usage=self.usage(percent))

    def test_a_disk_is_flagged_at_85_percent_and_not_below(self):
        self.assertTrue(self.rows(85)[0]["active"])
        self.assertFalse(self.rows(84)[0]["active"])
        detail = self.rows(91)[0]["detail"]
        self.assertIn("91% full", detail)
        self.assertIn("southcom", detail)

    def test_an_active_alert_clears_only_below_80_percent(self):
        with tempfile.TemporaryDirectory() as temp:
            key, paths = f"disk:{temp}", [Path(temp)]
            tracked = {key: {"active": True}}
            self.assertTrue(self.rows(82, tracked, paths)[0]["active"])
            self.assertFalse(self.rows(79, tracked, paths)[0]["active"])
            self.assertFalse(self.rows(82, {}, paths)[0]["active"])

    def test_paths_on_one_filesystem_are_one_row_and_missing_paths_are_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "a").mkdir()
            (Path(temp) / "b").mkdir()
            paths = [Path(temp) / "a", Path(temp) / "b", Path(temp) / "absent"]
            rows = watch.disk_rows(paths, {}, "h", usage=self.usage(90))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["detail"].count(temp), 2)

    def test_the_alert_needs_three_runs_before_it_emails(self):
        state, row = {}, self.rows(95)[0]
        kinds = [watch.track(state, row["key"], row["active"], NOW, row["confirm"], row["remind"])
                 for _ in range(3)]
        self.assertEqual(kinds, [None, None, "start"])

    def test_local_rows_include_the_backup_disk(self):
        with tempfile.TemporaryDirectory() as temp:
            rows = watch.local_rows({"BACKUP_ROOT": temp}, {}, NOW, "northcom",
                                    selfheal_path=Path(temp) / "absent")
        self.assertTrue(any(r["key"].startswith("disk:") for r in rows))


class DrillRow(unittest.TestCase):
    def marker(self, ok_days_ago):
        return json.dumps({"ok": False, "ok_time": stamp(ok_days_ago * 24)})

    def test_a_pass_within_45_days_is_fine_and_an_older_one_is_overdue(self):
        self.assertFalse(watch.drill_overdue(self.marker(30), NOW, NOW, "southcom")[0])
        overdue, detail = watch.drill_overdue(self.marker(46), NOW, NOW, "southcom")
        self.assertTrue(overdue)
        self.assertIn("46 days ago", detail)

    def test_a_failed_drill_does_not_reset_the_clock(self):
        text = json.dumps({"ok": False, "time": stamp(1), "ok_time": stamp(50 * 24)})
        self.assertTrue(watch.drill_overdue(text, NOW, NOW, "southcom")[0])

    def test_never_run_is_flagged_once_the_watcher_is_old_enough(self):
        self.assertFalse(watch.drill_overdue(None, NOW, NOW - 10 * 86400, "southcom")[0])
        self.assertTrue(watch.drill_overdue(None, NOW, NOW - 46 * 86400, "southcom")[0])
        self.assertTrue(watch.drill_overdue("not json", NOW, NOW - 46 * 86400, "southcom")[0])
        self.assertTrue(watch.drill_overdue("{}", NOW, NOW - 46 * 86400, "southcom")[0])


class FailoverRow(unittest.TestCase):
    def row(self, directory, age_minutes=None, first_seen_minutes=0):
        if age_minutes is not None:
            heartbeat = Path(directory) / "state.json"
            heartbeat.touch()
            os.utime(heartbeat, (NOW - age_minutes * 60, NOW - age_minutes * 60))
        return watch.failover_row(Path(directory), NOW, NOW - first_seen_minutes * 60, "southcom")

    def test_not_installed_means_no_row(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertIsNone(watch.failover_row(Path(temp) / "absent", NOW, NOW, "southcom"))

    def test_a_recent_heartbeat_is_quiet_and_a_stale_one_alerts(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(self.row(temp, age_minutes=2)["active"])
            row = self.row(temp, age_minutes=30)
            self.assertTrue(row["active"])
            self.assertIn("30 minutes", row["detail"])

    def test_no_heartbeat_yet_alerts_only_once_the_watcher_has_waited_the_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(self.row(temp, first_seen_minutes=5)["active"])
            self.assertTrue(self.row(temp, first_seen_minutes=15)["active"])


class VaultwardenRow(unittest.TestCase):
    def rows(self, marker_hours, vault=True):
        with tempfile.TemporaryDirectory() as temp:
            if marker_hours is not None:
                (Path(temp) / "vaultwarden").mkdir()
                (Path(temp) / "vaultwarden" / ".last-success").write_text(stamp(marker_hours) + "\n")
            return {r["key"]: r for r in watch.local_rows(
                {"BACKUP_ROOT": temp}, {}, NOW, "southcom", selfheal_path=Path(temp) / "absent", vault=vault)}

    def test_only_checked_when_vaultwarden_backups_are_configured_here(self):
        self.assertNotIn("vaultwarden-backup", self.rows(100, vault=False))

    def test_overdue_after_48_hours(self):
        row = self.rows(60)["vaultwarden-backup"]
        self.assertTrue(row["active"])
        self.assertIn("The encrypted Vaultwarden backup is overdue", row["detail"])
        self.assertFalse(self.rows(5)["vaultwarden-backup"]["active"])

    def test_never_run_is_flagged_once_the_watcher_is_old_enough(self):
        row = self.rows(None)["vaultwarden-backup"]
        self.assertFalse(row["active"])  # first_seen is now
        self.assertIn("No successful Vaultwarden backup", row["detail"])


class OffsiteRow(unittest.TestCase):
    ENV = {"BACKUP_S3_BUCKET": "bucket", "BACKUP_S3_PREFIX": "pre"}

    def name(self, hours_ago):
        moment = datetime.datetime.fromtimestamp(NOW - hours_ago * HOUR).astimezone()
        return moment.strftime("%Y%m%d-%H%M%S")

    def row(self, lister, state=None, env=None, now=NOW):
        return watch.offsite_row(self.ENV if env is None else env,
                                 {} if state is None else state, now, "southcom", lister)

    def test_not_checked_without_a_bucket(self):
        self.assertIsNone(self.row(lambda *a: self.fail("listed"), env={}))

    def test_current_backup_in_the_bucket_is_fine(self):
        self.assertFalse(self.row(lambda *a: self.name(5))["active"])

    def test_old_newest_backup_is_flagged_with_where_it_looked(self):
        row = self.row(lambda *a: self.name(60))
        self.assertTrue(row["active"])
        self.assertIn("s3://bucket/pre/", row["detail"])
        self.assertIn("overdue", row["detail"])

    def test_unlistable_bucket_is_retried_every_run_and_waits_for_three_runs(self):
        state = {}

        def broken(*args):
            raise OSError("AccessDenied")

        row = self.row(broken, state)
        self.assertTrue(row["active"])
        self.assertEqual(row["confirm"], 3)
        self.assertIn("AccessDenied", row["detail"])
        self.assertNotIn("checked", state.get("offsite", {}))

    def test_listing_is_cached_for_six_hours_and_keeps_aging(self):
        state, calls = {}, []

        def lister(*args):
            calls.append(1)
            return self.name(40)

        self.assertFalse(self.row(lister, state)["active"])
        self.assertFalse(self.row(lister, state, now=NOW + 5 * HOUR)["active"])
        self.assertEqual(len(calls), 1)
        # Eleven hours on the same cached answer is over the limit; it relists first.
        self.assertTrue(self.row(lambda *a: self.name(40), state, now=NOW + 11 * HOUR)["active"])

    def test_listing_parses_the_newest_backup_directory(self):
        done = mock.Mock(returncode=0, stderr="", stdout=(
            "                           PRE 20261201-031501/\n"
            "                           PRE 20261203-031502/\n"
            "2026-12-03 03:20:00        120 stray.txt\n"))
        with mock.patch.object(watch.subprocess, "run", return_value=done) as run:
            self.assertEqual(watch.list_offsite(self.ENV, "southcom"), "20261203-031502")
        self.assertIn("s3://bucket/pre/southcom/", run.call_args.args[0])

    def test_listing_failure_raises_the_last_line_of_the_error(self):
        done = mock.Mock(returncode=1, stdout="", stderr="noise\nAn error occurred (AccessDenied)\n")
        with mock.patch.object(watch.subprocess, "run", return_value=done):
            with self.assertRaisesRegex(OSError, "AccessDenied"):
                watch.list_offsite(self.ENV, "southcom")

    def test_local_rows_include_it_only_with_a_bucket(self):
        with tempfile.TemporaryDirectory() as temp:
            common = dict(selfheal_path=Path(temp) / "absent", offsite_lister=lambda *a: self.name(1))
            with_bucket = {r["key"] for r in watch.local_rows(
                {"BACKUP_ROOT": temp, **self.ENV}, {}, NOW, "southcom", **common)}
            without = {r["key"] for r in watch.local_rows(
                {"BACKUP_ROOT": temp}, {}, NOW, "southcom", **common)}
        self.assertIn("offsite-backup", with_bucket)
        self.assertNotIn("offsite-backup", without)


class Probes(unittest.TestCase):
    CONFIG = {"hosts": ["northcom", "southcom", "eastcom"], "status": {"port": 18086},
              "proxy": {"primary": "northcom", "standby": "southcom"},
              "services": {"pihole": {"placement": [{"host": "northcom"}, {"host": "eastcom"}]}}}

    def test_probe_host_is_the_first_without_a_pihole_unless_pinned(self):
        self.assertEqual(watch.probe_host_name(self.CONFIG, {}), "southcom")
        self.assertEqual(watch.probe_host_name(self.CONFIG, {"DNS_FAILOVER_HOST": "eastcom"}), "eastcom")

    def test_the_watcher_is_the_last_other_host_and_checks_only_the_probe_host(self):
        self.assertEqual(watch.watcher_host_name(self.CONFIG, {}), "eastcom")
        self.assertEqual(watch.watcher_host_name(self.CONFIG, {"DNS_FAILOVER_HOST": "eastcom"}), "southcom")
        values = {"VPN_DOMAIN": "example.test", "TAILSCALE_IP_NORTHCOM": "100.1.1.1",
                  "TAILSCALE_IP_SOUTHCOM": "100.1.1.2", "TAILSCALE_IP_EASTCOM": "100.1.1.3"}
        config = dict(self.CONFIG, services={
            **self.CONFIG["services"], "rss": {"dashboard": "tools", "title": "RSS", "icon": "i"}})
        with mock.patch.object(watch, "probe_agent", return_value="refused") as agent, \
             mock.patch.object(watch, "probe_app") as app:
            rows = watch.probe_checks(config, values, "eastcom", only=["southcom"])
        app.assert_not_called()
        agent.assert_called_once_with("100.1.1.2", 18086)
        self.assertEqual([r["key"] for r in rows], ["host:southcom"])
        self.assertIn("also runs DNS and proxy failover", rows[0]["detail"])
        self.assertIn("eastcom is the only one watching", rows[0]["detail"])

    def test_with_four_hosts_the_last_one_watches(self):
        config = dict(self.CONFIG, hosts=[*self.CONFIG["hosts"], "westcom"])
        self.assertEqual(watch.watcher_host_name(config, {}), "westcom")

    def test_probe_rows_report_each_host_and_application(self):
        config = dict(self.CONFIG, services={
            "pihole": self.CONFIG["services"]["pihole"],
            "rss": {"dashboard": "tools", "title": "RSS", "icon": "i"},
            "ha": {"dashboard": "tools", "path": "/x", "title": "HA", "icon": "i"},
            "hidden": {}})
        values = {"VPN_DOMAIN": "example.test", "TAILSCALE_IP_NORTHCOM": "100.1.1.1",
                  "TAILSCALE_IP_SOUTHCOM": "100.1.1.2"}
        with mock.patch.object(watch, "probe_agent",
                               side_effect=lambda ip, port: "refused" if ip == "100.1.1.2" else None), \
             mock.patch.object(watch, "probe_app",
                               side_effect=lambda url: "HTTP 502" if "ha." in url else None):
            rows = {r["key"]: r for r in watch.probe_checks(config, values, "southcom")}
        self.assertEqual(set(rows), {"host:northcom", "host:southcom", "app:rss", "app:ha"})
        self.assertTrue(rows["host:southcom"]["active"])
        self.assertIn("100.1.1.2:18086", rows["host:southcom"]["detail"])
        self.assertTrue(rows["app:ha"]["active"])
        self.assertIn("https://ha.example.test/x", rows["app:ha"]["detail"])
        self.assertFalse(rows["app:rss"]["active"])
        self.assertEqual(rows["app:rss"]["confirm"], 3)


class ContainerRows(unittest.TestCase):
    NOW = 1_800_000_000

    def active(self, state="running", health="", restarts=0, age=3600):
        started = datetime.datetime.fromtimestamp(self.NOW - age, datetime.timezone.utc)
        container = ("app", state, health, restarts, started.strftime("%Y-%m-%dT%H:%M:%S.123456789Z"))
        row, = watch.container_rows([container], "southcom", self.NOW)
        return row["active"]

    def test_restarting_unhealthy_and_crash_looping_containers_alert(self):
        self.assertTrue(self.active(state="restarting"))
        self.assertTrue(self.active(health="unhealthy"))
        self.assertTrue(self.active(health="starting"))
        self.assertTrue(self.active(restarts=4, age=60))

    def test_healthy_stopped_and_long_recovered_containers_do_not(self):
        self.assertFalse(self.active(health="healthy"))
        self.assertFalse(self.active())
        self.assertFalse(self.active(state="exited"))
        self.assertFalse(self.active(restarts=4, age=3600))


class SshRows(unittest.TestCase):
    CONFIG = {"ssh": {"westcom": [{"name": "dev", "label": "Dev", "port": 18092}]}}

    def test_only_the_host_running_it_probes_and_a_failure_is_reported(self):
        values = {"TAILSCALE_IP_WESTCOM": "100.0.0.4"}
        up, = watch.ssh_rows(self.CONFIG, values, "westcom", probe=lambda *args: None)
        down, = watch.ssh_rows(self.CONFIG, values, "westcom", probe=lambda *args: "timed out")
        self.assertEqual((up["active"], down["active"], down["confirm"]), (False, True, watch.PROBE_CONFIRM))
        self.assertIn("100.0.0.4:18092", down["detail"])
        self.assertEqual(watch.ssh_rows(self.CONFIG, values, "southcom"), [])


class FirewallRows(unittest.TestCase):
    CONFIG = {"ssh": {"westcom": [{"name": "dev"}]},
              "services": {"openclaw": {"placement": [{"host": "southcom"}]}}}

    def test_hosts_running_agents_are_checked(self):
        up, = watch.firewall_rows(self.CONFIG, "westcom", check=lambda: None)
        down, = watch.firewall_rows(self.CONFIG, "southcom", check=lambda: "not active")
        self.assertEqual((up["active"], down["active"]), (False, True))
        self.assertIn("not active", down["detail"])
        self.assertEqual(watch.firewall_rows(self.CONFIG, "eastcom", check=self.fail), [])


class Heartbeat(unittest.TestCase):
    def test_requests_the_url_only_when_set_and_never_logs_it(self):
        with mock.patch.object(watch.urllib.request, "urlopen") as urlopen:
            watch.heartbeat(None)
            urlopen.assert_not_called()
            watch.heartbeat("https://hc.example/secret")
            urlopen.assert_called_once_with("https://hc.example/secret", timeout=10)
        with mock.patch.object(watch.urllib.request, "urlopen", side_effect=OSError("secret")), \
             mock.patch.object(watch, "log") as log:
            watch.heartbeat("https://hc.example/secret")
        log.assert_called_once_with("heartbeat failed: OSError")


class RootDisk(unittest.TestCase):
    CONFIG = {"root_disk": {"southcom": "sd"}, "status": {"port": 18086}}

    def rows(self, **probe):
        with mock.patch.object(watch.registry, "host_ip", return_value="100.0.0.1"), \
                mock.patch.object(watch, "probe_root_disk", **probe):
            return watch.root_disk_rows(self.CONFIG, {}, only=["southcom"])

    def test_only_the_listed_disk_is_accepted(self):
        for disk, active in (("sda2", False), ("mmcblk0p2", True), (None, True)):
            with self.subTest(disk=disk):
                self.assertEqual(self.rows(return_value=disk)[0]["active"], active)

    def test_a_host_that_cannot_be_asked_has_no_row(self):
        self.assertEqual(self.rows(side_effect=OSError("refused")), [])


class StandbyProxy(unittest.TestCase):
    CONFIG = Probes.CONFIG
    VALUES = {"VPN_DOMAIN": "example.test", "TAILSCALE_IP_NORTHCOM": "100.1.1.1",
              "TAILSCALE_IP_SOUTHCOM": "100.1.1.2"}

    def rows(self, error, days, primary_days=None):
        """primary_days defaults to days; the standby is probed first, then the primary."""
        both = [days, days if primary_days is None else primary_days]
        with mock.patch.object(watch, "probe_standby", return_value=error) as probe, \
             mock.patch.object(watch, "cert_days_left", side_effect=both) as cert:
            rows = {r["key"]: r for r in watch.standby_rows(self.CONFIG, self.VALUES, NOW)}
        probe.assert_called_once_with("example.test", "100.1.1.2")
        self.assertEqual([call.args[1] for call in cert.call_args_list], ["100.1.1.2", "100.1.1.1"])
        return rows

    def test_healthy_standby_raises_nothing(self):
        rows = self.rows(None, 60)
        self.assertEqual(set(rows), {"standby:proxy", "standby:cert", "primary:cert"})
        self.assertFalse(any(row["active"] for row in rows.values()))

    def test_failing_checks_are_reported_with_the_script_output(self):
        row = self.rows("dashboard: connection or TLS failure", 60)["standby:proxy"]
        self.assertTrue(row["active"])
        self.assertIn("TLS failure", row["detail"])
        self.assertIn("southcom (100.1.1.2)", row["detail"])

    def test_certificate_under_14_days_alerts_but_an_unreadable_one_does_not(self):
        self.assertTrue(self.rows(None, 13.2)["standby:cert"]["active"])
        self.assertIn("13 days", self.rows(None, 13.2)["standby:cert"]["detail"])
        rows = self.rows("tls", None)
        # No row at all, so an alert already raised is not reported as recovered.
        self.assertEqual(set(rows), {"standby:proxy"})

    def test_each_proxys_certificate_alerts_on_its_own(self):
        rows = self.rows(None, 60, primary_days=9.4)
        self.assertTrue(rows["primary:cert"]["active"])
        self.assertIn("primary proxy northcom", rows["primary:cert"]["detail"])
        self.assertIn("9 days", rows["primary:cert"]["detail"])
        self.assertFalse(rows["standby:cert"]["active"])

    def test_an_unknown_primary_address_skips_only_its_certificate(self):
        values = {k: v for k, v in self.VALUES.items() if k != "TAILSCALE_IP_NORTHCOM"}
        with mock.patch.object(watch, "probe_standby", return_value=None), \
             mock.patch.object(watch, "cert_days_left", return_value=60):
            rows = {r["key"] for r in watch.standby_rows(self.CONFIG, values, NOW)}
        self.assertEqual(rows, {"standby:proxy", "standby:cert"})

    def test_nothing_without_a_domain_or_the_standby_address(self):
        self.assertEqual(watch.standby_rows(self.CONFIG, {"VPN_DOMAIN": "example.test"}, NOW), [])
        self.assertEqual(watch.standby_rows(self.CONFIG, {"TAILSCALE_IP_SOUTHCOM": "100.1.1.2"}, NOW), [])

    def test_probe_standby_reports_the_script_failure_lines(self):
        failed = mock.Mock(returncode=1, stderr="a: down\nb: down\n")
        with mock.patch.object(watch.subprocess, "run", return_value=failed):
            self.assertEqual(watch.probe_standby("example.test", "100.1.1.2"), "a: down; b: down")
        with mock.patch.object(watch.subprocess, "run", return_value=mock.Mock(returncode=0, stderr="")):
            self.assertIsNone(watch.probe_standby("example.test", "100.1.1.2"))
        with mock.patch.object(watch.subprocess, "run", side_effect=watch.subprocess.TimeoutExpired("sh", 1)):
            self.assertIn("timed out", watch.probe_standby("example.test", "100.1.1.2"))


class Compose(unittest.TestCase):
    def test_subject_lists_problems_and_recoveries(self):
        due = [("a", "start", "backup overdue", "Backups are overdue."),
               ("b", "end", "rss down", "rss is reachable again.")]
        subject, body = watch.compose("southcom", due)
        self.assertEqual(subject, "[centcom] southcom: backup overdue; recovered: rss down")
        self.assertIn("* Backups are overdue.", body)
        self.assertIn("* rss is reachable again.", body)


class Main(unittest.TestCase):
    def run_main(self, temp, argv=(), configured=True, sent=True):
        env = {"BACKUP_ROOT": temp, "DNS_ALERT_FROM": "a@x", "DNS_ALERT_TO": "b@x",
               "SMTP_HOST": "smtp.test"} if configured else {"BACKUP_ROOT": temp}
        patches = [mock.patch.dict(os.environ, {"CENTCOM_ALERT_STATE": str(Path(temp) / "state")}),
                   mock.patch.object(watch.alerts, "settings", return_value=env),
                   mock.patch.object(watch.socket, "gethostname", return_value="northcom.local"),
                   mock.patch.object(watch, "SELFHEAL_EVENTS", Path(temp) / "absent"),
                   mock.patch.object(watch.registry, "load", side_effect=OSError("no services.toml")),
                   mock.patch.object(watch, "log"),
                   mock.patch.object(watch.alerts, "send_email", return_value=sent)]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6] as send:
            with mock.patch.object(watch.datetime, "datetime", wraps=datetime.datetime) as clock:
                clock.now.return_value = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc)
                self.assertEqual(watch.main(list(argv)), 0)
        return send

    def test_overdue_backup_emails_once_and_failed_sends_are_retried(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / ".last-success").write_text(stamp(72) + "\n")
            self.assertEqual(self.run_main(temp, sent=False).call_count, 1)
            self.assertEqual(self.run_main(temp, sent=True).call_count, 1)  # retried
            send = self.run_main(temp)
            send.assert_not_called()  # acknowledged
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / ".last-success").write_text(stamp(72) + "\n")
            send = self.run_main(temp)
            subject = send.call_args.args[1]
            self.assertEqual(subject, "[centcom] northcom: backup overdue")

    def test_the_watcher_host_emails_when_the_probe_host_goes_quiet(self):
        config = dict(Probes.CONFIG)
        env = {"VPN_DOMAIN": "example.test", "TAILSCALE_IP_SOUTHCOM": "100.1.1.2"}
        with tempfile.TemporaryDirectory() as temp:
            sent = []
            with mock.patch.dict(os.environ, {"CENTCOM_ALERT_STATE": str(Path(temp) / "state")}), \
                 mock.patch.object(watch.alerts, "settings", return_value=dict(env, BACKUP_ROOT=temp,
                                   DNS_ALERT_FROM="a@x", DNS_ALERT_TO="b@x", SMTP_HOST="smtp.test")), \
                 mock.patch.object(watch.socket, "gethostname", return_value="eastcom"), \
                 mock.patch.object(watch, "SELFHEAL_EVENTS", Path(temp) / "absent"), \
                 mock.patch.object(watch.registry, "load", return_value=config), \
                 mock.patch.object(watch, "probe_agent", return_value="timed out"), \
                 mock.patch.object(watch, "log"), \
                 mock.patch.object(watch.alerts, "send_email",
                                   side_effect=lambda *a: sent.append(a) or True):
                for _ in range(watch.PROBE_CONFIRM):
                    watch.main([])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1], "[centcom] eastcom: southcom unreachable")

    def test_a_run_that_finds_the_previous_one_still_going_does_nothing(self):
        import fcntl
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / ".last-success").write_text(stamp(72) + "\n")
            state = Path(temp) / "state"
            state.mkdir()
            with (state / "lock").open("w") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                self.run_main(temp).assert_not_called()
            self.assertFalse((state / "state.json").exists())
            self.assertEqual(self.run_main(temp).call_count, 1)  # the lock was released

    def test_unconfigured_smtp_does_not_nag(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / ".last-success").write_text(stamp(72) + "\n")
            self.assertEqual(self.run_main(temp, configured=False, sent=False).call_count, 1)
            self.run_main(temp, configured=False, sent=False).assert_not_called()

    def test_dry_run_sends_nothing_and_saves_no_state(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / ".last-success").write_text(stamp(72) + "\n")
            self.run_main(temp, ["--dry-run"]).assert_not_called()
            self.assertFalse((Path(temp) / "state").exists())

    def test_recovery_emails_after_the_backup_is_current(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / ".last-success"
            marker.write_text(stamp(72) + "\n")
            self.run_main(temp)
            marker.write_text(stamp(1) + "\n")
            send = self.run_main(temp)
            self.assertEqual(send.call_args.args[1], "[centcom] northcom: recovered: backup overdue")
            state = json.loads((Path(temp) / "state" / "state.json").read_text())
            self.assertIsNone(state["checks"]["backup"]["alerted"])


if __name__ == "__main__":
    unittest.main()
