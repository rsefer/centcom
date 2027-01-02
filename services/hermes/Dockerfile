# The official Hermes image plus Claude Code, which Hermes' Claude subscription plugin drives
# to use a Claude subscription login. Both are pinned; change them here to upgrade.
# The -desktop tag adds the packages for Hermes' screen, which cannot be installed later.
FROM nousresearch/hermes-agent:v1.1.3-desktop

USER root
RUN npm install -g --prefix /usr/local --allow-scripts=@anthropic-ai/claude-code "@anthropic-ai/claude-code@2.1.358" \
 && claude --version \
 && npm cache clean --force
COPY --chmod=0755 start.sh /usr/local/bin/hermes-start
USER hermes
