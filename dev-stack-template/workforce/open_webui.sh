#!/usr/bin/env bash
# Launch stock Open WebUI with a read-only connection to Workforce.
set -euo pipefail
umask 077

export DATA_DIR="${WORKFORCE_OPEN_WEBUI_DATA_DIR:-$HOME/.local/share/limpid-workforce/open-webui}"
mkdir -p "$DATA_DIR"
cd "$DATA_DIR"
export ENABLE_OLLAMA_API=false ENABLE_OPENAI_API=true
export OFFLINE_MODE=true RAG_EMBEDDING_MODEL_AUTO_UPDATE=false
export CORS_ALLOW_ORIGIN="http://127.0.0.1:8767"
export ENABLE_TITLE_GENERATION=false ENABLE_TAGS_GENERATION=false ENABLE_FOLLOW_UP_GENERATION=false
export OPENAI_API_BASE_URL="${WORKFORCE_BOARD_URL:-http://127.0.0.1:8765}/open-webui/v1"
export OPENAI_API_KEY="${WORKFORCE_OPEN_WEBUI_KEY:?Load the Workforce connection token first.}"

exec uv tool run --python 3.12 --torch-backend cpu --from open-webui==0.13.4 \
    open-webui serve --host 127.0.0.1 --port 8767
