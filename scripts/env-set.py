#!/usr/bin/env python3
"""Set one KEY=value entry for one host, several hosts or all of them.

Usage: scripts/env-set.py KEY --host all|local|NAME[,NAME...] [--value VALUE]
                          [--dry-run] [--show] [--user USER] [--direct]
       scripts/env-set.py KEY[,KEY...] --host ... --unset [--dry-run] [--user USER] [--direct]

Targets (--host is required, so a typo never writes to every host):
  all    every host in services.toml, reached as <host>.local
  NAME   one host from services.toml
  local  this computer: it has no .env, so only its 1Password Environment changes
         ("CENTCOM local"), which the workstation commands read directly
Combine them with commas, e.g. `--host all,local`.

1Password holds the values. `all` sets KEY in the shared Environment (CENTCOM); a host
name or `local` sets it in that target's own Environment ("CENTCOM <name>"), which wins
over the shared one. The script then runs the sync (scripts/env-sync.py) for the hosts,
so their files follow. With --direct it skips 1Password and edits the files over SSH;
the next env-sync reverts that, so use it only when 1Password is out of reach.

--unset removes the key(s) instead: from the Environment the --host names (all = the
shared one) and from the targets' files, which sync never does on its own. A key still
supplied by another Environment (shared, after removing a host's own) stays.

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
    """`targets` are hosts (files to sync); the Environments come from args.host."""
    op = envlib.OnePassword()
    try:
        for name in environments_to_set(args.host):
            identifier = op.find(name)
            if identifier is None and not args.dry_run:
                identifier = op.create(name)
                if envlib.service_account_token():
                    print(f"note: '{name}' is new, so `make deploy` cannot read it until you replace "
                          "the service account token (docs/environment.md)")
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
        print("Dry run: nothing written." + (f" Then it would sync: {', '.join(targets)}" if targets else ""))
        return 0
    if not targets:
        print("No host files to sync: this computer reads 1Password directly.")
        return 0
    # Read back through the app: the service account cannot see a newly created Environment.
    return load_sync().main(["sync", "--desktop", "--host", ",".join(targets)]
                       + (["--show"] if args.show else [])
                       + (["--user", args.user] if args.user else []))


def unset(args, targets, keys):
    """Remove `keys` from the named Environments, then from the files that no longer get them."""
    wanted = None
    if not args.direct:
        op = envlib.OnePassword()
        try:
            for name in environments_to_set(args.host):
                identifier = op.find(name)
                present = [k for k in keys if identifier and k in op.secrets(identifier)]
                print(f"1Password '{name}': " + (f"removing {', '.join(present)}" if present
                                                  else "nothing to remove"))
                for key in present:
                    if not args.dry_run:
                        op.delete(identifier, key)
            wanted = envlib_desired(op, targets) if not args.dry_run else None
        except envlib.OnePasswordError as error:
            print(f"1Password: {error}", file=sys.stderr)
            return 1
    plans, failed = [], False
    for target in envlib.make_targets(targets, args.user):
        try:
            text = target.read()
        except OSError as error:
            print(f"{target.name}: SKIPPED ({error})", file=sys.stderr)
            failed = True
            continue
        gone = [k for k in keys if wanted is None or k not in wanted[target.name]]
        new, found = envlib.remove(text, gone)
        print(f"{target.name}: " + (f"removing {', '.join(found)}" if found else "nothing to remove"))
        for key, value in (wanted or {}).get(target.name, {}).items():
            if envlib.managed(key, value):
                # a key another Environment still supplies takes that value, in the same write
                new, _ = envlib.update(new, key, value)
        plans.append((target, new, new != text))
    if failed:
        print("No file was changed: fix the hosts above, or leave them out with --host.",
              file=sys.stderr)
        return 1
    if args.dry_run and not args.direct:
        print("(A dry run assumes no other Environment still supplies a key; the real run keeps "
              "any that does.)")
    return envlib.commit(plans, args.dry_run, "Redeploy for containers to pick it up: make deploy")


def envlib_desired(op, targets):
    return {target: envlib.environment_values(op, target) for target in targets}


def load_sync():
    return envlib.load_script("env-sync.py")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Set one KEY=value entry for host .env files.")
    ap.add_argument("key")
    ap.add_argument("--host", required=True, help="all, local or host name(s), comma separated")
    ap.add_argument("--value", help="the value (visible in shell history; prefer the prompt for secrets)")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
    ap.add_argument("--show", action="store_true", help="print values instead of their lengths")
    ap.add_argument("--user", help="SSH user, if not your local user")
    ap.add_argument("--unset", action="store_true",
                    help="remove KEY (or KEY,KEY) from the Environment and the files")
    ap.add_argument("--direct", action="store_true", help="edit the files over SSH, skipping 1Password")
    args = ap.parse_args(argv)

    keys = args.key.split(",") if args.unset else [args.key]
    for key in keys:
        if not envlib.KEY.match(key):
            raise SystemExit(f"invalid key '{key}': use letters, digits and underscores")
    targets = envlib.resolve_targets(args.host, envlib.hosts(), allow_local=True)
    if args.direct and "local" in targets:
        raise SystemExit("local has no .env to edit; drop --direct to change its 1Password Environment")
    hosts = [t for t in targets if t != "local"]
    if args.unset:
        return unset(args, hosts, keys)
    value = read_value(args)
    if any(c in value for c in "\r\n\0"):
        raise SystemExit("the value must be a single line")
    if args.direct:
        return direct(args, hosts, value)
    return via_1password(args, hosts, value)


if __name__ == "__main__":
    sys.exit(main())
