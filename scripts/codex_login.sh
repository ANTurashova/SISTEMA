#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
docker run --rm -i --network host --user "$SISTEMA_UID:$SISTEMA_GID" \
  -e HOME=/tmp -e CODEX_HOME=/data/codex -v "$SISTEMA_DATA_DIR:/data" \
  sistema-app codex login "$@"
docker run --rm --user "$SISTEMA_UID:$SISTEMA_GID" -e HOME=/tmp -e CODEX_HOME=/data/codex \
  -v "$SISTEMA_DATA_DIR:/data" sistema-app codex login status
