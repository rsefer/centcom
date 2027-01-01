#!/usr/bin/env python3
"""Email when something needs attention and nobody is looking at the dashboard.

Run every 5 minutes from cron on every host (setup-cron.sh installs it).

Every host checks itself:
* backups overdue: $BACKUP_ROOT/.last-success (default ~/centcom-backups) is more
  than 48 hours old, the dashboard's threshold. A failed backup also emails at
  once from backup.sh; this catches a backup that never ran.
* the encrypted Vaultwarden backup (scripts/backup-vaultwarden.sh) is more than 48
  hours old, on the host that runs Vaultwarden once VAULTWARDEN_AGE_RECIPIENT is set.
* off-site backup missing: when BACKUP_S3_BUCKET is set, the newest backup
  directory actually listed in the bucket is more than 48 hours old (or the
  bucket cannot be listed). backup.sh already fails when its sync fails; this
  catches the bucket changing underneath it (an expired key, a lifecycle rule
  deleting too early, a deleted prefix). Listed at most every 6 hours.
* self-heal gave up: the newest /var/lib/centcom-selfheal/events.log line says
  "reboot suppressed", the dashboard's "Needs attention".
* disk nearly full: a filesystem holding / , /var/lib/docker or the backups is at
  85% or more (df's measure). A full disk stops Docker, the databases and the
  backup itself, and the host's own email may not get out by then. Paths on the same
  filesystem are one alert. It clears below 80%.
* SSH server down: each services.toml [ssh] entry on the host (dev) must send an
  SSH banner; the tailnet policy keeps other hosts off that port.
* failing containers: restarting, unhealthy or never becoming healthy.
* agent egress firewall: on a host that runs dev, OpenClaw or Hermes, `dev-firewall.sh
  check` passes (its unit is active and matches the current rules).
* restore drill overdue: $BACKUP_ROOT/.last-drill (written by scripts/restore-drill.py,
  monthly from cron) records no passing drill in the last 45 days. A failing
  drill also emails at once from the drill itself.

One host also probes the others, so a dead host cannot report itself: the
DNS_FAILOVER_HOST from .env, else the first host in services.toml without a
Pi-hole (the host that runs dns-failover.py). It checks
* that dns-failover.py is still completing runs: its `state.json` (in
  /var/lib/centcom-dns-failover) was rewritten in the last 10 minutes.
  Skipped when that directory does not exist, i.e. the timer was never installed.
* each host's status agent (http://<tailscale ip>:<status port>/healthz), and
* that a host listed in services.toml [root_disk] runs from that disk, not a fallback, and
* each dashboard application's HTTPS URL; redirects and authentication
  challenges count as up, as they do on the dashboard, and
* the standby proxy: scripts/check-proxy.sh against its Tailscale IP, and its
  certificate, which must have more than 14 days left. The standby serves no
  traffic until failover, so without this a broken standby is found out when it
  is needed.
* the primary proxy's certificate, with the same 14-day limit. Caddy renews it
  at 30 days, so this fires only when renewal has been failing for about two
  weeks; an unreachable primary is reported by the host and application probes.

Nothing could report the probe host's own failure, so the last other host in
services.toml (westcom) checks that one host's status agent and nothing else.

A problem must persist for 3 runs (15 minutes) before probes email, then emails
once, repeats after 6 hours (24 for backups and self-heal) while it lasts, and
emails once more when it clears. A message that fails to send is retried on
the next run. Steady state prints nothing.

Email from these hosts cannot say that all of them, or their network, are down. With
HEARTBEAT_URL set, each run also requests that URL, so an outside dead-man's switch
can report the silence.

    alert-watch.py             one run
    alert-watch.py --dry-run   report what would be sent; no email and no state

Needs SMTP_* and DNS_ALERT_* in .env (see alerts.py). State: ~/.local/state/centcom-alerts.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import fcntl
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


alerts = load("alerts", "alerts.py")
checks = load("check_services", "check-services.py")
registry = checks.registry

BACKUP_MAX_AGE = datetime.timedelta(hours=48)
OFFSITE_CHECK_EVERY = 6 * 3600
AWS_CLI_IMAGE = "amazon/aws-cli:2.27.49"  # keep in step with scripts/backup.sh
DRILL_MAX_AGE = datetime.timedelta(days=45)
CERT_WARN_DAYS = 14
SELFHEAL_EVENTS = Path("/var/lib/centcom-selfheal/events.log")
FAILOVER_STATE = Path("/var/lib/centcom-dns-failover")  # the systemd unit's state directory
FAILOVER_MAX_AGE = 10 * 60  # dns-failover.py completes a run every minute
DISK_WARN_PERCENT = 85
DISK_CLEAR_PERCENT = 80  # hysteresis: an alert clears only below this
DISK_PATHS = (Path("/"), Path("/var/lib/docker"))
PROBE_CONFIRM = 3
PROBE_REMIND = 6 * 3600
LOCAL_REMIND = 24 * 3600


# --- Episode tracking (pure) -------------------------------------------------

def track(state, key, active, now, confirm=1, remind=None):
    """Update state[key]; return 'start', 'remind' or 'end' when an email is due.

    A change needs `confirm` consecutive observations. 'start' repeats on every
    run until acknowledge() records it as sent, so a failed send is retried.
    """
    entry = state.setdefault(key, {"active": False, "streak": 0, "alerted": None})
    if active != entry["active"]:
        entry["streak"] += 1
        if entry["streak"] < confirm:
            return None
        entry["active"], entry["streak"] = active, 0
    else:
        entry["streak"] = 0
    if entry["active"]:
        if entry["alerted"] is None:
            return "start"
        if remind and now - entry["alerted"] >= remind:
            return "remind"
    elif entry["alerted"] is not None:
        return "end"
    return None


def acknowledge(state, key, kind, now):
    state[key]["alerted"] = None if kind == "end" else now


# --- Local checks (pure) -----------------------------------------------------

def parse_time(text):
    return datetime.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))


def backup_overdue(marker, now, first_seen, host):
    """marker: text of .last-success or None. Return (overdue, detail)."""
    now_time = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    try:
        last = parse_time(marker) if marker else None
    except ValueError:
        last = None
    if last is None:
        # A host that has never completed a backup is only flagged once the
        # watcher itself has been running for longer than the limit.
        since = datetime.datetime.fromtimestamp(first_seen, datetime.timezone.utc)
        detail = f"No successful backup is recorded on {host} (checked since {since:%F %T} UTC)."
        return now_time - since > BACKUP_MAX_AGE, detail
    age = now_time - last
    hours = int(age.total_seconds() // 3600)
    detail = (f"Backups are overdue on {host}: the last success was {last:%F %T} UTC "
              f"({hours} hours ago; the limit is {BACKUP_MAX_AGE.days * 24}).")
    return age > BACKUP_MAX_AGE, detail


def offsite_prefix(env, host):
    """The key prefix backup.sh syncs this host's backups to."""
    return f"{(env.get('BACKUP_S3_PREFIX') or 'centcom').rstrip('/')}/{host}"


