#!/usr/bin/env python3
"""Rebuild this host's data from one backup, service by service (run on the host).

    restore-host.py --list             show the backups available from each source
    restore-host.py                    restore the newest backup from any source
    restore-host.py --source s3        local, replica or s3 (default: the newest of any)
    restore-host.py --at 20261218-031500   a specific timestamp instead of the newest
    restore-host.py --only vault,keep  just those services (names from --list)
    restore-host.py --check            verify the backup and show the plan, change nothing
    restore-host.py --yes              skip the confirmation

Use it after `make new-host` has replaced a dead Pi: the host runs, but its volumes are
empty. For each application in the `backup` table of services.toml that runs here (plus
Pi-hole, Beszel, Caddy, FreshRSS and GoLink, whose backups are bespoke) it
  1. checks the archives with the restore drill's checks (expect_files, expect_rows,
     SQLite integrity, and for Postgres that the archive's major version matches the
     image), before anything is stopped;
  2. stops the service, restores each archive with scripts/restore.sh, starts it again;
  3. runs the post-restore step (Pi-hole gravity, FreshRSS subscriptions) and confirms the
     service stays up;
and then reports pass or fail per service. A service whose archives fail the checks is left
untouched. Steps that cannot be automated (Karakeep's search reindex) are listed at the end.

The `env` file in a backup is not restored: 1Password is the source of truth for .env.
Settings come from .env like backup.sh: BACKUP_ROOT, BACKUP_S3_BUCKET, BACKUP_S3_PREFIX,
BACKUP_REPLICA_HOST, BACKUP_REPLICA_DIR. A backup from S3 or the replica is downloaded
into a scratch directory under BACKUP_ROOT first, which needs space for one backup.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
SOURCES = ("local", "replica", "s3")
REPLICA_PATH = re.compile(r"^[A-Za-z0-9._@/-]+$")
SETTLE = 5          # seconds a started service must stay up
START_TIMEOUT = 90  # seconds to wait for a started service to be running


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


registry = load_module("centcom_services", "services.py")
drill = load_module("centcom_restore_drill", "restore-drill.py")

PIHOLE_GRAVITY = ("cp /etc/pihole/gravity-config.db /etc/pihole/gravity.db"
                  " && chown pihole:pihole /etc/pihole/gravity.db && pihole -g")

# Services whose backup code is hand-written in scripts/backup.sh. `gate` is the Compose service
# a host must run for the backup to exist; `services` are stopped around the restore.
BESPOKE = [
    {"name": "pihole", "gate": "pihole", "services": ["pihole"], "archives": ["pihole_data", "pihole_dnsmasq"]},
    {"name": "beszel", "gate": "beszel", "services": ["beszel"], "archives": ["beszel_data"]},
    {"name": "beszel-agent", "gate": "beszel-agent", "services": ["beszel-agent"],
     "archives": ["beszel_agent_data"]},
    {"name": "caddy", "gate": "caddy", "services": ["caddy"], "archives": ["caddy_data"]},
    {"name": "freshrss", "gate": "rss", "services": ["rss"],
     "archives": ["freshrss_data", "freshrss_extensions"]},
    {"name": "golink", "gate": "golink", "services": ["golink"], "archives": ["golink_data"]},
]

# After the service is back up: commands run in order (a failure fails the service), and notes
# for the steps nobody can script, printed at the end.
POST = {
    "pihole": {"commands": [["docker", "compose", "exec", "-T", "pihole", "sh", "-c", PIHOLE_GRAVITY]]},
    "freshrss": {"commands": [["sh", "scripts/restore-freshrss-subscriptions.sh"],
                              ["sh", "scripts/freshrss-category-defaults.sh"]]},
    "keep": {"manual": "Karakeep: rebuild search under Admin > Background Jobs > Reindex."},
}


def run(args, timeout=3600, input=None):
    """Run a command in the repository root, capturing its output."""
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout, input=input)


def tail(done, size=300):
    return " ".join(((done.stderr or "") + " " + (done.stdout or "")).split())[-size:]


def components(config, running):
    """Everything restorable on a host running the Compose services `running`, in restore order."""
    found = [{"name": name, "gate": service["backup"]["services"][0],
              "services": list(service["backup"]["services"]),
              "archives": [volume["name"] for volume in service["backup"]["volumes"]]}
             for name, service in config["services"].items() if "backup" in service]
    return [item for item in found + BESPOKE if item["gate"] in running]


def compose_state():
    """({service: image}, error) from the host's Compose selection."""
    done = run(["docker", "compose", "config", "--format", "json"], timeout=120)
    if done.returncode:
        return {}, f"docker compose config failed: {tail(done)}"
    try:
        loaded = json.loads(done.stdout)["services"]
    except (ValueError, KeyError):
        return {}, "unreadable docker compose config output"
    return {name: service.get("image", "") for name, service in loaded.items()}, None


