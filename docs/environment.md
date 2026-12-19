# Environment and secrets

Every host keeps one private `~/centcom/.env` (mode 600, never in git). `.env.sample`
lists every key with its purpose. Your workstation's checkout has a copy too: `make
new-host` copies it to a new Pi, and `make policy-apply` and similar commands read it.
The files are mostly the same, plus a few host-specific lines (`BACKUP_REPLICA_HOST`,
`DNS_FAILOVER_HOST`, `TAILSCALE_IP_*` values that `make sync-tailscale-ips` maintains).

## Setting one entry: `make env-set`

```sh
make env-set KEY=SMTP_PASSWORD HOST=all            # every host in services.toml
make env-set KEY=BACKUP_S3_BUCKET HOST=southcom    # one host
make env-set KEY=TS_AUTHKEY HOST=local             # this checkout's .env
make env-set KEY=MCP VALUE=on HOST=southcom,local  # several; VALUE only for non-secrets
make env-set KEY=SMTP_PASSWORD HOST=all DRY_RUN=1  # report what would change, write nothing
```

- `HOST` is required, so a typo never writes to every host. `all` is every host in
  `services.toml` (reached as `<host>.local`, like `make deploy`); `local` is this
  checkout; join them with commas.
- Without `VALUE` the script prompts without echo (or reads one line from stdin), so a
  secret stays out of shell history and `ps`. An empty answer sets the key blank.
- A key that is already set is **replaced, with a warning**. Old and new values are
  printed only as lengths; add `SHOW=1` to see them. Repeated `KEY=` lines collapse to one
  and the run says so. A value that is already there is reported as `unchanged`.
- Every target is read before anything is written, so an unreachable host or a missing
  `.env` stops the run with all files untouched; name the reachable hosts to carry on.
- Each write is atomic and keeps mode 600. The previous file is kept as `.env.bak`
  next to a local `.env` and as `~/.centcom-env.bak` on a host (outside the checkout,
  because a stray untracked file there fails the deploy's clean-tree check).
- Values are written raw, with no quoting: `docker run --env-file` and `backup.sh` read
  them literally, and a single line only. Docker Compose expands `$` in `.env`, as it
  always has.

The change takes effect when containers are next recreated: `make deploy`. A new key
that a commit starts to require is checked by the deploy preflight
([New `.env` keys](deploying.md#new-env-keys)); set it with `env-set` first.
