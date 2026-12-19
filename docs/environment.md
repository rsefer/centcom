# Environment and secrets

Each host keeps a private `~/centcom/.env` (mode 600, never in git), and your
workstation's checkout has one too: `make new-host` copies it to a new Pi, and
`make policy-apply` and similar commands read it. `.env.sample` lists every key.

**1Password is the source of truth.** The files are generated from 1Password
Environments, so you change a value in one place and `make env-sync` (or the next
`make deploy`) carries it to every host. The Pis hold a plain file and no 1Password
credential, so boot recovery, backups of `.env` and offline operation behave as before.

## The Environments

In the personal 1Password account (`my.1password.com`; set `OP_ACCOUNT` to use another):

| Environment | Holds | Wins over |
| --- | --- | --- |
| `CENTCOM` | Settings every host shares | |
| `CENTCOM southcom`, `CENTCOM northcom`, `CENTCOM eastcom` | That host's own keys and differing values | `CENTCOM` |
| `CENTCOM local` | Workstation-only keys (this checkout's `.env`) | `CENTCOM` |

Edit them in the 1Password app (Developer > View Environments) or with `make env-set`.
A host that needs the same key with a different value gets it in its own Environment.

## Changing a value

```sh
make env-set KEY=SMTP_PASSWORD HOST=all            # set in CENTCOM, sync every host
make env-set KEY=BACKUP_S3_BUCKET HOST=southcom    # that host's Environment only
make env-set KEY=TS_API_KEY HOST=local             # workstation-only
make env-set KEY=MCP VALUE=on HOST=southcom,local  # several; VALUE only for non-secrets
make env-set KEY=SMTP_PASSWORD HOST=all DRY_RUN=1  # report, write nothing
```

- `HOST` is required, so a typo never writes to every host. `all` is every host in
  `services.toml` (reached as `<host>.local`, like `make deploy`); `local` is this
  checkout; join them with commas. `all` sets the shared Environment; naming a host sets
  that host's, and the run says when a host Environment already overrides the shared key.
- Without `VALUE` the script prompts without echo (or reads one line from stdin), so a
  secret stays out of shell history and `ps`. An empty answer sets the key blank.
- A key that is already set is **replaced, with a warning**. Values print only as
  lengths; add `SHOW=1` to see them.
- `DIRECT=1` skips 1Password and edits the files over SSH. The next `make env-sync` puts
  the 1Password values back, so use it only when 1Password is out of reach.

## Syncing

```sh
make env-sync DRY_RUN=1    # what would change; default targets: every host and local
make env-sync              # write it
make env-sync HOST=southcom
```

`make deploy` runs the sync for its hosts first and stops if it fails (1Password locked,
a host unreachable). `SKIP_ENV_SYNC=1 make deploy` skips it.

- Run on your workstation. `op` signs in with the 1Password app (biometric unlock); the
  hosts are only reached over SSH, as for a deploy.
- It upserts and **never deletes**. A key a file has that 1Password lacks is listed as
  "not in 1Password" and left alone; a value that differs is replaced with a warning.
- Every target is read before any is written, so an unreachable host stops the run with
  all files untouched; name the reachable hosts to carry on.
- Writes are atomic and mode 600. The previous file is kept as `.env.bak` next to a local
  `.env` and as `~/.centcom-env.bak` on a host (outside the checkout, because a stray
  untracked file there fails the deploy's clean-tree check).
- Values are written raw, with no quoting: `docker run --env-file` and `backup.sh` read
  them literally. A value must be a single line. Docker Compose expands `$` in `.env`, as
  it always has.

A change takes effect when containers are next recreated: `make deploy`. A key a commit
newly requires is checked by the deploy preflight ([New `.env` keys](deploying.md#new-env-keys));
add it with `env-set` first.

## Tailscale addresses

`TAILSCALE_IP_<HOST>` is in `CENTCOM` like any other key (every host needs every host's
address). `make sync-tailscale-ips` reads `tailscale status`, updates those keys in
`CENTCOM`, then runs the sync so the files follow (dry run unless `APPLY=1`; `make
new-host` runs it for you). Do not edit the addresses by hand in 1Password or the files.

## First setup, or a new host

```sh
make env-import            # dry run: which keys go where, no values
make env-import APPLY=1    # create the Environments from the current .env files
make env-sync DRY_RUN=1    # should change nothing on the hosts
```

The import reads every host's `.env` and this checkout's. A key every host has with one
value goes to `CENTCOM`; anything else goes to that target's own Environment, so nothing
changes on a host. It lists keys the hosts disagree on, which is where to look for
leftovers. It never overwrites a value already in 1Password and can be re-run.

A new host (`make new-host`) needs a `CENTCOM <host>` Environment only if it has keys of
its own; everything shared reaches it with the next sync.

## Why not resolve on the hosts

`op run`, `op://` references or a service account on each Pi would make a host ask
1Password before it can start a container. The stack is built to survive outages
([Resilience](resilience.md)): two hosts run Pi-hole, so after a power cut a Pi needs
DNS and the internet before 1Password could answer, and `docker compose`, `backup.sh`
(`docker run --env-file`) and the cron and recovery scripts would all have to be wrapped.
Resolving on the workstation keeps the hosts independent of it.
