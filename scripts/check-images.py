#!/usr/bin/env python3
"""Report container images that are behind, without changing anything.

Run from your workstation (like check-hosts.py). For each host it lists the
images of the running centcom containers and asks the image's registry which
digest the tag points at now. Two kinds of lag are reported:

* a newer build of the same tag exists (floating tags such as `latest`, and
  rebuilt base images such as `postgres:17-alpine`): `make deploy` pulls it.
  A tag pinned by digest (golink) is compared too; edit the digest to take it
* a newer upstream release than the pinned version, for the images listed in
  UPSTREAM below (looked up from GitHub releases): bump the pin
* a newer release than a version pinned in a Dockerfile (PINS below): edit it

Images built on the host (named centcom/... or centcom-...: Caddy, Doop, OpenClaw, Hermes)
have no registry, so only the release checks apply to them. An unreachable registry or GitHub is reported
as "could not check", not as a problem. Set GITHUB_TOKEN to raise GitHub's
60 requests an hour limit. Exits 1 when something is behind.

    check-images.py [host|all]        from the workstation, over SSH
    check-images.py --local           on a host: check its own containers
    check-images.py --digest --email  one email covering every host's last result

Cron runs the last two weekly on every host (setup-cron.sh installs them), so a
stale image or an upstream release is noticed without remembering to look. A
--local run leaves its result in the host's status volume, which the Live status
page shows as the host's "Images" row. An hour later --digest reads every host's
result from its status agent and emails them together; it does nothing except on
the host that probes the others (see alert-watch.py), so one email is sent. It
emails only when something is behind, using the SMTP_* and DNS_ALERT_* settings in
.env (see alerts.py). Nothing is ever changed or deployed. To act on what it reports, see bump-image.py (make bump).
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# Pinned image name -> (GitHub repository, pattern for release tags that apply,
# whose group 1 is the version as it appears in the image tag).
UPSTREAM = {
    "ghcr.io/usefulsoftwareco/executor-selfhost": ("usefulsoftwareco/executor", r"^executor@(2\..+)$"),
    "centcom-doop": ("doop-design/doop", r"^v(\d.*)$"),
    "getmeili/meilisearch": ("meilisearch/meilisearch", r"^v(\d.*)$"),
    "vaultwarden/server": ("dani-garcia/vaultwarden", r"^(\d.*)$"),
    "ghcr.io/lovelaze/nebula-sync": ("lovelaze/nebula-sync", r"^v(\d.*)$"),
    "ghcr.io/duartesantos8/opennutrition": ("DuarteSantos8/openNutrition", r"^v(\d.*)$"),
    "ghcr.io/duartesantos8/opengym-api": ("DuarteSantos8/openGym", r"^v(\d.*)$"),
    "ghcr.io/duartesantos8/opengym-web": ("DuarteSantos8/openGym", r"^v(\d.*)$"),
    "ghcr.io/duartesantos8/opengym-mcp": ("DuarteSantos8/openGym", r"^v(\d.*)$"),
    "ghcr.io/karakeep-app/karakeep": ("karakeep-app/karakeep", r"^v(\d.*)$"),
    "henrygd/beszel": ("henrygd/beszel", r"^v(\d.*)$"),
    "henrygd/beszel-agent": ("henrygd/beszel", r"^v(\d.*)$"),
    "pihole/pihole": ("pi-hole/docker-pi-hole", r"^(\d{4}\..+)$"),
    "freshrss/freshrss": ("FreshRSS/FreshRSS", r"^(\d.*)$"),
}

# Versions pinned inside a Dockerfile, which no image tag shows: (name in the report, image
# that carries it, Dockerfile, pattern finding the pin, GitHub repository, release tag pattern).
PINS = (
    ("openclaw", "centcom-openclaw", "services/openclaw/Dockerfile",
     r"ghcr\.io/openclaw/openclaw:([\d.]+)", "openclaw/openclaw", r"^v(\d[\d.]*)$"),
    ("claude-code (OpenClaw)", "centcom-openclaw", "services/openclaw/Dockerfile",
     r"claude-code@([\d.]+)", "anthropics/claude-code", r"^v(\d[\d.]*)$"),
    ("hermes", "centcom-hermes", "services/hermes/Dockerfile",
     r"nousresearch/hermes-agent:v([\d.]+)", "NousResearch/hermes-agent", r"^v(\d+\.\d+\.\d+)$"),
    ("claude-code (Hermes)", "centcom-hermes", "services/hermes/Dockerfile",
     r"claude-code@([\d.]+)", "anthropics/claude-code", r"^v(\d[\d.]*)$"),
    ("caddy-dns/route53", "centcom/caddy-route53", "services/caddy/Dockerfile",
     r"caddy-dns/route53@v([\d.]+)", "caddy-dns/route53", r"^v(\d[\d.]*)$"),
)

STATUS_IMAGE = "python:3.13-alpine"   # already pulled for the status agent

# Images the stack builds itself (centcom/caddy-route53, centcom-doop) have no registry.
BUILT_ON_HOST = ("centcom/", "centcom-")

# "-alpine" names a variant of a release, not a prerelease of it.
VERSION = re.compile(r"\d+(?:\.\d+)*(?:-(?!alpine)[0-9A-Za-z.]+)?")

REMOTE = r"""
set -u
ids=$(docker ps -q --filter label=com.docker.compose.project=centcom 2>/dev/null || true)
if [ -z "$ids" ]; then echo "error|no running centcom containers"; exit 0; fi
docker inspect --format '{{.Config.Image}}' $ids </dev/null | sort -u | while read -r ref; do
	local_digests=$(docker image inspect --format '{{range .RepoDigests}}{{.}},{{end}}' "$ref" </dev/null 2>/dev/null || true)
	remote=$(timeout 60 docker buildx imagetools inspect "${ref%@*}" </dev/null 2>/dev/null | awk '/^Digest:/ { print $2; exit }')
	echo "image|$ref|$local_digests|$remote"
