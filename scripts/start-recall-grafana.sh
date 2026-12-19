#!/usr/bin/env bash
# Owner-run only: initialize Grafana without passing a password in arguments or environment.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 1 || ! $1 =~ ^[1-9][0-9]{3,4}$ ]] || (( $1 < 1024 || $1 > 65535 )); then
  echo "Usage: bash scripts/start-recall-grafana.sh <free-loopback-port> (check both Windows and WSL)" >&2
  exit 2
fi
export RECALL_GID
RECALL_GID=$(id -g)
export RECALL_GRAFANA_PORT="$1"
stack=(docker compose --env-file /dev/null -p lab-market-recall
  -f compose.connected-market.yaml -f compose.market-memory.yaml
  -f compose.market-recall.yaml -f compose.recall-monitoring.yaml)
"${stack[@]}" config --quiet
existing=$("${stack[@]}" ps -a --format '{{.Ports}}' grafana)
if [[ -n $existing && $existing != "127.0.0.1:$1->3000/tcp" ]]; then
  echo "Existing Grafana mapping differs from the requested port. No changes made." >&2
  exit 1
fi
if [[ $("${stack[@]}" ps --format '{{.Health}}' prometheus) != healthy ]]; then
  echo "Start the recall project and verify Prometheus first." >&2
  exit 1
fi

umask 077
file=.secrets/recall_grafana_password
if [[ -L .secrets || -L $file ]]; then
  echo "Refusing a symlinked secret path." >&2
  exit 1
fi
if [[ ! -e $file ]]; then
  if [[ ! -t 0 || -n $(docker volume ls -q --filter name='^lab-market-recall_recall_grafana$') ]]; then
    echo "First start needs a terminal and a fresh Grafana volume. Do not reset an existing password." >&2
    exit 1
  fi
  mkdir -p .secrets
  read -r -s -p 'New local Grafana password (12+ characters): ' password
  printf '\n'
  read -r -s -p 'Confirm: ' confirmation
  printf '\n'
  if [[ ${#password} -lt 12 || $password != "$confirmation" ]]; then
    echo "Password too short or mismatch. Nothing saved." >&2
    exit 1
  fi
  (set -o noclobber; printf '%s' "$password" > "$file")
  unset password confirmation
  chmod 640 "$file"
fi
if [[ ! -f $file || ! -s $file || ! -O $file || $(stat -c '%a:%g' "$file") != "640:$RECALL_GID" ]]; then
  echo "Expected a nonempty, owner-controlled Grafana password file (mode 640, private primary group)." >&2
  exit 1
fi
"${stack[@]}" up --no-deps --no-build --no-recreate --pull never --wait --wait-timeout 120 grafana
actual=$("${stack[@]}" port grafana 3000)
if [[ $actual != "127.0.0.1:$1" ]]; then
  echo "Unexpected Grafana mapping: $actual. Check the project before signing in." >&2
  exit 1
fi
echo "$actual"
