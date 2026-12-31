import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


diagram = load("centcom_diagram", "diagram.py")
registry = diagram.registry

CONFIG = {
    "hosts": ["a", "b", "c"],
    "proxy": {"primary": "a", "standby": "b"},
    "services": {
        "pihole": {"title": "Pi-hole", "container": "pihole:80", "placement": [{"host": "a"}, {"host": "c", "port": 1}]},
        "app": {"title": "App", "container": "app:80", "compose": "apps", "placement": [{"host": "b", "port": 2}]},
        "beszel": {"title": "Beszel", "container": "beszel:8090", "placement": [{"host": "b", "port": 3}]},
        "ext": {"tailnet": "machine"},
    },
}
COMPOSE = {
    "a": "services:\n  caddy:\n    image: x\n  pihole:\n    x: 1\n  pihole-sync:\n    x: 1\n  beszel-agent:\n    x: 1\n",
    "b": "name: t\nservices:\n  caddy:\n    x: 1\n  app:\n    x: 1\n  apps-db:\n    x: 1\n  beszel:\n    x: 1\n"
         "  beszel-agent:\n    x: 1\n  golink:\n    x: 1\nvolumes:\n  data:\n",
    "c": "services:\n  pihole:\n    x: 1\n  mystery:\n    x: 1\n  status-agent:\n    x: 1\n",
}


class DiagramTests(unittest.TestCase):
    def draw(self, config=CONFIG, compose=COMPOSE):
        with tempfile.TemporaryDirectory() as temp:
            for host, text in compose.items():
                (Path(temp) / f"docker-compose.{host}.yml").write_text(text)
            return diagram.diagram(config, Path(temp))

    def test_hardware_is_listed_directly_under_the_host_name(self):
        lines = self.draw({**CONFIG, "hardware": {"a": ["Raspberry Pi 5", "8 GB RAM"]}}).splitlines()
        name = next(i for i, line in enumerate(lines) if line.startswith("| A "))
        self.assertTrue(lines[name + 1].startswith("| Raspberry Pi 5 "))
        self.assertTrue(lines[name + 2].startswith("| 8 GB RAM "))
        self.assertTrue(lines[name + 3].startswith("+-"))

    def test_compose_services_ignores_other_top_level_keys_and_nested_fields(self):
        self.assertEqual(diagram.compose_services(COMPOSE["b"]),
                         ["caddy", "app", "apps-db", "beszel", "beszel-agent", "golink"])

    def test_boxes_list_apps_roles_and_unknown_services_by_name(self):
        text = self.draw()
        self.assertIn("| Caddy (primary proxy)      |", text)
        self.assertIn("Caddy (standby proxy)", text)
        self.assertIn("Pi-hole (primary DNS)", text)
        self.assertIn("Pi-hole (secondary DNS)", text)
        self.assertIn("mystery", text)  # a new service needs no change here
        self.assertIn("GoLinks", text)

    def test_a_containers_sidecars_fold_into_their_application(self):
        text = self.draw()
        for hidden in ("apps-db", "pihole-sync"):
            self.assertNotIn(hidden, text)
        self.assertEqual(text.count("Beszel agent"), 2)  # named in NAMES: shown beside the hub too

    def test_routes_and_dns_sync_follow_placement(self):
        lines = self.draw().splitlines()
        self.assertTrue(any("--- routes to ->" in line and "| B" not in line for line in lines))
        self.assertIn("DNS sync", self.draw())

    def test_no_routes_arrow_without_a_routed_host(self):
        config = {**CONFIG, "services": {"pihole": CONFIG["services"]["pihole"]}}
        self.assertNotIn("routes to", self.draw(config))

    def test_every_line_of_a_box_has_the_same_width(self):
        widths = {len(line) for line in self.draw().splitlines() if line.startswith("+") and "+  " not in line}
        self.assertEqual(len(widths), 1)

    def test_replace_block_swaps_only_what_is_between_the_markers(self):
        readme = f"before\n{diagram.START}\nold\n{diagram.END}\nafter\n"
        new = diagram.replace_block(readme, "X")
        self.assertTrue(new.startswith("before\n") and new.endswith("\nafter\n"))
        self.assertIn("```\nX\n```", new)
        self.assertEqual(diagram.replace_block(new, "X"), new)
        with self.assertRaises(ValueError):
            diagram.replace_block("no markers", "X")


class ReadmeIsCurrent(unittest.TestCase):
    def test_readme_matches_services_toml_and_the_compose_files(self):
        readme = (ROOT / "README.md").read_text()
        expected = diagram.replace_block(readme, diagram.diagram(registry.load(ROOT / "services.toml")))
        self.assertEqual(readme, expected, "README.md diagram is out of date: run `make diagram`")


if __name__ == "__main__":
    unittest.main()
