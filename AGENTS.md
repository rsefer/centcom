# Agents Instructions

This document serves as a guide to leveraging agents for working within this repo. See `README.md` and the topic guides in `docs/` for more information. Below are the essential instructions and guidelines:

## Environment files
- 1Password Environments are the source of truth for every host's `.env`. To add or change an entry, use `make env-set KEY=<name> HOST=<all|local|host[,host]>`; it writes to 1Password and syncs the files. Do not hand-edit a host's `.env` or write `sed`/`echo >>` one-offs: the next `make env-sync` (and every `make deploy`) overwrites them. Use `DIRECT=1` only when 1Password is unreachable. See `docs/environment.md`.
- Never pass a secret as `VALUE=`; leave it out so the script prompts for it.
- Add any new key to `.env.sample` too.

## Host diagram
- README.md shows the hosts and what each runs, generated from `services.toml` and the `docker-compose.<host>.yml` files. After changing hosts, services or compose files, run `make diagram` and commit the README; `make test` fails when it is stale. Do not edit the diagram by hand.
