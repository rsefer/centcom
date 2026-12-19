#!/usr/bin/env python3
"""Move a pinned image to a newer version in the Compose files. Never deploys.

    bump-image.py IMAGE [--to VERSION] [--dry-run]

IMAGE is the image name as the Compose files write it (vaultwarden/server,
ghcr.io/usefulsoftwareco/executor-selfhost, getmeili/meilisearch ...), the same name
check-images.py reports. Without --to the target is the newest upstream release listed
in UPSTREAM in check-images.py (GitHub; GITHUB_TOKEN raises its rate limit). With --to
it is that version (a leading v is optional; the tag keeps whichever prefix it had).
Only the version inside the tag changes; for a tag written ${VAR:-1.2.3}, that is the
default. The edit is a plain working tree change: read the diff, commit it, then
`make deploy`. Floating tags (latest, release, main) have nothing to bump.
"""
import argparse
import importlib.util
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("check_images", Path(__file__).with_name("check-images.py"))
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)

IMAGE_LINE = re.compile(r"^(?P<head>\s*image:\s*)(?P<ref>[^\s#]+)(?P<tail>.*)$")
ENV_TAG = re.compile(r"^(?P<name>[^:$\s]+):\$\{(?P<var>\w+):-(?P<tag>[^}]*)\}$")
# Images whose version cannot be moved by editing a tag.
REFUSED = {"postgres": "a major version change needs a dump and restore; see docs/applications.md"}


def compose_files(root=None):
    root = root or ROOT
    return sorted(root.glob("services/*/compose.yaml")) + sorted(root.glob("docker-compose.*.yml")) \
        + sorted(root.glob("compose.single.yml"))


def parse_ref(ref):
    """Return (name, tag, variable) for an image reference; variable is None for a literal tag."""
    match = ENV_TAG.match(ref)
    if match:
        return match["name"], match["tag"], match["var"]
    name, tag = images.split_ref(ref)
    return name, tag, None


def find_pins(image, root=None):
    """Every `image:` line using this image: (path, line number, text, tag, variable)."""
    found = []
    for path in compose_files(root):
        for number, text in enumerate(path.read_text().splitlines(), 1):
            match = IMAGE_LINE.match(text)
            if match:
                name, tag, variable = parse_ref(match["ref"])
                if name == image:
                    found.append((path, number, text, tag, variable))
    return found


def clean_version(version):
    return version[1:] if re.match(r"v\d", version) else version


def new_tag(tag, version):
    """tag with its version part replaced; None when the tag carries no version."""
    match = images.VERSION.search(tag)
    if not match:
        return None
    return tag[:match.start()] + version + tag[match.end():]


def target_version(image, current, to):
    """The version to move to, and where its release notes are; raises ValueError when unknown."""
    if to:
        return clean_version(to), None
    if image not in images.UPSTREAM:
        raise ValueError(f"{image} is not in UPSTREAM in check-images.py, so its newest release is "
                         "unknown; pass --to VERSION")
    repo, pattern = images.UPSTREAM[image]
    try:
        releases = images.fetch_releases(repo)
    except (OSError, ValueError) as error:
        raise ValueError(f"could not read the releases of {repo}: {error}")
    latest = images.latest_release(releases, pattern, allow_prerelease="-" in current)
    if latest is None:
        raise ValueError(f"no release of {repo} matches {pattern}")
    return latest, f"https://github.com/{repo}/releases"


def edit(pin, version, dry_run):
    path, number, text, tag, variable = pin
    replacement = new_tag(tag, version)
    start = text.index(tag)
    updated = text[:start] + replacement + text[start + len(tag):]
    if not dry_run:
        content = path.read_text()
        lines = content.splitlines(keepends=True)
        lines[number - 1] = updated + lines[number - 1][len(text):]
        path.write_text("".join(lines))
    return updated


def mentions(old, root=None):
    """Prose and samples that still show the old version: (relative path, line number, text)."""
    root = root or ROOT
    found = []
    for path in sorted(root.glob("docs/*.md")) + [root / ".env.sample"]:
        if path.exists():
            for number, text in enumerate(path.read_text().splitlines(), 1):
                if old in text:
                    found.append((path.relative_to(root), number, text.strip()[:110]))
    return found


def main(argv):
    parser = argparse.ArgumentParser(prog="bump-image.py", description=__doc__.split("\n")[0])
    parser.add_argument("image")
    parser.add_argument("--to", help="the version to move to (default: newest upstream release)")
    parser.add_argument("--dry-run", action="store_true", help="show the change without writing it")
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return 2 if error.code else 0
    if args.image in REFUSED:
        print(f"Not bumping {args.image}: {REFUSED[args.image]}", file=sys.stderr)
        return 1
    pins = find_pins(args.image)
    if not pins:
        print(f"No Compose file pins {args.image}. Use the name check-images.py prints.", file=sys.stderr)
        return 1
    pinned = [pin for pin in pins if images.VERSION.search(pin[3])]
    if not pinned:
        print(f"{args.image} uses the floating tag {pins[0][3]}, so there is nothing to bump; "
              "make deploy pulls its newer builds.", file=sys.stderr)
        return 1
    try:
        version, notes = target_version(args.image, images.VERSION.search(pinned[0][3]).group(0), args.to)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    changed, old_versions = [], set()
    for pin in pinned:
        old = images.VERSION.search(pin[3]).group(0)
        if old == version:
            continue
        old_versions.add(old)
        updated = edit(pin, version, args.dry_run)
        changed.append((pin, updated))
    if not changed:
        print(f"{args.image} is already at {version}.")
        return 0
    verb = "Would change" if args.dry_run else "Changed"
    for (path, number, text, _, variable), updated in changed:
        print(f"{verb} {path.relative_to(ROOT)}:{number}\n  - {text.strip()}\n  + {updated.strip()}")
        if variable:
            print(f"  A host whose .env sets {variable} keeps that value; update or remove it "
                  "(make env-set / make env-unset).")
    for old in sorted(old_versions):
        for path, number, text in mentions(old):
            print(f"Still mentions {old}: {path}:{number}: {text}")
    if args.dry_run:
        return 0
    print("\nNothing was deployed. Next:")
    if notes:
        print(f"  1. Read the release notes ({notes}) and take a backup if the app holds data.")
    else:
        print("  1. Read the release notes and take a backup if the app holds data.")
    print("  2. Review the change with git diff and commit it.")
    print("  3. make deploy")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
