#!/usr/bin/env python3
"""Scaffold a new containerised application: `make new-service NAME=... IMAGE=... HOST=... PORT=...`.

Writes the pieces that are the same for every app, so only the app-specific parts are left
to fill in (marked TODO):

  services/<name>/compose.yaml      container, data volume, shared defaults
  services.toml                     registry entry, next free published port, backup table
  docker-compose.<host>.yml         the service and its volume
  compose.single.yml                the single-host include
  services/caddy/www/public/images  a placeholder icon to replace
  docs/applications.md, docs/hosts.md   a stub section and the host's service list

Nothing is written unless every change can be made and the new registry validates.
Afterwards run `make generate && make test`; the checklist is "Adding an application" in
docs/registry.md.
"""
import argparse
import importlib.util
from pathlib import Path
import re
import shutil
import sys
import tomllib

HERE = Path(__file__).resolve().parent
FLOATING_TAGS = {"latest", "release", "stable", "main", "master", "nightly", "edge", "dev"}
PLACEHOLDER_ICON = "images/square-up-right.svg"


class Refusal(Exception):
    pass


def load_services():
    spec = importlib.util.spec_from_file_location("centcom_services", HERE / "services.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_image(image):
    if re.search(r"@sha256:[0-9a-f]{64}$", image):
        return
    name, _, tag = image.rpartition(":")
    if not name or "/" in tag or not tag:
        raise Refusal(f"IMAGE {image!r} has no version tag. Pin one, for example {image}:1.2.3.")
    if tag in FLOATING_TAGS:
        raise Refusal(f"IMAGE tag {tag!r} floats, so a deploy could change the app unannounced and "
                      "there is no downgrade path. Pin a version.")


def next_port(config):
    used = {config["status"]["port"]}
    for service in config["services"].values():
        used |= {p["port"] for p in service.get("placement", []) if "port" in p}
    return max(used | {18080}) + 1


def compose_stub(args):
    lines = [f"# {args.title}. TODO: say what this is and anything non-obvious: what is backed up,",
             "# how to upgrade, which settings matter.",
             "services:",
             f"  {args.name}:",
             "    extends:",
             "      file: ../common/compose.yaml",
             "      service: networked-service",
             f"    image: {args.image}",
             f"    container_name: {args.name}"]
    if args.data:
        lines += ["    volumes:", f"      - {args.name}_data:{args.data}"]
    lines += ["    # TODO: add a health check for this image (self-heal restarts only containers that",
              "    # report unhealthy). Use a command the image really has; a wrong one restarts the",
              "    # container forever. Add `environment:` here, with secrets from .env.sample.",
              "    # healthcheck:",
              f"    #   test: [\"CMD\", \"wget\", \"-q\", \"-O\", \"/dev/null\", \"http://127.0.0.1:{args.port}/\"]",
              "    #   interval: 60s",
              "    #   timeout: 10s",
              "    #   retries: 3",
              "    #   start_period: 60s",
              ""]
    if args.data:
        lines += ["volumes:", f"  {args.name}_data:", ""]
    lines += ["networks:", "  caddy_net:", "    external: true", ""]
    return "\n".join(lines)


def registry_block(args, published):
    lines = ["", f"[services.{args.name}]",
             f'title = "{args.title}"',
             f'icon = "images/{args.name}.svg"',
             f'dashboard = "{args.group}"',
             f'container = "{args.name}:{args.port}"',
             f'placement = [{{ host = "{args.host}", port = {published} }}]',
             'checks = ["deploy", "failover"]']
    if args.data:
        lines += ["",
                  "# TODO: stop = false only if the app never needs a stopped copy; list files the restore",
                  "# drill must find under expect_files, and exclude anything regenerable.",
                  f"[services.{args.name}.backup]",
                  f'services = ["{args.name}"]',
                  f"[[services.{args.name}.backup.volumes]]",
                  f'name = "{args.name}_data"']
    return "\n".join(lines) + "\n"


def add_to_host_file(text, args, host_file):
    """Insert the service before the top-level `volumes:` and its volume at the end of it."""
    lines = text.split("\n")
    try:
        start = lines.index("volumes:")
    except ValueError:
        raise Refusal(f"{host_file} has no top-level volumes: section to extend") from None
    service = [f"  {args.name}:", "    extends:",
               f"      file: services/caddy/generated/{args.host}.compose.yaml",
               f"      service: {args.name}", ""]
    end = start + 1
    while end < len(lines) and re.match(r"^ +\S", lines[end]):
        end += 1
    if args.data:
        lines[end:end] = [f"  {args.name}_data:"]
    lines[start:start] = service
    return "\n".join(lines)


def add_to_hosts_doc(text, args):
    """Append the title to the host's row in docs/hosts.md; None when the row is not found."""
    pattern = re.compile(rf"^(\| {re.escape(args.host)} \|[^|]*\| )(.*?)( \|)$", re.M)
    if not pattern.search(text):
        return None
    return pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}, {args.title}{m.group(3)}", text, count=1)


