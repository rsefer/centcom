#!/usr/bin/env python3
"""Prove this host's newest backup restores, without touching live data.

    restore-drill.py                 verify the offsite copy (S3) if configured, else the local one
    restore-drill.py --source local  newest local backup under $BACKUP_ROOT
    restore-drill.py --source s3     download the newest S3 backup for this host, then verify it
    restore-drill.py --backup DIR    a specific backup directory
    restore-drill.py --no-alert      do not email on failure

Each archive is unpacked into a throwaway container volume (never a live
volume or path) and checked:
* it extracts (an empty archive passes: some volumes are legitimately empty);
* every SQLite database in it passes PRAGMA integrity_check;
* the files that service cannot run without are present (EXPECT below), plus a
  few row counts that rule out an empty database (Vaultwarden users, Pi-hole adlists);
An off-site copy encrypted with BACKUP_AGE_RECIPIENT is decrypted first with
BACKUP_AGE_IDENTITY, so a passing drill also proves the key works.
It also checks that the newest encrypted Vaultwarden backup is a non-empty age
file. It cannot decrypt it: that needs your private key for that job.
Postgres (Doop) is checked for its version and control files, not started.

Prints the time taken, a rough floor for how long a restore of this host takes.
The result goes to $BACKUP_ROOT/.last-drill, which scripts/alert-watch.py reads: a
host with no passing drill for 45 days emails. A failing drill emails at once.
Cron runs this monthly (setup-cron.sh). Settings come from .env like backup.sh:
BACKUP_ROOT, BACKUP_S3_BUCKET, BACKUP_S3_PREFIX, BACKUP_AGE_IDENTITY.
"""
import argparse
import datetime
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
CHECK_IMAGE = "python:3.13-alpine"   # already pulled for the status agent
AWS_IMAGE = "amazon/aws-cli:2.27.49"  # the version backup.sh syncs with
TIMESTAMP = re.compile(r"^\d{8}-\d{6}$")
AGE_HEADER = b"age-encryption.org/v1"

# Per archive: files (globs under the archive root) that must exist, and
# rows = {sqlite file: (table, minimum rows)}. Anything not listed still has to
# extract, hold files and pass SQLite integrity checks.
# The expectations for applications listed under `backup` in services.toml live there
# (expect_files, expect_rows); the entries below are for the bespoke backups only.
EXPECT = {
    "pihole_data": {"files": ["gravity-config.db", "pihole.toml"],
                    "rows": {"gravity-config.db": ("adlist", 1)}},
    "beszel_data": {"files": ["data.db"]},
    "freshrss_data": {"files": ["opml-*.xml"]},
}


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


spec = importlib.util.spec_from_file_location("centcom_services", SCRIPTS / "services.py")
services = importlib.util.module_from_spec(spec)
spec.loader.exec_module(services)
EXPECT.update(services.backup_expect(services.load()))

# Runs inside CHECK_IMAGE. Argument 1: archive path; 2: JSON expectation.
CONTAINER_CHECK = r'''
import glob, json, os, sqlite3, subprocess, sys
scratch = os.environ.get("SCRATCH", "/scratch")
archive, expect = sys.argv[1], json.loads(sys.argv[2])
out = {"files": 0, "bytes": 0, "sqlite": {}, "missing": [], "error": None}
done = subprocess.run(["tar", "xzf", archive, "-C", scratch], capture_output=True, text=True)
if done.returncode:
    out["error"] = "extract failed: " + " ".join(done.stderr.split())[-300:]
    print(json.dumps(out)); sys.exit(0)
# List everything before opening any database: SQLite checkpoints a WAL on
# close and deletes the -wal and -shm files, which must not break the walk.
databases = []
for base, _, names in os.walk(scratch):
    for name in names:
        path = os.path.join(base, name)
        if os.path.islink(path):
            continue
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as handle:
                magic = handle.read(16)
        except OSError:
            continue
        out["files"] += 1
        out["bytes"] += size
        if magic == b"SQLite format 3\x00":
            databases.append(path)
for path in databases:
    rel = os.path.relpath(path, scratch)
    try:
        db = sqlite3.connect(path)
        verdict = db.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {t: None for (t,) in db.execute("select name from sqlite_master where type='table'")}
        wanted = expect.get("rows", {}).get(rel)
        if wanted and wanted[0] in tables:
            tables[wanted[0]] = db.execute('select count(*) from "%s"' % wanted[0]).fetchone()[0]
        out["sqlite"][rel] = {"integrity": verdict, "tables": tables}
        db.close()
    except sqlite3.Error as error:
        out["sqlite"][rel] = {"integrity": "error: %s" % error, "tables": {}}
for pattern in expect.get("files", []):
    if not glob.glob(os.path.join(scratch, pattern)):
        out["missing"].append(pattern)
print(json.dumps(out))
'''


