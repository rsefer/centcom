#!/usr/bin/env python3
"""Keep every .env in step with the 1Password Environments.

    scripts/env-sync.py sync   [--host all] [--dry-run] [--show] [--user USER] [--ask-after SECONDS]
    scripts/env-sync.py import [--apply] [--user USER]
    scripts/env-sync.py render HOST [--bootstrap]

1Password is the source of truth. The Environment named CENTCOM holds the settings every
host shares; "CENTCOM <host>" (a host from services.toml) holds that host's own settings
and wins over the shared ones. "CENTCOM local" holds the workstation's: this computer has
no .env, and the commands that need a setting read CENTCOM and CENTCOM local from
1Password. Edit them in the 1Password app, or with `make env-set`.

sync   Reads the Environments here, on your workstation (the hosts need no 1Password
       credential and no `op`), and upserts each key into the host's .env. It never
       deletes: keys a file has that 1Password does not are listed, not removed. A value
       that differs is replaced with a warning. Every target is read before any is
       written, so an unreachable host stops the run with all files untouched. Files are
       written atomically, mode 600; the previous one is kept as ~/.centcom-env.bak.
       `make deploy` runs this first, with --ask-after: when `op` has not answered
       within that many seconds (usually the 1Password app waiting for a biometric
       approval on a Mac nobody is at), it asks on the terminal whether to keep waiting,
       skip the sync and carry on with the hosts' current .env, or stop. Without a
       terminal it just waits.
import One-time (and safe to repeat): read each host's .env and fill the Environments. A
       key every host has with one value goes to CENTCOM; anything else goes to that
       host's own Environment, so a sync afterwards changes nothing. Existing
       1Password values are never overwritten. Dry run unless --apply.
render Print the .env a new host starts with (CENTCOM plus its own Environment) to
       stdout; `make new-host` pipes it to the Pi. --bootstrap adds TS_AUTHKEY and
       LAN_SUBNET from CENTCOM local, which provisioning needs once.

`make sync-tailscale-ips` keeps TAILSCALE_IP_<HOST> in the CENTCOM Environment current.
OP_ACCOUNT picks the 1Password account (default: the one in envlib.py).
"""
import argparse
import importlib.util
import sys
from pathlib import Path

if "envlib" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("envlib", Path(__file__).resolve().parent / "envlib.py")
    sys.modules["envlib"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules["envlib"])
envlib = sys.modules["envlib"]


def names(keys):
    return ", ".join(sorted(keys))


def desired(op, targets):
    """{target: {KEY: value}} from the shared Environment plus each target's own."""
    wanted = {target: envlib.environment_values(op, target) for target in targets}
    for target in targets:
        envlib.warn_if_hidden(op, target)
    return wanted


def interactive():
    return sys.stdin.isatty()


def ask_to_wait(seconds):
    """Ask what to do about a 1Password that has not answered: "wait", "skip" or "stop"."""
    print(f"\n1Password has not answered after {seconds:g}s. It is probably waiting for you to approve\n"
          "the request in the 1Password app on your Mac.")
    while True:
        try:
            answer = input("[w] keep waiting and sync   [s] skip the sync and deploy with the hosts' current .env"
                           "   [a] abort: [w/s/a] (w) ").strip().lower()
        except EOFError:
            return "stop"
        if answer in ("", "w", "wait", "y", "yes"):
            return "wait"
        if answer in ("s", "skip"):
            return "skip"
        if answer in ("a", "abort", "n", "no"):
            return "stop"


def sync(args):
    known = envlib.hosts()
    targets = envlib.resolve_targets(args.host, known)
    patience = args.ask_after if args.ask_after and interactive() else None
    op = envlib.OnePassword(patience=patience, ask=ask_to_wait, read_only=not args.desktop)
    try:
        wanted = desired(op, targets)
    except envlib.OnePasswordSkipped:
        print("Skipped the .env sync: the hosts keep their current .env files.", file=sys.stderr)
        return 0
    except envlib.OnePasswordError as error:
        print(f"1Password: {error}", file=sys.stderr)
        return 1

    plans, failed = [], False
    for target in envlib.make_targets(targets, args.user):
        values = {k: v for k, v in wanted[target.name].items() if envlib.managed(k, v)}
        skipped = set(wanted[target.name]) - set(values)
        try:
            text = target.read()
        except OSError as error:
            print(f"{target.name}: SKIPPED ({error})", file=sys.stderr)
            failed = True
            continue
        present = envlib.parse(text)
        added, replaced, unchanged = [], [], 0
        for key, value in sorted(values.items()):
            text, old = envlib.update(text, key, value)
            outcome, changed = envlib.describe(old, value, args.show)
            if not changed:
                unchanged += 1
            elif old:
                replaced.append(key)
                print(f"{target.name}: {key} {outcome}")
            else:
                added.append(key)
        extra = sorted(k for k in present if k not in values)
        parts = [f"{len(added)} added", f"{len(replaced)} replaced", f"{unchanged} unchanged"]
        print(f"{target.name}: " + ", ".join(parts)
              + (f"; added: {names(added)}" if added else ""))
        if skipped:
            print(f"{target.name}: ignored (not a plain KEY or not a single line): {names(skipped)}")
        if extra:
            print(f"{target.name}: not in 1Password (left alone): {names(extra)}")
        plans.append((target, text, bool(added or replaced)))
    if failed:
        print("Nothing was written: fix the hosts above, or leave them out with --host.",
              file=sys.stderr)
        return 1
    return envlib.commit(plans, args.dry_run,
                         "Redeploy for containers to pick it up: make deploy")


