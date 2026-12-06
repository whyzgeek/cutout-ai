# Cutout delegate image for `harness = "opencode"`: OpenCode (`opencode acp`), plus Python for the guest
# bridge. The version is pinned to the one checked in M0 and M1 (2.4.2); bump it deliberately.
FROM node:22.17.0-bookworm-slim AS node

FROM python:3.12.11-slim-bookworm
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && npm install -g --no-fund --no-audit @opencode/cli@2.4.2 \
 && npm cache clean --force \
 && test -x "$(command -v opencode)" \
 && useradd --uid 10001 --create-home cutout
COPY guest_bridge.py /opt/cutout/guest_bridge.py
ENV OPENCODE_DISABLE_AUTOUPDATE=1
USER 10001
