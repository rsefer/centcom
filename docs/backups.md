# Backups

- `scripts/backup.sh` backs up persistent data for the host's configured Compose services to a timestamped directory under `~/centcom-backups/`, prunes backup directories at least 100 days old based on their modification time, and syncs each new backup to S3. Manual runs do not reduce the retention period. `scripts/setup-cron.sh` installs a daily 3:15 AM cron job in each host's local time; logs go to `~/centcom/backup.log`. Deployments ensure the jobs are installed. Run one manually with `make backup` on the host. Missing required data or failed exports make the backup fail without pruning older backups (see the next point); check the log for failures. A failed S3 sync also prevents local pruning.
- If some parts fail, the parts that succeeded are still synced to S3, and the timestamp's directory gets an `INCOMPLETE` file listing the failed parts. The run still fails: it emails, does not prune older backups and records no success, so `alert-watch.py` still flags it when it persists.
- A failed backup emails `DNS_ALERT_TO`. A successful run writes `~/centcom-backups/.last-success`, which `alert-watch.py` uses to flag backups more than 48 hours old. See [Alerts](resilience.md#alerts).
- Applications whose data is plain volumes (openGym, openNutrition, Karakeep, Doop, Executor, Vaultwarden, OpenClaw, Hermes) are listed under `backup` in `services.toml`, which `backup.sh`, `restore.sh` and the restore drill all read; see [Adding an application](registry.md#the-backup-table). Pi-hole, Beszel, FreshRSS, GoLink and Caddy have their own code in `backup.sh`.
- Included: the `opengym_data`, `karakeep_data`, `vaultwarden_data`, `doop_pg`, `doop_data`, `nutrition_pg`, `nutrition_data`, `executor_data`, `openclaw_home`, `hermes_data`, `pihole_data`, `pihole_dnsmasq`, `beszel_data`, `beszel_agent_data`, and `caddy_data` volumes; FreshRSS `data/` and `extensions/`; and GoLink `/opt/golink/data`. `.env` is not backed up: 1Password is its source of truth ([Environment and secrets](environment.md)).
- **openGym uploaded media (progress photos in `uploads/`) is excluded** to keep backups small. Everything else — accounts, passkeys, workouts, server secrets — is included. `opengym-api` is stopped briefly during its archive for a consistent snapshot and restarted automatically.
- **openNutrition** keeps everything (accounts, diary, weights, settings) in Postgres (`nutrition_pg`), and in `nutrition_data` only the meal photos users chose to keep. `nutrition` and `nutrition-db` are stopped briefly during their archives. Postgres archives restore only onto the same major version (17); see [OpenNutrition](applications.md#opennutrition).
- **Karakeep** keeps its bookmarks, lists, tags, highlights, users, API keys and `assets/` (saved page text, screenshots, banners, uploads). The background-job queue (`queue.db`) is left out, and the Meilisearch index (`karakeep_meili`) is not backed up at all because it is derived data. `karakeep` is stopped briefly during its archive so the database is consistent. To restore: `docker compose stop karakeep`, `./scripts/restore.sh karakeep_data.tar.gz`, `docker compose up -d`, then rebuild search from Admin > Background Jobs > Reindex.
- **Hermes** keeps its whole data directory (settings, memory, sessions, plugins, logins and the Claude login) except caches and logs. `hermes` is stopped briefly during its archive. To restore, see [Hermes](applications.md#hermes).
- **OpenClaw** keeps its whole home directory (settings, memory, sessions, service logins and the Claude login) except caches, temporary files and logs. `openclaw` is stopped briefly during its archive. To restore, see [OpenClaw](applications.md#openclaw).
- **Pi-hole query history and the compiled blocklist are excluded** (together they are ~290MB of regenerable data). Config is fully covered: `pihole.toml`, `dnsmasq.conf`, `hosts/`, Pi-hole's own rolling `config_backups/`, and `gravity-config.db`, a copy of the gravity database (adlists, rules, groups and clients) with the blocklist emptied. The hourly `gravity_backups/` are not included. After restoring `pihole_data`, start Pi-hole, then recover that config and rebuild the blocklist with `docker compose exec pihole sh -c 'cp /etc/pihole/gravity-config.db /etc/pihole/gravity.db && chown pihole:pihole /etc/pihole/gravity.db && pihole -g'` (`make restore-host` does this itself).
- **FreshRSS feed items are excluded** (`users/*/db.sqlite`, `cache/`, `favicons/`). Before archiving, the script exports each user's subscriptions as OPML (`data/opml-<user>.xml`), which carries feeds, categories, and per-feed settings; `config.php` files (including login credentials) are included as-is. After restoring `freshrss_data` and starting FreshRSS, run `sh scripts/restore-freshrss-subscriptions.sh` to initialize the empty SQLite databases and import the OPML. It refuses to modify non-empty databases. Read/starred state is not preserved. Run `make freshrss-categories` afterwards to reapply the duplicate-title category rules (a reload also does this).
- **Beszel historical metrics are excluded**: the `system_stats` and `container_stats` tables are deleted from a pruned copy of the PocketBase database before archiving. Monitor definitions, users, alert config, and the hub's agent SSH key (`id_ed25519`) are kept, so a restored hub reconnects to agents immediately and history simply regrows. The hub is stopped briefly during its archive.
- Archives are created inside throwaway `alpine` containers. S3 sync uses `amazon/aws-cli:2.27.49` with the credentials already in `.env`; newer images may require a newer ARM CPU than the Pi 3. Nothing extra needs installing on the Pi.
- Configuration in `.env`: `BACKUP_S3_BUCKET` (bucket name; S3 sync is skipped when unset), and optionally `BACKUP_S3_PREFIX` (default `centcom`), `BACKUP_ROOT`, `BACKUP_RETENTION` (local retention in days, default 100).
- Provision the S3 side with CloudFormation: `make backup-infra BUCKET=your-bucket IAM_USER=your-route53-user` (run with **admin** AWS credentials, e.g. `AWS_PROFILE=admin`). The stack (`scripts/backup-infra.yaml`) creates a private, encrypted bucket with a lifecycle rule expiring backups after 100 days (override with `DAYS=n`) and keeping overwritten versions for 30 days (the backup key cannot delete them), plus an IAM managed policy attached to your existing Route53 user granting `s3:PutObject`/`s3:GetObject`/`s3:ListBucket` on the `centcom/` prefix. The bucket is retained if the stack is ever deleted. Re-run to update.
- **Second copy on another host.** Set `BACKUP_REPLICA_HOST` (for example `northcom.local`) in the `.env` of the host that holds the data (southcom) and each successful backup is also streamed there over SSH with `tar` (no `rsync` needed) into `~/centcom-backups-replica/<host>/<timestamp>/`, or `BACKUP_REPLICA_DIR`. The copy is staged and moved into place only when complete, and old copies are pruned with the same `BACKUP_RETENTION`. It needs key-based SSH from the backing-up host to the replica: on southcom run `ssh-keygen -t ed25519` if it has no key, `ssh-copy-id northcom.local`, then confirm `ssh -o BatchMode=yes northcom.local true` works. A failed copy fails the backup (it emails and records no success). To restore from it, copy a directory back and use `restore.sh` as usual (decrypting first if [encrypted](#encrypting-off-site-copies)). Without encryption the replica holds the same plaintext archives as the source, so keep that host as locked down.
- Local pruning does not delete from S3; the stack's lifecycle rule caps storage cost instead.
- To rebuild a whole host, use `make restore-host` ([below](#rebuilding-a-host-from-a-backup)). Restore a single archive with `./scripts/restore.sh <archive.tar.gz>` — it maps the archive name back to its volume or host path and replaces the target's contents after confirmation. The archive is checked and extracted into a temporary Docker volume before the target is touched; the staging volume needs enough free disk space. A failure during the subsequent replacement can still leave the target incomplete. Stop the owning service first (e.g. `docker compose stop opengym-api`), then `docker compose up -d` afterwards. Test a restore occasionally; a backup you've never restored is a hope, not a backup.

## Encrypting off-site copies

With `BACKUP_AGE_RECIPIENT` set, `backup.sh` encrypts each archive with
[age](https://age-encryption.org) before it goes to S3 or the replica
(`name.tar.gz.age`). Local copies stay plain. Without it the off-site copies are
not encrypted, and the log warns. If encrypting fails, nothing is sent and the
backup fails.

**Setup, once per host** (a key each, so the replica host cannot read another
host's copies):
1. On your workstation, `brew install age`, then `age-keygen -o centcom-southcom.key`.
2. Keep that file somewhere that does not depend on the Pis or Vaultwarden.
3. `make env-set KEY=BACKUP_AGE_RECIPIENT HOST=southcom` and enter the `age1...`
   public key; `make env-set KEY=BACKUP_AGE_IDENTITY HOST=southcom` and enter the
   `AGE-SECRET-KEY-1...` line.
4. On the host, run `make backup` and then `make restore-drill SOURCE=s3`.

`make restore-host` and the drill decrypt with `BACKUP_AGE_IDENTITY`, which a
rebuilt host gets from 1Password with the rest of its `.env`. To decrypt one
archive by hand:

```sh
age -d -i centcom-southcom.key -o vaultwarden_data.tar.gz vaultwarden_data.tar.gz.age
```

Keep old keys for as long as backups made with them exist. Copies uploaded before
encryption was set up stay readable until they expire (100 days by default).

## Rebuilding a host from a backup

After `make new-host` replaces a dead Pi (southcom, where Vaultwarden, Karakeep, Doop,
openGym and openNutrition live, or westcom with OpenClaw) the host runs but its volumes are empty. On the new
host, in `~/centcom`, run:

```sh
make restore-host LIST=1        # which backups each source has (local, replica, s3)
make restore-host CHECK=1       # verify the newest backup and show the plan, change nothing
make restore-host               # restore it
```

With no options it picks the newest backup from any source (local `BACKUP_ROOT`, the
`BACKUP_REPLICA_HOST` copy, or S3), preferring a local copy and then the replica when
timestamps tie. `SOURCE=local|replica|s3` limits the choice, `AT=20261218-031500` picks a
timestamp, and `ONLY=vault,keep` restores just those services (`CHECK=1` lists the names). A backup from the replica or S3 is downloaded to a scratch directory under
`BACKUP_ROOT` first, which needs free space for one backup, and removed afterwards.

It restores every service of the `backup` table in `services.toml` that this host runs, plus
Pi-hole, Beszel, Caddy, FreshRSS and GoLink. For each service:

1. **Check, before anything changes.** Each archive goes through the restore drill's checks
   (it extracts, SQLite integrity, `expect_files`, `expect_rows`) and, for Postgres, its major
   version must match the image (Doop 16, openNutrition 17). A service that fails, or whose
   archive is missing from the backup, is left untouched and reported; re-run with an earlier
   `AT=`. An `INCOMPLETE` marker in the backup is shown as a warning.
2. **Stop, restore, start.** It stops the service's containers, restores each archive with
   `scripts/restore.sh`, starts them again and waits for them to be running and stay up.
3. **Post-restore step.** Pi-hole: copy `gravity-config.db` over `gravity.db` and run
   `pihole -g`. FreshRSS: `scripts/restore-freshrss-subscriptions.sh`, then
   `scripts/freshrss-category-defaults.sh`.

One confirmation covers the whole run. The report ends with PASS or FAIL per service and exits
non-zero if any failed; a service whose restore failed part way is left stopped, and one that
`restore.sh` refused before touching is started again with its old data. Karakeep's search
reindex cannot be scripted, so it is listed under "Still to do by hand": Admin > Background
Jobs > Reindex.

Not covered: `.env` (it is not in backups, and an `env` file in an older one is ignored: `make new-host` writes it from
1Password, which is the source of truth), the encrypted Vaultwarden backup (decrypt it
and use `restore.sh`, see below), `dev_home`, `brain_home` and the Time Machine drive.
`restore.sh` still restores one archive at a time.

## Vaultwarden encrypted backup

`scripts/backup-vaultwarden.sh` is a second, separate backup of the password
vault, run daily at 4:30 from cron on the host that runs Vaultwarden (southcom).
`make deploy` installs the job; it does nothing until you set a key.

Why it exists next to `backup.sh`: that job's local archives are not encrypted, and it is a
large job with many parts, so the vault gets a small, separately scheduled and
separately alerted backup of its own. This job snapshots the live database with SQLite's `.backup`
(no downtime, and checked with `PRAGMA integrity_check`), adds the RSA keys,
attachments, sends and config, and encrypts the lot with [age](https://age-encryption.org)
to your **public** key. Only the holder of the private key can open these files.
`backup.sh` also archives the vault volume; its off-site copy is protected only
when [off-site encryption](#encrypting-off-site-copies) is set up. `icon_cache/` and `tmp/` are left out.

**Setup (once)**
1. On your workstation, install age (`brew install age`) and run
   `age-keygen -o centcom-vault-key.txt`. It prints `Public key: age1...`.
2. Keep `centcom-vault-key.txt` (the private key) somewhere that does not depend on
   Vaultwarden, such as a printed copy or a second password manager. A key that
   lives only in the vault it protects cannot recover it.
3. Add the public key: `make env-set KEY=VAULTWARDEN_AGE_RECIPIENT HOST=southcom`.
   Several keys, separated by commas, let more than one person or key decrypt.
4. Run `make backup-vaultwarden` on southcom once, and try a restore as below.

Files go to `~/centcom-backups/vaultwarden/` (newest 30 kept; change with
`VAULTWARDEN_BACKUP_KEEP`) and, when `BACKUP_S3_BUCKET` is set, to
`s3://<bucket>/<prefix>/<host>/vaultwarden/`, where the bucket's usual 100-day
expiry applies. A failure emails `DNS_ALERT_TO`, and `alert-watch.py` emails if
the last success is over 48 hours old. For a copy outside AWS, fetch the newest
file to a machine you control, for example
`scp 'southcom.local:centcom-backups/vaultwarden/*.age' ~/vault-backups/`.

**Restore** (on a machine with the private key and Docker):
```sh
age -d -i centcom-vault-key.txt vaultwarden-southcom-<timestamp>.tar.gz.age > vaultwarden_data.tar.gz
docker compose stop vaultwarden
./scripts/restore.sh vaultwarden_data.tar.gz     # replaces the vault volume's contents
docker compose start vaultwarden
```
The file must be named `vaultwarden_data.tar.gz` for `restore.sh` to find the volume.

## Restore drill

A backup that has never been restored is a guess. `make restore-drill` (run on a
host) proves the newest backup restores, without touching live data:

- It verifies the S3 copy when `BACKUP_S3_BUCKET` is set, by downloading the host's newest
  backup (the copy a rebuild would use, decrypting it if needed), else the newest local one. `make restore-drill SOURCE=local`
  or `SOURCE=s3` forces one; `scripts/restore-drill.py --backup DIR` checks a specific directory.
- Each archive is unpacked into a throwaway container volume (`python:3.13-alpine`, which the status
  agent already uses) and checked: it extracts (empty archives pass: some volumes are legitimately empty), every SQLite database passes
  `PRAGMA integrity_check`, and the files that service cannot run without are present
  (`EXPECT` in the script). Vaultwarden must hold at least one user and Pi-hole at least one adlist.
- A backup marked `INCOMPLETE`, or missing an archive for a service this host runs, fails.
- The newest encrypted Vaultwarden backup is checked to be a non-empty age file. The drill cannot
  decrypt it: that needs your private key, so test that yourself now and then with
  `age -d -i key.txt <file> | tar tz`.
- Postgres (Doop) is checked for its version and control files, not started. Meilisearch is not backed up.
- It prints the time taken and the data unpacked. That is a floor for a real restore, which adds
  provisioning the Pi (`make new-host`) and starting the services.

The result is in `~/centcom-backups/.last-drill` and the log in `~/centcom/restore-drill.log`.
Cron runs it monthly (05:00 on the 1st, installed by `setup-cron.sh`). A failing drill emails at once, and
`alert-watch.py` emails when a host has had no passing drill for 45 days.
A download needs free disk space equal to one backup under `BACKUP_ROOT`; it is deleted afterwards.
For an application listed under `backup` in `services.toml`, its `expect_files` and `expect_rows` set what the archive must contain; only the bespoke backups use `EXPECT` in the script.

