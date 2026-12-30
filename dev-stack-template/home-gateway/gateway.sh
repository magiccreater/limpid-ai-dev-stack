#!/usr/bin/env bash
# LiteLLM for every project on this machine: http://127.0.0.1:4000/v1
#   gateway.sh up             create or update the gateway; it restarts with Docker
#   gateway.sh bench [--full] test and re-rank the free models; --paid adds Bedrock (a few cents)
#   gateway.sh apply          use the new order (restarts for about a minute if it changed)
#   gateway.sh rank           show the ranking
#   gateway.sh key PROJECT [MODELS]
#                             create a key for one project ($1 a month paid cap),
#                             optionally limited to a comma-separated list of models
#   gateway.sh connect opencode|openclaw
#                             give the tool its own key and config: free models, plus
#                             private-* when you switch to one
#   gateway.sh schedule       with cron: re-rank every 6 hours, apply at 04:40
#   gateway.sh status         check the gateway and which providers have keys
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export GATEWAY_ENV="${GATEWAY_ENV:-$HOME/dev-stack/.env}"
# Docker from snap cannot read hidden folders in the home directory.
export GATEWAY_STATE="${GATEWAY_STATE:-$HOME/litellm-home}"
url=http://127.0.0.1:4000

value() { sed -nE "s/^(export +)?$1=[\"']?([^\"']*)[\"']?[[:space:]]*\$/\2/p" "$GATEWAY_ENV" | tail -1; }
rank() { uv run --no-project --with pyyaml python "$here/rank.py" "$@"; }
compose() { LITELLM_DB_PASSWORD="$(value LITELLM_DB_PASSWORD)" docker compose -f "$here/docker-compose.yml" "$@"; }
wait_ready() {
  for _ in $(seq 90); do curl -sf -m 2 "$url/health/readiness" >/dev/null && return; sleep 1; done
  echo "The gateway did not become ready. See: docker logs litellm-home" >&2; return 1
}
# Keep the key out of the process list.
api() { curl -sS --fail-with-body -K <(printf 'header = "Authorization: Bearer %s"\n' "$(value LITELLM_MASTER_KEY)") "$@"; }

umask 077
mkdir -p "$GATEWAY_STATE/config" "$GATEWAY_STATE/keys"
[ -r "$GATEWAY_ENV" ] || { echo "Missing $GATEWAY_ENV" >&2; exit 1; }

apply_config() {   # the container user must be able to read the config, which holds no secrets
  chmod 755 "$GATEWAY_STATE" "$GATEWAY_STATE/config"; chmod 644 "$GATEWAY_STATE/config/config.yaml"
}

