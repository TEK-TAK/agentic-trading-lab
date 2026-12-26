#!/usr/bin/env bash
# Owner-executed OmniRoute / VIO two-tier TLS verification harness (Priority 7).
# Runs outside Copilot in your own terminal using your dedicated OmniRoute client key.
# Sends two non-financial random hex JSON challenges (Fast + Deep tiers on vio/Default)
# through the hardened TLS relay (scripts/omniroute-inference-tls.cjs).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export R2P_TAG="${R2P_TAG:-upstox-ready-029dcd1-06}"
export OMNIROUTE_RUNTIME_NETWORK="${OMNIROUTE_RUNTIME_NETWORK:-agentic-d3_omniroute_private}"
export READER_MODEL="${READER_MODEL:-vio/Default}"
export READER_DEEP_MODEL="${READER_DEEP_MODEL:-vio/Default}"
export OMNIROUTE_READER_MODEL="${OMNIROUTE_READER_MODEL:-$READER_MODEL}"
export OMNIROUTE_DEEP_MODEL="${OMNIROUTE_DEEP_MODEL:-$READER_DEEP_MODEL}"
export OMNIROUTE_SHARED_MODEL="${OMNIROUTE_SHARED_MODEL:-$READER_MODEL}"
UPSTREAM_ORIGIN="${OMNIROUTE_UPSTREAM_ORIGIN:-http://agentic-d3-omniroute-1:20128}"
SOURCE_KEY_FILE="${OMNIROUTE_READER_FILE:-$ROOT/.secrets/omniroute_reader_key}"

if [[ ! -s "$SOURCE_KEY_FILE" ]]; then
  echo "Error: Dedicated OmniRoute client key file not found or empty at $SOURCE_KEY_FILE" >&2
  echo "Save your OmniRoute client API key (from http://127.0.0.1:20128) to $SOURCE_KEY_FILE (chmod 600)." >&2
  exit 1
fi

STAGE_DIR="$(mktemp -d /tmp/omniroute-owner-stage.XXXXXXXX)"
chmod 0711 "$STAGE_DIR"
RELAY_CONTAINER="lab-omniroute-tls-relay-$$"

cleanup() {
  docker stop "$RELAY_CONTAINER" >/dev/null 2>&1 || true
  docker run --rm --network none --pull never --user 0:0 -v "$STAGE_DIR:/stage" \
    --entrypoint rm "agentic-trading-lab-worker:${R2P_TAG}" -rf /stage/reader_key >/dev/null 2>&1 || true
  rm -rf "$STAGE_DIR" >/dev/null 2>&1 || true
}
trap cleanup EXIT

openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -subj "/CN=omniroute-runtime" \
  -addext "subjectAltName=DNS:omniroute-runtime" \
  -keyout "$STAGE_DIR/gateway.key" -out "$STAGE_DIR/gateway.crt" >/dev/null 2>&1
chmod 0644 "$STAGE_DIR/gateway.crt" "$STAGE_DIR/gateway.key"

docker run --rm --network none --pull never --user 0:0 \
  -v "$SOURCE_KEY_FILE:/in:ro" \
  -v "$STAGE_DIR:/stage" \
  --entrypoint sh "agentic-trading-lab-worker:${R2P_TAG}" -ec \
  'cp /in /stage/reader_key && chown 10001:10001 /stage/reader_key && chmod 0400 /stage/reader_key'

echo "[1/2] Starting hardened OmniRoute TLS inference relay on ${OMNIROUTE_RUNTIME_NETWORK}..."
docker run -d --rm --pull never --name "$RELAY_CONTAINER" \
  --network "$OMNIROUTE_RUNTIME_NETWORK" \
  --network-alias omniroute-runtime \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  -e OMNIROUTE_UPSTREAM="$UPSTREAM_ORIGIN" \
  -e OMNIROUTE_TLS_CERT=/opt/check/gateway.crt \
  -e OMNIROUTE_TLS_KEY=/opt/check/gateway.key \
  -e PORT=20128 \
  -v "$ROOT/scripts/omniroute-inference-tls.cjs:/opt/check/relay.cjs:ro" \
  -v "$STAGE_DIR/gateway.crt:/opt/check/gateway.crt:ro" \
  -v "$STAGE_DIR/gateway.key:/opt/check/gateway.key:ro" \
  --entrypoint node nodered/node-red:5.0.11-24 /opt/check/relay.cjs >/dev/null

export OMNIROUTE_READER_FILE="$STAGE_DIR/reader_key"
export OMNIROUTE_CA_FILE="$STAGE_DIR/gateway.crt"

echo "[2/2] Probing Fast (${READER_MODEL}) and Deep (${READER_DEEP_MODEL}) tiers via compose.omniroute-probe.yaml..."
docker compose --env-file /dev/null -f compose.omniroute-probe.yaml \
  --profile inference-check run --rm \
  -e OMNIROUTE_PROBE_APPROVED=yes \
  inference-check omniroute-check --probe
