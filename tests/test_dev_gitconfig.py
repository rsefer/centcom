"""scripts/dev-gitconfig.py carries only safe git settings into dev, and dev's git uses its GitHub token."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dev_gitconfig", ROOT / "scripts" / "dev-gitconfig.py")
dev_gitconfig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev_gitconfig)

SOURCE = """
[user]
	name = Test Person
	email = test@example.invalid
	signingkey = ABC123
[credential]
	helper = osxkeychain
[commit]
	gpgsign = true
[core]
	pager = delta
	excludesfile = ~/.gitignore_global
[filter "lfs"]
	required = true
[include]
	path = INCLUDED
[url "https://someone:secret@github.com/"]
	insteadOf = gh:
[http]
	extraheader = Authorization: Bearer secret
[alias]
	st = status -sb
	lg = log --pretty=format:'%h %s'
	sh = !echo secret
	mine = log --author=/Users/someone
[push]
	followTags = true
"""


class FilterTests(unittest.TestCase):
    def test_keeps_only_safe_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            included = Path(directory) / "included"
            included.write_text("[user]\n\tname = From Include\n")
            source = Path(directory) / "gitconfig"
            source.write_text(SOURCE.replace("INCLUDED", str(included)))
            text, left_out = dev_gitconfig.filtered(source)
            result = Path(directory) / "result"
            result.write_text(text)
            kept = dev_gitconfig.git_config(result, "--list").splitlines()
        self.assertEqual(kept, ["user.name=Test Person", "user.email=test@example.invalid",
                                "alias.st=status -sb", "alias.lg=log --pretty=format:'%h %s'",
                                "push.followtags=true"])
        self.assertNotIn("secret", text)
        for key in ("credential.helper", "commit.gpgsign", "user.signingkey", "core.pager",
                    "filter.lfs.required", "include.path", "alias.sh", "alias.mine"):
            self.assertIn(key, left_out)


class EntrypointTests(unittest.TestCase):
    def test_git_uses_the_token_and_local_settings_beat_the_copy(self):
        script = (ROOT / "services/dev/entrypoint.sh").read_text()
        block = script[script.index('touch "$home/.gitconfig"'):script.index("# sshd gives login")]
        with tempfile.TemporaryDirectory() as home:
            Path(home, ".gitconfig").write_text("[user]\n\tname = Set In Dev\n")
            Path(home, ".gitconfig.deployed").write_text(
                "[user]\n\tname = Deployed\n\temail = test@example.invalid\n")
            env = {"HOME": home, "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                   "GIT_CONFIG_NOSYSTEM": "1"}

            def run(*command):
                return subprocess.run(command, env=env, check=True, capture_output=True,
                                      text=True).stdout.strip()

            for _ in range(2):  # a restart changes nothing
                run("bash", "-euc", f'home="$HOME"\n{block}')
            self.assertEqual(run("git", "config", "--global", "--includes", "user.name"), "Set In Dev")
            self.assertEqual(run("git", "config", "--global", "--includes", "user.email"),
                             "test@example.invalid")
            self.assertEqual(Path(home, ".gitconfig").read_text().count("gitconfig.deployed"), 1)
            env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=str(Path(home, ".gitconfig")))
            Path(home, ".github-token").write_text("copied-token\n")

            def password(**extra):
                filled = subprocess.run(["git", "credential", "fill"], env=dict(env, **extra),
                                        check=True, text=True, capture_output=True,
                                        input="protocol=https\nhost=github.com\n\n")
                return [line for line in filled.stdout.splitlines() if line.startswith("password=")]

            self.assertEqual(password(), ["password=copied-token"])
            self.assertEqual(password(GH_TOKEN="set-token"), ["password=set-token"])


if __name__ == "__main__":
    unittest.main()
