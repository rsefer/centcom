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

# Claude has no git: these commands run around it. Nothing in a clone may run as a hook.
repo_git() {
	git -c core.hooksPath=/dev/null -c core.fsmonitor=false "$@"
}

repo_dirs() {
	for entry in $repos; do
		dir=${entry#*:}
		dir=${dir%%:*}
		echo "$root${dir:+/$dir}"
	done
}

sync_repos() {
	for entry in $repos; do
		IFS=: read -r key dir name <<-ENTRY
			$entry
		ENTRY
		if [ -d "$root${dir:+/$dir}/.git" ]; then
			repo_git -C "$root${dir:+/$dir}" pull -q --rebase --autostash
		else
			repo_git clone -q "github-$key:$name.git" "$root${dir:+/$dir}"
		fi
	done
}

# Commit and push what a run changed. A repository that fails is left for `unsaved` to report.
save_repos() {
	for repo in $(repo_dirs); do
		repo_git -C "$repo" add -A &&
			{ repo_git -C "$repo" diff --cached --quiet || repo_git -C "$repo" commit -q -m "$1"; } &&
			{ repo_git -C "$repo" push -q ||
				{ repo_git -C "$repo" pull -q --rebase && repo_git -C "$repo" push -q; }; } ||
			echo "brain: could not save $repo" >&2
	done
}

# run_claude PROMPT COMMIT_MESSAGE
run_claude() {
	# Claude only warns when it cannot read its rules, so refuse to run without them.
	jq -e .permissions.allow /etc/claude-code/managed-settings.json > /dev/null
	# One run at a time: both write to the same clones.
	exec 9> /home/brain/run.lock
	flock 9
	sync_repos
	cd "$root"
	# dontAsk refuses whatever managed-settings.json does not allow.
	status=0
	timeout 45m claude -p "$1" --permission-mode dontAsk --output-format json || status=$?
	[ "$status" -ne 0 ] || save_repos "$2"
	return "$status"
}

unattended="This is a scheduled, unattended run: follow \"Scheduled runs\" in how-to.md. You cannot run git and need not: the repositories are already pulled, and your changes are committed and pushed when you finish, so skip those steps. Put pm flags after the subcommand, and get today's date with \`date +%F\`. Write any new question to open-questions.md (brain-personal/open-questions.md for personal ones) before you reply."

case "${1:-}" in
	keys) cat /home/brain/.ssh/shared.pub /home/brain/.ssh/business.pub /home/brain/.ssh/personal.pub ;;
	sync) sync_repos ;;
	update) run_claude "Read ~/brain/how-to.md and run \`update\`. $unattended" "Update: scheduled run" ;;
	review) run_claude "Read ~/brain/how-to.md and run \`review\`. $unattended If nothing failed and there is no new question, reply with the report." "Review: scheduled run" ;;
	unsaved)
		for repo in $(repo_dirs); do
			repo_git -C "$repo" status --porcelain
			repo_git -C "$repo" log --oneline '@{upstream}..'
		done
		;;
	*) echo "Usage: brain keys|sync|update|review|unsaved" >&2; exit 2 ;;
esac
