# Brain

`brain` runs the scheduled jobs for the brain (three Markdown repositories): `update` nightly
at 11:30 PM and `review` on Mondays at 6 AM, the host's local time. It runs on westcom. Each
run is `claude -p` inside the container, started by the host's cron through
`scripts/brain-run.py`; what a run does is set by `how-to.md` in the brain itself.

It emails (the same settings as the other [alerts](resilience.md)) when a run fails, leaves a
question or unpushed work, or the Claude sign-in ends within 10 days. Each review
becomes a "Review Brain" task in pm. Output goes to
`~/centcom/brain-run.log` on the host; weekly reviews are saved in the brain's `log/` folders.

## Isolation

Runs read text written by other people, so the container has its own bridge (`brain0`) that
`scripts/dev-firewall.sh` limits to the public internet, no ports, no bind mounts and no root.
Its GitHub access is three deploy keys.

That text can carry instructions for Claude, so `managed-settings.json`, root-owned in the
image, limits what a run can do:

- It runs in `dontAsk` mode, so anything not listed is refused.
- Claude may read and edit the notes, read pm, Calendar and Monarch, and run `date`.
- It has no `git`: `brain.sh` pulls before a run, then commits and pushes what a successful run
  changed, with hooks off.
- It cannot edit `AGENTS.md`, `CLAUDE.md` or `how-to.md`, which later runs follow.
- Only the Calendar and Monarch connectors load.

A new tool or `pm` command the brain needs has to be added there. A fooled run can still write
false notes, so skim what it commits. These rules are not a sandbox, and egress is not limited
beyond the firewall.

## Setting it up

1. `make deploy HOST=westcom`. It stops at the firewall check, since the rules changed; until
   step 2 is done, so does any other deploy to westcom.
2. `ssh -t westcom 'cd ~/centcom && sh scripts/dev-firewall.sh install'`, then deploy again.
   This starts `brain` and installs the two cron jobs.
3. `ssh westcom docker exec brain brain keys` prints three public keys. Add them in order as
   deploy keys **with write access** to `rsefer/brain-shared`, `SeferDesign/brain` and
   `rsefer/brain` (each repository's **Settings > Deploy keys**).
4. `ssh westcom docker exec brain brain sync` clones the three repositories.
5. `ssh -t westcom docker exec -it brain claude auth login`. A `claude setup-token` token
   will not do: it cannot load the claude.ai connectors. Connect Calendar and Monarch on
   claude.ai first if they are not already.
6. `ssh -t westcom docker exec -it brain pm login --device --url https://api.pm.seferdesign.com`
7. Try it: `ssh westcom 'python3 ~/centcom/scripts/brain-run.py update'`.

## Upkeep

- **Sign-in.** It ends on a fixed date; repeat step 5 when the email asks.
- **Claude Code** follows the same release as `dev`. **pm** is pinned: bump `PM_REF` in
  `services/brain/Dockerfile` and deploy.
- **A deploy that recreates the container** cuts off a run in progress; the next one catches up.
