# The official OpenClaw image plus Claude Code, which OpenClaw runs to use a Claude
# subscription login, and Tailscale, which tells it who is signing in. All are pinned; change them here to upgrade.
FROM ghcr.io/openclaw/openclaw:2026.12.22

USER root
RUN npm install -g --allow-scripts=@anthropic-ai/claude-code "@anthropic-ai/claude-code@2.1.358" \
 && claude --version \
 && npm cache clean --force
COPY --from=tailscale/tailscale:v1.106.6 /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
# tailscaled runs as node and puts its socket here.
RUN install -d -o node -g node /var/run/tailscale
COPY --chmod=0755 start.sh /usr/local/bin/openclaw-start
USER node
