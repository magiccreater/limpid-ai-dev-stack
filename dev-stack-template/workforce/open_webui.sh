#!/usr/bin/env bash
# Launch Open WebUI with the Workforce folder board and saved report connection.
set -euo pipefail
umask 077
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

export DATA_DIR="${WORKFORCE_OPEN_WEBUI_DATA_DIR:-$HOME/.local/share/limpid-workforce/open-webui}"
mkdir -p "$DATA_DIR"
cd "$DATA_DIR"
export ENABLE_OLLAMA_API=false ENABLE_OPENAI_API=true
export OFFLINE_MODE=true RAG_EMBEDDING_MODEL_AUTO_UPDATE=false
export WORKFORCE_WEBUI_PORT="${WORKFORCE_WEBUI_PORT:-8767}"
export WORKFORCE_DATABASE="${WORKFORCE_DATABASE:-$HOME/.local/share/limpid-workforce/project.sqlite}"
export WORKFORCE_ARMY="${WORKFORCE_ARMY:-$HOME/projects/my-army}"
export WORKFORCE_BOARD_URL="${WORKFORCE_BOARD_URL:-http://127.0.0.1:8765}"
export CORS_ALLOW_ORIGIN="http://127.0.0.1:$WORKFORCE_WEBUI_PORT"
export ENABLE_TITLE_GENERATION=false ENABLE_TAGS_GENERATION=false ENABLE_FOLLOW_UP_GENERATION=false
export OPENAI_API_BASE_URL="$WORKFORCE_BOARD_URL/open-webui/v1"
export OPENAI_API_KEY="${WORKFORCE_OPEN_WEBUI_KEY:?Load the Workforce connection token first.}"

exec uv tool run --python 3.12 --torch-backend cpu --from open-webui==0.13.4 \
    python "$source_dir/open_webui_workforce.py"
