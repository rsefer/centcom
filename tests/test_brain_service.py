"""The brain container stays isolated, and a run that needs a person says so."""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("brain_run", ROOT / "scripts" / "brain-run.py")
brain_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(brain_run)

COMPOSE = "\n".join(line for line in (ROOT / "services/brain/compose.yaml").read_text().splitlines()
                    if not line.lstrip().startswith("#"))
FIREWALL = (ROOT / "scripts/dev-firewall.sh").read_text()
TODAY = datetime.date(2027, 1, 1)


class IsolationTests(unittest.TestCase):
    def test_no_host_access_or_shared_network(self):
        for forbidden in ("caddy_net", "networked-service", "docker.sock", "privileged",
                          "network_mode", "cap_add", "ports:"):
            self.assertNotIn(forbidden, COMPOSE)
        self.assertEqual(re.findall(r"(?m)^\s+- (\S+:/\S+)", COMPOSE), ["brain_home:/home/brain"])
        self.assertRegex(COMPOSE, r"cap_drop:\s*\n\s+- ALL")
        self.assertIn('user: "1000:1000"', COMPOSE)

    def test_the_firewall_filters_its_bridge(self):
        bridge = re.search(r"(?m)^BRAIN_BRIDGE=(\S+)$", FIREWALL)[1]
        for name in ("services/brain/compose.yaml", "docker-compose.westcom.yml"):
            self.assertIn(f"com.docker.network.bridge.name: {bridge}", (ROOT / name).read_text())
        self.assertIn('apply_isolated brain "$BRAIN_FORWARD_CHAIN" "$BRAIN_INPUT_CHAIN" "$BRAIN_BRIDGE"',
                      FIREWALL)

    def test_the_permission_rules_are_root_owned_and_allow_only_reads_and_notes(self):
        dockerfile = (ROOT / "services/brain/Dockerfile").read_text()
        self.assertLess(dockerfile.index("install -d -m 0755 /etc/claude-code"),
                        dockerfile.index("COPY --chmod=0644 managed-settings.json /etc/claude-code/"))
        script = (ROOT / "services/brain/brain.sh").read_text()
        self.assertIn("jq -e .permissions.allow", script)
        self.assertIn("--permission-mode dontAsk", script)
        self.assertNotIn("--allowedTools", script)
        settings = json.loads((ROOT / "services/brain/managed-settings.json").read_text())
        for key in ("allowManagedPermissionRulesOnly", "allowManagedMcpServersOnly", "disableAllHooks"):
            self.assertIs(settings[key], True, key)
        allow, deny = settings["permissions"]["allow"], settings["permissions"]["deny"]
        for rule in allow:
            # No git (it can run any command), no bare tool and no write through pm or a connector.
            self.assertRegex(rule, r"^(Edit\(//home/brain/brain/\*\*\)|Bash\(date:\*\)"
                                   r"|Bash\(pm (status|ls|show|url|search|clients|projects|project show|note ls|note show):\*\)"
                                   r"|mcp__claude_ai_Google_Calendar__(list|search|get)_\w+"
                                   r"|mcp__claude_ai_Monarch__(Get|List)\w+)$")
        for name in ("AGENTS.md", "how-to.md", ".git/**"):
            self.assertIn(f"Edit(//home/brain/brain/**/{name})", deny)