def latest_timestamp(names):
    stamps = sorted(name for name in names if TIMESTAMP.match(name))
    return stamps[-1] if stamps else None


def problems_for(name, report):
    """Turn one archive's container report into a list of problems (empty = pass)."""
    if report.get("error"):
        return [report["error"]]
    problems = []
    for pattern in report["missing"]:
        problems.append(f"missing {pattern}")
    for path, info in report["sqlite"].items():
        if info["integrity"] != "ok":
            problems.append(f"{path} failed integrity_check: {info['integrity'][:120]}")
    for path, (table, minimum) in EXPECT.get(name, {}).get("rows", {}).items():
        info = report["sqlite"].get(path)
        if info is None or info["integrity"] != "ok":
            continue  # already reported as missing or corrupt
        count = info["tables"].get(table)
        if table not in info["tables"]:
            problems.append(f"{path} has no {table} table")
        elif count is None or count < minimum:
            problems.append(f"{path}: {table} has {count} rows, expected at least {minimum}")
    return problems


def s3_prefix(env, host):
    prefix = env.get("BACKUP_S3_PREFIX") or "centcom"
    return f"{prefix.rstrip('/')}/{host}"


def docker(*args, timeout=3600, input=None, env=None):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, input=input,
                          env=env)


def publish_status(record):
    """Copy the result into the volume the dashboard's status agent reads, as backup.sh does.

    Best effort: the drill's result and exit status do not depend on it.
    """
    summary = {key: record.get(key) for key in ("time", "ok", "ok_time")}
    try:
        done = docker("run", "--rm", "-i", "-v", "centcom_status_data:/status", CHECK_IMAGE, "sh", "-c",
                      "cat > /status/last-drill.tmp && mv /status/last-drill.tmp /status/last-drill.json",
                      timeout=300, input=json.dumps(summary) + "\n")
    except (OSError, subprocess.SubprocessError) as error:
        print(f"could not publish the drill result to the dashboard: {error}", file=sys.stderr)
        return
    if done.returncode != 0:
        print(f"could not publish the drill result to the dashboard: {done.stderr.strip()}", file=sys.stderr)


def check_archive(directory, archive):
    name = archive.name.removesuffix(".tar.gz")
    done = docker("run", "--rm", "-v", f"{directory}:/backup:ro", "-v", "/scratch",
                  CHECK_IMAGE, "python", "-c", CONTAINER_CHECK,
                  f"/backup/{archive.name}", json.dumps(EXPECT.get(name, {})))
    if done.returncode:
        return name, None, [f"checker failed: {(done.stderr or done.stdout).strip()[-300:]}"]
    try:
        report = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return name, None, [f"unreadable checker output: {done.stdout.strip()[-200:]}"]
    return name, report, problems_for(name, report)


def check_backup(directory):
    """Return ([(name, report, problems)], extra problems) for a backup directory."""
    directory = Path(directory)
    results = [check_archive(directory, archive) for archive in sorted(directory.glob("*.tar.gz"))]
    extra = []
    if not results:
        extra.append("no .tar.gz archives in the backup")
    marker = directory / "INCOMPLETE"
    if marker.is_file():
        extra.append(f"INCOMPLETE: {marker.read_text().strip()}")
    return results, extra


