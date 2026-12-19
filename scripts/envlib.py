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


def resolve_targets(spec_text, known):
    """Expand a --host value into an ordered list of unique targets (hosts, and "local")."""
    targets = []
    for name in (part.strip().removesuffix(".local") for part in spec_text.split(",")):
        names = known if name == "all" else [name]
        for item in names:
            if item != "local" and item not in known:
                raise SystemExit(f"unknown host '{item}'; use all, local or one of: {', '.join(known)}")
            if item not in targets:
                targets.append(item)
    if not targets:
        raise SystemExit("--host needs all, local or a host name")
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


def make_targets(names, user=None):
    return [Local() if n == "local" else Remote(n, user) for n in names]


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
        print(f"Written to {len(pending)} of {len(plans)}. Old files are kept as .env.bak "
              f"(local) or ~/.centcom-env.bak (hosts). {label}")
    else:
        print("Nothing to change.")
    return 0


class OnePasswordError(Exception):
    pass


class OnePassword:
    """The 1Password Environments, through the `op` CLI (2.43 or later)."""

    def __init__(self):
        self.environ = dict(os.environ)
        self.environ.setdefault("OP_ACCOUNT", OP_ACCOUNT)
        self._ids = None

    def run(self, *args, stdin=None):
        try:
            result = subprocess.run(["op", *args], input=stdin, capture_output=True, text=True,
                                    env=self.environ)
        except FileNotFoundError:
            raise OnePasswordError("the 1Password CLI (op) is not installed") from None
        if result.returncode:
            message = result.stderr.strip().splitlines()
            raise OnePasswordError(message[-1] if message else "op failed")
        return json.loads(result.stdout) if result.stdout.strip() else None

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