def list_offsite(env, host):
    """Name of the newest backup directory in the bucket (YYYYMMDD-HHMMSS), or None."""
    url = f"s3://{env['BACKUP_S3_BUCKET']}/{offsite_prefix(env, host)}/"
    flags, environment = registry.aws_docker(env)
    result = subprocess.run(
        ["docker", "run", "--rm", *flags, AWS_CLI_IMAGE, "s3", "ls", url],
        capture_output=True, text=True, timeout=120, env=environment)
    if result.returncode != 0:
        raise OSError((result.stderr.strip().splitlines() or ["aws s3 ls failed"])[-1])
    names = re.findall(r"PRE (\d{8}-\d{6})/", result.stdout)
    return max(names) if names else None


def offsite_row(env, state, now, host, lister=list_offsite):
    """Row for the off-site backup check, or None when no bucket is configured."""
    bucket = env.get("BACKUP_S3_BUCKET")
    if not bucket:
        return None
    cache = state.setdefault("offsite", {})
    error = None
    if now - cache.get("checked", 0) >= OFFSITE_CHECK_EVERY:
        try:
            cache.update(checked=now, newest=lister(env, host))
        except (OSError, subprocess.SubprocessError) as problem:
            error = str(problem) or type(problem).__name__
    where = f"s3://{bucket}/{offsite_prefix(env, host)}/"
    if error:
        # A listing that cannot run is retried every run (nothing is cached), and
        # only reported once it persists.
        detail, active = f"Could not list {where}: {error}.", True
    else:
        newest = cache.get("newest")
        marker = None
        if newest:
            # Directory names are the host's local time when backup.sh ran.
            marker = datetime.datetime.strptime(newest, "%Y%m%d-%H%M%S").astimezone().isoformat()
        active, detail = backup_overdue(marker, now, state.setdefault("first_seen", now), host)
        detail = (detail.replace("Backups are overdue on", "The newest off-site backup is overdue for")
                  .replace("No successful backup is recorded on", "No off-site backup was found for")
                  .replace("the last success was", f"the newest in {where} is"))
    return {"key": "offsite-backup", "label": "off-site backup missing", "active": active,
            "detail": detail, "recovered": f"The off-site backup for {host} is current again.",
            "confirm": 3 if error else 1, "remind": LOCAL_REMIND}


