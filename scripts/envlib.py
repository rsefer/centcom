"""Shared by env-set.py and env-sync.py: reading and writing .env files on this
checkout and on the hosts, and the 1Password Environments that feed them.

Not a command; import it with importlib like scripts/services.py.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("centcom_hostaddr", ROOT / "scripts" / "hostaddr.py")
hostaddr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hostaddr)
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

# 1Password: the account that holds the Environments (OP_ACCOUNT overrides it), the shared
# Environment, and the per-target ones named "<SHARED> <host>" (hosts and "local").
OP_ACCOUNT = "my.1password.com"
SHARED = "CENTCOM"
# macOS Keychain item holding the read-only service account token (docs/environment.md);
# CENTCOM_OP_TOKEN_SERVICE overrides the name, and an empty value turns the lookup off.
TOKEN_SERVICE = "centcom-op-service-account"


def service_account_token():
    """The service account token: $OP_SERVICE_ACCOUNT_TOKEN, else the Keychain item, else None."""
    if os.environ.get("OP_SERVICE_ACCOUNT_TOKEN"):
        return os.environ["OP_SERVICE_ACCOUNT_TOKEN"]
    service = os.environ.get("CENTCOM_OP_TOKEN_SERVICE", TOKEN_SERVICE)
    if not service or sys.platform != "darwin":
        return None
    try:
        found = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                               capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout.strip() or None if found.returncode == 0 else None


def load_script(filename):
    """Load another script in scripts/ as a module (their names have hyphens)."""
    module_spec = importlib.util.spec_from_file_location(
        filename.removesuffix(".py").replace("-", "_"), Path(__file__).resolve().parent / filename)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


def environment_name(target):
    return f"{SHARED} {target}"


def hosts():
    return sorted(registry.load(ROOT / "services.toml")["hosts"])


def resolve_targets(spec_text, known, allow_local=False):
    """Expand a --host value into an ordered list of unique targets.

    `local` is the workstation: it has a 1Password Environment but no file, so only the
    commands that change Environments accept it (allow_local)."""
    targets = []
    for name in (part.strip().removesuffix(".local") for part in spec_text.split(",")):
        names = known if name == "all" else [name]
        for item in names:
            if item == "local" and not allow_local:
                raise SystemExit("local has no .env to write: its values are read from 1Password "
                                 "(CENTCOM local) when a command needs them")
            if item != "local" and item not in known:
                raise SystemExit(f"unknown host '{item}'; use all"
                                 f"{', local' if allow_local else ''} or one of: {', '.join(known)}")
            if item not in targets:
                targets.append(item)
    if not targets:
        raise SystemExit("--host needs all or a host name")
    return targets


def managed(key, value):
    """True when 1Password may write this key and value into a .env."""
    return bool(KEY.match(key)) and not any(c in value for c in "\r\n\0")


def parse(text):
    """The active KEY=value lines of a .env as a dict; the last of a repeated key wins."""
    values = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if separator and KEY.match(key):
            values[key] = value
    return values


def update(text, key, value):
    """Return (new_text, active_values_before). Replaces the first `key=` line, drops repeats."""
    old, out = [], []
    for line in text.splitlines():
        if line.startswith(f"{key}="):
            old.append(line[len(key) + 1:])
            if len(old) > 1:
                continue
            line = f"{key}={value}"
        out.append(line)
    if not old:
        out.append(f"{key}={value}")
    return "\n".join(out) + "\n", old


def remove(text, keys):
    """Return (new_text, keys_that_were_set) with every `key=` line of `keys` dropped."""
    found, out = set(), []
    for line in text.splitlines():
        key = line.partition("=")[0]
        if line.startswith(f"{key}=") and key in keys:
            found.add(key)
            continue
        out.append(line)
    return "\n".join(out) + "\n", sorted(found)


def describe(old, value, show):
    """The one-line outcome for a key, and whether it needs a write."""
    if not old:
        return "added", True
    if len(old) == 1 and old[0] == value:
        return "unchanged", False
    shown = (f"'{old[-1]}' -> '{value}'" if show
             else f"old value {len(old[-1])} chars, new {len(value)} chars")
    extra = f"; collapsing {len(old)} duplicate lines" if len(old) > 1 else ""
    return f"WARNING already set ({shown}); replacing{extra}", True


class Remote:
    def __init__(self, name, user):
        self.name = name
        self.destination = f"{user + '@' if user else ''}{name}.local"

    def ssh(self, command, stdin=None):
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                               *hostaddr.ssh_options(self.name), self.destination, command],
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


def make_targets(names, user=None):
    return [Remote(n, user) for n in names]


def commit(plans, dry_run, label):
    """Write the (target, new_text) pairs that changed; return the exit code."""
    pending = [(target, new) for target, new, changed in plans if changed]
    if dry_run:
        print(f"Dry run: {len(pending)} of {len(plans)} would change. Drop the dry run to write.")
        return 0
    for target, new in pending:
        try:
            target.write(new)
        except OSError as error:
            print(f"{target.name}: WRITE FAILED ({error})", file=sys.stderr)
            return 1
    if pending:
        print(f"Written to {len(pending)} of {len(plans)}. Each host keeps its previous file as "
              f"~/.centcom-env.bak. {label}")
    else:
        print("Nothing to change.")
    return 0


class OnePasswordError(Exception):
    pass


class OnePasswordSkipped(OnePasswordError):
    """The person chose to carry on without 1Password while `op` was waiting for approval."""


class OnePassword:
    """The 1Password Environments, through the `op` CLI (2.43 or later).

    `op` can wait indefinitely for an approval on another screen (the desktop app's
    biometric prompt). With `patience` seconds and an `ask` function, a call that takes
    longer asks once what to do: ask(patience) returns "wait" (keep going, and never ask
    again), "skip" (raises OnePasswordSkipped) or anything else (raises OnePasswordError).

    `read_only` callers sign in with the read-only service account token when there is one,
    so no approval is needed. Writers never use it (it cannot write): they go through the
    desktop app.
    """

    def __init__(self, patience=None, ask=None, read_only=False):
        self.environ = dict(os.environ)
        self.environ.pop("OP_SERVICE_ACCOUNT_TOKEN", None)
        token = service_account_token() if read_only else None
        if token:
            self.environ["OP_SERVICE_ACCOUNT_TOKEN"] = token
        self.environ.setdefault("OP_ACCOUNT", OP_ACCOUNT)
        self._ids = None
        self.patience, self.ask = patience, ask

    def run(self, *args, stdin=None):
        try:
            process = subprocess.Popen(["op", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, env=self.environ)
        except FileNotFoundError:
            raise OnePasswordError("the 1Password CLI (op) is not installed") from None
        while True:
            try:
                stdout, stderr = process.communicate(stdin, timeout=self.patience)
                break
            except subprocess.TimeoutExpired:
                stdin = None  # already sent
                answer = self.ask(self.patience) if self.ask else "wait"
                if answer == "wait":
                    self.patience = None
                    continue
                process.kill()
                process.communicate()
                if answer == "skip":
                    raise OnePasswordSkipped("skipped while 1Password was waiting for approval") from None
                raise OnePasswordError("stopped while 1Password was waiting for approval") from None
        if process.returncode:
            message = stderr.strip().splitlines()
            raise OnePasswordError(message[-1] if message else "op failed")
        return json.loads(stdout) if stdout.strip() else None

    def ids(self):
        if self._ids is None:
            self._ids = {}
            for env in self.run("environment", "list", "--format", "json") or []:
                self._ids.setdefault(env["name"], []).append(env["id"])
        return self._ids

    def find(self, name):
        """The id of the Environment called `name`, or None."""
        found = self.ids().get(name, [])
        if len(found) > 1:
            raise OnePasswordError(f"{len(found)} Environments are named '{name}'; delete the extras")
        return found[0] if found else None

    def create(self, name):
        env = self.run("environment", "create", name, "--format", "json")
        self._ids = None
        return env["id"]

    def secrets(self, environment_id):
        listed = self.run("environment", "secret", "list", environment_id, "--reveal",
                          "--format", "json")
        return {s["name"]: s["value"] for s in listed or []}

    def delete(self, environment_id, name):
        self.run("environment", "secret", "delete", name, "--environment", environment_id)

    def set(self, environment_id, name, value, exists):
        verb = "edit" if exists else "create"
        self.run("environment", "secret", verb, name, "-", "--environment", environment_id,
                 "--format", "json", stdin=json.dumps({"value": value}))


def environment_values(op, target):
    """{KEY: value} for a target: the shared Environment, then the target's own on top."""
    shared_id = op.find(SHARED)
    if shared_id is None:
        raise OnePasswordError(
            f"no 1Password Environment named '{SHARED}' in {op.environ['OP_ACCOUNT']}; "
            "create it, or fill it from the current files with `make env-import APPLY=1`")
    values = op.secrets(shared_id)
    own = op.find(environment_name(target))
    if own:
        values.update(op.secrets(own))
    return values


def warn_if_hidden(op, target):
    """The service account sees only the Environments that existed when it was created."""
    if "OP_SERVICE_ACCOUNT_TOKEN" in op.environ and op.find(environment_name(target)) is None:
        print(f"{target}: the service account token sees no '{environment_name(target)}'; if it exists, "
              "replace the token (docs/environment.md)", file=sys.stderr)


def workstation_values():
    """What a command on this computer would find in a .env: CENTCOM plus CENTCOM local.

    Raises OnePasswordError when 1Password cannot be read."""
    return environment_values(OnePassword(read_only=True), "local")