class WrapperTests(unittest.TestCase):
    """brain.sh against real repositories, with stand-ins for claude, flock and timeout."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        script = (ROOT / "services/brain/brain.sh").read_text()
        rules = ROOT / "services/brain/managed-settings.json"
        (self.root / "brain.sh").write_text(script.replace("/etc/claude-code/managed-settings.json", str(rules))
                                            .replace("/home/brain", str(self.root)))
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name, body in {"flock": "exit 0", "timeout": 'shift; exec "$@"',
                           "claude": 'echo note >> brain-personal/note.md; echo "{}"; exit "${CLAUDE_EXIT:-0}"'}.items():
            (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
            (bin_dir / name).chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@t")
        for folder in ("", "brain-sefer-design", "brain-personal"):
            origin = self.root / "origins" / (folder or "shared")
            self.git("init", "-q", "--bare", "-b", "main", str(origin))
            clone = self.root / "brain" / folder
            self.git("clone", "-q", str(origin), str(clone))
            (clone / ".gitignore").write_text("/brain-personal/\n/brain-sefer-design/\n")
            self.git("-C", str(clone), "add", "-A")
            self.git("-C", str(clone), "commit", "-qm", "start")
            self.git("-C", str(clone), "push", "-qu", "origin", "HEAD")

    def git(self, *args):
        return subprocess.run(["git", *args], env=self.env, check=True, capture_output=True, text=True).stdout

    def brain(self, command, **env):
        return subprocess.run(["sh", str(self.root / "brain.sh"), command], env={**self.env, **env},
                              capture_output=True, text=True)

    def pushed(self):
        return self.git("-C", str(self.root / "origins/brain-personal"), "log", "--format=%s", "-1").strip()

    def test_a_runs_changes_are_committed_and_pushed_without_running_hooks(self):
        hook = self.root / "brain/brain-personal/.git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        result = self.brain("update")
        self.assertEqual((result.returncode, result.stdout), (0, "{}\n"), result.stderr)
        self.assertEqual(self.pushed(), "Update: scheduled run")
        self.assertEqual(self.brain("unsaved").stdout, "")

    def test_a_failed_run_is_not_committed(self):
        self.assertEqual(self.brain("update", CLAUDE_EXIT="1").returncode, 1)
        self.assertEqual(self.pushed(), "start")
        self.assertIn("note.md", self.brain("unsaved").stdout)


class RunTests(unittest.TestCase):
    def check(self, mode="update", result="Nothing needed.", status=0, unsaved="",
              ends="2027-02-01", new_question=False, log="Invoice the client.\n",
              personal="See the dentist.\n", pm=0):
        ran = []
        self.tasks = []

        def run(*command, timeout=None):
            if command[0] == "sh":
                asked = new_question and mode in ran and command[-1].endswith("brain/open-questions.md")
                return 0, "Which rate?\n" if asked else ""
            if command[0] == "cat":
                logs = {f"brain-sefer-design/log/{TODAY}.md": log, f"brain-personal/log/{TODAY}.md": personal}
                text = next((text for end, text in logs.items() if command[1].endswith(end)), "")
                return (0, text) if text else (1, "")
            if command[0] == "pm":
                self.tasks.append(command)
                return pm, ""
            if command[0] == "claude":
                return 0, f"Sign-in ends: between {ends} and 2027-03-01"
            ran.append(command[1])
            if command[1] == mode:
                return status, json.dumps({"is_error": False, "result": result})
            return 0, unsaved if command[1] == "unsaved" else ""

        return brain_run.check(mode, run=run, today=TODAY)

    def test_a_quiet_run_needs_nobody(self):
        self.assertEqual(self.check(), [])

    def test_a_review_report_is_not_a_problem(self):
        self.assertEqual(self.check("review", result="Needs you: ..."), [])

    def test_an_update_that_says_more_is_passed_on_without_quoting_it(self):
        self.assertEqual(self.check(result="Secret thing"), ["The update run has something for you."])

    def test_a_review_becomes_a_pm_task_from_both_logs(self):
        self.assertEqual(self.check("review", result="Private thing"), [])
        self.assertEqual(self.tasks[0][:3], ("pm", "new", "Review Brain"))
        self.assertEqual(self.tasks[0][-1], "Invoice the client.\n\nSee the dentist.")

    def test_only_a_successful_review_makes_a_task(self):
        self.check()
        self.assertEqual(self.tasks, [])
        self.check("review", status=1)
        self.assertEqual(self.tasks, [])

    def test_a_task_that_cannot_be_made_is_reported(self):
        for broken in ({"log": "", "personal": ""}, {"pm": 1}):
            self.assertEqual(self.check("review", **broken), ["The weekly review's pm task could not be made."])

    def test_a_new_question(self):
        self.assertEqual(self.check(result="Which rate?", new_question=True),
                         ["A question is waiting: run /brain questions."])

    def test_a_failed_run(self):
        self.assertEqual(self.check(status=1), ["The update run failed."])

    def test_unpushed_work(self):
        self.assertEqual(self.check(unsaved="abc123 Update\n"), ["The run left uncommitted or unpushed work."])

    def test_the_sign_in_is_about_to_end(self):
        self.assertIn("ends in 9 days", self.check(ends="2027-01-10")[0])


if __name__ == "__main__":
    unittest.main()