def drill_overdue(marker, now, first_seen, host):
    """marker: text of .last-drill (JSON with "ok_time", the last passing run) or None.

    Return (overdue, detail). Only a passing drill counts; a host that has never
    passed one is flagged once the watcher itself is older than the limit.
    """
    now_time = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    last = None
    try:
        last = parse_time(json.loads(marker)["ok_time"]) if marker else None
    except (ValueError, KeyError, TypeError):
        pass
    if last is None:
        since = datetime.datetime.fromtimestamp(first_seen, datetime.timezone.utc)
        detail = (f"No passing restore drill is recorded on {host} (checked since {since:%F %T} UTC). "
                  "Run `make restore-drill` on it.")
        return now_time - since > DRILL_MAX_AGE, detail
    age = now_time - last
    detail = (f"The last passing restore drill on {host} was {last:%F %T} UTC ({age.days} days ago; "
              f"the limit is {DRILL_MAX_AGE.days}). Run `make restore-drill` and read its output.")
    return age > DRILL_MAX_AGE, detail


def disk_rows(paths, tracked, host, usage=shutil.disk_usage):
    """Rows for filesystems at or over DISK_WARN_PERCENT, one per distinct filesystem.

    Paths that do not exist (or cannot be read) are skipped. An alert already
    active stays active until usage drops below DISK_CLEAR_PERCENT, so a disk
    hovering around the limit does not flap.
    """
    groups = {}
    for path in paths:
        try:
            groups.setdefault(os.stat(path).st_dev, []).append(str(path))
        except OSError:
            continue
    rows = []
    for names in groups.values():
        try:
            total, used, free = usage(names[0])
        except OSError:
            continue
        percent = used / (used + free) * 100 if used + free else 0
        key = f"disk:{names[0]}"
        was_active = tracked.get(key, {}).get("active", False)
        active = percent >= (DISK_CLEAR_PERCENT if was_active else DISK_WARN_PERCENT)
        where = ", ".join(names)
        rows.append({
            "key": key, "label": f"disk {percent:.0f}% full", "active": active,
            "detail": (f"The disk holding {where} on {host} is {percent:.0f}% full "
                       f"({free / 1e9:.1f} GB free of {total / 1e9:.1f} GB). Docker, the databases and "
                       "backups fail when it fills. Look at `df -h`, `docker system df` and "
                       "~/centcom-backups."),
            "recovered": f"The disk holding {where} on {host} is below {DISK_CLEAR_PERCENT}% again.",
            "confirm": PROBE_CONFIRM, "remind": LOCAL_REMIND})
    return rows