# --- finding backups -------------------------------------------------------------------------

def replica_location(env):
    """(ssh host, absolute-or-$HOME-relative directory) of the replica, or None when unset."""
    host = env.get("BACKUP_REPLICA_HOST")
    if not host:
        return None
    directory = env.get("BACKUP_REPLICA_DIR") or f"centcom-backups-replica/{socket.gethostname().split('.')[0]}"
    if not REPLICA_PATH.match(host + directory) or host.startswith("-"):
        raise RuntimeError("BACKUP_REPLICA_HOST and BACKUP_REPLICA_DIR may only contain letters, "
                           "digits and ._@/-, and the host must not start with -")
    return host, directory if directory.startswith("/") else f"$HOME/{directory}"


SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]


def list_replica_stamps(env):
    location = replica_location(env)
    if location is None:
        raise RuntimeError("BACKUP_REPLICA_HOST is not set")
    host, directory = location
    done = run([*SSH, host, f'ls -1 "{directory}"'], timeout=60)
    if done.returncode:
        raise RuntimeError(f"could not list {host}:{directory}: {tail(done)}")
    return sorted(name for name in done.stdout.split() if drill.TIMESTAMP.match(name))


def download_from_replica(env, stamp, destination):
    host, directory = replica_location(env)
    remote = subprocess.Popen([*SSH, host, f'tar -C "{directory}/{stamp}" -cf - .'],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT)
    local = subprocess.run(["tar", "-xf", "-", "-C", str(destination)], stdin=remote.stdout,
                           capture_output=True, text=True)
    remote.stdout.close()
    error = remote.stderr.read().decode(errors="replace")
    if remote.wait() or local.returncode:
        raise RuntimeError(f"could not copy {stamp} from {host}: {' '.join((error + local.stderr).split())[-300:]}")


def list_sources(env, root, host_specific, wanted):
    """({source: [timestamps, oldest first]}, {source: why it is unavailable})."""
    found, unavailable = {}, {}
    for source in SOURCES:
        if wanted != "auto" and wanted != source:
            continue
        try:
            if source == "local":
                found[source] = sorted(p.name for p in root.iterdir()
                                       if p.is_dir() and drill.TIMESTAMP.match(p.name)) if root.is_dir() else []
            elif source == "replica":
                found[source] = list_replica_stamps(env)
            else:
                found[source] = drill.list_s3_stamps(env, host_specific)
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            unavailable[source] = str(error)
    return found, unavailable


def choose(found, at):
    """(source, timestamp): the newest backup, or `at`; ties go to local, then replica, then s3."""
    best = None
    for source in SOURCES:
        for stamp in found.get(source, []):
            if at and stamp != at:
                continue
            if best is None or stamp > best[1]:
                best = (source, stamp)
    return best


def fetch(env, source, stamp, root, host_specific, scratch):
    """The directory holding the chosen backup; remote ones are downloaded into `scratch`."""
    if source == "local":
        return root / stamp
    if source == "replica":
        download_from_replica(env, stamp, scratch)
    else:
        drill.download_from_s3(env, host_specific, scratch, stamp)
    return scratch


# --- verifying and restoring -----------------------------------------------------------------

