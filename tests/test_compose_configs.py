import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
# The tests run against a scratch copy of the checkout, so generating the gitignored
# Compose bindings never touches the working tree (or a stack running from it).
ROOT = REPO
SKIP = shutil.ignore_patterns(".git", ".env", "node_modules", "dist", "data", "extensions",
                              "generated", "services.json", "__pycache__")


# Services that differ from the default of the shared proxy network only.
PRIVATE_NETWORKS = {
    # Published on its own port; the proxied apps have no business reaching it.
    "timemachine": {"default"},
    # Its egress is filtered by bridge (scripts/dev-firewall.sh).
    "openclaw": {"claw_net"},
    "hermes": {"hermes_net"},
    "brain": {"brain_net"},
    "doop": {"caddy_net", "doop_net"},
    "doop-db": {"doop_net"},
    "nutrition": {"caddy_net", "nutrition_net"},
    "nutrition-db": {"nutrition_net"},
    "karakeep": {"caddy_net", "karakeep_net", "karakeep_browser"},
    "karakeep-meili": {"karakeep_net"},
    "karakeep-chrome": {"karakeep_browser"},
}


class ComposeConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global ROOT
        try:
            subprocess.run(["docker", "compose", "version"], check=True,
                           capture_output=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            raise unittest.SkipTest("Docker Compose is not available")
        cls.scratch = tempfile.TemporaryDirectory()
        ROOT = Path(cls.scratch.name).resolve() / "centcom"
        shutil.copytree(REPO, ROOT, ignore=SKIP)
        (ROOT / "services/caddy/www/src").mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, str(ROOT / "scripts/services.py"), "generate"],
                       cwd=ROOT, check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        global ROOT
        ROOT = REPO
        cls.scratch.cleanup()

    def config(self, host):
        env = dict(os.environ, TAILSCALE_IP_NORTHCOM="100.73.192.117",
                   TAILSCALE_IP_SOUTHCOM="100.97.91.90",
                   TAILSCALE_IP_EASTCOM="100.127.122.57",
                   TAILSCALE_IP_WESTCOM="100.64.0.4",
                   PIHOLE_NORTHCOM_PASSWORD="primary-test",
                   PIHOLE_EASTCOM_PASSWORD="replica-test", VPN_DOMAIN="example.com",
                   DOOP_POSTGRES_PASSWORD="test-pg-password",
                   NUTRITION_POSTGRES_PASSWORD="test-nutrition-password",
                   DEV_SSH_PUBLIC_KEYS="ssh-ed25519 AAAA test")
        result = subprocess.run(
            ["docker", "compose", "--env-file", ".env.sample",
             "-f", f"docker-compose.{host}.yml",
             "--profile", "mcp",
             "config", "--format", "json"],
            cwd=ROOT, env=env, capture_output=True, text=True, check=True,
        )
        config = json.loads(result.stdout)
        for service in config["services"].values():
            self.assertEqual(service["restart"], "unless-stopped")
            self.assertEqual(service["logging"], {
                "driver": "json-file",
                "options": {"max-size": "10m", "max-file": "3"},
            })
        return config

    def test_services_reload_waits_for_poll_health_quickly_while_starting(self):
        # reload.sh blocks until these report healthy. Without start_interval Docker
        # makes the first check wait a full interval (up to two minutes), which
        # slows every deploy that recreates them.
        reload = (ROOT / "scripts/reload.sh").read_text()
        match = re.search(r"for service in ([a-z ]+); do", reload)
        self.assertIsNotNone(match, "reload.sh no longer waits for services in a loop")
        waited = match.group(1).split()
        for host in ("northcom", "southcom", "eastcom", "westcom"):
            services = self.config(host)["services"]
            for name in waited:
                if name in services:
                    with self.subTest(host=host, service=name):
                        healthcheck = services[name].get("healthcheck", {})
                        self.assertIn("start_interval", healthcheck)
                        # Docker refuses to create the container without it.
                        self.assertIn("start_period", healthcheck)

    def test_shared_defaults_preserve_network_modes_without_adding_services(self):
        for host in ("northcom", "southcom", "eastcom", "westcom"):
            with self.subTest(host=host):
                services = self.config(host)["services"]
                self.assertNotIn("service-defaults", services)
                self.assertNotIn("networked-service", services)
                self.assertEqual(services["beszel-agent"]["network_mode"], "host")
                self.assertNotIn("networks", services["beszel-agent"])
                for name, service in services.items():
                    if name == "dev":
                        # dev runs agent code: its own network, never the shared proxy one.
                        self.assertEqual(set(service["networks"]), {"dev_net"}, name)
                    elif name != "beszel-agent":
                        self.assertEqual(set(service["networks"]),
                                         PRIVATE_NETWORKS.get(name, {"caddy_net"}), name)
                if host == "southcom":
                    networks = self.config(host)["networks"]
                    for name in ("doop_net", "nutrition_net", "karakeep_net"):
                        self.assertTrue(networks[name].get("internal"), name)

    def test_northcom_reuses_caddy_with_correct_paths_and_upstreams(self):
        config = self.config("northcom")
        self.assertEqual(set(config["services"]),
                         {"caddy", "pihole", "pihole-sync", "beszel-agent", "status-agent"})
        caddy = config["services"]["caddy"]
        self.assertEqual(caddy["build"]["context"], str(ROOT / "services/caddy"))
        self.assertEqual(caddy["environment"]["RSS_UPSTREAM"], "100.97.91.90:18084")
        mounts = {v["target"]: v["source"] for v in caddy["volumes"]}
        self.assertEqual(mounts["/etc/caddy/Caddyfile"],
                         str(ROOT / "services/caddy/Caddyfile"))
        self.assertEqual(mounts["/etc/caddy/generated"],
                         str(ROOT / "services/caddy/generated"))
        self.assertTrue(all(p["host_ip"] == "100.73.192.117" for p in caddy["ports"]))
        agent = config["services"]["beszel-agent"]
        self.assertEqual(agent["network_mode"], "host")
        self.assertEqual(agent["environment"]["LISTEN"], "100.73.192.117:45876")
        self.assertEqual(agent["environment"]["HUB_URL"], "")
        self.assertEqual(agent["environment"]["TOKEN"], "")

    def test_caddy_upstreams_resolve_per_host(self):
        southcom, eastcom = "100.97.91.90", "100.127.122.57"
        northcom = "100.73.192.117"
        expected = {
            "northcom": {
                "PIHOLE_UPSTREAM": "pihole:80", "RSS_UPSTREAM": f"{southcom}:18084",
                "DRAW_UPSTREAM": f"{southcom}:18081", "GYM_UPSTREAM": f"{southcom}:18082",
                "BESZEL_UPSTREAM": f"{southcom}:18090",
                "KEEP_UPSTREAM": f"{southcom}:18087",
                "DOOP_UPSTREAM": f"{southcom}:18083",
                "EXECUTOR_UPSTREAM": f"{southcom}:18089",
                "VAULT_UPSTREAM": f"{southcom}:18088",
                "NUTRITION_UPSTREAM": f"{southcom}:18091",
                "OPENCLAW_UPSTREAM": "100.64.0.4:18094",
                "OPENCLAW_APPS_UPSTREAM": "100.64.0.4:18095",
                "HERMES_UPSTREAM": "100.64.0.4:18096",
                "STATUS_NORTHCOM_UPSTREAM": "status-agent:8080",
                "STATUS_SOUTHCOM_UPSTREAM": f"{southcom}:18086",
                "STATUS_EASTCOM_UPSTREAM": f"{eastcom}:18086",
                "STATUS_WESTCOM_UPSTREAM": "100.64.0.4:18086",
            },
            "southcom": {
                "PIHOLE_UPSTREAM": f"{eastcom}:18085", "RSS_UPSTREAM": "rss:80",
                "DRAW_UPSTREAM": "excalidraw:80", "GYM_UPSTREAM": "opengym-app:80",
                "BESZEL_UPSTREAM": "beszel:8090",
                "KEEP_UPSTREAM": "karakeep:3000",
                "DOOP_UPSTREAM": "doop:4400",
                "EXECUTOR_UPSTREAM": "executor:4400",
                "VAULT_UPSTREAM": "vaultwarden:80",
                "NUTRITION_UPSTREAM": "nutrition:3000",
                "OPENCLAW_UPSTREAM": "100.64.0.4:18094",
                "OPENCLAW_APPS_UPSTREAM": "100.64.0.4:18095",
                "HERMES_UPSTREAM": "100.64.0.4:18096",
                "STATUS_NORTHCOM_UPSTREAM": f"{northcom}:18086",
                "STATUS_SOUTHCOM_UPSTREAM": "status-agent:8080",
                "STATUS_EASTCOM_UPSTREAM": f"{eastcom}:18086",
                "STATUS_WESTCOM_UPSTREAM": "100.64.0.4:18086",
            },
        }
        for host, upstreams in expected.items():
            environment = self.config(host)["services"]["caddy"]["environment"]
            self.assertEqual({k: v for k, v in environment.items() if k.endswith("_UPSTREAM")},
                             upstreams, host)

    def test_status_agents_mount_the_service_registry(self):
        for host in ("northcom", "southcom", "eastcom", "westcom"):
            targets = {v["target"] for v in
                       self.config(host)["services"]["status-agent"]["volumes"]}
            self.assertTrue({"/app/services.py", "/app/services.toml"} <= targets, host)

    def test_status_agents_receive_registry_derived_resolvers_and_proxy_roles(self):
        for host in ("northcom", "southcom", "eastcom", "westcom"):
            environment = self.config(host)["services"]["status-agent"]["environment"]
            self.assertEqual(json.loads(environment["DNS_RESOLVERS"]), {
                "primary": "100.73.192.117", "secondary": "100.127.122.57",
            })
            self.assertEqual(environment["DNS_PRIMARY_PROXY"], "100.73.192.117")
            self.assertEqual(environment["DNS_STANDBY_PROXY"], "100.97.91.90")

    def test_status_agents_mount_selfheal_state_read_only(self):
        for host in ("northcom", "southcom", "eastcom", "westcom"):
            volumes = {v["target"]: v for v in
                       self.config(host)["services"]["status-agent"]["volumes"]}
            self.assertEqual(volumes["/selfheal"]["source"], "/var/lib/centcom-selfheal", host)
            self.assertTrue(volumes["/selfheal"]["read_only"], host)

    def test_eastcom_uses_only_its_own_tailscale_ip(self):
        config = self.config("eastcom")
        self.assertEqual(set(config["services"]),
                         {"pihole", "beszel-agent", "status-agent"})
        pihole = config["services"]["pihole"]
        self.assertEqual(pihole["environment"]["FTLCONF_dns_listeningMode"], "ALL")
        self.assertEqual(
            {(p["host_ip"], p["published"], p["target"], p["protocol"])
             for p in pihole["ports"]},
            {("100.127.122.57", "53", 53, "tcp"),
             ("100.127.122.57", "53", 53, "udp"),
             ("100.127.122.57", "18085", 80, "tcp")},
        )
        self.assertEqual(config["services"]["beszel-agent"]["environment"]["LISTEN"],
                         "100.127.122.57:45876")
        self.assertEqual(config["services"]["status-agent"]["environment"]["STATUS_HOST"], "eastcom")
        self.assertEqual(
            {p["host_ip"] for p in config["services"]["status-agent"]["ports"]},
            {"100.127.122.57"},
        )

    def test_westcom_publishes_dev_only_on_its_tailscale_ip(self):
        config = self.config("westcom")
        self.assertLessEqual({"beszel-agent", "status-agent", "dev", "openclaw", "hermes"}, set(config["services"]))
        self.assertEqual({(p["host_ip"], p["published"]) for p in config["services"]["openclaw"]["ports"]},
                         {("100.64.0.4", "18094"), ("100.64.0.4", "18095")})
        self.assertEqual({(p["host_ip"], p["published"]) for p in config["services"]["hermes"]["ports"]},
                         {("100.64.0.4", "18096")})
        self.assertEqual({(p["host_ip"], p["published"]) for p in config["services"]["dev"]["ports"]},
                         {("100.64.0.4", "18092"), ("100.64.0.4", "18093")})

    def test_southcom_reuses_service_paths_and_binds_to_tailnet(self):
        config = self.config("southcom")
        services = config["services"]
        caddy = services["caddy"]
        self.assertEqual({p["host_ip"] for p in caddy["ports"]}, {"100.97.91.90"})
        self.assertEqual(caddy["environment"]["PIHOLE_UPSTREAM"], "100.127.122.57:18085")
        self.assertEqual(caddy["environment"]["STATUS_NORTHCOM_UPSTREAM"], "100.73.192.117:18086")
        self.assertEqual(caddy["environment"]["STATUS_SOUTHCOM_UPSTREAM"], "status-agent:8080")
        self.assertEqual(caddy["environment"]["STATUS_EASTCOM_UPSTREAM"], "100.127.122.57:18086")
        self.assertEqual(caddy["environment"]["RSS_UPSTREAM"], "rss:80")
        self.assertEqual(caddy["build"]["context"], str(ROOT / "services/caddy"))
        self.assertEqual({v["target"]: v["source"] for v in caddy["volumes"]}["/etc/caddy/Caddyfile"],
                         str(ROOT / "services/caddy/Caddyfile"))
        generated = next(v for v in caddy["volumes"] if v["target"] == "/etc/caddy/generated")
        self.assertEqual(generated["source"], str(ROOT / "services/caddy/generated"))
        self.assertTrue(generated["read_only"])
        rss = services["rss"]
        mounts = {v["target"]: v["source"] for v in rss["volumes"]}
        self.assertEqual(mounts["/var/www/FreshRSS/data"], str(ROOT / "data"))
        self.assertEqual(mounts["/var/www/FreshRSS/extensions"], str(ROOT / "extensions"))
        mcp = services["opengym-mcp"]
        self.assertRegex(mcp["image"], r"^ghcr\.io/duartesantos8/opengym-mcp:\d")
        self.assertNotIn("ports", mcp)
        self.assertEqual(services["opengym-app"]["environment"]["MCP_BACKEND"], "opengym-mcp")
        status = services["status-agent"]
        self.assertEqual(status["environment"]["STATUS_HOST"], "southcom")
        self.assertEqual({p["host_ip"] for p in status["ports"]}, {"100.97.91.90"})
        self.assertEqual({v["target"]: v["source"] for v in status["volumes"]}["/app/status-agent.py"],
                         str(ROOT / "scripts/status-agent.py"))
        vaultwarden = services["vaultwarden"]
        self.assertEqual(vaultwarden["environment"]["SIGNUPS_ALLOWED"], "false")
        self.assertEqual(vaultwarden["environment"]["DOMAIN"], "https://vault.example.com")
        self.assertEqual(
            {(p["host_ip"], p["published"], p["target"]) for p in vaultwarden["ports"]},
            {("100.97.91.90", "18088", 80)},
        )
        doop = services["doop"]
        self.assertEqual(doop["environment"]["BETTER_AUTH_URL"], "https://doop.example.com")
        self.assertEqual(doop["environment"]["DATABASE_URL"],
                         "postgres://doop:test-pg-password@doop-db:5432/doop")
        self.assertEqual(doop["build"]["context"],
                         "https://github.com/doop-design/doop.git#v0.20.0")
        self.assertEqual(doop["depends_on"]["doop-db"]["condition"], "service_healthy")
        self.assertEqual({v["source"] for v in doop["volumes"]}, {"doop_data"})
        self.assertEqual({v["source"] for v in services["doop-db"]["volumes"]}, {"doop_pg"})
        self.assertNotIn("ports", services["doop-db"])
        nutrition = services["nutrition"]
        self.assertEqual(nutrition["image"], "ghcr.io/duartesantos8/opennutrition:0.3.3")
        self.assertEqual(nutrition["environment"]["DATABASE_URL"],
                         "postgres://opennutrition:test-nutrition-password@nutrition-db:5432/opennutrition")
        self.assertEqual(nutrition["environment"]["APP_URL"], "https://nutrition.example.com")
        self.assertEqual(nutrition["environment"]["OPENGYM_URL"], "https://gym.example.com")
        self.assertEqual(nutrition["environment"]["REGISTRATION_OPEN"], "false")
        self.assertEqual(nutrition["depends_on"]["nutrition-db"]["condition"], "service_healthy")
        self.assertEqual({v["source"] for v in nutrition["volumes"]}, {"nutrition_data"})
        self.assertEqual({v["source"] for v in services["nutrition-db"]["volumes"]}, {"nutrition_pg"})
        self.assertNotIn("ports", services["nutrition-db"])
        executor = services["executor"]
        self.assertEqual(executor["environment"]["BETTER_AUTH_URL"],
                         "https://executor.example.com")
        self.assertRegex(executor["image"],
                         r"^ghcr\.io/usefulsoftwareco/executor-selfhost:2\.0\.0-beta\.\d+$")
        self.assertEqual(executor["environment"]["EXECUTOR_APPS_ALLOW_PRIVATE_FETCH"], "true")
        self.assertEqual(executor["environment"]["EXECUTOR_URL_ALLOW_HTTP_ORIGINS"],
                         '["https://gym.example.com","https://ha.example.com"]')
        self.assertEqual({v["source"] for v in executor["volumes"]}, {"executor_data"})
        for service in (
            "beszel", "doop", "excalidraw", "executor", "karakeep", "nutrition", "opengym-app", "rss",
            "vaultwarden"
        ):
            self.assertIn("100.97.91.90", {p["host_ip"] for p in services[service]["ports"]})


if __name__ == "__main__":
    unittest.main()
