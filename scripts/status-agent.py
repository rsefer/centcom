#!/usr/bin/env python3

from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import urllib.error


spec = importlib.util.spec_from_file_location("check_services", Path(__file__).with_name("check-services.py"))
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)
BACKUP_MARKER = Path("/state/last-backup.json")
DRILL_MARKER = Path("/state/last-drill.json")
IMAGES_MARKER = Path("/state/last-images.json")
SELFHEAL_DIR = Path("/selfheal")
UPTIME_FILE = Path("/proc/uptime")
DISKS_DIR = Path("/disks")


def backup_status():
    try:
        with BACKUP_MARKER.open() as marker:
            data = json.load(marker)
        if (not isinstance(data, dict) or not isinstance(data.get("offsite"), bool)
                or not isinstance(data.get("last_success"), str)):
            raise ValueError("invalid backup marker")
        datetime.fromisoformat(data["last_success"].replace("Z", "+00:00"))
        return {"last_success": data["last_success"], "offsite": data["offsite"]}
    except FileNotFoundError:
        return {"last_success": None, "offsite": None}
    except (OSError, ValueError, TypeError, KeyError) as error:
        return {"last_success": None, "offsite": None, "error": str(error)}


def drill_status():
    """The restore drill's last run and last pass, published by restore-drill.py."""
    try:
        with DRILL_MARKER.open() as marker:
            data = json.load(marker)
        if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
            raise ValueError("invalid drill marker")
        result = {"ok": data["ok"]}
        for key in ("time", "ok_time"):
            value = data.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError("invalid drill marker")
                datetime.fromisoformat(value.replace("Z", "+00:00"))
            result[key] = value
        return result
    except FileNotFoundError:
        return {"ok": None}
    except (OSError, ValueError, TypeError) as error:
        return {"ok": None, "error": str(error)}


def images_status():
    """The weekly image check's result, published by check-images.py --local."""
    try:
        with IMAGES_MARKER.open() as marker:
            data = json.load(marker)
        behind = data.get("behind") if isinstance(data, dict) else None
        if (not isinstance(data.get("time"), str) or not isinstance(data.get("checked"), int)
                or not isinstance(behind, list) or not all(isinstance(line, str) for line in behind)):
            raise ValueError("invalid images marker")
        datetime.fromisoformat(data["time"].replace("Z", "+00:00"))
        result = {"time": data["time"], "checked": data["checked"], "behind": [line[:200] for line in behind[:20]]}
        unchecked = data.get("unchecked")
        if isinstance(unchecked, list) and unchecked:
            result["unchecked"] = [str(line)[:200] for line in unchecked[:20]]
        return result
    except FileNotFoundError:
        return {"time": None}
    except (OSError, ValueError, TypeError, AttributeError) as error:
        return {"time": None, "error": str(error)}


def disk_status(path=None):
    """Use of the filesystem holding /var/lib (the self-heal mount), the one Docker fills."""
    try:
        total, used, free = shutil.disk_usage(path or SELFHEAL_DIR)
    except OSError as error:
        return {"error": str(error)}
    percent = used / (used + free) * 100 if used + free else 0
    return {"percent": round(percent, 1), "free_bytes": free, "total_bytes": total}


def extra_disks(entries):
    """The host's drives from services.toml [disks]. One that is not mounted shows the
    system disk's folder instead, so it is told apart by device."""
    result = []
    for disk in entries:
        path = DISKS_DIR / disk["name"]
        row = {"name": disk["name"], "label": disk["label"]}
        if disk.get("fills"):
            row["fills"] = True
        try:
            row["mounted"] = path.stat().st_dev != SELFHEAL_DIR.stat().st_dev
        except OSError as error:
            row.update(mounted=False, error=str(error))
        if row["mounted"]:
            row.update(disk_status(path))
        result.append(row)
    return result


def root_disk():
    """The device the host runs from (sda2, mmcblk0p2), found through a folder mounted from it."""
    try:
        device = SELFHEAL_DIR.stat().st_dev
        return Path(os.readlink(f"/sys/dev/block/{os.major(device)}:{os.minor(device)}")).name
    except OSError:
        return None


def selfheal_status():
    result = {"uptime_seconds": None, "events": []}
    try:
        result["uptime_seconds"] = int(float(UPTIME_FILE.read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        pass
    try:
        lines = (SELFHEAL_DIR / "events.log").read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return result
    except OSError as error:
        result["error"] = str(error)
        return result
    result["events"] = [line[:200] for line in lines[-5:]]
    return result


def dns_status(server, primary, domain, standby=None):
    try:
        addresses = checks.dns_lookup(server, f"rss.{domain}")
        if len(addresses) != 1 or addresses[0] not in (primary, standby):
            return {"ok": False, "error": "Unexpected DNS answer"}
        return {"ok": True, "proxy": "primary" if primary in addresses else "standby"}
    except (OSError, ValueError, UnicodeError) as error:
        return {"ok": False, "error": str(error)}


def ssh_status(entries, address):
    result = []
    for entry in entries:
        error = checks.registry.ssh_error(address, entry["port"])
        row = {"name": entry["name"], "label": entry["label"], "ok": error is None}
        if error:
            row["error"] = error
        result.append(row)
    return result


def status():
    domain = os.environ["VPN_DOMAIN"]
    primary = os.environ["DNS_PRIMARY_PROXY"]
    servers = json.loads(os.environ["DNS_RESOLVERS"])
    host = os.environ["STATUS_HOST"]
    config = checks.registry.load()
    return {
        "host": host,
        "backup": backup_status(),
        "drill": drill_status(),
        "images": images_status(),
        "disk": disk_status(),
        "root_disk": root_disk(),
        "disks": extra_disks(checks.registry.disks(config, host)),
        "ssh": ssh_status(checks.registry.ssh_checks(config, host), os.environ.get("STATUS_ADDRESS")),
        "selfheal": selfheal_status(),
        "dns": {
            name: dns_status(server, primary, domain, os.environ.get("DNS_STANDBY_PROXY"))
            for name, server in servers.items() if server
        },
    }


def application_status(service, path, domain):
    url = f"https://{service}.{domain}{path}"
    try:
        return {"ok": True, "status": checks.check_url(url)}
    except urllib.error.HTTPError as error:
        return {"ok": False, "error": f"HTTP {error.code}"}
    except (OSError, urllib.error.URLError, ValueError) as error:
        return {"ok": False, "error": str(error)}


def applications_status():
    domain = os.environ["VPN_DOMAIN"]
    applications = checks.registry.applications(checks.registry.load())
    with ThreadPoolExecutor(max_workers=len(applications)) as executor:
        futures = {
            service: executor.submit(application_status, service, path, domain)
            for service, path in applications.items()
        }
        return {"applications": {service: future.result() for service, future in futures.items()}}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            result = {"ok": True}
        elif self.path == "/":
            result = status()
        elif self.path == "/status/applications":
            result = applications_status()
        else:
            self.send_error(404)
            return
        data = json.dumps(result).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    for key in ("VPN_DOMAIN", "DNS_PRIMARY_PROXY", "DNS_RESOLVERS", "STATUS_HOST"):
        if not os.environ.get(key):
            raise SystemExit(f"{key} must be set")
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