def postgres_problems(item, directory, images):
    """Archives of a Postgres data directory only restore onto the same major version."""
    problems = []
    for archive in item["archives"]:
        if not archive.endswith("_pg") or not (directory / f"{archive}.tar.gz").is_file():
            continue
        wanted = {m.group(1) for service in item["services"]
                  if (m := re.match(r"^postgres:(\d+)", images.get(service, "")))}
        if not wanted:
            continue
        done = run(["docker", "run", "--rm", "-v", f"{directory}:/backup:ro", "alpine", "sh", "-c",
                    'tar xzOf "$1" ./PG_VERSION', "sh", f"/backup/{archive}.tar.gz"], timeout=600)
        have = done.stdout.strip().split(".")[0] if done.returncode == 0 else ""
        if have and have not in wanted:
            problems.append(f"{archive} is Postgres {have} but this host runs "
                            f"{'/'.join(sorted(wanted))}; restoring it would not start")
    return problems


def preflight(item, directory, images):
    """Problems that rule out restoring this component from the backup; [] when it is safe."""
    problems = []
    for archive in item["archives"]:
        path = directory / f"{archive}.tar.gz"
        if not path.is_file():
            problems.append(f"{archive}.tar.gz is not in the backup")
            continue
        _, _, found = drill.check_archive(directory, path)
        problems += [f"{archive}: {problem}" for problem in found]
    return problems + postgres_problems(item, directory, images)


def running(services):
    return all(run(["docker", "compose", "ps", "-q", "--status", "running", service], timeout=60).stdout.strip()
               for service in services)


def wait_running(services):
    """True once every service is running and still is after SETTLE seconds."""
    deadline = time.monotonic() + START_TIMEOUT
    while not running(services):
        if time.monotonic() > deadline:
            return False
        time.sleep(2)
    time.sleep(SETTLE)
    return running(services)


def restore_component(item, directory):
    """Stop, restore, start and post-process one component; return its list of failures."""
    services = item["services"]
    done = run(["docker", "compose", "stop", *services], timeout=600)
    if done.returncode:
        return [f"could not stop {' '.join(services)}: {tail(done)}"]
    for archive in item["archives"]:
        print(f"    restoring {archive}")
        done = run(["sh", str(SCRIPTS / "restore.sh"), str(directory / f"{archive}.tar.gz")], input="yes\n")
        if done.returncode:
            if "target was not changed" in done.stderr:
                run(["docker", "compose", "up", "-d", "--no-recreate", *services], timeout=600)
                return [f"{archive}: {tail(done)} (service started again with its old data)"]
            return [f"{archive}: {tail(done)} (service left stopped: its data may be incomplete)"]
    done = run(["docker", "compose", "up", "-d", "--no-recreate", *services], timeout=600)
    if done.returncode:
        return [f"could not start {' '.join(services)}: {tail(done)}"]
    if not wait_running(services):
        return [f"{' '.join(services)} did not stay running after the restore; see docker compose logs"]
    for command in POST.get(item["name"], {}).get("commands", []):
        print(f"    {' '.join(command[:4])} ...")
        done = run(command, timeout=3600)
        if done.returncode:
            return [f"post-restore step failed ({' '.join(command[-1:])[:60]}): {tail(done)}"]
    return []


