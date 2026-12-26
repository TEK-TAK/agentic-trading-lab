#!/usr/bin/env bash
# Owner-executed live Upstox OAuth2 + full-suite verification on the isolated lab-upstox-check stack.
# Runs outside Copilot in your own terminal using your read-only .secrets/upstox_analytics_token.
# Never writes to the main trading database, never calls AI, and never places orders.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export UPSTOX_WORKER_TAG="${UPSTOX_WORKER_TAG:-upstox-ready-029dcd1-06}"
export UPSTOX_STATUS_SUBNET="${UPSTOX_STATUS_SUBNET:-192.168.243.192/29}"
export UPSTOX_STATUS_PORT="${UPSTOX_STATUS_PORT:-18506}"
SOURCE_TOKEN_FILE="${UPSTOX_ANALYTICS_FILE:-$ROOT/.secrets/upstox_analytics_token}"
export UPSTOX_EGRESS_NETWORK="${UPSTOX_EGRESS_NETWORK:-lab-upstox-egress}"
export UPSTOX_EGRESS_SUBNET="${UPSTOX_EGRESS_SUBNET:-192.168.243.200/29}"

VENUE="${UPSTOX_CHECK_VENUE:-NSE}"
ISIN="${UPSTOX_CHECK_ISIN:-INE002A01018}"
SYMBOL="${UPSTOX_CHECK_SYMBOL:-RELIANCE}"
SESSION="${UPSTOX_CHECK_SESSION:-2026-02-10}"
BATCH_ID="${UPSTOX_CHECK_BATCH_ID:-owner-live-suite-01}"
AUTH_ID="${UPSTOX_CHECK_AUTH_ID:-owner-upstox-analytics-01}"

if [[ ! -s "$SOURCE_TOKEN_FILE" ]]; then
  echo "Error: Read-only Upstox Analytics Token file not found or empty at $SOURCE_TOKEN_FILE" >&2
  exit 1
fi

STAGE_DIR="$(mktemp -d /tmp/upstox-owner-stage.XXXXXXXX)"
RELAY_DIR="$STAGE_DIR/relay"
mkdir -p "$RELAY_DIR"
chmod 0711 "$STAGE_DIR" "$RELAY_DIR"
RELAY_PID=""
cleanup() {
  if [[ -n "$RELAY_PID" ]]; then
    kill "$RELAY_PID" >/dev/null 2>&1 || true
    wait "$RELAY_PID" 2>/dev/null || true
  fi
  docker run --rm --network none --pull never --user 0:0 -v "$STAGE_DIR:/stage" \
    --entrypoint rm "agentic-trading-lab-worker:${UPSTOX_WORKER_TAG}" -rf /stage/token >/dev/null 2>&1 || true
  rm -rf "$STAGE_DIR" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run --rm --network none --pull never --user 0:0 \
  -v "$SOURCE_TOKEN_FILE:/in:ro" \
  -v "$STAGE_DIR:/stage" \
  --entrypoint sh "agentic-trading-lab-worker:${UPSTOX_WORKER_TAG}" -ec \
  'cp /in /stage/token && chown 33:33 /stage/token && chmod 0400 /stage/token'
export UPSTOX_ANALYTICS_FILE="$STAGE_DIR/token"
export UPSTOX_RELAY_DIR="$RELAY_DIR"

if ! docker network inspect "$UPSTOX_EGRESS_NETWORK" >/dev/null 2>&1; then
  docker network create --driver bridge --subnet "$UPSTOX_EGRESS_SUBNET" "$UPSTOX_EGRESS_NETWORK" >/dev/null
fi

WIN_CURL="/mnt/c/Windows/System32/curl.exe"
WIN_PS="/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
CORP_PROXY="${UPSTOX_CORPORATE_PROXY:-}"
if [[ -z "$CORP_PROXY" && -x "$WIN_PS" ]]; then
  DETECTED_PROXY="$("$WIN_PS" -NoProfile -NonInteractive -Command '
    $u = [uri]"https://api.upstox.com/"
    $p = [System.Net.WebRequest]::GetSystemWebProxy()
    if (-not $p.IsBypassed($u)) { Write-Output $p.GetProxy($u).AbsoluteUri.TrimEnd("/") }
  ' 2>/dev/null | tr -d "\r" | tail -n 1)"
  if [[ -n "$DETECTED_PROXY" && "$DETECTED_PROXY" != "https://api.upstox.com" ]]; then
    CORP_PROXY="$DETECTED_PROXY"
  fi
fi

if [[ -x "$WIN_CURL" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
    -subj "/CN=api.upstox.com" \
    -addext "subjectAltName=DNS:api.upstox.com,DNS:assets.upstox.com" \
    -keyout "$STAGE_DIR/relay.key" -out "$STAGE_DIR/relay.crt" >/dev/null 2>&1
  cat /etc/ssl/certs/ca-certificates.crt "$STAGE_DIR/relay.crt" > "$STAGE_DIR/ca-bundle.crt"
  chmod 0644 "$STAGE_DIR/ca-bundle.crt"
  python3 -B "$ROOT/scripts/corporate-upstox-relay.py" \
    --uds "$RELAY_DIR/relay.sock" \
    --cert "$STAGE_DIR/relay.crt" --key "$STAGE_DIR/relay.key" \
    --corporate-proxy "$CORP_PROXY" --win-curl "$WIN_CURL" &
  RELAY_PID="$!"
  for _ in $(seq 1 30); do
    if [[ -S "$RELAY_DIR/relay.sock" ]]; then
      break
    fi
    sleep 0.1
  done
  export UPSTOX_HTTPS_PROXY=""
  export UPSTOX_RELAY_SOCKET="/run/upstox-relay/relay.sock"
  export UPSTOX_CA_FILE="$STAGE_DIR/ca-bundle.crt"
else
  export UPSTOX_HTTPS_PROXY=""
  export UPSTOX_RELAY_SOCKET=""
  export UPSTOX_CA_FILE="/etc/ssl/certs/ca-certificates.crt"
fi

echo "[1/3] Ensuring isolated Upstox status stack is running on 127.0.0.1:${UPSTOX_STATUS_PORT}..."
docker compose --env-file /dev/null -f compose.upstox-check.yaml up --no-build --pull never --wait --wait-timeout 60 worker

CommonArgs=(
  --venue "$VENUE"
  --isin "$ISIN"
  --symbol "$SYMBOL"
  --session "$SESSION"
  --batch-id "$BATCH_ID"
  --authorization-id "$AUTH_ID"
  --full-suite
)

echo "[2/3] Authorizing exact read-only diagnostic request in isolated lab-upstox-check registry..."
docker compose --env-file /dev/null -f compose.upstox-check.yaml -f compose.upstox-fetch.yaml \
  --profile owner-fetch run --rm grant "${CommonArgs[@]}"

echo "[3/3] Verifying Upstox OAuth2 token + V3 candles + V3 LTP + fundamentals + shareholding + news + FII/DII..."
docker compose --env-file /dev/null -f compose.upstox-check.yaml -f compose.upstox-fetch.yaml \
  --profile owner-fetch run --rm fetch "${CommonArgs[@]}" --confirm-fetch

echo ""
echo "Live status JSON:"
curl -q --noproxy '*' -fsS "http://127.0.0.1:${UPSTOX_STATUS_PORT}/health"
echo ""
echo "Open http://127.0.0.1:${UPSTOX_STATUS_PORT}/ in your browser to view the verified Upstox status."
