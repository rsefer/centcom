FROM rust:1-bookworm AS pm
# pm's repository is public. Bump PM_REF when pm's API changes.
ARG PM_REF=f5c6024728b45a4c2e74388a27efe781d76f9a34
RUN git init -q /src && cd /src \
 && git fetch -q --depth 1 https://github.com/SeferDesign/pm.git "$PM_REF" \
 && git checkout -q FETCH_HEAD \
 && cargo install --locked --path cli --root /out

FROM node:22-bookworm-slim

ENV LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive TZ=America/Chicago

RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client ca-certificates curl jq tzdata util-linux \
 && rm -rf /var/lib/apt/lists/*

# GitHub's host keys, fetched over TLS so the first connection is not taken on trust.
RUN curl -fsSL https://api.github.com/meta | jq -er '.ssh_keys[] | "github.com \(.)"' > /etc/ssh/ssh_known_hosts

RUN userdel -r node && useradd -m -u 1000 -s /bin/bash brain

COPY --from=pm /out/bin/pm /usr/local/bin/pm
# Root-owned, so nothing running as brain can loosen it. The folder is made first: --chmod on
# the COPY would otherwise apply to it too, and an unreadable file means no rules at all.
RUN install -d -m 0755 /etc/claude-code
COPY --chmod=0644 managed-settings.json /etc/claude-code/managed-settings.json
COPY --chmod=0755 entrypoint.sh /usr/local/bin/brain-entrypoint
COPY --chmod=0755 brain.sh /usr/local/bin/brain

ARG CLAUDE_CODE_VERSION=latest
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force

USER brain
WORKDIR /home/brain
ENTRYPOINT ["/usr/local/bin/brain-entrypoint"]
