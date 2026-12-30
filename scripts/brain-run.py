#!/usr/bin/env python3
"""Run the brain's scheduled `update` or `review`, and email when it needs a person.

    brain-run.py update|review

Cron runs this on the host (setup-cron.sh). The email goes out when a run fails, leaves a
question or unpushed work, or the Claude sign-in is about to end. It never quotes the brain.

After a review, both halves of its log become a pm task.
"""
import datetime
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

QUESTIONS = ("open-questions.md", "brain-personal/open-questions.md")
TIMEOUT = 50 * 60  # longer than brain.sh's own limit on a run
WARN_DAYS = 10
TASK_PROJECT = "sefer-design-co/admin-biz"
LOG_REPOS = ("brain-sefer-design", "brain-personal")


def execute(*command, timeout=TIMEOUT):
    """Run a command in the brain container: (exit status, stdout)."""
    try:
        result = subprocess.run(["docker", "exec", "brain", *command],
                                capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, ""
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
    return result.returncode, result.stdout


def questions(run):
    lines = set()
    for name in QUESTIONS:
        # Neither file exists until there is a question.
        status, text = run("sh", "-c", '[ ! -f "$0" ] || cat "$0"', f"/home/brain/brain/{name}", timeout=60)
        if status == 0:
            lines |= {line.strip() for line in text.splitlines() if line.strip()}
    return lines


def days_left(status_text, today):
    """Days until the earliest date the sign-in may end, or None when it says nothing."""
    found = re.search(r"Sign-in ends: between (\d{4}-\d{2}-\d{2})", status_text)
    return (datetime.date.fromisoformat(found[1]) - today).days if found else None


def make_task(run, today):
    """Put the review's two logs in pm. False when there are none or pm refuses them."""
    logs = [run("cat", f"/home/brain/brain/{repo}/log/{today}.md", timeout=60) for repo in LOG_REPOS]
    text = "\n\n".join(log.strip() for status, log in logs if status == 0 and log.strip())
    if not text:
        return False
    status, _ = run("pm", "new", "Review Brain", "--project", TASK_PROJECT, "--due", "today",
                    "--body", text, timeout=120)
    return status == 0


def check(mode, run=execute, today=None):
    """Run the mode and return the reasons a person is needed."""
    today = today or datetime.date.today()
    reasons = []
    # Pull first, so questions added elsewhere do not count as this run's.
    synced, _ = run("brain", "sync", timeout=300)
    before = questions(run)
    status, output = run("brain", mode) if synced == 0 else (synced, "")
    print(output)
    try:
        reply = json.loads(output)
        failed = status != 0 or bool(reply.get("is_error"))
    except (ValueError, AttributeError):
        reply, failed = {}, True
    asked = questions(run) - before
    if failed:
        reasons.append(f"The {mode} run failed.")
    if asked:
        reasons.append("A question is waiting: run /brain questions.")
    elif mode == "update" and not failed and str(reply.get("result", "")).strip() != "Nothing needed.":
        reasons.append("The update run has something for you.")
    if not failed:
        unsaved_status, unsaved = run("brain", "unsaved", timeout=60)
        if unsaved_status != 0 or unsaved.strip():
            reasons.append("The run left uncommitted or unpushed work.")
    _, auth = run("claude", "auth", "status", "--text", timeout=60)
    left = days_left(auth, today)
    if left is not None and left <= WARN_DAYS:
        reasons.append(f"The Claude sign-in ends in {left} days: "
                       "ssh -t westcom docker exec -it brain claude auth login")
    if mode == "review" and not failed and not make_task(run, today):
        reasons.append("The weekly review's pm task could not be made.")
    return reasons


def notify(reasons):
    spec = importlib.util.spec_from_file_location("alerts", Path(__file__).with_name("alerts.py"))
    alerts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(alerts)
    body = "\n".join([*reasons, "", "Log: ~/centcom/brain-run.log on the host."])
    return alerts.send_email(alerts.settings(), "centcom: the brain needs you", body)


def main(argv):
    if argv not in (["update"], ["review"]):
        print("Usage: brain-run.py update|review", file=sys.stderr)
        return 2
    print(f"--- {datetime.datetime.now():%Y-%m-%d %H:%M} {argv[0]}")
    reasons = check(argv[0])
    if not reasons:
        return 0
    print("\n".join(reasons))
    notify(reasons)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
