# Deploying and rolling back

Shipping a commit to every host, checking for drift, and undoing a deploy.

## Deploying

Commit and push changes to GitHub, then run `make deploy` from this checkout.
It discovers host names from the published `docker-compose.<host>.yml` files,
checks every host before changing any, and deploys the same commit to each.
It requires Tailscale DNS, SSH access configured for `<host>.local`, a clean
working tree and active cron on each Pi, and a fast-forwardable `main` branch.
Local uncommitted changes are not deployed, and local commits not yet pushed
cause deployment to stop. The preflight checks all hosts at once and stops before
any change if one fails.

Hosts then deploy one at a time: the standby proxy first, then the rest in
`services.toml` order (hosts it does not list follow alphabetically). After each
host, the DNS and HTTPS service checks run from that host before the next one is
touched, so a release that breaks something stops after a single host. A failure
leaves the hosts already updated as they are; fix the problem and run it again. The
check needs Python 3 and outbound tailnet access on each host, and HTTP redirects
and authentication challenges count as reachable, not proof of application health.

`make deploy` prints one line per step (preflight, then each host with the commit it
moved from and to and its check result) and surfaces any `Warning:` a host
reports. The full output of every step, with how long each took, goes to
`${TMPDIR:-/tmp}/centcom-deploy.log` (`DEPLOY_LOG=path` changes it; each run
replaces it). A failing step prints the end of its own output and the log path.
`VERBOSE=1 make deploy` streams everything. Runs reuse one SSH connection per
host. `make deploy HOST=northcom.local` targets one SSH host; `BRANCH=name` selects
another published branch.
Run `make check-services` on a configured host to repeat the checks.

`make check-hosts` reports drift without changing anything. It connects to
each host as `make deploy` does and compares the checked-out commit (against
each other and `origin/main`), branch and working-tree cleanliness, the
`compose.yaml` symlink target, each container's Compose config hash against the
checked-out files, anything a `docker compose up -d --dry-run` would still
change (such as a newer image), and registry digests for images shared across
hosts. It also flags services that are missing, stopped, or no longer in the
config. A stale config hash or a pending change means the host needs
`make reload`. Locally built images (Caddy)
are not compared by digest across hosts, and hashes assume the same
`COMPOSE_PROFILES` as the `.env` on the host. The command exits non-zero when
drift is found. `make check-hosts HOST=northcom.local` checks one SSH host, and
skips the symlink expectation like `make deploy`. It also flags a container
still running an older image than its tag points at; Compose's dry run does not
notice that, and `make reload` recreates such containers.

### Reaching the hosts

The workstation scripts connect to `<host>.local`. If that name does not resolve and Tailscale is
connected, `make deploy`, `make rollback`, `make check-hosts`, `make check-images` and the env
commands use the host's Tailscale address instead (`scripts/hostaddr.py`), checking the same SSH
host key. Setting up a new host (`make new-host`) still needs the local network.

### Checking for outdated images