def components(config, running):
    """Everything restorable on a host running the Compose services `running`, in restore order."""
    found = [{"name": name, "gate": service["backup"]["services"][0],
              "services": list(service["backup"]["services"]),
              "archives": [volume["name"] for volume in service["backup"]["volumes"]]}
             for name, service in config["services"].items() if "backup" in service]
    return [item for item in found + BESPOKE if item["gate"] in running]


def missing_archives(directory):
    """Problems for archives this host should have backed up and `directory` does not hold."""
    done = docker("compose", "--project-directory", str(ROOT), "config", "--services", timeout=120)
    if done.returncode:
        return [f"could not list this host's services: {done.stderr.strip()[-300:]}"]
    return [f"missing archive {name}.tar.gz"
            for item in components(services.load(), set(done.stdout.split()))
            for name in item["archives"] if not (Path(directory) / f"{name}.tar.gz").is_file()]


def check_vaultwarden_age(root):
    """Problems with the newest encrypted Vaultwarden backup; [] when none exist."""
    files = sorted((Path(root) / "vaultwarden").glob("vaultwarden-*.tar.gz.age"))
    if not files:
        return []
    newest = files[-1]
    try:
        with open(newest, "rb") as handle:
            head = handle.read(len(AGE_HEADER))
    except OSError as error:
        return [f"{newest.name}: {error}"]
    if newest.stat().st_size == 0 or head != AGE_HEADER:
        return [f"{newest.name} is not a valid age file"]
    return []


def s3_base(env):
    bucket = env.get("BACKUP_S3_BUCKET")
    if not bucket:
        raise RuntimeError("BACKUP_S3_BUCKET is not set")
    return f"s3://{bucket}/{s3_prefix(env, socket.gethostname().split('.')[0])}/"


def aws(env, *args):
    """Run the AWS CLI image with only the AWS credentials from .env, as backup.sh does."""
    flags, environment = services.aws_docker(env)
    return docker("run", "--rm", *flags, *args, env=environment)


def list_s3_stamps(env):
    """Every backup timestamp under this host's S3 prefix, oldest first."""
    base = s3_base(env)
    listing = aws(env, AWS_IMAGE, "s3", "ls", base)
    if listing.returncode:
        raise RuntimeError(f"could not list {base}: {listing.stderr.strip()[-300:]}")
    return sorted(name for name in (line.split()[-1].rstrip("/") for line in listing.stdout.splitlines()
                                    if line.strip().startswith("PRE")) if TIMESTAMP.match(name))


def download_from_s3(env, destination, stamp=None):
    """Sync an S3 backup for this host (the newest unless `stamp` is given) into destination."""
    base = s3_base(env)
    stamp = stamp or latest_timestamp(list_s3_stamps(env))
    if not stamp:
        raise RuntimeError(f"no timestamped backups under {base}")
    synced = aws(env, "-v", f"{destination}:/backup",
                 AWS_IMAGE, "s3", "sync", f"{base}{stamp}/", "/backup", "--no-progress")
    if synced.returncode:
        raise RuntimeError(f"could not download {base}{stamp}/: {synced.stderr.strip()[-300:]}")
    return stamp


# Runs in a throwaway alpine container with the downloaded backup at /backup.
DECRYPT = r'''
set -eu
apk add --no-cache age >/dev/null
umask 077
printf '%s\n' "$BACKUP_AGE_IDENTITY" > /tmp/identity
for file in /backup/*.tar.gz.age; do
	age -d -i /tmp/identity -o "${file%.age}" "$file"
	chmod 644 "${file%.age}"
	rm "$file"
done
'''


