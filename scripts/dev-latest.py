#!/usr/bin/env python3
"""Look up the latest Claude Code, Rex, T3 Code and OpenClaw releases for the dev image.

The dev image follows these tools' latest releases (services/dev/Dockerfile). Docker caches
build layers, so a bare `latest` would never refresh. reload.sh runs this and evaluates its
output, which exports the current versions as build arguments (services/dev/compose.yaml).
The layers then rebuild only when a release has appeared, and a deploy that finds nothing new
leaves the running container, and the sessions in it, alone.

    eval "$(python3 scripts/dev-latest.py)"

Prints `export NAME=value` lines (values are validated, so eval is safe) and warnings on
stderr. The last successful lookup is kept in .dev-latest.env, and a failed lookup falls back
to it, so a deploy while the registry is unreachable still builds what was built before.

  --cached   print the last lookup without using the network (rollbacks must not upgrade)

A DEV_CLAUDE_CODE_VERSION, DEV_T3_VERSION or DEV_OPENCLAW_VERSION in .env pins that tool: it is left alone here.
"""
import json
from pathlib import Path
import re
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".dev-latest.env"
NPM_URL = "https://registry.npmjs.org/@anthropic-ai/claude-code/latest"
T3_URL = "https://registry.npmjs.org/t3/latest"
OPENCLAW_URL = "https://registry.npmjs.org/openclaw/latest"
REX_URL = "https://blob.superlogical.com/api/releases/rex/stable"

T3_VERSION = re.compile(r"\d+\.\d+\.\d+")
CLAUDE_VERSION = re.compile(r"\d+\.\d+\.\d+")
# Calendar versions; a re-release of one adds -1, -2 and so on.
OPENCLAW_VERSION = re.compile(r"\d+\.\d+\.\d+(-\d+)?")
REX_COMMIT = re.compile(r"[0-9a-f]{40}")


def fetch(url, timeout=20):
    request = urllib.request.Request(url, headers={"User-Agent": "centcom-dev-latest"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode()


def parse_claude(text):
    version = json.loads(text)["version"]
    if not isinstance(version, str) or not CLAUDE_VERSION.fullmatch(version):
        raise ValueError(f"unexpected Claude Code version {version!r}")
    return version


def parse_rex(text):
    commit = json.loads(text)["commit"]
    if not isinstance(commit, str) or not REX_COMMIT.fullmatch(commit):
        raise ValueError(f"unexpected Rex commit {commit!r}")
    return commit


def parse_t3(text):
    version = json.loads(text)["version"]
    if not isinstance(version, str) or not T3_VERSION.fullmatch(version):
        raise ValueError(f"unexpected T3 Code version {version!r}")
    return version


def parse_openclaw(text):
    version = json.loads(text)["version"]
    if not isinstance(version, str) or not OPENCLAW_VERSION.fullmatch(version):
        raise ValueError(f"unexpected OpenClaw version {version!r}")
    return version


def pinned(env_text, key):
    """The value of KEY in a .env file's text, or "" when it is unset or blank."""
    value = ""
    for line in env_text.splitlines():
        if line.startswith(f"{key}="):
            value = line.split("=", 1)[1].strip().strip("'\"")
    return value


def read_cache(path=CACHE):
    found = {}
    if path.exists():
        for line in path.read_text().splitlines():
            name, _, value = line.partition("=")
            found[name] = value
    return found


def valid(name, value):
    pattern = {"DEV_CLAUDE_CODE_VERSION": CLAUDE_VERSION, "DEV_REX_RELEASE": REX_COMMIT,
               "DEV_T3_VERSION": T3_VERSION, "DEV_OPENCLAW_VERSION": OPENCLAW_VERSION}.get(name)
    return bool(pattern and pattern.fullmatch(value))


def resolve(get=fetch, cache_path=CACHE, env_path=ROOT / ".env", cached_only=False):
    """{NAME: value} to export, and a list of warnings."""
    cached = {k: v for k, v in read_cache(cache_path).items() if valid(k, v)}
    warnings, found = [], {}
    if cached_only:
        return cached, warnings
    for name, url, parse in (("DEV_CLAUDE_CODE_VERSION", NPM_URL, parse_claude),
                             ("DEV_REX_RELEASE", REX_URL, parse_rex),
                             ("DEV_T3_VERSION", T3_URL, parse_t3),
                             ("DEV_OPENCLAW_VERSION", OPENCLAW_URL, parse_openclaw)):
        try:
            found[name] = parse(get(url))
        except Exception as error:  # the network, the registry and the JSON can all fail
            warnings.append(f"could not look up {name}: {error}")
            if name in cached:
                found[name] = cached[name]
                warnings.append(f"using the last known {name}={cached[name]}")
    merged = {**cached, **{k: v for k, v in found.items() if valid(k, v)}}
    if merged != cached:
        cache_path.write_text("".join(f"{k}={v}\n" for k, v in sorted(merged.items())))
    env_text = env_path.read_text() if env_path.exists() else ""
    for name in ("DEV_CLAUDE_CODE_VERSION", "DEV_T3_VERSION", "DEV_OPENCLAW_VERSION"):
        if pinned(env_text, name):
            found.pop(name, None)  # the pin in .env wins
    return found, warnings


def main(argv):
    found, warnings = resolve(cached_only="--cached" in argv)
    for warning in warnings:
        print(f"dev-latest: {warning}", file=sys.stderr)
    for name, value in sorted(found.items()):
        print(f"export {name}={value}")
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
