import http.server
import importlib.util
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sync_beszel_monitors",
                                              ROOT / "scripts" / "sync-beszel-monitors.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

CONFIG = {
    "hosts": ["north", "south"],
    "proxy": {"primary": "north", "standby": "south"},
    "services": {
        "pihole": {"container": "pihole:80", "path": "/admin/",
                   "placement": [{"host": "north"}, {"host": "south", "port": 18085}]},
        "rss": {"container": "rss:80", "placement": [{"host": "south", "port": 18084}]},
        "quiet": {"container": "quiet:80", "monitor": False},
    },
}
VALUES = {"VPN_DOMAIN": "example.com", "TAILSCALE_IP_NORTH": "100.1.1.1",
          "TAILSCALE_IP_SOUTH": "100.1.1.2"}


class FakePocketBase(http.server.BaseHTTPRequestHandler):
    """Just enough of the hub: login, systems, and the network_monitors collection."""
    monitors = []
    created = []
    password = "right"

    def log_message(self, *args):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/auth-with-password"):
            if body["password"] == self.password:
                return self.reply(200, {"token": "tok", "record": {"id": "me"}})
            return self.reply(400, {"message": "Failed to authenticate."})
        if self.headers.get("Authorization") != "tok":
            return self.reply(401, {})
        self.created.append(body)
        self.reply(200, {"id": "new"})

    def do_GET(self):
        if self.headers.get("Authorization") != "tok":
            return self.reply(401, {})
        if "/collections/systems/" in self.path:
            return self.reply(200, {"totalPages": 1, "items": [
                {"id": "sys-south", "name": "south", "host": "/beszel_socket/beszel.sock"},
                {"id": "sys-north", "name": "north", "host": "100.1.1.1"}]})
        self.reply(200, {"totalPages": 1, "items": self.monitors})


