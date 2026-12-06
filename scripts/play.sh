#!/usr/bin/env bash
# Play siege-duel in the browser against an AI.
#
#   scripts/play.sh            # Gemma E4B on :8081 (started if needed) + web UI on :8010
#   scripts/play.sh e2b        # start Gemma E2B instead (only if nothing is on :8081 yet)
#   NO_GEMMA=1 scripts/play.sh # web UI only (bots / Claude)
#
# Env: HOST (127.0.0.1), PORT (8010), GEMMA_PORT (8081). If llama-server is
# already listening on GEMMA_PORT it is reused; a server started here is
# stopped again when the web server exits.
set -euo pipefail

cd "$(dirname "$0")/.."
variant="${1:-e4b}"
gport="${GEMMA_PORT:-8081}"
host="${HOST:-127.0.0.1}"
port="${PORT:-8010}"
gemma_pid=""

cleanup() {
  if [[ -n "$gemma_pid" ]] && kill -0 "$gemma_pid" 2>/dev/null; then
    echo "stopping llama-server (pid $gemma_pid)" >&2
    kill "$gemma_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

if [[ -z "${NO_GEMMA:-}" ]]; then
  if curl -fsS -m 2 "http://127.0.0.1:$gport/health" >/dev/null 2>&1; then
    echo "llama-server already running on :$gport, reusing it" >&2
  elif [[ -x scripts/start_gemma.sh ]]; then
    mkdir -p traces
    log="traces/llama-server.log"
    echo "starting Gemma ($variant) on :$gport (log: $log)" >&2
    GEMMA_PORT="$gport" scripts/start_gemma.sh "$variant" >"$log" 2>&1 &
    gemma_pid=$!
    for _ in $(seq 1 180); do
      if curl -fsS -m 2 "http://127.0.0.1:$gport/health" >/dev/null 2>&1; then break; fi
      if ! kill -0 "$gemma_pid" 2>/dev/null; then
        echo "llama-server failed to start, see $log (Gemma opponents will show an error; bots still work)" >&2
        gemma_pid=""
        break
      fi
      sleep 1
    done
  else
    echo "scripts/start_gemma.sh not found: Gemma opponents unavailable" >&2
  fi
  export GEMMA_BASE_URL="${GEMMA_BASE_URL:-http://127.0.0.1:$gport/v1}"
fi

echo "open http://$host:$port" >&2
HOST="$host" PORT="$port" uv run python -m siege.server
