#!/usr/bin/env bash
# Start llama.cpp's llama-server with a local Gemma 4 GGUF (Apple Silicon, Metal).
#
#   scripts/start_gemma.sh [e4b|e2b]       # default e4b, foreground
#   GEMMA_MODEL_PATH=/path/to/model.gguf scripts/start_gemma.sh
#
# Env overrides: GEMMA_MODEL_PATH, GEMMA_PORT (8081), GEMMA_CTX (8192),
# GEMMA_REASONING (off|on|auto, default off: actions are short JSON),
# LLAMA_SERVER (/opt/homebrew/bin/llama-server). Extra args pass through.
# The OpenAI-compatible API is then at http://127.0.0.1:$GEMMA_PORT/v1
# (set GEMMA_BASE_URL if you change the port).
set -euo pipefail

variant="${1:-e4b}"
case "$variant" in
  e2b|E2B) variant=E2B; shift || true ;;
  e4b|E4B) variant=E4B; shift || true ;;
  -*) variant=E4B ;;
  *) echo "usage: $0 [e2b|e4b] [extra llama-server args]" >&2; exit 2 ;;
esac

models_dir="$HOME/Library/Application Support/BreakTheBot/models"
model="${GEMMA_MODEL_PATH:-$models_dir/gemma-4-${variant}_q4_0-it.gguf}"
server="${LLAMA_SERVER:-/opt/homebrew/bin/llama-server}"
port="${GEMMA_PORT:-8081}"

[[ -x "$server" ]] || { echo "llama-server not found at $server (brew install llama.cpp)" >&2; exit 1; }
[[ -f "$model" ]] || { echo "model not found: $model (set GEMMA_MODEL_PATH)" >&2; exit 1; }
if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "port $port is already in use (server already running?)" >&2; exit 1
fi

alias_name="gemma-4-$(echo "$variant" | tr 'A-Z' 'a-z')"
echo "starting $alias_name from $model on 127.0.0.1:$port" >&2
exec "$server" \
  -m "$model" \
  --alias "$alias_name" \
  --host 127.0.0.1 --port "$port" \
  --jinja \
  -ngl 99 \
  -c "${GEMMA_CTX:-8192}" \
  --reasoning "${GEMMA_REASONING:-off}" \
  "$@"
