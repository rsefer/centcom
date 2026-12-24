# Environment and secrets

**1Password is the source of truth.** Each Pi keeps a private `~/centcom/.env` (mode 600,
never in git), generated from 1Password Environments: change a value in one place and
`make env-sync` (or the next `make deploy`) carries it to every host. The Pis hold a
plain file and no 1Password credential, so boot recovery and offline operation do not
depend on it. Backups do not include the file: it is regenerated, never restored. `.env.sample` lists every key.

**This computer has no `.env`.** The few commands you run here that need a setting
(`make policy-*`, `check-tailscale-dns`, `sync-tailscale-dns`, `check-services`,
`dns-records`) read the Environments from 1Password when there is no file. Hosts always
have the file, so they never ask 1Password. Reading needs no approval when this Mac has the
[service account token](#service-account-token); otherwise `op` must be signed in (the
1Password app's biometric unlock).

## The Environments

In the personal 1Password account (`my.1password.com`; set `OP_ACCOUNT` to use another):

| Environment | Holds | Reaches |
| --- | --- | --- |
| `CENTCOM` | Settings every host shares, including `TAILSCALE_IP_*` | Every host's `.env`, and this computer's commands |
| `CENTCOM <host>`, such as `CENTCOM southcom` | That host's own keys; wins over `CENTCOM` | That host's `.env` |
| `CENTCOM local` | Workstation-only keys (Tailscale API credentials, the `new-host` auth key); wins over `CENTCOM` | Commands run here, never a host |

Put a key only where it is used: a host's Environment holds what that host's services need,
`CENTCOM local` what only your commands need, and `CENTCOM` what several hosts share.
Edit them in the 1Password app (Developer > View Environments) or with `make env-set`.

## Service account token

Reads (`make deploy`, `make env-sync`, and the workstation commands above) sign in with a
read-only 1Password service account, `centcom-deploy`, so they never wait for a Touch ID
approval. It can read only the Environments it was given when it was created (`CENTCOM`,
`CENTCOM local` and the host ones that existed then), and cannot write. Its token lives in this Mac's login Keychain (item `centcom-op-service-account`),
never in a file or the repo, and `envlib.py` reads it with `security`.

- No token (a new Mac, or the item deleted): reads fall back to the 1Password app.
- Writes (`env-set`, `env-unset`, `env-import`, `sync-tailscale-ips APPLY=1`) never use it
  and always ask the app, because a service account cannot write to existing Environments.
- A service account's Environments cannot change after creation. To add one, create a new
  service account and replace the token (1Password > Developer > Directory > Infrastructure Secrets).
  `make env-set` reads through the app, so it still syncs a new Environment; `make deploy` and
  `make env-sync` warn about hosts whose Environment the token cannot see.
- Set up or replace the token (it is shown once, so keep it in 1Password too). Run this and paste
  the token at the prompt. Do not use `security`'s own `-w` prompt: it cuts the token off at 128 characters.

  ```sh
  printf 'Token: '; read -rs token; echo; printf 'add-generic-password -U -s centcom-op-service-account -a %s -w %s\n' "$USER" "$token" | security -i; unset token
  ```

  Remove it with `security delete-generic-password -s centcom-op-service-account`.
- If the token is revoked or rate-limited (1,000 reads an hour) reads fail with the 1Password
  error; delete the Keychain item to fall back to the app.
- `OP_SERVICE_ACCOUNT_TOKEN` in the environment takes precedence, and `CENTCOM_OP_TOKEN_SERVICE=`
  (empty) turns the Keychain lookup off.

## Changing a value

```sh
make env-set KEY=SMTP_PASSWORD HOST=all            # set in CENTCOM, sync every host
make env-set KEY=BACKUP_S3_BUCKET HOST=southcom    # that host's Environment only
make env-set KEY=TS_API_KEY HOST=local             # workstation commands only; no file
make env-set KEY=MCP VALUE=on HOST=southcom        # VALUE only for non-secrets
make env-set KEY=SMTP_PASSWORD HOST=all DRY_RUN=1  # report, write nothing
make env-unset KEY=OLD_KEY,OTHER HOST=northcom     # remove from 1Password and the file
```

- `HOST` is required, so a typo never writes to every host. `all` is every host in
  `services.toml` (reached as `<host>.local`, like `make deploy`) and sets the shared
  Environment; naming a host sets that host's. The run says when a host Environment
  already overrides a shared key.
- Without `VALUE` the script prompts without echo (or reads one line from stdin), so a
  secret stays out of shell history and `ps`. An empty answer sets the key blank.
- A key that is already set is **replaced, with a warning**. Values print only as
  lengths; add `SHOW=1` to see them.
- `make env-unset` removes keys from the Environment and the host's file in one write,
  because sync never deletes. A key another Environment still supplies takes that value.
- `DIRECT=1` skips 1Password and edits host files over SSH. The next `make env-sync` puts
  the 1Password values back, so use it only when 1Password is out of reach.

## Syncing

```sh
make env-sync DRY_RUN=1    # what would change on every host
make env-sync              # write it
make env-sync HOST=southcom
```

`make deploy` runs the sync for its hosts first and stops if it fails (1Password locked,
a host unreachable). `SKIP_ENV_SYNC=1 make deploy` skips it.
If `op` has not answered after 20 seconds and there is a terminal, the deploy asks whether
to keep waiting, skip the sync (the hosts keep their current files) or abort; see
[Deploying](deploying.md). Skip it only when no `.env` value has changed since the last
sync.

- Run on your workstation; the hosts are only reached over SSH, as for a deploy.
- It upserts and **never deletes**. A key a file has that 1Password lacks is listed as
  "not in 1Password" and left alone; a value that differs is replaced with a warning.
- Every host is read before any is written, so an unreachable host stops the run with
  all files untouched; name the reachable hosts to carry on.
- Writes are atomic and mode 600. The previous file is kept as `~/.centcom-env.bak`
  (outside the checkout, because a stray untracked file there fails the deploy's
  clean-tree check).
- Values are written raw, with no quoting: Compose's `env_file` and `backup.sh` read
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
make env-import APPLY=1    # create the Environments from the hosts' current .env files
make env-sync DRY_RUN=1    # should change nothing
```

The import reads every host's `.env`. A key every host has with one value goes to
`CENTCOM`; anything else goes to that host's own Environment, so nothing changes on a
host. It lists keys the hosts disagree on, which is where to look for leftovers. It never
overwrites a value already in 1Password and can be re-run. `CENTCOM local` is filled by
hand with `make env-set ... HOST=local`.

`make new-host` writes the new Pi's `.env` from the Environments (`python3
scripts/env-sync.py render <host> --bootstrap` prints it): `CENTCOM`, the host's own
Environment if it has one, plus `TS_AUTHKEY` and `LAN_SUBNET` from `CENTCOM local` for
provisioning. It removes `TS_AUTHKEY` from the Pi afterwards.

## Why not resolve on the hosts

`op run`, `op://` references or a service account on each Pi would make a host ask
1Password before it can start a container. The stack is built to survive outages
([Resilience](resilience.md)): two hosts run Pi-hole, so after a power cut a Pi needs
DNS and the internet before 1Password could answer, and `docker compose`, `backup.sh`
(`docker run --env-file`) and the cron and recovery scripts would all have to be wrapped.
Resolving on the workstation keeps the hosts independent of it.
