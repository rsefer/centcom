#!/usr/bin/env python3
"""Point the repo at another host for the Time Machine drive: `make move-timemachine HOST=x`.

Moves the service between the Compose files and renames its [[disks.<host>]] table in
services.toml; the status page, alerts, Beszel and the diagram follow from that. The drive
itself is moved by hand (docs/timemachine.md).
"""
from pathlib import Path
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
BLOCK = """  # Time Machine share on the external drive (docs/timemachine.md).
  timemachine:
    extends:
      file: services/timemachine/compose.yaml
      service: timemachine

"""


def plan(host, root=ROOT):
    """Every file to write, as path -> text. Raises ValueError before anything is written."""
    registry_path = root / "services.toml"
    registry = registry_path.read_text()
    config = tomllib.loads(registry)
    if host not in config["hosts"]:
        raise ValueError(f"{host} is not in services.toml (make add-host HOST={host} first)")
    current = next((name for name, disks in config.get("disks", {}).items()
                    if any(disk["name"] == "timemachine" for disk in disks)), None)
    if current is None:
        raise ValueError("services.toml has no timemachine disk to move")
    if current == host:
        raise ValueError(f"{host} already has it")
    old = root / f"docker-compose.{current}.yml"
    new = root / f"docker-compose.{host}.yml"
    old_text, new_text = old.read_text(), new.read_text()
    if BLOCK not in old_text:
        raise ValueError(f"{old.name} does not have the expected timemachine service")
    if "\nvolumes:\n" not in new_text:
        raise ValueError(f"{new.name} has no volumes: section to insert before")
    table = f"[[disks.{current}]]"
    if registry.count(table) != 1:
        raise ValueError(f"{current} has other disks; edit services.toml by hand")
    return {
        old: old_text.replace(BLOCK, ""),
        new: new_text.replace("\nvolumes:\n", "\n" + BLOCK.rstrip("\n") + "\n\nvolumes:\n", 1)
        .replace("\n\n\n  # Time Machine", "\n\n  # Time Machine"),
        registry_path: registry.replace(table, f"[[disks.{host}]]"),
    }


def main(argv):
    if len(argv) != 1:
        print("Usage: move-timemachine.py <host>", file=sys.stderr)
        return 2
    try:
        changes = plan(argv[0])
    except (ValueError, OSError) as error:
        print(f"move-timemachine: {error}", file=sys.stderr)
        return 1
    for path, text in changes.items():
        path.write_text(text)
        print(f"wrote {path.name}")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "diagram.py")], check=True)
    print("Now follow \"Moving it to another host\" in docs/timemachine.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