case "${1:-}" in
  up)
    rank config; apply_config
    if ! docker exec litellm-db psql -U litellm -d litellm -Atc \
        "select 1 from pg_database where datname='litellm_home'" | grep 1 >/dev/null; then
      # Start from a copy, so existing keys keep working and the original stays as it was.
      docker exec litellm-db createdb -U litellm -T litellm litellm_home || {
        echo "Stop anything using the litellm database (docker stop litellm), then run this again." >&2; exit 1; }
    fi
    compose up -d; wait_ready; echo "Ready: $url/v1" ;;
  bench)
    exec 9>"$GATEWAY_STATE/bench.lock"; flock -n 9 || { echo "A benchmark is already running."; exit 0; }
    wait_ready
    rank bench "${@:2}" ;;
  apply)
    changed="$(rank config)"; apply_config
    if [ -n "$changed" ]; then compose up -d --force-recreate; wait_ready; echo "New order applied."; else echo "No change."; fi ;;
  rank) rank show ;;
  key)
    name="${2:?Usage: gateway.sh key PROJECT}"
    [[ "$name" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "Use letters, digits, dot, dash or underscore." >&2; exit 1; }
    file="$GATEWAY_STATE/keys/$name.env"
    [ ! -e "$file" ] || { echo "$file already exists." >&2; exit 1; }
    models="${3:-}"
    [[ "$models" =~ ^[A-Za-z0-9._,-]*$ ]] || { echo "Separate model names with commas." >&2; exit 1; }
    [ -z "$models" ] || models="\"${models//,/\",\"}\""
    key="$(api "$url/key/generate" -H 'Content-Type: application/json' \
      -d "{\"key_alias\":\"$name\",\"max_budget\":1,\"budget_duration\":\"30d\",\"models\":[$models]}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["key"])')"
    printf 'OPENAI_BASE_URL=%s/v1\nOPENAI_API_KEY=%s\n' "$url" "$key" > "$file"
    echo "Saved $file" ;;
  connect)
    case "${2:-}" in
      opencode) source=opencode.jsonc; target="$HOME/.config/opencode/opencode.jsonc" ;;
      openclaw) source=openclaw.json; target="$HOME/.openclaw/openclaw.json" ;;
      *) echo "Usage: gateway.sh connect opencode|openclaw" >&2; exit 1 ;;
    esac
    [ "$GATEWAY_STATE" = "$HOME/litellm-home" ] || {
      echo "connect needs the default GATEWAY_STATE: the client configs read keys from ~/litellm-home." >&2; exit 1; }
    models="$(sed -n 's/^  - model_name: \(private-.*\)$/\1/p' "$here/../litellm_config.yaml" | paste -sd,)"
    models="free-auto,free-coder,free-fast,auto,private-auto,$models"
    if [ -e "$GATEWAY_STATE/keys/$2.env" ]; then
      printf '{"key":"%s","models":["%s"]}' "$(sed -n 's/^OPENAI_API_KEY=//p' "$GATEWAY_STATE/keys/$2.env")" "${models//,/\",\"}" |
        api "$url/key/update" -H 'Content-Type: application/json' -d @- >/dev/null
    else
      "$0" key "$2" "$models"
    fi
    sed -n 's/^OPENAI_API_KEY=//p' "$GATEWAY_STATE/keys/$2.env" > "$GATEWAY_STATE/keys/$2.key"
    if [ "$2" = openclaw ] && [ ! -s "$GATEWAY_STATE/keys/openclaw-control.key" ]; then
      python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$GATEWAY_STATE/keys/openclaw-control.key"
    fi
    mkdir -p "$(dirname "$target")"; chmod 700 "$(dirname "$target")"
    if [ -e "$target" ] && ! cmp -s "$here/clients/$source" "$target"; then
      cp -p "$target" "$target.backup-$(date +%Y%m%d-%H%M%S)"
    fi
    cp "$here/clients/$source" "$target"; echo "Wrote $target" ;;
  schedule)
    # cron starts with a bare PATH
    tools="$(dirname "$(command -v uv)"):$(dirname "$(command -v docker)"):/usr/bin:/bin"
    run="$(printf 'PATH=%q GATEWAY_ENV=%q GATEWAY_STATE=%q %q' "$tools" "$GATEWAY_ENV" "$GATEWAY_STATE" "$here/gateway.sh")"
    log="$(printf '>> %q 2>&1 # litellm-home' "$GATEWAY_STATE/bench.log")"
    { crontab -l 2>/dev/null | grep -v '# litellm-home$' || true
      echo "17 */6 * * * $run bench $log"
      echo "40 4 * * * $run apply $log"; } | crontab -
    echo "Scheduled: tests every 6 hours, new order applied at 04:40." ;;
  status)
    curl -sf -m 5 "$url/health/readiness" >/dev/null && echo "Gateway: ready" || echo "Gateway: not answering"
    if [ -n "$(value AWS_ACCESS_KEY_ID)" ]; then echo "AWS key for private-*: set"; else echo "AWS key for private-*: missing"; fi
    for key in $(sed -nE 's/^    key: (.*)$/\1/p' "$here/catalog.yaml"); do
      if [ -n "$(value "$key")" ]; then echo "$key: set"; else echo "$key: missing"; fi
    done ;;
  *) sed -n '2,15p' "$0"; exit 1 ;;
esac
