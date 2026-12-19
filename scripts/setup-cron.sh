#!/bin/bash

# The cron commands keep a literal ~ so each user's crontab expands it.
# shellcheck disable=SC2088

CRON_SCHEDULE="*/3 * * * *"
CRON_COMMAND="~/centcom/services/freshrss/refresh-rss.sh"
CRON_JOB="$CRON_SCHEDULE $CRON_COMMAND"
REBOOT_COMMAND="~/centcom/scripts/boot-recover.sh >> ~/centcom/boot-recover.log 2>&1"
REBOOT_JOB="@reboot $REBOOT_COMMAND"
BACKUP_SCHEDULE="15 3 * * *"
BACKUP_COMMAND="~/centcom/scripts/backup.sh >> ~/centcom/backup.log 2>&1"
BACKUP_JOB="$BACKUP_SCHEDULE $BACKUP_COMMAND"
VAULT_COMMAND="~/centcom/scripts/backup-vaultwarden.sh >> ~/centcom/backup-vaultwarden.log 2>&1"
VAULT_JOB="30 4 * * * $VAULT_COMMAND"
ALERT_COMMAND="python3 ~/centcom/scripts/alert-watch.py >> ~/centcom/alert-watch.log 2>&1"
ALERT_JOB="*/5 * * * * $ALERT_COMMAND"
DRILL_COMMAND="python3 ~/centcom/scripts/restore-drill.py >> ~/centcom/restore-drill.log 2>&1"
DRILL_JOB="0 5 1 * * $DRILL_COMMAND"
IMAGES_COMMAND="python3 ~/centcom/scripts/check-images.py --local --email >> ~/centcom/check-images.log 2>&1"
IMAGES_JOB="0 7 * * 1 $IMAGES_COMMAND"
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$(dirname "$SCRIPT_DIR")" || exit 1
python3 scripts/services.py generate || exit 1
SERVICES="$(docker compose config --services)" || exit 1

if [ -L compose.yaml ]; then
	echo "Multi-host FreshRSS uses its container's CRON_MIN schedule."
elif ! printf '%s\n' "$SERVICES" | grep -Fxq rss; then
	echo "FreshRSS is not configured on this host; skipping its cron job."
elif crontab -l 2>/dev/null | grep -F "$CRON_COMMAND" > /dev/null; then
	echo "✓ Cron job already exists. Skipping."
else
	(crontab -l 2>/dev/null; echo "$CRON_JOB") | crontab -
	if [ $? -eq 0 ]; then
		echo "✓ Cron job successfully added!"
		echo "Job: $CRON_JOB"
		crontab -l | grep "$CRON_COMMAND"
	else
		echo "✗ Failed to add cron job"
		exit 1
	fi
fi

if crontab -l 2>/dev/null | grep -F "$REBOOT_COMMAND" > /dev/null; then
	echo "✓ Reboot recovery job already exists. Skipping."
else
	(crontab -l 2>/dev/null; echo "$REBOOT_JOB") | crontab -
	if [ $? -eq 0 ]; then
		echo "✓ Reboot recovery job successfully added!"
		echo "Job: $REBOOT_JOB"
		crontab -l | grep "$REBOOT_COMMAND"
	else
		echo "✗ Failed to add reboot recovery job"
		exit 1
	fi
fi

if crontab -l 2>/dev/null | grep -F "$BACKUP_COMMAND" > /dev/null; then
	echo "✓ Backup job already exists. Skipping."
else
	(crontab -l 2>/dev/null; echo "$BACKUP_JOB") | crontab -
	if [ $? -eq 0 ]; then
		echo "✓ Backup job successfully added!"
		echo "Job: $BACKUP_JOB"
		crontab -l | grep "$BACKUP_COMMAND"
	else
		echo "✗ Failed to add backup job"
		exit 1
	fi
fi

if crontab -l 2>/dev/null | grep -F "$ALERT_COMMAND" > /dev/null; then
	echo "✓ Alert watcher job already exists. Skipping."
else
	(crontab -l 2>/dev/null; echo "$ALERT_JOB") | crontab -
	if [ $? -eq 0 ]; then
		echo "✓ Alert watcher job successfully added!"
		echo "Job: $ALERT_JOB"
		crontab -l | grep "$ALERT_COMMAND"
	else
		echo "✗ Failed to add alert watcher job"
		exit 1
	fi
fi

if ! printf '%s\n' "$SERVICES" | grep -Fxq vaultwarden; then
	echo "Vaultwarden is not configured on this host; skipping its backup job."
elif crontab -l 2>/dev/null | grep -F "$VAULT_COMMAND" > /dev/null; then
	echo "✓ Vaultwarden backup job already exists. Skipping."
else
	(crontab -l 2>/dev/null; echo "$VAULT_JOB") | crontab -
	if [ $? -eq 0 ]; then
		echo "✓ Vaultwarden backup job successfully added!"
		echo "Job: $VAULT_JOB"
		crontab -l | grep "$VAULT_COMMAND"
	else
		echo "✗ Failed to add Vaultwarden backup job"
		exit 1
	fi
fi

if crontab -l 2>/dev/null | grep -F "$DRILL_COMMAND" > /dev/null; then
	echo "✓ Monthly restore drill job already exists. Skipping."
else
	(crontab -l 2>/dev/null; echo "$DRILL_JOB") | crontab -
	if [ $? -eq 0 ]; then
		echo "✓ Monthly restore drill job successfully added!"
		echo "Job: $DRILL_JOB"
		crontab -l | grep "$DRILL_COMMAND"
	else
		echo "✗ Failed to add restore drill job"
		exit 1
	fi
fi

if crontab -l 2>/dev/null | grep -F "$IMAGES_COMMAND" > /dev/null; then
	echo "✓ Weekly image check job already exists. Skipping."
else
	(crontab -l 2>/dev/null; echo "$IMAGES_JOB") | crontab -
	if [ $? -eq 0 ]; then
		echo "✓ Weekly image check job successfully added!"
		echo "Job: $IMAGES_JOB"
		crontab -l | grep "$IMAGES_COMMAND"
	else
		echo "✗ Failed to add weekly image check job"
		exit 1
	fi
fi
