# Cutout delegate image for `harness = "claude-code"`: Claude Code through its ACP adapter
# (@agentclientprotocol/claude-agent-acp, which bundles Claude Code), plus Python for the guest bridge.
# Versions are pinned; bump them deliberately (the adapter version was checked in M0).
FROM node:22.17.0-bookworm-slim AS node

FROM python:3.12.11-slim-bookworm
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && npm install -g --no-fund --no-audit @agentclientprotocol/claude-agent-acp@0.113.0 \
 && npm cache clean --force \
 && test -x "$(command -v claude-agent-acp)" \
 && useradd --uid 10001 --create-home cutout
COPY guest_bridge.py /opt/cutout/guest_bridge.py
ENV DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_TELEMETRY=1
USER 10001
