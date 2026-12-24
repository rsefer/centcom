FROM node:24-bookworm-slim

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

# The node image's uid 1000 user is replaced by dev. Nothing in the container runs as
# root after the build: sshd serves this one user, and there is no sudo. /run/user/1000 is
# where the Rex server keeps its socket (no systemd-logind creates it here); the entrypoint
# clears it on every start.
RUN userdel -r node \
 && useradd -m -u 1000 -s /bin/bash dev \
 && install -d -m 0755 /run/sshd /etc/dev \
 && install -d -m 0700 -o dev -g dev /run/user/1000
ENV XDG_RUNTIME_DIR=/run/user/1000

COPY sshd_config /etc/dev/sshd_config
COPY tmux.conf /etc/tmux.conf
COPY --chmod=0755 entrypoint.sh /usr/local/bin/dev-entrypoint
COPY --chmod=0755 install-rex.sh /usr/local/bin/install-rex
COPY --chmod=0755 install-t3.sh /usr/local/bin/install-t3

# Rex, T3 Code, OpenClaw and Claude Code follow their latest releases. scripts/dev-latest.py (run by reload.sh)
# looks up the current versions and passes them in, so these layers are rebuilt only when
# a release appears, and are otherwise cached. Rex is first because it changes less often, and
# a new Claude Code release then rebuilds only the last layer. Built by hand without those
# arguments, they take whatever is latest at that moment.
ARG REX_RELEASE=latest
RUN install-rex

ARG T3_VERSION=latest
RUN install-t3 "${T3_VERSION}"

# Installed even when off (DEV_OPENCLAW_URL), so turning it on needs no new image.
ARG OPENCLAW_VERSION=latest
RUN npm install -g --allow-scripts=openclaw "openclaw@${OPENCLAW_VERSION}" \
 && npm cache clean --force

ARG CLAUDE_CODE_VERSION=latest
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force

USER dev
WORKDIR /home/dev
EXPOSE 2222
ENTRYPOINT ["/usr/local/bin/dev-entrypoint"]
