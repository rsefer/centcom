"""A fake 1Password CLI for the env tests: `op environment ...` backed by a JSON file."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
import unittest.mock

FAKE_OP = r'''#!/usr/bin/env python3
import json, os, sys, time
time.sleep(float(os.environ.get("FAKE_OP_DELAY", "0")))
state_path = os.environ["FAKE_OP_STATE"]
state = json.load(open(state_path))
state.setdefault("calls", []).append({"args": sys.argv[1:], "account": os.environ.get("OP_ACCOUNT"),
                                     "token": os.environ.get("OP_SERVICE_ACCOUNT_TOKEN")})
args = sys.argv[1:]
assert args[0] == "environment", args
def save():
    json.dump(state, open(state_path, "w"))
def fail(message):
    save()
    sys.stderr.write("[ERROR] 2026/12/18 00:00:00 " + message + "\n")
    sys.exit(1)
def option(name):
    return args[args.index(name) + 1]
envs = state["environments"]
if args[1] == "list":
    print(json.dumps([{"id": i, "name": e["name"]} for i, e in envs.items()]))
elif args[1] == "create":
    new = "env%d" % (len(envs) + 1)
    envs[new] = {"name": args[2], "secrets": {}}
    print(json.dumps({"id": new, "name": args[2]}))
elif args[1:3] == ["secret", "list"]:
    if args[3] not in envs:
        fail("environment couldn't be found")
    assert "--reveal" in args
    print(json.dumps([{"name": k, "value": v, "concealed": True}
                      for k, v in envs[args[3]]["secrets"].items()]))
elif args[1:3] == ["secret", "create"] or args[1:3] == ["secret", "edit"]:
    secrets = envs[option("--environment")]["secrets"]
    exists = args[3] in secrets
    if (args[2] == "create") == exists:
        fail("secret exists" if exists else "secret not found")
    secrets[args[3]] = json.load(sys.stdin)["value"]
    print(json.dumps({"name": args[3], "value": "[use --reveal to reveal]", "concealed": True}))
elif args[1:3] == ["secret", "delete"]:
    secrets = envs[option("--environment")]["secrets"]
    if args[3] not in secrets:
        fail("secret not found")
    del secrets[args[3]]
else:
    fail("unsupported: %r" % args)
save()
'''


class FakeOp(unittest.TestCase):
    """Mixin: puts a fake `op` first on PATH, with Environments as {name: {KEY: value}}."""

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bin = Path(temp.name)
        (self.bin / "op").write_text(FAKE_OP)
        (self.bin / "op").chmod(stat.S_IRWXU)
        self.state = self.bin / "state.json"
        self.state.write_text(json.dumps({"environments": {}}))
        for key, value in {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                           "FAKE_OP_STATE": str(self.state)}.items():
            self.enterContext(unittest.mock.patch.dict(os.environ, {key: value}))
        self.enterContext(unittest.mock.patch.dict(os.environ))
        os.environ.pop("OP_ACCOUNT", None)
        os.environ.pop("OP_SERVICE_ACCOUNT_TOKEN", None)
        os.environ["CENTCOM_OP_TOKEN_SERVICE"] = ""  # never read the real Keychain

    def op_state(self):
        return json.loads(self.state.read_text())

    def set_environment(self, name, secrets):
        state = self.op_state()
        state["environments"][f"env{len(state['environments']) + 1}"] = {
            "name": name, "secrets": dict(secrets)}
        self.state.write_text(json.dumps(state))

    def environment(self, name):
        """The {KEY: value} of the Environment called `name`, or None."""
        for env in self.op_state()["environments"].values():
            if env["name"] == name:
                return env["secrets"]
        return None