def decrypt_backup(env, directory):
    """Decrypt a downloaded backup's *.tar.gz.age files in place; a plain backup is left alone."""
    if not any(Path(directory).glob("*.tar.gz.age")):
        return
    identity = env.get("BACKUP_AGE_IDENTITY")
    if not identity:
        raise RuntimeError("the backup is encrypted and BACKUP_AGE_IDENTITY is not set")
    done = docker("run", "--rm", "-e", "BACKUP_AGE_IDENTITY", "-v", f"{directory}:/backup",
                  "alpine", "sh", "-c", DECRYPT, env={**os.environ, "BACKUP_AGE_IDENTITY": identity})
    if done.returncode:
        raise RuntimeError(f"could not decrypt the backup: {done.stderr.strip()[-300:]}")


def read_marker(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=("auto", "local", "s3"), default="auto")
    parser.add_argument("--backup", help="verify this backup directory")
    parser.add_argument("--no-alert", action="store_true")
    args = parser.parse_args(argv)

    alerts_spec = importlib.util.spec_from_file_location("alerts", SCRIPTS / "alerts.py")
    alerts = importlib.util.module_from_spec(alerts_spec)
    alerts_spec.loader.exec_module(alerts)
    env = alerts.settings()
    for key in ("BACKUP_ROOT", "BACKUP_S3_BUCKET", "BACKUP_S3_PREFIX"):
        env[key] = os.environ.get(key) or env.get(key, "")
    host = socket.gethostname().split(".")[0]
    root = Path(env["BACKUP_ROOT"] or Path.home() / "centcom-backups")
    source = args.source
    if source == "auto":
        source = "s3" if env["BACKUP_S3_BUCKET"] else "local"

    started = time.monotonic()
    scratch_dir = None
    failures, label = [], None
    results, extra = [], []
    try:
        if args.backup:
            directory, label, source = Path(args.backup), Path(args.backup).name, "local"
        elif source == "local":
            stamp = latest_timestamp(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else None
            if not stamp:
                raise RuntimeError(f"no backups under {root}")
            directory, label = root / stamp, stamp
        else:
            root.mkdir(parents=True, exist_ok=True)
            scratch_dir = Path(tempfile.mkdtemp(prefix=".drill-", dir=root))
            label = download_from_s3(env, scratch_dir)
            decrypt_backup(env, scratch_dir)
            directory = scratch_dir
        print(f"Restore drill on {host}: {source} backup {label}")
        results, extra = check_backup(directory)
        if not args.backup:  # --backup may point at another host's
            extra += missing_archives(directory)
        extra += check_vaultwarden_age(root)
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        failures.append(str(error))
    finally:
        if scratch_dir:
            shutil.rmtree(scratch_dir, ignore_errors=True)

    total = 0
    for name, report, problems in results:
        size = (report or {}).get("bytes", 0)
        total += size
        status = "ok" if not problems else "FAILED: " + "; ".join(problems)
        detail = (f"{report['files']} files, {size / 1e6:.1f} MB" if report["files"]
                  else "empty") if report else "no report"
        print(f"  {name:<22} {detail:<28} {status}")
        failures += [f"{name}: {problem}" for problem in problems]
    failures += extra
    seconds = round(time.monotonic() - started)
    ok = not failures
    print(f"{len(results)} archives, {total / 1e6:.1f} MB unpacked in {seconds}s: "
          + ("PASSED" if ok else "FAILED"))
    for failure in failures:
        print(f"  ✗ {failure}", file=sys.stderr)

    marker = root / ".last-drill"
    previous = read_marker(marker)
    record = {"time": now_iso(), "ok": ok, "source": source, "backup": label, "seconds": seconds,
              "archives": len(results), "failures": failures,
              "ok_time": now_iso() if ok else previous.get("ok_time")}
    try:
        root.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(record, indent=1) + "\n")
    except OSError as error:
        print(f"could not write {marker}: {error}", file=sys.stderr)
    publish_status(record)
    if not ok and not args.no_alert:
        body = (f"The restore drill on {host} failed against the {source} backup {label} at "
                f"{datetime.datetime.now():%F %T}.\n\n" + "\n".join(f"* {f}" for f in failures)
                + "\n\nRun `make restore-drill` on the host for details.\n")
        alerts.send_email(env, f"[centcom] restore drill FAILED on {host}", body)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
