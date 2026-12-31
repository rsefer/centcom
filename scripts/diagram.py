#!/usr/bin/env python3
"""Draw the hosts and what each runs as a text diagram, and keep it current in README.md.

Usage: scripts/diagram.py [--check] [--print]

The diagram comes from services.toml (hosts, hardware, proxy roles, service placement) and each
docker-compose.<host>.yml (what the host runs). It is written between the
`<!-- diagram:start -->` and `<!-- diagram:end -->` markers in README.md, so run it after
changing hosts, services or compose files (`make diagram`). --check changes nothing and
exits 1 when the README is out of date (`make test` does this too); --print shows it.

Applications placed on a host in services.toml are listed by title; the other Compose
services on a host are listed by name (a few known ones have friendlier names below), so a
new service shows up without changing this script. Containers that belong to an
application (a database, a sidecar) are folded into it.
"""
import argparse
import importlib.util
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("centcom_services", Path(__file__).with_name("services.py"))
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)

START, END = "<!-- diagram:start -->", "<!-- diagram:end -->"
# Friendlier names for Compose services that services.toml does not describe.
NAMES = {"status-agent": "Status agent", "beszel-agent": "Beszel agent", "golink": "GoLinks",
         "dev": "Dev shell", "brain": "Brain", "timemachine": "Time Machine"}
TITLES = {"beszel": "Beszel hub"}  # a service key whose title needs more context here
LAST = ("status-agent", "beszel-agent")  # listed after everything else
MIN_WIDTH = 26
ARROW = " --- routes to -> "


def compose_services(text):
    """Service names in a Compose file, in order (the keys under the top-level `services:`)."""
    names, inside = [], False
    for line in text.splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith("services:")
        elif inside and (found := re.match(r"^  ([A-Za-z0-9_.-]+):\s*(#.*)?$", line)):
            names.append(found.group(1))
    return names


def covers(service, name):
    """Whether a Compose service belongs to an application from services.toml."""
    bases = {service.get("compose"), service.get("container", "").split(":")[0]} - {None, ""}
    return any(name == base or name.startswith(base + "-") for base in bases)


def host_items(config, host, composed):
    """The lines in a host's box, from services.toml and the host's Compose services."""
    services = config["services"]
    placed = {key: svc for key, svc in services.items()
              if any(p["host"] == host for p in svc.get("placement", []))}
    items = []
    if "caddy" in composed:
        role = ("primary proxy" if host == config["proxy"]["primary"]
                else "standby proxy" if host == config["proxy"]["standby"] else "proxy")
        items.append(f"Caddy ({role})")
    for key, svc in placed.items():
        title = TITLES.get(key) or svc.get("title") or key
        if key == "pihole":
            order = [p["host"] for p in svc["placement"]].index(host)
            title += f" ({'primary' if order == 0 else 'secondary'} DNS)"
        items.append(title)
    rest = [name for name in composed
            if name != "caddy" and (name in NAMES or not any(covers(svc, name) for svc in placed.values()))]
    rest.sort(key=lambda name: name in LAST)  # stable: Compose order otherwise
    return items + [NAMES.get(name, name) for name in rest]


def box(title, hardware, items, width):
    border = "+" + "-" * (width + 2) + "+"
    def rows(lines):
        return [f"| {line:<{width}} |" for line in lines]
    return [border, *rows([title, *hardware]), border, *rows(items), border]


def layout(config, boxes, width):
    """Primary proxy host top left, hosts it routes to on the right, the rest under it."""
    primary = config["proxy"]["primary"]
    pihole = config["services"].get("pihole", {}).get("placement", [])
    synced = [p["host"] for p in pihole[1:]]
    right = []
    for host in config["hosts"]:
        if host != primary and any(svc.get("placement", [{}])[0].get("host") == host
                                   for svc in config["services"].values() if svc.get("placement")):
            right.append(host)
    left = [primary] + [h for h in config["hosts"] if h != primary and h not in right]
    column = []
    for index, host in enumerate(left):
        if index:
            pad = " " * 15
            column += ([pad + "|", pad + "| DNS sync", pad + "v"] if host in synced else [""])
        column += boxes[host]
    stack = []
    for host in right:
        stack += ([""] if stack else []) + boxes[host]
    full = width + 4
    lines = []
    for row in range(max(len(column), len(stack))):
        a = column[row] if row < len(column) else ""
        b = stack[row] if row < len(stack) else ""
        gap = ARROW if row == 3 and stack else " " * len(ARROW)
        lines.append((a.ljust(full) + gap + b).rstrip() if b else a.rstrip())
    return "\n".join(lines)


def diagram(config, root=ROOT):
    composed = {}
    for host in config["hosts"]:
        path = root / f"docker-compose.{host}.yml"
        composed[host] = compose_services(path.read_text()) if path.exists() else []
    items = {host: host_items(config, host, composed[host]) for host in config["hosts"]}
    hardware = {host: [*config.get("hardware", {}).get(host, []),
                       *(disk["size"] for disk in registry.disks(config, host) if "size" in disk)]
                for host in config["hosts"]}
    width = max([MIN_WIDTH] + [len(h) for h in items]
                + [len(line) for v in (*items.values(), *hardware.values()) for line in v])
    boxes = {host: box(host.upper(), hardware[host], items[host], width) for host in config["hosts"]}
    return layout(config, boxes, width)


def block(text):
    return (f"{START}\n"
            "Generated by `make diagram` from `services.toml` and the Compose files; do not edit.\n\n"
            f"```\n{text}\n```\n{END}")


def replace_block(readme, text):
    start, end = readme.find(START), readme.find(END)
    if start < 0 or end < start:
        raise ValueError(f"README.md needs the {START} and {END} markers")
    return readme[:start] + block(text) + readme[end + len(END):]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if README.md is out of date")
    ap.add_argument("--print", action="store_true", help="print the diagram, change nothing")
    args = ap.parse_args(argv)
    text = diagram(registry.load())
    if args.print:
        print(text)
        return 0
    readme = ROOT / "README.md"
    try:
        new = replace_block(readme.read_text(), text)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    if new == readme.read_text():
        print("README.md diagram is up to date.")
        return 0
    if args.check:
        print("README.md diagram is out of date; run `make diagram`.", file=sys.stderr)
        return 1
    readme.write_text(new)
    print("README.md diagram updated.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