class BeszelMonitorTests(unittest.TestCase):
    def setUp(self):
        FakePocketBase.monitors = []
        FakePocketBase.created = []
        self.server = http.server.HTTPServer(("127.0.0.1", 0), FakePocketBase)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.lines = []

    def run_sync(self, system="south", dry_run=False, password="right"):
        hub = sync.Hub(self.url, "me@example.com", password)
        return sync.sync(CONFIG, VALUES, hub, system, dry_run, out=self.lines.append)

    def test_only_hosts_missing_from_the_hub_are_added(self):
        config = {**CONFIG, "hosts": ["north", "south", "east", "west", "renamed", "noip"]}
        values = {**VALUES, "TAILSCALE_IP_EAST": "100.1.1.3", "TAILSCALE_IP_WEST": "100.1.1.4",
                  "TAILSCALE_IP_RENAMED": "100.1.1.1"}
        hub = sync.Hub(self.url, "me@example.com", "right")
        hosts = ["north", "south", "west", "renamed", "noip"]
        self.assertEqual(sync.sync_systems(config, values, hub, "south", hosts,
                                           dry_run=True, out=self.lines.append), 1)
        self.assertEqual(FakePocketBase.created, [])
        sync.sync_systems(config, values, hub, "south", hosts, out=self.lines.append)
        self.assertEqual(FakePocketBase.created,
                         [{"name": "west", "host": "100.1.1.4", "port": "45876", "users": ["me"]}])

    def test_every_host_with_an_agent_is_found(self):
        config = sync.registry.load()
        self.assertEqual(sync.agent_hosts(config), ["northcom", "southcom", "eastcom", "westcom"])

    def test_desired_monitors_follow_the_registry(self):
        wanted = sync.desired(CONFIG, VALUES)
        self.assertEqual(wanted, [
            ("http", "https://example.com", 0, 60),
            ("http", "https://pihole.example.com/admin/", 0, 60),
            ("http", "https://rss.example.com", 0, 60),
            ("tcp", "100.1.1.1", 53, 30),
            ("tcp", "100.1.1.2", 53, 30),
        ])

    def test_creates_every_missing_monitor_on_the_named_system(self):
        self.assertEqual(self.run_sync(), 5)
        self.assertEqual({m["system"] for m in FakePocketBase.created}, {"sys-south"})
        by_target = {m["target"]: m for m in FakePocketBase.created}
        self.assertEqual(by_target["https://rss.example.com"],
                         {"system": "sys-south", "protocol": "http",
                          "target": "https://rss.example.com", "interval": 60, "enabled": True})
        self.assertEqual(by_target["100.1.1.1"]["port"], 53)
        self.assertEqual(by_target["100.1.1.1"]["interval"], 30)
        self.assertNotIn("https://quiet.example.com", by_target)

    def test_existing_monitors_are_never_recreated_or_changed(self):
        FakePocketBase.monitors = [
            # Trailing slash and a hand-edited interval still count as present.
            {"system": "sys-south", "protocol": "http", "target": "https://example.com/", "port": 0},
            {"system": "sys-south", "protocol": "http", "target": "https://rss.example.com", "port": 0},
            {"system": "sys-south", "protocol": "tcp", "target": "100.1.1.1", "port": 53},
            # Same target on another system does not satisfy this system.
            {"system": "sys-north", "protocol": "http", "target": "https://pihole.example.com/admin/", "port": 0},
        ]
        self.assertEqual(self.run_sync(), 2)
        self.assertEqual({m["target"] for m in FakePocketBase.created},
                         {"https://pihole.example.com/admin/", "100.1.1.2"})
        FakePocketBase.monitors += [{"system": "sys-south", "protocol": "http",
                                     "target": "https://pihole.example.com/admin/", "port": 0},
                                    {"system": "sys-south", "protocol": "tcp", "target": "100.1.1.2", "port": 53}]
        FakePocketBase.created = []
        self.assertEqual(self.run_sync(), 0)
        self.assertEqual(FakePocketBase.created, [])
        self.assertIn("already cover", self.lines[-1])

    def test_dry_run_reports_without_creating(self):
        self.assertEqual(self.run_sync(dry_run=True), 5)
        self.assertEqual(FakePocketBase.created, [])
        self.assertTrue(all(line.startswith("Would create") for line in self.lines))

    def test_unknown_system_lists_the_ones_that_exist(self):
        with self.assertRaisesRegex(RuntimeError, "no Beszel system named 'west'.*north, south"):
            self.run_sync(system="west")
        self.assertEqual(FakePocketBase.created, [])

    def test_bad_login_is_reported(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
            self.run_sync(password="wrong")

    def test_main_skips_quietly_without_credentials(self):
        with patch.object(sync, "settings", return_value=dict(VALUES)):
            with patch.object(sync.Hub, "__init__", side_effect=AssertionError("contacted the hub")):
                self.assertEqual(sync.main([]), 0)

    def test_main_reports_a_failure_with_exit_status_1(self):
        values = dict(VALUES, BESZEL_HUB_EMAIL="me@example.com", BESZEL_HUB_PASSWORD="wrong",
                      BESZEL_HUB_URL=self.url, BESZEL_MONITOR_SYSTEM="south")
        with patch.object(sync, "settings", return_value=values), \
                patch.object(sync.registry, "load", return_value=CONFIG), \
                patch.object(sync, "agent_hosts", return_value=CONFIG["hosts"]):
            self.assertEqual(sync.main([]), 1)
            values["BESZEL_HUB_PASSWORD"] = "right"
            self.assertEqual(sync.main(["--dry-run"]), 0)
        self.assertEqual(FakePocketBase.created, [])


class RegistryMonitorKeyTests(unittest.TestCase):
    def test_monitor_must_be_a_boolean(self):
        config = {"hosts": ["a"], "proxy": {"primary": "a", "standby": "a"},
                  "status": {"port": 1, "container": "s:1"},
                  "services": {"x": {"tailnet": "x", "monitor": "no"}}}
        with self.assertRaisesRegex(ValueError, "monitor must be true or false"):
            sync.registry.validate(config)


if __name__ == "__main__":
    unittest.main()