done
"""


def load_script(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_check_hosts():
    return load_script("check_hosts", "check-hosts.py")


def parse(output):
    report = {"images": {}, "errors": []}
    for line in output.splitlines():
        kind, _, rest = line.partition("|")
        fields = rest.split("|")
        if kind == "image" and len(fields) == 3:
            local = {d.split("@", 1)[-1] for d in fields[1].split(",") if d}
            report["images"][fields[0]] = {"local": local, "remote": fields[2]}
        elif kind == "error":
            report["errors"].append(rest)
    return report


def split_ref(ref):
    """Return (name, tag) for an image reference; the tag is "" when absent."""
    name, sep, tag = ref.rpartition(":")
    if not sep or "/" in tag:
        return ref, ""
    return name, tag


def pinned_version(ref):
    name, tag = split_ref(ref)
    match = VERSION.search(tag)
    return name, match.group(0) if match else None


def latest_release(releases, pattern, allow_prerelease):
    """The newest release tag's version matching pattern, or None."""
    for release in releases:
        if release.get("draft") or (release.get("prerelease") and not allow_prerelease):
            continue
        match = re.match(pattern, release.get("tag_name", ""))
        if match:
            return match.group(1)
    return None


def dockerfile_pins(refs, root=None):
    """(name, version, repository, release pattern) for each PINS entry whose image is in refs."""
    found = []
    for name, image, dockerfile, pattern, repo, release in PINS:
        if any(split_ref(ref)[0] == image for ref in refs):
            match = re.search(pattern, ((root or ROOT) / dockerfile).read_text())
            found.append((name, match[1] if match else None, repo, release))
    return found


def upstream_pins(refs):
    """Every pinned version among these images that has a release feed to compare with."""
    found = []
    for ref in sorted(refs):
        name, version = pinned_version(ref)
        if name in UPSTREAM and version:
            found.append((name, version, *UPSTREAM[name]))
    return found + dockerfile_pins(refs)


