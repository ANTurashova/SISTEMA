#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
mkdir -p "$SISTEMA_DATA_DIR/claude" && chmod 700 "$SISTEMA_DATA_DIR/claude"
docker run --rm -it --network host --user "$SISTEMA_UID:$SISTEMA_GID" \
  -e HOME=/tmp -e CLAUDE_CONFIG_DIR=/data/claude \
  -e NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt \
  -v "$SISTEMA_DATA_DIR:/data" \
  -v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/ca-certificates.crt:ro \
  sistema-app claude auth login "$@"
docker run --rm --user "$SISTEMA_UID:$SISTEMA_GID" -e HOME=/tmp -e CLAUDE_CONFIG_DIR=/data/claude \
  -v "$SISTEMA_DATA_DIR:/data" sistema-app claude auth status --text
