#!/bin/sh
# Prepares the SSH setup in the brain's home (a volume), then waits: runs arrive by `docker exec`.
# GitHub allows a deploy key on one repository only, hence one key and one host alias each.
set -eu
umask 077

ssh_dir=/home/brain/.ssh
mkdir -p "$ssh_dir"
: > "$ssh_dir/config"
for repo in shared business personal; do
	[ -f "$ssh_dir/$repo" ] || ssh-keygen -q -t ed25519 -N '' -C "brain-$repo@centcom" -f "$ssh_dir/$repo"
	printf 'Host github-%s\n  HostName github.com\n  HostKeyAlias github.com\n  User git\n  IdentityFile %s\n  IdentitiesOnly yes\n' \
		"$repo" "$ssh_dir/$repo" >> "$ssh_dir/config"
done

git config --global user.name Brain
git config --global user.email brain@centcom.invalid

exec sleep infinity