`make check-images` (read-only, from your workstation) asks each image's registry
which digest the tag points at now and lists the images with a newer build, such
as a rebuilt `postgres:17-alpine` or anything on `latest`; `make deploy` pulls
those, except golink, which is pinned by digest (edit it to update). For the pinned
images in `UPSTREAM` in `scripts/check-images.py` it also compares the pinned version
with the newest upstream GitHub release, which you then bump with `make bump`
(below). It does the same for the versions pinned in Dockerfiles (`PINS`: OpenClaw, Hermes,
its Claude Code and Caddy's Route 53 plugin), which you edit by hand. Locally built
images (Caddy, Doop, OpenClaw, Hermes) have no registry digest, so only the release checks
apply to them. Add an entry to `UPSTREAM` when you pin a new application. An unreachable registry or GitHub is listed as "could not check", and
`GITHUB_TOKEN` raises GitHub's 60 requests an hour limit. The command exits 1 when
something is behind. `make check-images HOST=northcom.local` checks one SSH host.

Every host also runs the check itself weekly (`check-images.py --local`, Fridays
at 14:00 host time; the log is `~/centcom/check-images.log`). Each host checks only
its own containers. At 15:00, one host (the one that probes the others:
`DNS_FAILOVER_HOST`) reads every host's result from its status agent and sends a
single email to `DNS_ALERT_TO` when anything is behind, listing the hosts beside
each image and any host it could not check (`check-images.py --digest --email`).
`setup-cron.sh` installs both jobs, so `make deploy` adds them. It only reports.
`make deploy` also ends by running the local check on the hosts it deployed, about 20
seconds, so Live status reflects the release. That uses about 19 of GitHub's 60 hourly
requests for a full deploy; past the limit, a host shows "Partly checked".
`python3 scripts/check-images.py --local` on a host fills in that host's "Images"
row on [Live status](dashboard.md), which turns amber when an image is behind and
when no check has run for 10 days.

### Bumping a pinned image

`make bump IMAGE=vaultwarden/server` edits the pinned tag in the Compose file to the
newest upstream release (the `UPSTREAM` table in `scripts/check-images.py`); give
`TO=1.38.0` to choose the version, and `DRY_RUN=1` to see the change without
writing it. `IMAGE` is the name `check-images` and the digest email print. Only the
version inside the tag changes, so a `v` prefix stays and a tag written
`${EXECUTOR_VERSION:-<version>}` gets a new default (it warns that a host's `.env`
setting of that variable would still win). It never deploys: read the release notes, take a backup if the application
holds data, review `git diff`, commit, then `make deploy`. Floating tags (`latest`)
have nothing to bump, and `postgres` is refused because a major version change needs a
dump and restore. Meilisearch and the beta applications can also need a data migration:
check their notes first.

### Disk cleanup

`make reload` (so every deploy) ends by deleting images that the pull or build
left untagged and build cache unused for a week (`docker image prune -f`,
`docker builder prune --filter until=168h -f`). It keeps tagged images, including
the `aws-cli` and `alpine` images the backup job runs and pinned versions an
earlier release used. A prune failure only warns, and a rollback prunes nothing.

### New `.env` keys

Each host's private `.env` is not in git, so a commit that needs a new setting
(or renames one) would otherwise fail on the host mid-deploy. The preflight
compares the target commit's `.env.sample` with the host's current one. Any key
the commit adds, including a rename's new name, must already be a `KEY=` line in
every host's `~/centcom/.env`, and the deploy stops before changing any host if
one is missing. A blank value satisfies it for optional settings. Keys the host
already lacked before this commit, and commented-out samples, are not checked.
`SKIP_ENV_CHECK=1 make deploy` bypasses the check.

Add a key to the hosts with `make env-set KEY=<name> HOST=all`. `make deploy` first runs
`make env-sync` for its hosts, which writes the 1Password values into each `.env`
(`SKIP_ENV_SYNC=1` skips it); see [Environment and secrets](environment.md).
When the 1Password CLI has not answered after 20 seconds (usually the app waiting for a
biometric approval on a Mac you are not at, as when you deploy from a phone over Rex),
the deploy asks at the terminal: `w` keeps waiting and syncs, `s` skips the sync and
deploys with the hosts' current `.env`, `a` aborts. Change the delay with
`ASK_AFTER=60`, or `ASK_AFTER=0` to never ask. Without a terminal it simply waits.

When a commit renames a key, add the new name to every host first and keep the
old one until the deploy is verified. Rolling back runs the older code, which
still reads the old name.

### Backing up first

`make deploy BACKUP=1` runs `scripts/backup.sh` on every host after the
preflight and before any host changes. A failed backup stops the deploy with
all hosts untouched. Backups stop some services briefly and sync to S3 when
configured, so this is opt-in. Use it for releases that may migrate data,
including ones that only pull newer images. The snapshot is the newest
directory under `~/centcom-backups/` on each host; see [Backups](backups.md)
to restore it.

## Rolling back

`make rollback` undoes a bad deploy. Each `make deploy` records the commit a host
was running before it moved, in the git ref `refs/centcom/previous-deploy` (a ref,
so the working tree stays clean). Rollback uses the same discovery and preflight
as deploy, checking every host before changing any. It then runs
`git reset --hard` to the earlier commit, reinstalls cron and reloads the stack.

- `make rollback` returns every host to the commit it ran before its last deploy.
  If hosts would return to different commits (for example after a single-host
  deploy), it stops and asks for `TO=<commit>`.
- `make rollback HOST=southcom.local` rolls back one SSH host.
- `make rollback TO=<commit>` rolls all hosts to a specific commit. It must be
  an ancestor of what each host is running. Use `git log` locally to pick one.
  Hosts already at that commit are skipped.
- It refuses when a host's tree is dirty, a host is unreachable, the target is
  the current commit, or no previous deploy is recorded (hosts that have not
  deployed since this feature was added).
- A rollback restores configuration and code only. It runs `reload.sh` with
  `RELOAD_SKIP_PULL=1`, so it does not pull images, and containers keep whatever
  image version they already have, and it neither recreates containers whose tag
  has since moved nor prunes images. Images tagged `latest` are not reverted;
  pin the version in Compose to roll an application back. Data volumes are
  never touched, so if a release migrated data, restore the snapshot from
  `make deploy BACKUP=1` (see [Backing up first](#backing-up-first)).
- The hosts end up behind `origin/main`, which `make check-hosts` reports as drift.
  Fix the problem and `make deploy` to roll forward, or revert the bad commit
  and push it. A second rollback stops rather than flipping back.
- Like deploy, it checks DNS and service URLs from the last host afterwards, and
  hosts already rolled back stay that way if a later host fails.
