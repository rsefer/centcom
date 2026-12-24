#!/usr/bin/env python3
"""Create the Beszel systems and network monitors that services.toml implies. Add-only.

    sync-beszel-monitors.py             create the missing systems and monitors
    sync-beszel-monitors.py --dry-run   report what would be created; change nothing

A system is added for every other host whose Compose file runs beszel-agent, at
its Tailscale IP, port 45876. One whose name or address is already in the hub is
left alone.

Desired monitors, all run from one Beszel system (the host this runs on, or
BESZEL_MONITOR_SYSTEM): an HTTP monitor for the dashboard and for every service
(https://<name>.${VPN_DOMAIN}<path>, 60s), and a TCP :53 monitor for each Pi-hole
host's Tailscale IP (30s). A service opts out with `monitor = false` in
services.toml. A monitor that already exists is matched by system, protocol,
target and port and is never changed or deleted, so hand-made edits survive and
a service removed from the registry keeps its monitor until you delete it in the
hub.

Needs a Beszel user (not read-only) who can see that system. In .env:
BESZEL_HUB_EMAIL and BESZEL_HUB_PASSWORD; BESZEL_HUB_URL defaults to
http://127.0.0.1:8090 (the hub's loopback port on its host). Without the email and
password it does nothing and exits 0. Beszel does not document this API; the
script uses the hub's PocketBase `systems` and `network_monitors` collections, so a
Beszel upgrade that changes it makes this fail with a clear error.
"""
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("centcom_services", Path(__file__).with_name("services.py"))
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)

HTTP_INTERVAL = 60
TCP_INTERVAL = 30
AGENT_PORT = "45876"


def settings():
    values = registry.read_env(ROOT / ".env")
    values.update({key: value for key, value in os.environ.items()
                   if value and key.startswith("BESZEL_")})
    return values


def normal(target):
    return target.rstrip("/")


def desired(config, values):
    """[(protocol, target, port, interval)] the registry calls for."""
    domain = values["VPN_DOMAIN"]
    wanted = [("http", f"https://{domain}", 0, HTTP_INTERVAL)]
    for name, service in config["services"].items():
        if service.get("monitor", True):
            path = service.get("path", "/")
            wanted.append(("http", f"https://{name}.{domain}" + ("" if path == "/" else path),
                           0, HTTP_INTERVAL))
    for host in registry.pihole_hosts(config):
        address = registry.host_ip(config, values, host)
        if address:
            wanted.append(("tcp", address, 53, TCP_INTERVAL))
    return wanted


class Hub:
    def __init__(self, url, email, password):
        self.url = url.rstrip("/")
        login = self.call("POST", "/api/collections/users/auth-with-password",
                          {"identity": email, "password": password})
        self.token, self.user = login["token"], login["record"]["id"]

    def call(self, method, path, body=None):
        request = urllib.request.Request(
            self.url + path, method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     **({"Authorization": self.token} if getattr(self, "token", None) else {})})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path}: HTTP {error.code} {error.read()[:300].decode(errors='replace')}")
        except (urllib.error.URLError, OSError) as error:
            raise RuntimeError(f"{method} {path}: {error}")

    def records(self, collection, fields):
        items, page = [], 1
        while True:
            result = self.call("GET", f"/api/collections/{collection}/records"
                                      f"?perPage=200&page={page}&fields={fields}")
            items += result.get("items", [])
            if page >= result.get("totalPages", 1):
                return items
            page += 1


def agent_hosts(config, root=ROOT):
    """Hosts whose Compose file runs a Beszel agent."""
    return [host for host in config["hosts"]
            if "\n  beszel-agent:\n" in (root / f"docker-compose.{host}.yml").read_text()]


def sync_systems(config, values, hub, hub_system, hosts, dry_run=False, out=print):
    """Create the hub systems missing for hosts; return how many."""
    rows = hub.records("systems", "name,host")
    names, addresses = {row["name"] for row in rows}, {row["host"] for row in rows}
    created = 0
    for name in hosts:
        address = registry.host_ip(config, values, name)
        # The hub's own host is reached over a socket, set up by hand.
        if name == hub_system or name in names or not address or address in addresses:
            continue
        if dry_run:
            out(f"Would add system {name} at {address}:{AGENT_PORT}")
        else:
            hub.call("POST", "/api/collections/systems/records",
                     {"name": name, "host": address, "port": AGENT_PORT, "users": [hub.user]})
            out(f"Added system {name} at {address}:{AGENT_PORT}")
        created += 1
    return created


def sync(config, values, hub, system_name, dry_run=False, out=print):
    """Create missing monitors; return how many were (or would be) created."""
    systems = {row["name"]: row["id"] for row in hub.records("systems", "id,name")}
    if system_name not in systems:
        raise RuntimeError(f"no Beszel system named {system_name!r} "
                           f"(have: {', '.join(sorted(systems)) or 'none'}); "
                           "set BESZEL_MONITOR_SYSTEM")
    have = {(row["system"], row["protocol"], normal(row["target"]), row.get("port") or 0)
            for row in hub.records("network_monitors", "system,protocol,target,port")}
    created = 0
    for protocol, target, port, interval in desired(config, values):
        if (systems[system_name], protocol, normal(target), port) in have:
            continue
        label = f"{protocol} {target}" + (f":{port}" if port else "")
        if dry_run:
            out(f"Would create {label} on {system_name} every {interval}s")
        else:
            body = {"system": systems[system_name], "protocol": protocol, "target": target,
                    "interval": interval, "enabled": True}
            if port:
                body["port"] = port
            hub.call("POST", "/api/collections/network_monitors/records", body)
            out(f"Created {label} on {system_name} every {interval}s")
        created += 1
    if not created:
        out(f"Beszel monitors already cover every service on {system_name}.")
    return created


def main(argv):
    if set(argv) - {"--dry-run"}:
        print(__doc__, file=sys.stderr)
        return 2
    values = settings()
    email, password = values.get("BESZEL_HUB_EMAIL"), values.get("BESZEL_HUB_PASSWORD")
    if not (email and password):
        print("Beszel sync skipped: set BESZEL_HUB_EMAIL and BESZEL_HUB_PASSWORD in .env")
        return 0
    if not values.get("VPN_DOMAIN"):
        print("Set VPN_DOMAIN in .env", file=sys.stderr)
        return 1
    try:
        config = registry.load()
        hub = Hub(values.get("BESZEL_HUB_URL", "http://127.0.0.1:8090"), email, password)
        system = values.get("BESZEL_MONITOR_SYSTEM") or socket.gethostname().split(".")[0]
        dry_run = "--dry-run" in argv
        sync_systems(config, values, hub, system, agent_hosts(config), dry_run=dry_run)
        sync(config, values, hub, system, dry_run=dry_run)
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(f"Beszel sync: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
