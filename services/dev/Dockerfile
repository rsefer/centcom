FROM node:22-bookworm-slim

# Pinned by the compose file (DEV_CLAUDE_CODE_VERSION); there is no default here so a
# plain `docker build` cannot silently install an unpinned CLI.
ARG CLAUDE_CODE_VERSION
RUN test -n "$CLAUDE_CODE_VERSION"

ENV LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      openssh-server openssh-client git curl ca-certificates gnupg rsync unzip \
      tmux ncurses-term build-essential python3 python3-venv python3-pip \
      ripgrep jq less nano procps \
 && install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends gh \
 && rm -rf /var/lib/apt/lists/*

RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force

# The node image's uid 1000 user is replaced by dev. Nothing in the container runs as
# root after the build: sshd serves this one user, and there is no sudo.
RUN userdel -r node \
 && useradd -m -u 1000 -s /bin/bash dev \
 && install -d -m 0755 /run/sshd /etc/dev

COPY sshd_config /etc/dev/sshd_config
COPY tmux.conf /etc/tmux.conf
COPY --chmod=0755 entrypoint.sh /usr/local/bin/dev-entrypoint

USER dev
WORKDIR /home/dev
EXPOSE 2222
ENTRYPOINT ["/usr/local/bin/dev-entrypoint"]
