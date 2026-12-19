#!/bin/bash

# The cron commands keep a literal ~ so each user's crontab expands it.
# shellcheck disable=SC2088

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$(dirname "$SCRIPT_DIR")" || exit 1
python3 scripts/services.py generate || exit 1
SERVICES="$(docker compose config --services)" || exit 1

# ensure_job LABEL SCHEDULE COMMAND: add the job unless the crontab already runs COMMAND
# (at any schedule, so a hand-edited one is left alone).
ensure_job() {
	label="$1"
	command="$3"
	job="$2 $3"
	if crontab -l 2>/dev/null | grep -F "$command" > /dev/null; then
		echo "✓ $label job already exists. Skipping."
	elif (crontab -l 2>/dev/null; echo "$job") | crontab -; then
		echo "✓ $label job successfully added!"
		echo "Job: $job"
		crontab -l | grep -F "$command"
	else
		echo "✗ Failed to add $label job"
		exit 1
	fi
}

if [ -L compose.yaml ]; then
	echo "Multi-host FreshRSS uses its container's CRON_MIN schedule."
elif ! printf '%s\n' "$SERVICES" | grep -Fxq rss; then
	echo "FreshRSS is not configured on this host; skipping its cron job."
else
	ensure_job "FreshRSS refresh" "*/3 * * * *" "~/centcom/services/freshrss/refresh-rss.sh"
fi

ensure_job "Reboot recovery" "@reboot" "~/centcom/scripts/boot-recover.sh >> ~/centcom/boot-recover.log 2>&1"
ensure_job "Backup" "15 3 * * *" "~/centcom/scripts/backup.sh >> ~/centcom/backup.log 2>&1"
ensure_job "Alert watcher" "*/5 * * * *" "python3 ~/centcom/scripts/alert-watch.py >> ~/centcom/alert-watch.log 2>&1"

if printf '%s\n' "$SERVICES" | grep -Fxq vaultwarden; then
	ensure_job "Vaultwarden backup" "30 4 * * *" "~/centcom/scripts/backup-vaultwarden.sh >> ~/centcom/backup-vaultwarden.log 2>&1"
else
	echo "Vaultwarden is not configured on this host; skipping its backup job."
fi

ensure_job "Monthly restore drill" "0 5 1 * *" "python3 ~/centcom/scripts/restore-drill.py >> ~/centcom/restore-drill.log 2>&1"
ensure_job "Weekly image check" "0 7 * * 1" "python3 ~/centcom/scripts/check-images.py --local --email >> ~/centcom/check-images.log 2>&1"
