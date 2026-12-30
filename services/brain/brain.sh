#!/bin/sh
# The brain's commands, run with `docker exec brain brain <command>`:
#   keys     print the three public deploy keys to add on GitHub
#   sync     clone the repositories, or pull them
#   update   the nightly run
#   review   the weekly run
#   unsaved  list uncommitted or unpushed work
set -eu

root=/home/brain/brain
repos="shared::rsefer/brain-shared business:brain-sefer-design:SeferDesign/brain personal:brain-personal:rsefer/brain"

sync_repos() {
	for entry in $repos; do
		IFS=: read -r key dir name <<-ENTRY
			$entry
		ENTRY
		if [ -d "$root${dir:+/$dir}/.git" ]; then
			git -C "$root${dir:+/$dir}" pull -q --rebase
		else
			git clone -q "github-$key:$name.git" "$root${dir:+/$dir}"
		fi
	done
}

run_claude() {
	# Claude only warns when it cannot read its rules, so refuse to run without them.
	jq -e .permissions.deny /etc/claude-code/managed-settings.json > /dev/null
	sync_repos
	cd "$root"
	# One run at a time: both write to the same clones.
	exec flock /home/brain/run.lock timeout 45m claude -p "$1" \
		--permission-mode auto --permission-prompts none --output-format json \
		--allowedTools 'Read,Glob,Grep,Edit,Write,Bash(git:*),Bash(pm:*),Bash(date:*),mcp__claude_ai_Google_Calendar__list_calendars,mcp__claude_ai_Google_Calendar__list_events,mcp__claude_ai_Google_Calendar__search_events,mcp__claude_ai_Google_Calendar__get_event'
}

unattended="This is a scheduled, unattended run: follow \"Scheduled runs\" in how-to.md. Write any new question to open-questions.md (brain-personal/open-questions.md for personal ones), commit and push before you reply."

case "${1:-}" in
	keys) cat /home/brain/.ssh/shared.pub /home/brain/.ssh/business.pub /home/brain/.ssh/personal.pub ;;
	sync) sync_repos ;;
	update) run_claude "Read ~/brain/how-to.md and run \`update\`. $unattended" ;;
	review) run_claude "Read ~/brain/how-to.md and run \`review\`. $unattended If nothing failed and there is no new question, reply with the report." ;;
	unsaved)
		for entry in $repos; do
			dir=${entry#*:}
			dir=${dir%%:*}
			git -C "$root${dir:+/$dir}" status --porcelain
			git -C "$root${dir:+/$dir}" log --oneline '@{upstream}..'
		done
		;;
	*) echo "Usage: brain keys|sync|update|review|unsaved" >&2; exit 2 ;;
esac