def applications_stub(args, published):
    lines = ["", f"## {args.title}",
             f"- {args.title} runs on {args.host} at `https://{args.name}.${{VPN_DOMAIN}}` "
             f"(published on port {published}, container port {args.port}).",
             "- TODO: first-run setup, upgrade steps and anything else you would want to know "
             "when rebuilding this from the repo."]
    if args.data:
        lines.append(f"- Its data is the `{args.name}_data` volume. It is stopped briefly each night so the "
                     "copy is consistent; restore with `./scripts/restore.sh "
                     f"{args.name}_data.tar.gz`.")
    return "\n".join(lines) + "\n"


def plan(args, root):
    """Every file to write, as path -> text. Raises Refusal before anything is written."""
    services = load_services()
    registry_path = root / "services.toml"
    registry = registry_path.read_text()
    config = tomllib.loads(registry)
    if args.name in config["services"]:
        raise Refusal(f"services.{args.name} already exists in services.toml")
    if args.host not in config["hosts"]:
        raise Refusal(f"HOST {args.host!r} is not one of {config['hosts']}")
    if (root / "services" / args.name).exists():
        raise Refusal(f"services/{args.name} already exists")
    check_image(args.image)
    published = args.published or next_port(config)
    if args.group not in services.GROUPS:
        raise Refusal(f"GROUP must be one of {services.GROUPS}")

    host_file = root / f"docker-compose.{args.host}.yml"
    single = root / "compose.single.yml"
    changes = {
        root / "services" / args.name / "compose.yaml": compose_stub(args),
        registry_path: registry.rstrip("\n") + "\n" + registry_block(args, published),
        host_file: add_to_host_file(host_file.read_text(), args, host_file.name),
        single: single.read_text().rstrip("\n") + f"\n  - services/{args.name}/compose.yaml\n",
        root / "docs" / "applications.md":
            (root / "docs" / "applications.md").read_text().rstrip("\n") + "\n" + applications_stub(args, published),
    }
    hosts_doc = root / "docs" / "hosts.md"
    updated = add_to_hosts_doc(hosts_doc.read_text(), args)
    if updated is not None:
        changes[hosts_doc] = updated
    services.validate(tomllib.loads(changes[registry_path]))
    return changes, published, updated is None


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("name", help="lowercase name: the subdomain, registry key and container name")
    parser.add_argument("--image", required=True, help="pinned image, e.g. ghcr.io/org/app:1.2.3")
    parser.add_argument("--host", required=True, help="host that runs it")
    parser.add_argument("--port", required=True, type=int, help="the port the container listens on")
    parser.add_argument("--title", help="dashboard title (default: the name, capitalised)")
    parser.add_argument("--group", default="tools", help="dashboard group: tools, home or system")
    parser.add_argument("--data", default="/data", help="where the image keeps its data (default /data)")
    parser.add_argument("--stateless", action="store_true", help="no data volume and no backup")
    parser.add_argument("--published", type=int, help="host port (default: the next free one)")
    parser.add_argument("--root", type=Path, default=HERE.parent, help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true", help="list the files without writing")
    args = parser.parse_args(argv)
    if args.stateless:
        args.data = None
    args.title = args.title or args.name.replace("-", " ").title()
    root = args.root
    try:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.name):
            raise Refusal("NAME must be lowercase letters, digits and hyphens")
        if not 1 <= args.port <= 65535:
            raise Refusal("PORT must be from 1 to 65535")
        changes, published, hosts_doc_missed = plan(args, root)
    except (Refusal, ValueError, OSError, tomllib.TOMLDecodeError) as error:
        print(f"new-service: {error}", file=sys.stderr)
        return 1

    for path in changes:
        print(("would write " if args.dry_run else "wrote ") + str(path.relative_to(root)))
    icon = root / "services/caddy/www/public/images" / f"{args.name}.svg"
    print(("would copy " if args.dry_run else "copied ") + f"a placeholder icon to {icon.relative_to(root)}")
    if args.dry_run:
        return 0
    for path, text in changes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    shutil.copy(root / "services/caddy/www/public" / PLACEHOLDER_ICON, icon)

    print(f"\n{args.title} is scaffolded on {args.host}, published on port {published}. Still to do:")
    todo = ["Add a health check in services/{0}/compose.yaml, plus any environment it needs; put "
            "secrets in .env.sample.".format(args.name),
            f"Replace the placeholder icon at {icon.relative_to(root)}.",
            "Fill in the TODOs in docs/applications.md"
            + (" and add the app to the host table in docs/hosts.md." if hosts_doc_missed else "."),
            f"If {args.name} needs more containers (a database, a worker), define each in "
            f"services/{args.name}/compose.yaml and add it to docker-compose.{args.host}.yml the same way "
            "(plus its volumes there). tests/test_host_files.py fails until you do.",
            "Run `make generate && make test`, then `make deploy`."]
    if args.data:
        todo.insert(1, "Set expect_files (and expect_rows for SQLite) under backup in services.toml "
                       "so the restore drill checks the archive, and add excludes for regenerable data.")
    for number, item in enumerate(todo, 1):
        print(f"  {number}. {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