def mount_rows(entries, host, mounted=os.path.ismount):
    """One row per drive in services.toml [disks]: it has to stay mounted."""
    return [{"key": f"mount:{disk['name']}", "label": f"{disk['label']} not mounted",
             "active": not mounted(disk["path"]),
             "detail": (f"{disk['label']} is not mounted at {disk['path']} on {host}. Check its power and "
                        f"cable, then `sudo mount {disk['path']}`."),
             "recovered": f"{disk['label']} is mounted again on {host}.",
             "confirm": PROBE_CONFIRM, "remind": LOCAL_REMIND}
            for disk in entries]


def ssh_rows(config, values, host, probe=registry.ssh_error):
    """One row per SSH server in services.toml [ssh] on this host."""
    ip = registry.host_ip(config, values, host)
    rows = []
    for entry in registry.ssh_checks(config, host) if ip else []:
        error = probe(ip, entry["port"])
        rows.append({"key": f"ssh:{entry['name']}", "label": f"{entry['name']} down", "active": error is not None,
                     "detail": (f"{entry['name']} is not answering SSH at {ip}:{entry['port']} on {host}: {error}. "
                                f"Look at `docker compose ps` and `docker compose logs {entry['name']}`."),
                     "recovered": f"{entry['name']} is answering SSH again.",
                     "confirm": PROBE_CONFIRM, "remind": PROBE_REMIND})
    return rows


def check_firewall():
    """None, or why dev-firewall.sh check fails. It needs no root."""
    try:
        result = subprocess.run(["sh", str(ROOT / "scripts" / "dev-firewall.sh"), "check"],
                                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)
    if result.returncode == 0:
        return None
    return result.stderr.strip() or f"exit status {result.returncode}"


def firewall_rows(config, host, check=check_firewall):
    """A row on a host that runs agent containers, whose egress must stay filtered."""
    placed = [p for name in ("openclaw", "hermes")
              for p in config.get("services", {}).get(name, {}).get("placement", [])]
    if not (any(p["host"] == host for p in placed)
            or any(e["name"] == "dev" for e in config.get("ssh", {}).get(host, []))):
        return []
    error = check()
    return [{"key": "agent-firewall", "label": "agent egress firewall not active", "active": error is not None,
             "detail": f"The containers running agents on {host} may be unfiltered:\n  {error}",
             "recovered": f"The agent egress firewall on {host} is in place again.",
             "confirm": PROBE_CONFIRM, "remind": PROBE_REMIND}]


