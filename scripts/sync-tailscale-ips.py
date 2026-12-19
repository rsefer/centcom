#!/usr/bin/env python3
"""Sync TAILSCALE_IP_<HOST> from `tailscale status` into 1Password and every .env.

Dry run by default; pass --apply to write. The addresses live in the shared CENTCOM
1Password Environment (every host needs every host's address); this updates that
Environment, then runs the env sync so the local .env and ~/centcom/.env on each host
listed in services.toml follow. Missing host keys are added. Pass
--deploy (implies --apply) to run `make deploy HOST=<h>` for changed hosts.

Usage: scripts/sync-tailscale-ips.py [--apply] [--deploy] [--user rsefer]
"""
import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("centcom_services", ROOT / "scripts" / "services.py")
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)
if "envlib" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("envlib", ROOT / "scripts" / "envlib.py")
    sys.modules["envlib"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules["envlib"])
envlib = sys.modules["envlib"]


def tailscale_ips():
    out = subprocess.run(["tailscale", "status", "--json"], capture_output=True,
                         text=True, check=True).stdout
    data = json.loads(out)
    nodes = list(data.get("Peer", {}).values()) + [data["Self"]]
    ips = {}
    for n in sorted(nodes, key=lambda n: bool(n.get("Online"))):  # online wins
        v4 = next((a for a in n.get("TailscaleIPs", []) if "." in a), None)
        if v4:
            ips[n["HostName"].lower()] = v4
    return ips


def hosts():
    return sorted(registry.load(ROOT / "services.toml")["hosts"])


def rewrite(text, wanted):
    changes = []

    def sub(m):
        key, old = m.group(1), m.group(2)
        new = wanted.get(key.removeprefix("TAILSCALE_IP_").lower().replace("_", "-"))
        if new and new != old:
            changes.append(f"{key}: {old or '(empty)'} -> {new}")
            return f"{key}={new}"
        return m.group(0)

    text = re.sub(r"^(TAILSCALE_IP_[A-Z0-9_]+)=(.*)$", sub, text, flags=re.M)
    for host, ip in wanted.items():
        key = registry.ip_var(host)
        if not re.search(rf"^{key}=", text, flags=re.M):
            text = text.rstrip("\n") + f"\n{key}={ip}\n"
            changes.append(f"{key}: (missing) -> {ip}")
    return text, changes


def ssh(user, host, cmd, stdin=None):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                           f"{user}@{host}.local", cmd], input=stdin,
                          capture_output=True, text=True)


def publish(wanted, apply):
    """Set TAILSCALE_IP_<HOST> in the CENTCOM Environment (only reports unless `apply`).

    Returns what differs, as "KEY: old -> new" strings."""
    op = envlib.OnePassword()
    identifier = op.find(envlib.SHARED)
    if identifier is None and apply:
        raise envlib.OnePasswordError(
            f"no 1Password Environment named '{envlib.SHARED}'; run `make env-import APPLY=1` first")
    current = op.secrets(identifier) if identifier else {}
    changes = []
    for host, ip in wanted.items():
        key = registry.ip_var(host)
        if current.get(key) != ip:
            changes.append(f"{key}: {current.get(key) or '(missing)'} -> {ip}")
            if apply:
                op.set(identifier, key, ip, key in current)
    return changes


def sync_files(targets, user):
    """Write the 1Password values into the files of `targets`; return the exit code."""
    return envlib.load_script("env-sync.py").main(
        ["sync", "--host", ",".join(targets), "--user", user])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--deploy", action="store_true")
    ap.add_argument("--user", default="rsefer")
    args = ap.parse_args()
    args.apply = args.apply or args.deploy

    ips = tailscale_ips()
    names = hosts()
    wanted = {h: ips[h] for h in names if h in ips}
    for h in names:
        if h not in wanted:
            print(f"warning: {h} not in tailscale status; leaving its IP alone", file=sys.stderr)
    print("Tailscale IPs:", ", ".join(f"{h}={ip}" for h, ip in wanted.items()))

    changed = []
    targets = [("local", ROOT / ".env")] + [(h, None) for h in names]
    for name, path in targets:
        if path:
            if not path.exists():
                continue
            text = path.read_text()
        else:
            r = ssh(args.user, name, "cat ~/centcom/.env")
            if r.returncode:
                print(f"{name}: SKIPPED ({r.stderr.strip().splitlines()[-1] if r.stderr.strip() else 'ssh failed'})")
                continue
            text = r.stdout
        new, changes = rewrite(text, wanted)
        if not changes:
            print(f"{name}: up to date")
            continue
        print(f"{name}: " + "; ".join(changes))
        changed.append(name)
    try:
        stale = publish(wanted, args.apply)
        if stale:
            print("1Password CENTCOM: " + "; ".join(stale))
    except envlib.OnePasswordError as error:
        print(f"1Password: {error}", file=sys.stderr)
        sys.exit(1)
    if args.apply and changed and sync_files(changed, args.user):
        sys.exit(1)

    remote = [h for h in changed if h != "local"]
    if not changed and not stale:
        print("Nothing to change.")
    elif not args.apply:
        print("Dry run. Re-run with --apply to write.")
    elif remote:
        if args.deploy:
            for h in remote:
                print(f"==> make deploy HOST={h}")
                if subprocess.run(["make", "deploy", f"HOST={h}"], cwd=ROOT).returncode:
                    print(f"deploy failed for {h}", file=sys.stderr)
                    sys.exit(1)
        else:
            print("Written. Redeploy: " + "; ".join(f"make deploy HOST={h}" for h in remote))


if __name__ == "__main__":
    main()
