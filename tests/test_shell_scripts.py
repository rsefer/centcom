from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = sorted([*ROOT.glob("scripts/*.sh"), *ROOT.glob("services/*/*.sh")])


def interpreter(script):
    return "bash" if script.read_text().startswith("#!/bin/bash") else "sh"


class ShellScriptTests(unittest.TestCase):
    def test_every_script_parses(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                result = subprocess.run([interpreter(script), "-n", str(script)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck is not installed")
    def test_scripts_have_no_shellcheck_warnings(self):
        # SC1007 flags the `CDPATH= cd` idiom used to locate each script's directory.
        result = subprocess.run(
            ["shellcheck", "--severity=warning", "--exclude=SC1007", "--external-sources",
             *map(str, SCRIPTS)],
            capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == "__main__":
    unittest.main()