def fetch_releases(repo):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases?per_page=30",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "check-images"})
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def analyze(reports, releases):
    """Return (newer_builds, behind_upstream, unchecked) lists of messages.

    releases maps a GitHub repository to its release list, or None when it
    could not be fetched.
    """
    builds, behind, unchecked = [], [], []
    seen = set()
    for host, report in sorted(reports.items()):
        if "unreachable" in report:
            unchecked.append(f"{host}: unreachable ({report['unreachable']})")
            continue
        for error in report["errors"]:
            unchecked.append(f"{host}: {error}")
        for ref, image in sorted(report["images"].items()):
            if image["local"] and not ref.startswith(BUILT_ON_HOST):
                if not image["remote"]:
                    unchecked.append(f"{host}: {ref} (registry did not answer)")
                elif image["remote"] not in image["local"]:
                    name, _, digest = ref.partition("@")
                    note = " (pinned by digest: edit it)" if digest else ""
                    builds.append(f"{host}: {name} has a newer build in its registry{note}")
    images = {ref for report in reports.values() for ref in report.get("images", {})}
    for name, version, repo, pattern in upstream_pins(images):
        if (name, version) in seen:
            continue
        seen.add((name, version))
        if version is None:
            unchecked.append(f"{name}: its pinned version was not found in the Dockerfile")
        elif releases.get(repo) is None:
            unchecked.append(f"{name}: GitHub releases for {repo} not available")
        else:
            latest = latest_release(releases[repo], pattern, allow_prerelease="-" in version)
            if latest is None:
                unchecked.append(f"{name}: no release of {repo} matches {pattern}")
            elif latest != version:
                behind.append(f"{name}: pinned {version}, upstream has {latest} (github.com/{repo}/releases)")
    return builds, behind, unchecked


def collect(hosts, host, target):
    try:
        result = subprocess.run(hosts.connect(host, target), input=REMOTE, capture_output=True,
                                text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"unreachable": str(error)}
    if result.returncode != 0:
        return {"unreachable": (result.stderr.strip().splitlines() or ["ssh failed"])[-1]}
    return parse(result.stdout)


def collect_local():
    """Check the containers running on this machine."""
    try:
        result = subprocess.run(["sh", "-s"], input=REMOTE, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"unreachable": str(error)}
    if result.returncode != 0:
        return {"unreachable": (result.stderr.strip().splitlines() or ["docker check failed"])[-1]}
    return parse(result.stdout)


SECTIONS = (("Newer build of the same tag (make deploy pulls it)", 0),
            ("Newer upstream release than the pinned version", 1),
            ("Could not check", 2))


def publish_status(count, builds, behind, unchecked=()):
    """Copy the result into the volume the dashboard's status agent reads, as restore-drill.py does.

    Best effort: the report and exit status do not depend on it.
    """
    lines = [line.split(": ", 1)[-1] for line in builds] + [line.split(" (github.com", 1)[0] for line in behind]
    record = {"time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "checked": count, "behind": lines,
              "unchecked": [line.split(": ", 1)[-1] for line in unchecked]}
    try:
        done = subprocess.run(
            ["docker", "run", "--rm", "-i", "-v", "centcom_status_data:/status", STATUS_IMAGE, "sh", "-c",
             "cat > /status/last-images.tmp && mv /status/last-images.tmp /status/last-images.json"],
            capture_output=True, text=True, timeout=300, input=json.dumps(record) + "\n")
    except (OSError, subprocess.SubprocessError) as error:
        print(f"could not publish the result to the dashboard: {error}", file=sys.stderr)
        return
    if done.returncode != 0:
        print(f"could not publish the result to the dashboard: {done.stderr.strip()}", file=sys.stderr)


def render(count, host_count, builds, behind, unchecked):
    """The report as text: a summary line, then each non-empty section."""
    lines = [f"Checked {count} images on {host_count} host(s)."]
    groups = (builds, behind, unchecked)
    for title, index in SECTIONS:
        if groups[index]:
            lines += ["", f"{title}:"] + [f"  - {line}" for line in groups[index]]
    if not builds and not behind:
        lines.append("Everything is up to date." if not unchecked else "Nothing is known to be behind.")
    return "\n".join(lines)


def email_body(report):
    return (f"{report}\n\nNothing was changed. To update a pinned image, run make bump "
            "IMAGE=<name> in the repo, review and commit the change, then make deploy; make deploy "
            "alone pulls newer builds of the same tag.\n"
            "(scripts/check-images.py, weekly from cron; see docs/deploying.md.)\n")


DIGEST_MAX_AGE = datetime.timedelta(days=2)  # older means this week's check did not run


