#!/usr/bin/env python3
"""Add a host to the repo: `make add-host HOST=westcom`.

Writes the files every host starts from, so only provisioning is left:

  docker-compose.<host>.yml   status agent and Beszel agent
  services.toml               the host, last in dashboard order
  .env.sample                 TAILSCALE_IP_<HOST> when it is not there yet
  docs/hosts.md               a row in the host table
  README.md                   the redrawn host diagram

Nothing is written unless every change can be made and the new registry validates.
Afterwards commit and push, then `make new-host HOST=<host>` provisions the Pi.
"""
import argparse
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tomllib

HERE = Path(__file__).resolve().parent


class Refusal(Exception):
    pass


def load_services():
    spec = importlib.util.spec_from_file_location("centcom_services", HERE / "services.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def host_file(host, ip_var):
    return f"""name: centcom

services:
  status-agent:
    extends:
      file: services/caddy/generated/{host}.compose.yaml
      service: status-agent

  beszel-agent:
    extends:
      file: services/caddy/generated/{host}.compose.yaml
      service: beszel-agent
    environment:
      LISTEN: "${{{ip_var}:?Set {ip_var}}}:45876"
      HUB_URL: ""
      TOKEN: ""

volumes:
  beszel_agent_data:
  beszel_socket:
  status_data:

networks:
  caddy_net:
    external: true
"""


def add_to_registry(text, host):
    pattern = re.compile(r"^hosts = \[(.*)\]$", re.M)
    if not pattern.search(text):
        raise Refusal("services.toml has no single-line `hosts = [...]` to extend")
    return pattern.sub(lambda m: f'hosts = [{m.group(1)}, "{host}"]', text, count=1)


def add_to_env_sample(text, ip_var):
    if re.search(rf"^{ip_var}=", text, re.M):
        return text
    lines = text.split("\n")
    last = max((i for i, line in enumerate(lines) if line.startswith("TAILSCALE_IP_")), default=None)
    if last is None:
        raise Refusal(".env.sample has no TAILSCALE_IP_ lines to add to")
    lines.insert(last + 1, f"{ip_var}=")
    return "\n".join(lines)


def add_to_hosts_doc(text, host):
    """A table row after the last host's; None when the table is not found."""
    rows = list(re.finditer(r"^\| \w+ \| `docker-compose\.\w+\.yml` \|.*\|$", text, re.M))
    if not rows:
        return None
    row = f"| {host} | `docker-compose.{host}.yml` | Beszel agent, status agent |"
    end = rows[-1].end()
    return text[:end] + "\n" + row + text[end:]


def plan(host, root):
    """Every file to write, as path -> text. Raises Refusal before anything is written."""
    services = load_services()
    if not re.fullmatch(r"[a-z][a-z0-9]*", host):
        raise Refusal("HOST must be lowercase letters and digits, starting with a letter")
    registry_path = root / "services.toml"
    registry = registry_path.read_text()
    if host in tomllib.loads(registry)["hosts"]:
        raise Refusal(f"{host} is already in services.toml")
    target = root / f"docker-compose.{host}.yml"
    if target.exists():
        raise Refusal(f"{target.name} already exists")
    ip_var = services.ip_var(host)
    changes = {
        target: host_file(host, ip_var),
        registry_path: add_to_registry(registry, host),
    }
    env_sample = root / ".env.sample"
    changes[env_sample] = add_to_env_sample(env_sample.read_text(), ip_var)
    hosts_doc = root / "docs" / "hosts.md"
    updated = add_to_hosts_doc(hosts_doc.read_text(), host)
    if updated is not None:
        changes[hosts_doc] = updated
    services.validate(tomllib.loads(changes[registry_path]))
    return changes, ip_var, updated is None


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("host", help="lowercase host name, e.g. westcom")
    parser.add_argument("--root", type=Path, default=HERE.parent, help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true", help="list the files without writing")
    args = parser.parse_args(argv)
    root = args.root
    try:
        changes, ip_var, hosts_doc_missed = plan(args.host, root)
    except (Refusal, ValueError, OSError, tomllib.TOMLDecodeError) as error:
        print(f"add-host: {error}", file=sys.stderr)
        return 1

    for path in changes:
        print(("would write " if args.dry_run else "wrote ") + str(path.relative_to(root)))
    if args.dry_run:
        return 0
    for path, text in changes.items():
        path.write_text(text)
    subprocess.run([sys.executable, str(root / "scripts" / "diagram.py")], cwd=root, check=True)

    print(f"\n{args.host} is added. Still to do:")
    todo = ["Add the services it runs to docker-compose.{0}.yml (extend the generated file, as the other "
            "hosts do) and to their placement in services.toml; the host table in docs/hosts.md "
            "lists what it runs.".format(args.host),
            "Run `make generate && make test`, commit and push to main.",
            f"Run `make new-host HOST={args.host}`: it provisions the Pi and records {ip_var}."
            "The next hub host deploy adds it to Beszel (`make new-host` runs one)."]
    if hosts_doc_missed:
        todo.insert(1, "Add the host to the table in docs/hosts.md (no table was found).")
    for number, item in enumerate(todo, 1):
        print(f"  {number}. {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
