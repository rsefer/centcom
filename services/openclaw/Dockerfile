# The official OpenClaw image plus Claude Code, which OpenClaw runs to use a Claude
# subscription login. Both are pinned; change them here to upgrade.
FROM ghcr.io/openclaw/openclaw:2026.12.19

USER root
RUN npm install -g --allow-scripts=@anthropic-ai/claude-code "@anthropic-ai/claude-code@2.1.358" \
 && claude --version \
 && npm cache clean --force
COPY --chmod=0755 start.sh /usr/local/bin/openclaw-start
USER node
