"""The host Compose files, compose.single.yml and the service definitions agree.

Each host file lists by hand the services it runs and the volumes they need, and
`services.toml` says where each application runs. Nothing else connects them, so a slip
shows up only at deploy time. These tests read the files as text, so they need neither
Docker nor PyYAML (`test_compose_configs` covers the rendered configuration where Docker
is available).
"""
from pathlib import Path
import re
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = tomllib.loads((ROOT / "services.toml").read_text())
HOSTS = REGISTRY["hosts"]
# Applications that only make sense on one machine, so compose.single.yml leaves them out.
HOST_ONLY = {"nas": "needs westcom's data disk and refuses to start without it"}


def block(text, key):
    """Lines of a top-level mapping (`services:`, `volumes:`), without comment lines."""
    lines, inside = [], False
    for line in text.splitlines():
        if re.match(rf"^{key}:\s*$", line):
            inside = True
        elif inside and re.match(r"^\S", line):
            inside = False
        elif inside and not line.lstrip().startswith("#"):
            lines.append(line)
    return lines


def entries(text, key):
    """{name: its lines} for the 2-space keys under a top-level mapping."""
    found, current = {}, None
    for line in block(text, key):
        match = re.match(r"^  ([A-Za-z0-9_.-]+):", line)
        if match:
            current = found.setdefault(match.group(1), [])
        elif current is not None:
            current.append(line)
    return found


def mounted_volumes(lines):
    """Named volumes a service mounts: `- name:/path`, not a bind mount or variable."""
    return {m.group(1) for line in lines if (m := re.match(r"^\s+- ([a-z][a-z0-9_]*):/", line))}


def compose_dirs():
    return {p.parent.name: p for p in sorted((ROOT / "services").glob("*/compose.yaml"))
            if p.parent.name != "common"}


class HostFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.definitions = {}   # service name -> (directory, its lines)
        cls.defined_in = {}    # directory -> service names
        for directory, path in compose_dirs().items():
            found = entries(path.read_text(), "services")
            cls.defined_in[directory] = list(found)
            for name, lines in found.items():
                cls.definitions[name] = (directory, lines)
        cls.host_text = {h: (ROOT / f"docker-compose.{h}.yml").read_text() for h in HOSTS}
        cls.runs = {h: entries(text, "services") for h, text in cls.host_text.items()}
        cls.placed = {}        # container name -> hosts the registry places it on
        cls.directory = {}     # container name -> its compose directory
        for service in REGISTRY["services"].values():
            if "container" in service:
                container = service["container"].split(":")[0]
                cls.placed[container] = {p["host"] for p in service["placement"]}
                cls.directory[container] = service.get("compose", container)

    def test_the_files_were_parsed(self):
        # Guards against the patterns above silently matching nothing.
        self.assertIn("vaultwarden", self.runs["southcom"])
        self.assertIn("vaultwarden", self.definitions)
        self.assertIn("karakeep-chrome", self.defined_in["karakeep"])

    def test_single_host_compose_includes_every_service_directory(self):
        text = (ROOT / "compose.single.yml").read_text()
        included = set(re.findall(r"(?m)^  - services/([^/\s]+)/compose\.yaml\s*$", text))
        self.assertEqual(sorted(set(compose_dirs()) - included - set(HOST_ONLY)), [],
                         "services/<dir>/compose.yaml missing from compose.single.yml")
        self.assertEqual(sorted(included - set(compose_dirs())), [],
                         "compose.single.yml includes a directory with no compose.yaml")
        self.assertEqual(sorted(included & set(HOST_ONLY)), [],
                         "compose.single.yml includes a host-only application")
        self.assertEqual(sorted(set(HOST_ONLY) - set(compose_dirs())), [],
                         "HOST_ONLY names a directory that no longer exists")

    def test_a_host_runs_a_registry_service_only_where_the_registry_places_it(self):
        for host, running in self.runs.items():
            for name in running:
                if name in self.placed:
                    with self.subTest(host=host, service=name):
                        self.assertIn(host, self.placed[name],
                                      f"docker-compose.{host}.yml runs {name}, but services.toml "
                                      f"places it on {sorted(self.placed[name])}")

    def test_the_containers_of_an_application_run_wherever_it_does(self):
        # A database or browser defined beside an app must follow it to each host.
        for container, hosts in self.placed.items():
            for host in hosts:
                for sidecar in self.defined_in.get(self.directory[container], []):
                    with self.subTest(host=host, application=container, sidecar=sidecar):
                        self.assertIn(sidecar, self.runs[host],
                                      f"{container} runs on {host}, but docker-compose.{host}.yml does "
                                      f"not run {sidecar}, defined in services/{self.directory[container]}/"
                                      "compose.yaml. Add it, extending that file.")

    def test_every_defined_service_runs_on_some_host(self):
        run_anywhere = {name for running in self.runs.values() for name in running}
        for name, (directory, _) in sorted(self.definitions.items()):
            with self.subTest(service=name):
                self.assertIn(name, run_anywhere,
                              f"services/{directory}/compose.yaml defines {name}, but no "
                              "docker-compose.<host>.yml runs it")

    def test_every_host_declares_the_volumes_its_services_mount(self):
        # `extends` does not import volumes, so each host file must declare its own.
        for host, text in self.host_text.items():
            declared = {m.group(1) for line in block(text, "volumes")
                        if (m := re.match(r"^  ([A-Za-z0-9_.-]+):", line))}
            for name, lines in self.runs[host].items():
                needed = mounted_volumes(lines)
                if name in self.definitions:
                    needed |= mounted_volumes(self.definitions[name][1])
                with self.subTest(host=host, service=name):
                    self.assertEqual(sorted(needed - declared), [],
                                     f"docker-compose.{host}.yml runs {name}, which mounts these volumes "
                                     "that the file does not declare under volumes:")


if __name__ == "__main__":
    unittest.main()
