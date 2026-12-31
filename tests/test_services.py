import copy
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "services.py"
spec = importlib.util.spec_from_file_location("centcom_services", SCRIPT)
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)

SAMPLE = {
    "hosts": ["a", "b"],
    "proxy": {"primary": "a", "standby": "b"},
    "status": {"port": 9000, "container": "status:80"},
    "services": {
        "app": {"title": "App", "icon": "app.svg", "dashboard": "tools", "path": "/x/",
                "container": "app:80", "placement": [{"host": "b", "port": 8001}],
                "checks": ["deploy", "failover"]},
        "dns": {"container": "dns:80", "placement": [{"host": "a"}, {"host": "b", "port": 8002}]},
        "ext": {"tailnet": "machine", "checks": ["failover"], "optional": True},
    },
}


class ServicesTests(unittest.TestCase):
    def test_upstreams_use_container_names_on_the_same_host(self):
        values = registry.upstreams(SAMPLE, "b")
        self.assertEqual(values["APP_UPSTREAM"], "app:80")
        self.assertEqual(values["STATUS_B_UPSTREAM"], "status:80")

    def test_upstreams_use_published_ports_on_other_hosts(self):
        values = registry.upstreams(SAMPLE, "a")
        self.assertEqual(values["APP_UPSTREAM"], "${TAILSCALE_IP_B:?Set TAILSCALE_IP_B}:8001")
        self.assertEqual(values["STATUS_B_UPSTREAM"], "${TAILSCALE_IP_B:?Set TAILSCALE_IP_B}:9000")
        self.assertEqual(values["STATUS_A_UPSTREAM"], "status:80")

    def test_placement_prefers_local_then_first_published_port(self):
        self.assertEqual(registry.upstreams(SAMPLE, "a")["DNS_UPSTREAM"], "dns:80")
        config = copy.deepcopy(SAMPLE)
        config["hosts"].append("c")
        self.assertEqual(registry.upstreams(config, "c")["DNS_UPSTREAM"],
                         "${TAILSCALE_IP_B:?Set TAILSCALE_IP_B}:8002")

    def test_unreachable_service_is_an_error(self):
        config = copy.deepcopy(SAMPLE)
        config["services"]["app"]["placement"] = [{"host": "b"}]
        with self.assertRaises(ValueError):
            registry.upstreams(config, "a")

    def test_dns_fallback_is_optional_and_must_be_unique_ip_addresses(self):
        self.assertEqual(registry.dns_fallbacks(SAMPLE), [])
        config = copy.deepcopy(SAMPLE)
        config["dns"] = {"fallback": ["9.9.9.9", "2620:fe::fe"]}
        registry.validate(config)
        self.assertEqual(registry.dns_fallbacks(config), ["9.9.9.9", "2620:fe::fe"])
        for bad in (["not-an-ip"], ["9.9.9.9", "9.9.9.9"], "9.9.9.9", [9]):
            with self.subTest(bad=bad):
                config["dns"] = {"fallback": bad}
                with self.assertRaises(ValueError):
                    registry.validate(config)

    def test_repository_registry_lists_the_quad9_fallback(self):
        self.assertEqual(registry.dns_fallbacks(registry.load(ROOT / "services.toml")), ["9.9.9.9"])

    def test_probe_lists(self):
        self.assertEqual(registry.checks(SAMPLE, "deploy"),
                         [("dashboard", "/", False), ("app", "/x/", False)])
        self.assertEqual(registry.checks(SAMPLE, "failover")[-1], ("ext", "/", True))
        self.assertEqual(registry.applications(SAMPLE), {"app": "/x/"})

    def test_validation_rejects_bad_configuration(self):
        for mutate in (
            lambda c: c["proxy"].update(primary="zzz"),
            lambda c: c["services"]["app"].update(tailnet="x"),
            lambda c: c["services"]["app"].update(color="red"),
            lambda c: c["services"]["app"]["placement"].append({"host": "nope"}),
            lambda c: c["services"]["app"].update(dashboard="side"),
            lambda c: c["services"]["app"].update(checks=["other"]),
            lambda c: c["services"]["ext"].update(tailnet="bad name"),
            lambda c: c["services"]["app"].update(proxy_path="/mcp*"),
            lambda c: c["services"]["app"].update(proxy_path="mcp"),
            lambda c: c["services"]["app"].update(proxy_path="/mcp\nrespond 200"),
            lambda c: c["services"]["app"].update(proxy_path=123),
            lambda c: c["services"]["app"].update(compose="../other"),
            lambda c: c["services"]["app"].update(container="app"),
            lambda c: c["services"]["app"].update(container=123),
            lambda c: c["services"]["app"]["placement"][0].update(port=0),
            lambda c: c["status"].update(container="status"),
            lambda c: c["hosts"].append("a"),
        ):
            config = copy.deepcopy(SAMPLE)
            mutate(config)
            with self.assertRaises(ValueError):
                registry.validate(config)
        registry.validate(SAMPLE)

    def test_env_parser_and_overrides_preserve_file_values(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.write_text('# ignored=value\nVPN_DOMAIN="file.example"\n'
                            "TAILSCALE_IP_NEW_HOST='100.1.1.1'\nOTHER=file\n")
            self.assertEqual(registry.read_env(path, environment={
                "VPN_DOMAIN": "process.example", "TAILSCALE_IP_NEW_HOST": "100.1.1.2",
                "OTHER": "process",
            }), {"VPN_DOMAIN": "process.example", "TAILSCALE_IP_NEW_HOST": "100.1.1.2",
                 "OTHER": "file"})

    def test_bindings_follow_placement_ports_and_base_directory(self):
        config = copy.deepcopy(SAMPLE)
        config["services"]["app"]["compose"] = "application"
        config["services"]["app"]["placement"][0]["port"] = 8123
        bindings = registry.compose_bindings(config, "b")
        self.assertIn("file: ../../application/compose.yaml\n      service: app", bindings)
        self.assertIn("${TAILSCALE_IP_B:?Set TAILSCALE_IP_B}:8123:80/tcp", bindings)
        self.assertIn("${TAILSCALE_IP_B:?Set TAILSCALE_IP_B}:9000:80", bindings)
        self.assertNotIn("8123:80", registry.compose_bindings(config, "a"))

    def test_status_roles_follow_proxy_and_pihole_placement_order(self):
        config = copy.deepcopy(SAMPLE)
        config["services"]["pihole"] = config["services"].pop("dns")
        config["services"]["pihole"]["placement"].reverse()
        output = registry.status_env(config)
        self.assertIn('"primary": "${TAILSCALE_IP_B:?Set TAILSCALE_IP_B}"', output)
        self.assertIn('"secondary": "${TAILSCALE_IP_A:-}"', output)
        self.assertIn("DNS_PRIMARY_PROXY=${TAILSCALE_IP_A:?Set TAILSCALE_IP_A}", output)

    def test_pihole_sync_uses_registry_replica_port_and_password_references(self):
        config = copy.deepcopy(SAMPLE)
        config["services"]["pihole"] = config["services"].pop("dns")
        config["services"]["pihole"]["placement"][1]["port"] = 8123
        output = registry.pihole_sync_env(config)
        self.assertIn("PRIMARY=http://dns:80|${PIHOLE_A_PASSWORD:?Set PIHOLE_A_PASSWORD}", output)
        self.assertIn("REPLICAS=http://${TAILSCALE_IP_B:?Set TAILSCALE_IP_B}:8123|"
                      "${PIHOLE_B_PASSWORD:?Set PIHOLE_B_PASSWORD}", output)
        del config["services"]["pihole"]["placement"][1]["port"]
        with self.assertRaisesRegex(ValueError, "published port"):
            registry.pihole_sync_env(config)

    def test_routes_derive_services_hosts_and_status_container(self):
        routes = registry.caddy_routes(SAMPLE)
        self.assertIn("app.{$VPN_DOMAIN} {\n  import access_log\n"
                      "  reverse_proxy {$APP_UPSTREAM}\n}", routes)
        self.assertIn("ext.{$VPN_DOMAIN} {\n  import access_log\n"
                      "  import ts_upstream machine\n}", routes)
        self.assertIn("handle /status/applications {\n    reverse_proxy status:80\n", routes)
        for host in SAMPLE["hosts"]:
            self.assertIn(f"handle_path /status/{host} {{\n"
                          "    reverse_proxy {$STATUS_%s_UPSTREAM}\n" %
                          registry.env_name(host), routes)
        self.assertNotIn("handle /x/", routes)

    def test_the_dashboard_is_compressed_and_only_the_dashboard(self):
        routes = registry.caddy_routes(SAMPLE)
        self.assertIn("    rewrite /live-status /index.html\n    encode zstd gzip\n    file_server\n", routes)
        self.assertEqual(routes.count("encode "), 1)

    def test_forwarded_headers_can_be_left_off_for_one_service(self):
        config = copy.deepcopy(SAMPLE)
        self.assertNotIn("header_up", registry.caddy_routes(config))
        config["services"]["app"]["forwarded_headers"] = False
        registry.validate(config)
        self.assertIn("reverse_proxy {$APP_UPSTREAM} {\n    header_up -X-Forwarded-For\n",
                      registry.caddy_routes(config))
        config["services"]["app"]["forwarded_headers"] = "no"
        with self.assertRaises(ValueError):
            registry.validate(config)

    def test_proxy_path_restricts_routing_without_changing_probe_path(self):
        config = copy.deepcopy(SAMPLE)
        config["services"]["app"]["proxy_path"] = "/mcp"
        registry.validate(config)
        routes = registry.caddy_routes(config)
        self.assertIn("handle /mcp {\n    reverse_proxy {$APP_UPSTREAM}\n  }\n"
                      '  handle {\n    respond "Not found" 404\n  }', routes)
        self.assertNotIn("handle_path /mcp", routes)
        self.assertEqual(registry.applications(config)["app"], "/x/")

    def test_change_batch_upserts_apex_and_wildcard(self):
        host, records = registry.dns_records(
            SAMPLE, "standby", {"VPN_DOMAIN": "vpn.example.com", "TAILSCALE_IP_B": "100.1.1.2"})
        batch = registry.change_batch(host, records)
        names = [c["ResourceRecordSet"]["Name"] for c in batch["Changes"]]
        self.assertEqual(names, ["vpn.example.com.", "*.vpn.example.com."])
        self.assertEqual({c["Action"] for c in batch["Changes"]}, {"UPSERT"})


class RepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = registry.load(ROOT / "services.toml")

    def test_generation_writes_missing_outputs_and_detects_drift(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(registry, "ROOT", Path(temp)):
            (Path(temp) / registry.DASHBOARD_JSON).parent.mkdir(parents=True)
            self.assertEqual(registry.generate(self.config, check=True), 1)
            self.assertEqual(registry.generate(self.config), 0)
            for relative, text in registry.outputs(self.config).items():
                self.assertEqual((Path(temp) / relative).read_text(), text)
            self.assertEqual(registry.generate(self.config, check=True), 0)
            routes = Path(temp) / "services/caddy/generated/routes.caddy"
            routes.write_text("# stale\n")
            self.assertEqual(registry.generate(self.config, check=True), 1)
            self.assertEqual(routes.read_text(), "# stale\n")

    def test_hosts_match_host_compose_files(self):
        found = sorted(re.match(r"docker-compose\.(.+)\.yml", p.name).group(1)
                       for p in ROOT.glob("docker-compose.*.yml"))
        self.assertEqual(sorted(self.config["hosts"]), found)

    def test_caddyfile_matches_services(self):
        self.assertIn("import generated/routes.caddy",
                      (ROOT / "services/caddy/Caddyfile").read_text())
        caddyfile = registry.caddy_routes(self.config)
        sites = set(re.findall(r"^([a-z0-9-]+)\.\{\$VPN_DOMAIN\} \{", caddyfile, re.M))
        self.assertEqual(sites, set(self.config["services"]))
        for name, service in self.config["services"].items():
            block = re.search(rf"^{name}\.\{{\$VPN_DOMAIN\}} \{{\n(.*?)^\}}", caddyfile, re.M | re.S)
            if "tailnet" in service:
                self.assertIn(f"import ts_upstream {service['tailnet']}\n", block.group(1))
            elif "redirect" in service:
                self.assertIn(f"redir {service['redirect']}{{uri}}\n", block.group(1))
            else:
                self.assertIn("{$%s_UPSTREAM}" % registry.env_name(name), block.group(1))

    def test_every_caddyfile_variable_is_generated_for_every_proxy(self):
        caddyfile = registry.caddy_routes(self.config)
        used = set(re.findall(r"\{\$([A-Z_]+_UPSTREAM)[:}]", caddyfile))
        self.assertFalse(any(":" in m for m in re.findall(r"\{\$[A-Z_]+_UPSTREAM(:[^}]*)\}",
                                                           caddyfile)), "defaults hide drift")
        proxy = self.config["proxy"]
        for host in (None, proxy["primary"], proxy["standby"]):
            self.assertEqual(used, set(registry.upstreams(self.config, host)), host)

    def test_host_compose_files_load_their_generated_upstreams(self):
        proxy = self.config["proxy"]
        for host in (proxy["primary"], proxy["standby"]):
            compose = (ROOT / f"docker-compose.{host}.yml").read_text()
            self.assertIn(f"services/caddy/generated/{host}.env", compose)
            self.assertNotIn("_UPSTREAM", compose)

    def test_every_container_service_is_defined_where_the_registry_places_it(self):
        for name, service in self.config["services"].items():
            if "container" not in service:
                continue
            container = service["container"].split(":")[0]
            with self.subTest(service=name):
                compose = ROOT / "services" / service.get("compose", container) / "compose.yaml"
                self.assertTrue(compose.exists(), f"{compose} is missing")
                self.assertRegex(compose.read_text(), rf"(?m)^  {re.escape(container)}:\n",
                                 f"{compose.name} does not define {container}")
                for placement in service["placement"]:
                    host_file = ROOT / f"docker-compose.{placement['host']}.yml"
                    self.assertRegex(host_file.read_text(), rf"(?m)^  {re.escape(container)}:\n",
                                     f"{host_file.name} does not run {container}")

    def test_every_dashboard_icon_exists(self):
        images = ROOT / "services/caddy/www/public"
        for name, service in self.config["services"].items():
            if "dashboard" in service:
                with self.subTest(service=name):
                    self.assertTrue((images / service["icon"]).is_file(),
                                    f"{service['icon']} is not in services/caddy/www/public")

    def test_command_line_outputs(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "checks", "failover"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = [line.split("\t") for line in result.stdout.splitlines()]
        self.assertEqual(lines[0], ["dashboard", "/", ""])

    def test_dashboard_data_covers_status_probes(self):
        data = json.loads(registry.dashboard_json(self.config))
        self.assertEqual({s["service"] for s in data["services"]},
                         set(registry.applications(self.config)))
        self.assertEqual(data["hosts"], self.config["hosts"])


if __name__ == "__main__":
    unittest.main()
