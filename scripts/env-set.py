#!/usr/bin/env python3
"""Set one KEY=value entry in the .env of one host, several hosts or all of them.

Usage: scripts/env-set.py KEY --host all|local|NAME[,NAME...] [--value VALUE]
                          [--dry-run] [--show] [--user USER]

Targets (--host is required, so a typo never writes to every host):
  all    every host in services.toml, reached as <host>.local
  NAME   one host from services.toml
  local  the .env in this checkout (the copy `make new-host` hands to new Pis)
Combine them with commas, e.g. `--host all,local`.

The value is prompted for without echo, or read from stdin when it is piped, so a
secret stays out of shell history and `ps`. `--value` is there for non-secrets.

A key that is already set is replaced, with a warning; the old and new value are only
printed as lengths unless you pass --show. Duplicate KEY= lines collapse into one.
Nothing is written until every target has been read, so an unreachable host stops the
run with all files untouched. The previous file is kept as .env.bak next to a local
.env and as ~/.centcom-env.bak on a host (outside the checkout, so it never makes the
deploy preflight see a dirty tree), mode 600. Values are written raw, with no quoting,
because `docker run --env-file` and scripts/backup.sh read them as they are.

Run `make deploy` afterwards for a change that containers need to pick up.
"""
import argparse
import getpass
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("centcom_services", ROOT / "scripts" / "services.py")
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)

KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")
REMOTE_ENV = "~/centcom/.env"
# Atomic replace on a host: stage next to .env, keep the old file outside the checkout.
REMOTE_WRITE = ("set -e; cd ~/centcom; umask 077; trap 'rm -f .env.new' EXIT; "
                "cat > .env.new; "
                "if [ -f .env ]; then cp .env ~/.centcom-env.bak; chmod 600 ~/.centcom-env.bak; fi; "
                "mv .env.new .env")


def hosts():
    return sorted(registry.load(ROOT / "services.toml")["hosts"])


def resolve_targets(spec_text, known):
    """Expand a --host value into an ordered list of unique targets."""
    targets = []
    for name in (part.strip() for part in spec_text.split(",")):
        names = known if name == "all" else [name]
        for item in names:
            if item != "local" and item not in known:
                raise SystemExit(f"unknown host '{item}'; use all, local or one of: {', '.join(known)}")
            if item not in targets:
                targets.append(item)
    if not targets:
        raise SystemExit("--host needs all, local or a host name")
    return targets


def update(text, key, value):
    """Return (new_text, active_values_before). Replaces the first `key=` line, drops repeats."""
    lines = text.splitlines()
    old, out = [], []
    for line in lines:
        if line.startswith(f"{key}="):
            old.append(line[len(key) + 1:])
            if len(old) > 1:
                continue
            line = f"{key}={value}"
        out.append(line)
    if not old:
        out.append(f"{key}={value}")
    return "\n".join(out) + "\n", old


def describe(old, value, show):
    """The one-line outcome for a target, and whether it needs a write."""
    if not old:
        return "added", True
    if len(old) == 1 and old[0] == value:
        return "unchanged", False
    shown = (f"'{old[-1]}' -> '{value}'" if show
             else f"old value {len(old[-1])} chars, new {len(value)} chars")
    extra = f"; collapsing {len(old)} duplicate lines" if len(old) > 1 else ""
    return f"WARNING already set ({shown}); replacing{extra}", True


class Local:
    name = "local"

    def __init__(self):
        self.path = ROOT / ".env"

    def read(self):
        if not self.path.exists():
            raise OSError(f"{self.path} does not exist; copy .env.sample to .env first")
        return self.path.read_text()

    def write(self, text):
        backup = self.path.with_name(".env.bak")
        backup.touch(mode=0o600)
        backup.chmod(0o600)
        backup.write_text(self.path.read_text())
        handle, temp = tempfile.mkstemp(prefix=".env.", dir=self.path.parent)
        try:
            with os.fdopen(handle, "w") as out:
                out.write(text)
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


class Remote:
    def __init__(self, name, user):
        self.name = name
        self.destination = f"{user + '@' if user else ''}{name}.local"

    def ssh(self, command, stdin=None):
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                               self.destination, command],
                              input=stdin, capture_output=True, text=True)

    def read(self):
        result = self.ssh(f"cat {REMOTE_ENV}")
        if result.returncode:
            raise OSError(result.stderr.strip().splitlines()[-1] if result.stderr.strip()
                          else "ssh failed")
        return result.stdout

    def write(self, text):
        result = self.ssh(REMOTE_WRITE, stdin=text)
        if result.returncode:
            raise OSError(result.stderr.strip() or "write failed")


def read_value(args):
    if args.value is not None:
        return args.value
    if sys.stdin.isatty():
        value = getpass.getpass(f"Value for {args.key} (hidden; empty sets it blank): ")
    else:
        value = sys.stdin.readline().rstrip("\r\n")
    return value


def main(argv=None):
    ap = argparse.ArgumentParser(description="Set one KEY=value entry in host .env files.")
    ap.add_argument("key")
    ap.add_argument("--host", required=True, help="all, local or host name(s), comma separated")
    ap.add_argument("--value", help="the value (visible in shell history; prefer the prompt for secrets)")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
    ap.add_argument("--show", action="store_true", help="print values instead of their lengths")
    ap.add_argument("--user", help="SSH user, if not your local user")
    args = ap.parse_args(argv)

    if not KEY.match(args.key):
        raise SystemExit(f"invalid key '{args.key}': use letters, digits and underscores")
    names = resolve_targets(args.host, hosts())
    value = read_value(args)
    if any(c in value for c in "\r\n\0"):
        raise SystemExit("the value must be a single line")

    targets = [Local() if n == "local" else Remote(n, args.user) for n in names]
    plans, failed = [], False
    for target in targets:
        try:
            new, old = update(target.read(), args.key, value)
        except OSError as error:
            print(f"{target.name}: SKIPPED ({error})", file=sys.stderr)
            failed = True
            continue
        outcome, needs_write = describe(old, value, args.show)
        print(f"{target.name}: {outcome}")
        plans.append((target, new, needs_write))
    if failed:
        print("Nothing was written: fix the hosts above, or leave them out with --host.",
              file=sys.stderr)
        return 1

    pending = [(target, new) for target, new, needs_write in plans if needs_write]
    if args.dry_run:
        print(f"Dry run: {len(pending)} of {len(plans)} would change. Drop --dry-run to write.")
        return 0
    for target, new in pending:
        try:
            target.write(new)
        except OSError as error:
            print(f"{target.name}: WRITE FAILED ({error})", file=sys.stderr)
            return 1
    if pending:
        print(f"Written to {len(pending)} of {len(plans)}. Old files are kept as .env.bak "
              "(local) or ~/.centcom-env.bak (hosts). "
              "Redeploy for containers to pick it up: make deploy")
    else:
        print("Nothing to change.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
