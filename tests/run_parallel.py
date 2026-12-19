#!/usr/bin/env python3
"""Run each tests/test_*.py module in its own process, a few at a time.

The suite is dominated by shell scripts and git run as subprocesses, so modules
overlap well. Every test works in its own temporary directory.

    run_parallel.py [jobs] [module ...]    jobs defaults to 4; modules, e.g. test_services
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import time

TESTS = Path(__file__).resolve().parent


def run(module):
    start = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(TESTS), "-p", f"{module}.py"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    ran = re.search(r"^Ran (\d+) tests?", result.stderr, re.M)
    return module, result, int(ran.group(1)) if ran else 0, time.monotonic() - start


def main(argv):
    jobs = int(argv[0]) if argv and argv[0].isdigit() else 4
    modules = [a for a in argv if not a.isdigit()] or sorted(p.stem for p in TESTS.glob("test_*.py"))
    failed, total, start = [], 0, time.monotonic()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for module, result, count, seconds in pool.map(run, modules):
            total += count
            status = "ok  " if result.returncode == 0 else "FAIL"
            print(f"{status} {module:<32} {count:>3} tests {seconds:5.1f}s", flush=True)
            if result.returncode != 0:
                failed.append(module)
                print(result.stdout + result.stderr, file=sys.stderr)
    print(f"\n{total} tests in {len(modules)} modules, {time.monotonic() - start:.1f}s: "
          + (f"FAILED ({', '.join(failed)})" if failed else "OK"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