def container_states():
    """Each of this project's containers as (name, state, health, restarts, started); [] when
    Docker cannot be asked (the application probes report a host whose Docker is down)."""
    template = ("{{.Name}}\t{{.State.Status}}\t{{if .State.Health}}{{.State.Health.Status}}{{end}}"
                "\t{{.RestartCount}}\t{{.State.StartedAt}}")
    try:
        ids = subprocess.run(["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=centcom"],
                             capture_output=True, text=True, timeout=60, check=True).stdout.split()
        if not ids:
            return []
        # A container removed since it was listed fails the command but not the others' lines.
        output = subprocess.run(["docker", "inspect", "--format", template, *ids],
                                capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [(name.lstrip("/"), state, health, int(restarts), started)
            for name, state, health, restarts, started in
            (line.split("\t") for line in output.splitlines() if line.count("\t") == 4)]


def container_rows(containers, host, now):
    """One row per container: restarting, not healthy, or restarted by Docker just now.

    "starting" counts, as self-heal restarts an unhealthy container before three runs could see it
    unhealthy. A stopped container does not: backups and people stop them on purpose.
    """
    rows = []
    for name, state, health, restarts, started in containers:
        problem = None
        if state == "restarting":
            problem = "is restarting over and over"
        elif state == "running" and health in ("unhealthy", "starting"):
            problem = f"is not healthy (health: {health})"
        elif state == "running" and restarts and now - parse_time(started[:19] + "+00:00").timestamp() < 600:
            problem = f"keeps restarting ({restarts} times so far)"
        rows.append({"key": f"container:{name}", "label": f"{name} failing", "active": problem is not None,
                     "detail": f"The container {name} on {host} {problem}. Look at `docker logs {name}`.",
                     "recovered": f"The container {name} on {host} is running normally again.",
                     "confirm": PROBE_CONFIRM, "remind": PROBE_REMIND})
    return rows


def failover_row(directory, now, first_seen, host):
    """Row for dns-failover.py's heartbeat (state.json is rewritten by every completed run), or None
    when it is not installed on this host."""
    if not directory.is_dir():
        return None
    try:
        last = (directory / "state.json").stat().st_mtime
    except OSError:
        last = None  # never completed a run: flagged once the watcher is older than the limit
    age = now - (first_seen if last is None else last)
    minutes = int(age // 60)
    detail = (f"DNS failover has not completed a run on {host} in {minutes} minutes (it runs every "
              "minute), so Pi-hole and proxy failover are not happening. Either the timer stopped, "
              "the run is failing, or this host's Tailscale is down: `journalctl -u "
              "centcom-dns-failover -n 50`, `systemctl status centcom-dns-failover.timer`.")
    return {"key": "dns-failover", "label": "DNS failover not running", "active": age > FAILOVER_MAX_AGE,
            "detail": detail, "recovered": f"DNS failover is completing runs again on {host}.",
            "confirm": 1, "remind": LOCAL_REMIND}


def selfheal_attention(lines, host):
    if not lines or "reboot suppressed" not in lines[-1]:
        return False, ""
    recent = "\n".join("  " + line for line in lines[-3:])
    return True, (f"Self-heal has stopped rebooting {host} and needs manual attention. "
                  f"Latest events:\n{recent}")


# --- Probes ------------------------------------------------------------------

def probe_agent(ip, port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{ip}:{port}/healthz", timeout=5):
            return None
    except (OSError, urllib.error.URLError, ValueError) as error:
        return str(error)


def probe_root_disk(ip, port):
    """The status agent's answer about the disk its host runs from; raises if it cannot be asked."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://{ip}:{port}/", timeout=20) as response:
        return json.load(response).get("root_disk")


def root_disk_rows(config, values, only=None):
    """Rows for hosts in services.toml [root_disk]. No row when the host cannot be asked
    (the host probe reports that)."""
    rows = []
    for name, prefix in config.get("root_disk", {}).items():
        ip = registry.host_ip(config, values, name)
        if not ip or (only is not None and name not in only):
            continue
        try:
            disk = probe_root_disk(ip, config["status"]["port"])
        except (OSError, ValueError):
            continue
        # An old copy of the host also runs old code, which reports no disk at all.
        found = f"is running from {disk}" if disk else "does not say which disk it runs from"
        rows.append({"key": f"root-disk:{name}", "label": f"{name} on the wrong disk",
                     "active": not str(disk or "").startswith(prefix),
                     "detail": (f"{name} {found}; it should be a {prefix}* device. It may be serving old "
                                "data from a fallback disk: do not save anything to its apps, check the "
                                "drive and power, then reboot it (docs/hosts.md)."),
                     "recovered": f"{name} is running from the right disk again.",
                     "confirm": PROBE_CONFIRM, "remind": PROBE_REMIND})
    return rows


def probe_app(url):
    try:
        checks.check_url(url)
        return None
    except urllib.error.HTTPError as error:
        return f"HTTP {error.code}"
    except (OSError, urllib.error.URLError, ValueError) as error:
        return str(error)


def probe_standby(domain, ip):
    """Run check-proxy.sh against the standby proxy; return an error or None."""
    try:
        result = subprocess.run(["sh", str(ROOT / "scripts" / "check-proxy.sh"), domain, ip],
                                capture_output=True, text=True, timeout=240)
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)
    if result.returncode == 0:
        return None
    return "; ".join(result.stderr.strip().splitlines()) or f"exit status {result.returncode}"


def cert_days_left(domain, ip, now):
    """Days until the certificate the proxy at ip serves for domain expires.

    Returns None when it cannot be read; probe_standby reports that failure.
    """
    context = ssl.create_default_context()
    try:
        with socket.create_connection((ip, 443), timeout=10) as raw, \
                context.wrap_socket(raw, server_hostname=domain) as tls:
            expires = ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])
    except (OSError, ValueError, KeyError):
        return None
    return (expires - now) / 86400


def cert_row(role, name, domain, days):
    """None when the certificate could not be read, which says nothing either way."""
    if days is None:
        return None
    expiring = days < CERT_WARN_DAYS
    return {"key": f"{role}:cert", "label": f"{role} proxy certificate expiring", "active": expiring,
            "detail": (f"The {role} proxy {name} serves a certificate for {domain} that expires in "
                       f"{days:.0f} days. Caddy should renew it at 30; check its logs and the Route 53 "
                       f"credentials." if expiring else ""),
            "recovered": f"The {role} proxy {name} has a fresh certificate again.",
            "confirm": PROBE_CONFIRM, "remind": LOCAL_REMIND}


def standby_rows(config, values, now):
    """Rows for the standby proxy's checks and for both proxies' certificates.

    An unreadable certificate raises nothing here: the standby's checks and the
    application probes report a proxy that is down or cannot complete TLS.
    """
    domain = values.get("VPN_DOMAIN")
    primary = config.get("proxy", {}).get("primary")
    standby = config.get("proxy", {}).get("standby")
    ip = registry.host_ip(config, values, standby) if standby else None
    if not (domain and ip):
        return []
    error = probe_standby(domain, ip)
    rows = [
        {"key": "standby:proxy", "label": "standby proxy failing", "active": error is not None,
         "detail": (f"The standby proxy {standby} ({ip}) is failing its checks, so failover to it "
                    f"would not work:\n  {error}"),
         "recovered": f"The standby proxy {standby} passes its checks again.",
         "confirm": PROBE_CONFIRM, "remind": PROBE_REMIND},
        cert_row("standby", standby, domain, cert_days_left(domain, ip, now)),
    ]
    primary_ip = registry.host_ip(config, values, primary) if primary and primary != standby else None
    if primary_ip:
        rows.append(cert_row("primary", primary, domain, cert_days_left(domain, primary_ip, now)))
    return [row for row in rows if row]


def probe_host_name(config, values):
    """The one host that probes the others."""
    pinned = values.get("DNS_FAILOVER_HOST")
    if pinned:
        return pinned
    with_pihole = set(registry.pihole_hosts(config))
    return next((h for h in config["hosts"] if h not in with_pihole), None)


def watcher_host_name(config, values):
    """The host that watches the probe host, which cannot report its own failure.

    It is the last host in services.toml other than the probe host (westcom), and
    it checks only that one host.
    """
    probe = probe_host_name(config, values)
    others = [h for h in config["hosts"] if h != probe]
    return others[-1] if probe and others else None


def probe_checks(config, values, host, only=None):
    """Return check dicts for host and application reachability.

    With only=[hosts], check just those hosts' status agents (no applications).
    """
    domain, port = values.get("VPN_DOMAIN"), config["status"]["port"]
    targets = {}
    for name in config["hosts"]:
        ip = registry.host_ip(config, values, name)
        if ip and (only is None or name in only):
            targets[f"host:{name}"] = (f"{name} unreachable", name, ip, port, None)
    if domain and only is None:
        for name, path in registry.applications(config).items():
            url = f"https://{name}.{domain}{path}"
            targets[f"app:{name}"] = (f"{name} down", name, None, None, url)

    def run(target):
        _, _, ip, agent_port, url = target
        return probe_app(url) if url else probe_agent(ip, agent_port)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(zip(targets, pool.map(run, targets.values())))
    rows = []
    for key, (label, name, ip, agent_port, url) in targets.items():
        error = results[key]
        if key.startswith("host:"):
            detail = f"{name}'s status agent at {ip}:{agent_port} is unreachable: {error}"
            if only is not None:
                detail += (f"\n  {name} also runs DNS and proxy failover and probes the other hosts, "
                           f"so none of that is happening and {host} is the only one watching.")
        else:
            detail = f"{name} is failing at {url}: {error}"
        rows.append({"key": key, "label": label, "active": error is not None, "detail": detail,
                     "recovered": f"{label.rsplit(' ', 1)[0]} is reachable again.",
                     "confirm": PROBE_CONFIRM, "remind": PROBE_REMIND})
    return rows


# --- Evaluation (pure) -------------------------------------------------------

def evaluate(state, rows, now):
    """Return [(key, kind, label, text)] for each email due."""
    due = []
    for row in rows:
        kind = track(state, row["key"], row["active"], now, row["confirm"], row["remind"])
        if kind:
            text = row["recovered"] if kind == "end" else row["detail"]
            due.append((row["key"], kind, row["label"], text))
    return due


def compose(host, due):
    problems = [label for _, kind, label, _ in due if kind != "end"]
    recovered = [label for _, kind, label, _ in due if kind == "end"]
    parts = []
    if problems:
        parts.append(", ".join(problems))
    if recovered:
        parts.append("recovered: " + ", ".join(recovered))
    body = "\n\n".join(f"* {text}" for _, _, _, text in due)
    return f"[centcom] {host}: " + "; ".join(parts), f"{body}\n\nChecked from {host}.\n"


# --- Main --------------------------------------------------------------------

def heartbeat(url):
    """Tell the outside dead-man's switch this host ran. The URL is a secret: never logged."""
    if not url:
        return
    try:
        with urllib.request.urlopen(url, timeout=10):
            pass
    except (OSError, ValueError, http.client.HTTPException) as error:
        log(f"heartbeat failed: {type(error).__name__}")

def read_text(path):
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return None


def state_dir():
    return Path(os.environ.get("CENTCOM_ALERT_STATE") or Path.home() / ".local" / "state" / "centcom-alerts")


def log(message):
    print(f"{datetime.datetime.now():%F %T} {message}", flush=True)


def local_rows(env, state, now, host, selfheal_path=SELFHEAL_EVENTS, vault=False,
               offsite_lister=list_offsite, disk_paths=None, extra_disks=()):
    state.setdefault("first_seen", now)
    root = Path(env.get("BACKUP_ROOT") or Path.home() / "centcom-backups")
    overdue, backup_detail = backup_overdue(read_text(root / ".last-success"), now,
                                            state["first_seen"], host)
    rows = [{"key": "backup", "label": "backup overdue", "active": overdue,
             "detail": backup_detail, "recovered": f"Backups are current again on {host}.",
             "confirm": 1, "remind": LOCAL_REMIND}]
    if vault:
        overdue, detail = backup_overdue(read_text(root / "vaultwarden" / ".last-success"), now,
                                         state["first_seen"], host)
        detail = (detail.replace("Backups are overdue", "The encrypted Vaultwarden backup is overdue")
                  .replace("No successful backup", "No successful Vaultwarden backup"))
        rows.append({"key": "vaultwarden-backup", "label": "Vaultwarden backup overdue",
                     "active": overdue, "detail": detail,
                     "recovered": f"The Vaultwarden backup is current again on {host}.",
                     "confirm": 1, "remind": LOCAL_REMIND})
    offsite = offsite_row(env, state, now, host, offsite_lister)
    if offsite:
        rows.append(offsite)
    overdue, detail = drill_overdue(read_text(root / ".last-drill"), now, state["first_seen"], host)
    rows.append({"key": "restore-drill", "label": "restore drill overdue", "active": overdue,
                 "detail": detail, "recovered": f"A restore drill has passed on {host}.",
                 "confirm": 1, "remind": LOCAL_REMIND})
    if disk_paths is None:
        disk_paths = [*DISK_PATHS, root]
    # An unmounted drive's folder is on the system disk and folds into that row.
    disk_paths = [*disk_paths, *(Path(disk["path"]) for disk in extra_disks if not disk.get("fills"))]
    rows += disk_rows(disk_paths, state.get("checks", {}), host)
    rows += mount_rows(extra_disks, host)
    events = read_text(selfheal_path)
    if events is not None:
        attention, detail = selfheal_attention(events.splitlines(), host)
        rows.append({"key": "selfheal", "label": "self-heal needs attention", "active": attention,
                     "detail": detail, "recovered": f"Self-heal no longer reports a suppressed reboot on {host}.",
                     "confirm": 1, "remind": LOCAL_REMIND})
    return rows


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    directory = state_dir()
    if args.dry_run:
        return run(args, directory)
    directory.mkdir(parents=True, exist_ok=True)
    # Cron starts a run every 5 minutes; a slow one (probes that time out) must not
    # overlap the next and race it on the state file.
    with (directory / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("the previous run is still going; skipping this one")
            return 0
        return run(args, directory)


def run(args, directory):
    env = alerts.settings()
    host = socket.gethostname().split(".")[0]
    now = datetime.datetime.now(datetime.timezone.utc).timestamp()
    state_file = directory / "state.json"
    try:
        state = json.loads(state_file.read_text())
    except (OSError, ValueError):
        state = {}
    tracked = state.setdefault("checks", {})

    config = None
    try:
        config = registry.load()
    except (OSError, ValueError) as error:
        log(f"services.toml: {error}")
    # The encrypted Vaultwarden backup only exists once a recipient key is configured.
    vault = bool(config and env.get("VAULTWARDEN_AGE_RECIPIENT") and host in {
        p["host"] for p in config["services"].get("vaultwarden", {}).get("placement", [])})
    rows = local_rows(env, state, now, host, vault=vault,
                      extra_disks=registry.disks(config, host) if config else ())
    rows += container_rows(container_states(), host, now)
    if config:
        try:
            rows += ssh_rows(config, env, host)
            rows += firewall_rows(config, host)
            probe = probe_host_name(config, env)
            if probe == host:
                rows += probe_checks(config, env, host)
                rows += root_disk_rows(config, env, only=[n for n in config["hosts"] if n != host])
                rows += standby_rows(config, env, now)
                row = failover_row(FAILOVER_STATE, now, state["first_seen"], host)
                if row:
                    rows.append(row)
            elif watcher_host_name(config, env) == host:
                rows += probe_checks(config, env, host, only=[probe])
                rows += root_disk_rows(config, env, only=[probe])
        except (OSError, ValueError, KeyError) as error:
            log(f"services.toml: {error}")

    due = evaluate(tracked, rows, now)
    if due:
        subject, body = compose(host, due)
        if args.dry_run:
            log(f"dry-run: would send '{subject}'\n{body}")
        else:
            log(f"sending '{subject}'")
            sent = alerts.send_email(env, subject, body)
            # Without SMTP settings there is nothing to retry, so do not nag;
            # a configured server that failed is retried on the next run.
            if sent or not alerts.configured(env):
                for key, kind, _, _ in due:
                    acknowledge(tracked, key, kind, now)
    if not args.dry_run:
        directory.mkdir(parents=True, exist_ok=True)
        temp = state_file.with_suffix(".tmp")
        temp.write_text(json.dumps(state, indent=1))
        temp.replace(state_file)
        heartbeat(env.get("HEARTBEAT_URL"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