def plan_import(files, known):
    """{environment name: {KEY: value}} from {host: {KEY: value}}."""
    hosts = [h for h in known if h in files]
    shared = {}
    if hosts:
        for key, value in files[hosts[0]].items():
            if all(files[h].get(key) == value for h in hosts[1:]):
                shared[key] = value
    plan = {envlib.SHARED: shared} if shared else {}
    for target, values in files.items():
        own = {k: v for k, v in values.items() if shared.get(k) != v}
        if own:
            plan[envlib.environment_name(target)] = own
    return plan


def import_files(args):
    known = envlib.hosts()
    files, failed = {}, False
    for target in envlib.make_targets(known, args.user):
        try:
            values = envlib.parse(target.read())
        except OSError as error:
            print(f"{target.name}: SKIPPED ({error})", file=sys.stderr)
            failed = True
            continue
        files[target.name] = {k: v for k, v in values.items()
                              if envlib.managed(k, v)}
    if failed:
        print("Nothing was imported: every host must be readable, or the split between shared "
              "and per-host keys would be wrong.", file=sys.stderr)
        return 1
    plan = plan_import(files, known)

    for name, values in plan.items():
        print(f"'{name}': {len(values)} keys: {names(values)}")
    conflicts = sorted({k for h in known if h in files for k in files[h]
                        if len({files[o].get(k) for o in known if o in files and k in files[o]}) > 1})
    if conflicts:
        print(f"hosts hold different values for: {', '.join(conflicts)} (kept per host)")
    if not args.apply:
        print("Dry run: nothing written to 1Password. Re-run with APPLY=1 (--apply).")
        return 0

    op = envlib.OnePassword()
    try:
        for name, values in plan.items():
            identifier = op.find(name) or op.create(name)
            existing = op.secrets(identifier)
            created = kept = 0
            for key, value in sorted(values.items()):
                if key not in existing:
                    op.set(identifier, key, value, False)
                    created += 1
                elif existing[key] != value:
                    kept += 1
                    print(f"'{name}': {key} differs from the file; keeping the 1Password value")
            print(f"'{name}': {created} created, {len(values) - created - kept} already there")
    except envlib.OnePasswordError as error:
        print(f"1Password: {error}", file=sys.stderr)
        return 1
    print("Imported. Check with: make env-sync DRY_RUN=1 (it should change nothing).")
    return 0


def render(args):
    host = envlib.resolve_targets(args.host, envlib.hosts())[0]
    op = envlib.OnePassword(read_only=True)
    try:
        values = envlib.environment_values(op, host)
        envlib.warn_if_hidden(op, host)
        if args.bootstrap:
            local = envlib.environment_values(op, "local")
            values.update({k: local[k] for k in ("TS_AUTHKEY", "LAN_SUBNET") if local.get(k)})
    except envlib.OnePasswordError as error:
        print(f"1Password: {error}", file=sys.stderr)
        return 1
    for key, value in sorted(values.items()):
        if envlib.managed(key, value):
            print(f"{key}={value}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Sync .env files with 1Password Environments.")
    commands = ap.add_subparsers(dest="command", required=True)
    one = commands.add_parser("sync", help="write the 1Password values into the .env files")
    one.add_argument("--host", default="all", help="all or host name(s), comma separated")
    one.add_argument("--dry-run", action="store_true")
    one.add_argument("--desktop", action="store_true",
                     help="read through the 1Password app, not the service account token")
    one.add_argument("--show", action="store_true", help="print values instead of their lengths")
    one.add_argument("--user", help="SSH user, if not your local user")
    one.add_argument("--ask-after", type=float, default=0, metavar="SECONDS",
                     help="when 1Password has not answered by then, ask whether to keep waiting or skip "
                          "(needs a terminal; 0 never asks)")
    two = commands.add_parser("import", help="fill the Environments from the current .env files")
    two.add_argument("--apply", action="store_true", help="write to 1Password (default: dry run)")
    two.add_argument("--user", help="SSH user, if not your local user")
    three = commands.add_parser("render", help="print the .env a new host starts with")
    three.add_argument("host")
    three.add_argument("--bootstrap", action="store_true",
                       help="add TS_AUTHKEY and LAN_SUBNET (CENTCOM local) for provisioning")
    args = ap.parse_args(argv)
    if args.command == "render":
        return render(argparse.Namespace(host=args.host, bootstrap=args.bootstrap))
    return sync(args) if args.command == "sync" else import_files(args)


if __name__ == "__main__":
    sys.exit(main())
