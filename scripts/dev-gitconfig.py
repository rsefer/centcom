#!/usr/bin/env python3
"""Print the part of this computer's ~/.gitconfig that dev may have.

    scripts/dev-gitconfig.py [SOURCE]

`make deploy` runs this and copies the output into dev (docs/dev.md). dev runs agent code
on Linux, so only the settings listed here are carried over. Everything else stays behind:
credential helpers, signing, includes, URL rewrites, paths, programs dev does not have.
Includes in SOURCE are not followed. The names of what was left out go to stderr.
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# git lists section and variable names in lower case.
ALLOWED = re.compile(r"""
    user\.(name|email)
  | alias\..+
  | color\..+
  | init\.defaultbranch
  | push\.(default|followtags|autosetupremote)
  | pull\.(rebase|ff)
  | fetch\.(prune|prunetags)
  | rebase\.(autostash|autosquash|updaterefs)
  | merge\.(conflictstyle|ff)
  | diff\.(algorithm|colormoved|renames)
  | status\.showuntrackedfiles
  | (branch|tag)\.sort
  | rerere\.(enabled|autoupdate)
""", re.VERBOSE)
# Shell aliases run arbitrary commands; home paths and URL logins mean nothing good there.
UNSAFE_VALUE = re.compile(r"^\s*!|/Users/|://[^/\s]*@|gh[opsur]_|github_pat_")


def git_config(path, *args):
    return subprocess.run(["git", "config", "--file", str(path), *args],
                          capture_output=True, text=True, check=True).stdout


def filtered(source):
    """(config text, names of the settings left out)."""
    listed = git_config(source, "--null", "--list")
    left_out = []
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "config"
        target.touch()
        for entry in filter(None, listed.split("\0")):
            key, newline, value = entry.partition("\n")
            if not newline:
                value = "true"  # a key written without "="
            if ALLOWED.fullmatch(key) and not UNSAFE_VALUE.search(value):
                git_config(target, "--add", key, value)
            else:
                left_out.append(key)
        return target.read_text(), sorted(set(left_out))


def main(argv):
    source = Path(argv[0] if argv else os.path.expanduser("~/.gitconfig"))
    if not source.is_file():
        print(f"dev-gitconfig: no {source}", file=sys.stderr)
        return 0
    text, left_out = filtered(source)
    if left_out:
        # A URL rewrite's name can itself hold a token.
        print("dev-gitconfig: left out " + ", ".join(
            re.sub(r"^(url|http|credential)\..*\.", r"\1.*.", key) for key in left_out), file=sys.stderr)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
