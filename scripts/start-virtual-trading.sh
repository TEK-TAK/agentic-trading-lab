#!/usr/bin/env bash
# Start the Live-Market Virtual Money stack (₹1,00,000 virtual INR, zero real orders)
# including the background corporate Windows Schannel TLS relay for read-only Upstox quotes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

STAGE_DIR="/tmp/atl-virtual-live-$(id -u)"
RELAY_DIR="$STAGE_DIR/relay"
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
WIN_CURL="/mnt/c/Windows/System32/curl.exe"
WIN_PS="/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
CORP_PROXY="${UPSTOX_CORPORATE_PROXY:-}"

mkdir -p "$STAGE_DIR"
# Keep this directory owned by the WSL user. The prior root-owned, 0711 staging
# directory prevented host relay/cert/log creation and left a dead socket mount.
docker run --rm --network none --pull never --user 0:0 \
  -v "$STAGE_DIR:/stage" \
  --entrypoint sh "agentic-trading-lab-worker:${R2P_TAG:-r2p-supervised-v5}" -ec \
  'chown "$1:$2" /stage && chmod 0700 /stage; rm -f /stage/upstox_token /stage/reader_token /stage/relay.sock /stage/relay.pid /stage/relay.log /stage/relay.key /stage/relay.crt /stage/ca-bundle.crt; mkdir -p /stage/relay; chown "$1:$2" /stage/relay; chmod 0755 /stage/relay' stage "$HOST_UID" "$HOST_GID"

# Stage read-only provider keys so the API's unprivileged uid can read them.
docker run --rm --network none --pull never --user 0:0 \
  -v "$ROOT/.secrets/upstox_analytics_token:/in_upx:ro" \
  -v "$ROOT/.secrets/reader_api_key:/in_rdr:ro" \
  -v "$STAGE_DIR:/stage" \
  --entrypoint sh "agentic-trading-lab-worker:${R2P_TAG:-r2p-supervised-v5}" -ec \
  'cp /in_upx /stage/upstox_token && cp /in_rdr /stage/reader_token && chown 33:33 /stage/upstox_token /stage/reader_token && chmod 0400 /stage/upstox_token /stage/reader_token'

export UPSTOX_STAGE_TOKEN_FILE="$STAGE_DIR/upstox_token"
export OMNIROUTE_STAGE_TOKEN_FILE="$STAGE_DIR/reader_token"
export UPSTOX_RELAY_DIR="$RELAY_DIR"
export UPSTOX_CA_FILE="$STAGE_DIR/ca-bundle.crt"
export UPSTOX_RELAY_SOCKET=""

if [[ -x "$WIN_CURL" ]]; then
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
  # In WSL2 with no Windows Schannel bridge, direct validated HTTPS is the fallback.
  if [[ ! -e /mnt/c ]]; then
    echo "WARN: Windows Schannel relay unavailable in this environment; using direct TLS." >&2
    export UPSTOX_RELAY_SOCKET=""
    export UPSTOX_CA_FILE="/etc/ssl/certs/ca-certificates.crt"
  else
  # Certs/key are generated into a host-owned staging dir; relay runs as a
  # persistent WSL host process so its Unix socket survives the short start job.
  docker run --rm --network none --pull never --user 0:0 \
    -v "$STAGE_DIR:/stage" \
    --entrypoint sh "agentic-trading-lab-worker:${R2P_TAG:-r2p-supervised-v5}" -ec \
    'openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=api.upstox.com" -addext "subjectAltName=DNS:api.upstox.com,DNS:assets.upstox.com" -keyout /stage/relay.key -out /stage/relay.crt >/dev/null 2>&1 && cat /etc/ssl/certs/ca-certificates.crt /stage/relay.crt > /stage/ca-bundle.crt && chown "$1:$2" /stage/relay.key /stage/relay.crt /stage/ca-bundle.crt && chmod 0600 /stage/relay.key && chmod 0644 /stage/relay.crt /stage/ca-bundle.crt' stage "$HOST_UID" "$HOST_GID"
  nohup python3 -B "$ROOT/scripts/corporate-upstox-relay.py" \
    --uds "$RELAY_DIR/relay.sock" \
    --cert "$STAGE_DIR/relay.crt" --key "$STAGE_DIR/relay.key" \
    --corporate-proxy "$CORP_PROXY" --win-curl "$WIN_CURL" \
    >"$STAGE_DIR/relay.log" 2>&1 </dev/null &
  RELAY_PID="$!"
  echo "$RELAY_PID" > "$STAGE_DIR/relay.pid"
  for _ in $(seq 1 50); do
    [[ -S "$RELAY_DIR/relay.sock" ]] && break
    sleep 0.1
  done
  if [[ -S "$RELAY_DIR/relay.sock" ]]; then
    export UPSTOX_RELAY_SOCKET="/run/upstox-relay/relay.sock"
  else
    echo "WARN: corporate Upstox relay did not create its socket; paper feed will remain not-ready." >&2
    cat "$STAGE_DIR/relay.log" >&2 || true
  fi
  fi
else
  echo "WARN: Windows curl unavailable; corporate TLS relay not started. Using direct TLS fallback." >&2
  export UPSTOX_RELAY_SOCKET=""
  export UPSTOX_CA_FILE="/etc/ssl/certs/ca-certificates.crt"
fi

docker compose -f compose.virtual-trading.yaml up -d --wait --wait-timeout 90
docker compose -f compose.virtual-trading.yaml up -d --force-recreate --wait --wait-timeout 90 api node-red dashboard
echo "Live Dashboard: http://127.0.0.1:18510 | Node-RED: http://127.0.0.1:18880 | API: http://127.0.0.1:18800"