def fetch_status(ip, port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://{ip}:{port}/", timeout=30) as response:
        return json.load(response)


def digest(results, now):
    """Merge {host: images result or an error string} into one report.

    Returns (number of distinct things behind, text). A line shared by several
    hosts is listed once, with the hosts.
    """
    behind, problems = {}, []
    for host, result in results.items():
        if isinstance(result, str):
            problems.append(f"{host}: {result}")
            continue
        try:
            checked_at = datetime.datetime.fromisoformat(result["time"].replace("Z", "+00:00"))
        except (KeyError, TypeError, ValueError, AttributeError):
            problems.append(f"{host}: no image check is recorded")
            continue
        if now - checked_at > DIGEST_MAX_AGE:
            problems.append(f"{host}: last checked {checked_at:%F}; see ~/centcom/check-images.log")
            continue
        for line in result.get("behind", []):
            behind.setdefault(line, []).append(host)
        problems += [f"{host}: {line}" for line in result.get("unchecked", [])]
    lines = [f"Image check across {', '.join(results)}."]
    if behind:
        lines += ["", "Behind:"] + [f"  - {line} [{', '.join(hosts)}]" for line, hosts in sorted(behind.items())]
    else:
        lines += ["", "Nothing is known to be behind."]
    if problems:
        lines += ["", "Could not check:"] + [f"  - {line}" for line in problems]
    return len(behind), "\n".join(lines)


def run_digest(email):
    watch = load_script("alert_watch", "alert-watch.py")
    env = watch.alerts.settings()
    config = watch.registry.load()
    host = socket.gethostname().split(".")[0]
    sender = watch.probe_host_name(config, env)
    if host != sender:
        print(f"{sender} sends the image digest; nothing to do on {host}")
        return 0
    results = {}
    for name in config["hosts"]:
        ip = watch.registry.host_ip(config, env, name)
        try:
            if not ip:
                raise ValueError("no Tailscale IP in .env")
            results[name] = fetch_status(ip, config["status"]["port"])["images"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            results[name] = f"status agent unreachable ({error})"
    count, report = digest(results, datetime.datetime.now(datetime.timezone.utc))
    print(report)
    if not count:
        return 0
    if not email:
        return 1
    subject = f"centcom: {count} image(s) behind"
    return 0 if watch.alerts.send_email(env, subject, email_body(report)) else 1


def main(argv):
    parser = argparse.ArgumentParser(prog="check-images.py", description=__doc__.split("\n")[0])
    parser.add_argument("host", nargs="?", default="all", help="an SSH host, or all (default)")
    parser.add_argument("--local", action="store_true", help="check this machine's containers, not over SSH")
    parser.add_argument("--email", action="store_true", help="email the report when something is behind")
    parser.add_argument("--digest", action="store_true", help="report every host's last --local result together")
    try:
        args = parser.parse_args(argv[1:])
    except SystemExit as error:
        return 2 if error.code else 0
    if args.local and args.host != "all":
        print("--local checks this machine; do not name a host", file=sys.stderr)
        return 2
    if args.digest:
        if args.local or args.host != "all":
            print("--digest covers every host; do not add --local or a host", file=sys.stderr)
            return 2
        return run_digest(args.email)
    reports = {}
    if args.local:
        reports[socket.gethostname().split(".")[0]] = collect_local()
    else:
        hosts = load_check_hosts()
        target = args.host
        if target != "all" and not hosts.SAFE_NAME.match(target):
            print("Invalid host", file=sys.stderr)
            return 2
        names = hosts.discover_hosts() if target == "all" else [target]
        if not names:
            print("No host Compose files found.", file=sys.stderr)
            return 2
        for host in names:
            print(f"Checking {host}", file=sys.stderr)
            reports[host] = collect(hosts, host, target)

    releases = {}
    for _, _, repo, _ in upstream_pins({ref for r in reports.values() for ref in r.get("images", {})}):
        if repo not in releases:
            print(f"Checking releases of {repo}", file=sys.stderr)
            try:
                releases[repo] = fetch_releases(repo)
            except (OSError, ValueError):
                releases[repo] = None

    builds, behind, unchecked = analyze(reports, releases)
    count = sum(len(r.get("images", {})) for r in reports.values())
    report = render(count, len(reports), builds, behind, unchecked)
    print(report)
    if args.local and not any("unreachable" in r for r in reports.values()):
        publish_status(count, builds, behind, unchecked)
    if not builds and not behind:
        return 0
    if args.email:
        names = ", ".join(sorted(reports))
        subject = f"centcom: {len(builds) + len(behind)} image(s) behind on {names}"
        alerts = load_script("alerts", "alerts.py")
        return 0 if alerts.send_email(alerts.settings(), subject, email_body(report)) else 1
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