def report(outcomes, notes):
    print()
    failed = [name for name, problems in outcomes if problems]
    for name, problems in outcomes:
        print(f"  {name:<14} " + ("PASS" if not problems else "FAIL"))
        for problem in problems:
            print(f"                 - {problem}")
    print(f"{len(outcomes) - len(failed)} of {len(outcomes)} services restored: "
          + ("PASSED" if not failed else "FAILED (" + ", ".join(failed) + ")"))
    if notes:
        print("\nStill to do by hand:")
        for note in notes:
            print(f"  - {note}")
    return 0 if not failed else 1


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=("auto", *SOURCES), default="auto")
    parser.add_argument("--at", help="backup timestamp, YYYYMMDD-HHMMSS (default: the newest)")
    parser.add_argument("--only", help="comma-separated service names to restore")
    parser.add_argument("--list", action="store_true", help="list the available backups and stop")
    parser.add_argument("--check", action="store_true", help="verify the backup and show the plan only")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args(argv)
    if args.at and not drill.TIMESTAMP.match(args.at):
        parser.error("--at must look like 20261218-031500")

    env = load_module("centcom_alerts", "alerts.py").settings()
    for key in ("BACKUP_ROOT", "BACKUP_S3_BUCKET", "BACKUP_S3_PREFIX", "BACKUP_REPLICA_HOST", "BACKUP_REPLICA_DIR"):
        env[key] = os.environ.get(key) or env.get(key, "")
    root = Path(env["BACKUP_ROOT"] or Path.home() / "centcom-backups")
    host_specific = (ROOT / "compose.yaml").is_symlink()
    host = socket.gethostname().split(".")[0]

    found, unavailable = list_sources(env, root, host_specific, args.source)
    if args.list:
        for source in SOURCES:
            if source in found:
                stamps = found[source]
                print(f"{source:<8} " + (", ".join(stamps[-10:]) + (f" (and {len(stamps) - 10} older)" if len(stamps) > 10 else "")
                                         if stamps else "no backups"))
            elif source in unavailable:
                print(f"{source:<8} unavailable: {unavailable[source]}")
        return 0
    chosen = choose(found, args.at)
    if chosen is None:
        for source, why in unavailable.items():
            print(f"{source}: {why}", file=sys.stderr)
        print("No backup found" + (f" with timestamp {args.at}" if args.at else "")
              + ". Try --list.", file=sys.stderr)
        return 1
    source, stamp = chosen

    images, error = compose_state()
    if error:
        print(error, file=sys.stderr)
        return 1
    config = registry.load()
    plan = components(config, set(images))
    if args.only:
        names = {name.strip() for name in args.only.split(",") if name.strip()}
        unknown = names - {item["name"] for item in plan}
        if unknown:
            print(f"Not restorable on {host}: {', '.join(sorted(unknown))} "
                  f"(available: {', '.join(item['name'] for item in plan)})", file=sys.stderr)
            return 1
        plan = [item for item in plan if item["name"] in names]
    if not plan:
        print(f"Nothing to restore: no backed-up service runs on {host}.", file=sys.stderr)
        return 1

    print(f"Restore {host} from the {source} backup {stamp}")
    scratch = None
    try:
        if source == "local":
            directory = root / stamp
        else:
            root.mkdir(parents=True, exist_ok=True)
            scratch = Path(tempfile.mkdtemp(prefix=".restore-", dir=root))
            print(f"  downloading {stamp} from {source} ...")
            directory = fetch(env, source, stamp, root, host_specific, scratch)
        incomplete = directory / "INCOMPLETE"
        if incomplete.is_file():
            print(f"  warning: {incomplete.read_text().strip()}")

        print("  checking the archives before changing anything ...")
        verdicts = {item["name"]: preflight(item, directory, images) for item in plan}
        for item in plan:
            problems = verdicts[item["name"]]
            print(f"  {item['name']:<14} {', '.join(item['archives'])}: "
                  + ("ready" if not problems else "NOT RESTORABLE"))
            for problem in problems:
                print(f"                 - {problem}")
        ready = [item for item in plan if not verdicts[item["name"]]]
        if args.check:
            return 0 if len(ready) == len(plan) else 1

        if ready:
            print(f"\nThis stops and REPLACES the data of: {', '.join(item['name'] for item in ready)}")
            if not args.yes and input("Type 'yes' to continue: ").strip() != "yes":
                print("Aborted")
                return 1
        outcomes, notes = [], []
        for item in plan:
            if verdicts[item["name"]]:
                outcomes.append((item["name"], [f"left untouched: {p}" for p in verdicts[item["name"]]]))
                continue
            print(f"\n==> {item['name']}")
            problems = restore_component(item, directory)
            outcomes.append((item["name"], problems))
            if not problems and "manual" in POST.get(item["name"], {}):
                notes.append(POST[item["name"]]["manual"])
        return report(outcomes, notes)
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
