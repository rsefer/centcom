#!/usr/bin/env python3
"""Set one KEY=value entry for one host, several hosts or all of them.

Usage: scripts/env-set.py KEY --host all|local|NAME[,NAME...] [--value VALUE]
                          [--dry-run] [--show] [--user USER] [--direct]

Targets (--host is required, so a typo never writes to every host):
  all    every host in services.toml, reached as <host>.local
  NAME   one host from services.toml
  local  the .env in this checkout (the copy `make new-host` hands to new Pis)
Combine them with commas, e.g. `--host all,local`.

1Password holds the values. `all` sets KEY in the shared Environment (CENTCOM); a host
name or `local` sets it in that target's own Environment ("CENTCOM <name>"), which wins
over the shared one. The script then runs the sync (scripts/env-sync.py) for those
targets, so the files follow. With --direct it skips 1Password and edits the files over
SSH; the next env-sync reverts that, so use it only when 1Password is out of reach.

The value is prompted for without echo, or read from stdin when it is piped, so a
secret stays out of shell history and `ps`. `--value` is there for non-secrets.

A key that is already set is replaced, with a warning; old and new values are only
printed as lengths unless you pass --show. See scripts/env-sync.py for how files are
written (atomic, mode 600, previous file kept) and docs/environment.md.
"""
import argparse
import getpass
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if "envlib" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("envlib", HERE / "envlib.py")
    sys.modules["envlib"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules["envlib"])
envlib = sys.modules["envlib"]


def read_value(args):
    if args.value is not None:
        return args.value
    if sys.stdin.isatty():
        return getpass.getpass(f"Value for {args.key} (hidden; empty sets it blank): ")
    return sys.stdin.readline().rstrip("\r\n")


def direct(args, names, value):
    """Edit the files themselves, without 1Password."""
    plans, failed = [], False
    for target in envlib.make_targets(names, args.user):
        try:
            new, old = envlib.update(target.read(), args.key, value)
        except OSError as error:
            print(f"{target.name}: SKIPPED ({error})", file=sys.stderr)
            failed = True
            continue
        outcome, changed = envlib.describe(old, value, args.show)
        print(f"{target.name}: {outcome}")
        plans.append((target, new, changed))
    if failed:
        print("Nothing was written: fix the hosts above, or leave them out with --host.",
              file=sys.stderr)
        return 1
    print("Written straight to the files; `make env-sync` will put the 1Password values back.")
    return envlib.commit(plans, args.dry_run, "Redeploy for containers to pick it up: make deploy")


def environments_to_set(spec_text):
    """The Environment names to write: the shared one for `all`, else one per named target."""
    names = []
    for part in (p.strip().removesuffix(".local") for p in spec_text.split(",")):
        name = envlib.SHARED if part == "all" else envlib.environment_name(part)
        if name not in names:
            names.append(name)
    return names


def via_1password(args, targets, value):
    op = envlib.OnePassword()
    try:
        for name in environments_to_set(args.host):
            identifier = op.find(name)
            if identifier is None and not args.dry_run:
                identifier = op.create(name)
            existing = op.secrets(identifier) if identifier else {}
            old = [existing[args.key]] if args.key in existing else []
            outcome, changed = envlib.describe(old, value, args.show)
            print(f"1Password '{name}': {outcome}")
            if changed and not args.dry_run:
                op.set(identifier, args.key, value, bool(old))
        if "all" in [p.strip() for p in args.host.split(",")]:
            for host in envlib.hosts():
                other = op.find(envlib.environment_name(host))
                if other and args.key in op.secrets(other):
                    print(f"note: '{envlib.environment_name(host)}' sets {args.key} itself, so "
                          f"{host} keeps that value, not the shared one")
    except envlib.OnePasswordError as error:
        print(f"1Password: {error}", file=sys.stderr)
        return 1
    if args.dry_run:
        print(f"Dry run: nothing written. Then it would sync: {', '.join(targets)}")
        return 0
    module_spec = importlib.util.spec_from_file_location("env_sync", HERE / "env-sync.py")
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module.main(["sync", "--host", ",".join(targets)]
                       + (["--show"] if args.show else [])
                       + (["--user", args.user] if args.user else []))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Set one KEY=value entry for host .env files.")
    ap.add_argument("key")
    ap.add_argument("--host", required=True, help="all, local or host name(s), comma separated")
    ap.add_argument("--value", help="the value (visible in shell history; prefer the prompt for secrets)")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
    ap.add_argument("--show", action="store_true", help="print values instead of their lengths")
    ap.add_argument("--user", help="SSH user, if not your local user")
    ap.add_argument("--direct", action="store_true", help="edit the files over SSH, skipping 1Password")
    args = ap.parse_args(argv)

    if not envlib.KEY.match(args.key):
        raise SystemExit(f"invalid key '{args.key}': use letters, digits and underscores")
    if envlib.UNMANAGED.match(args.key) and not args.direct:
        raise SystemExit(f"{args.key} is maintained by `make sync-tailscale-ips`, not 1Password")
    targets = envlib.resolve_targets(args.host, envlib.hosts())
    value = read_value(args)
    if any(c in value for c in "\r\n\0"):
        raise SystemExit("the value must be a single line")
    if args.direct:
        return direct(args, targets, value)
    return via_1password(args, targets, value)


if __name__ == "__main__":
    sys.exit(main())
