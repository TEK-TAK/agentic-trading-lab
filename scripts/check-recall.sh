#!/usr/bin/env bash
# Inspect the running recall project and export a verified note without submitting a scan.
set -euo pipefail
cd "$(dirname "$0")/.."
export RECALL_GID
RECALL_GID=$(id -g)
export RECALL_GRAFANA_PORT="${1:?Usage: bash scripts/check-recall.sh <WSL Grafana port> [--session YYYY-MM-DD] [--market BOTH|NSE|BSE] [--portfolio standard|issuer-cap|low-cash]}"
shift
stack=(docker compose --env-file /dev/null -p lab-market-recall
  -f compose.connected-market.yaml -f compose.market-memory.yaml
  -f compose.market-recall.yaml -f compose.recall-monitoring.yaml)
"${stack[@]}" config --quiet
for service in research-db mlflow api node-red streamlit prometheus grafana; do
  if [[ $("${stack[@]}" ps --format '{{.Health}}' "$service") != healthy ]]; then
    echo "Missing or unhealthy service: $service" >&2
    exit 1
  fi
done
if [[ $("${stack[@]}" port streamlit 8501) != 127.0.0.1:8503 ||
      $("${stack[@]}" port grafana 3000) != "127.0.0.1:$RECALL_GRAFANA_PORT" ]]; then
  echo "Unexpected dashboard binding; check the running project." >&2
  exit 1
fi
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:8503/_stcore/health
printf ' - Streamlit (WSL)\n'
curl --noproxy '*' -fsS --max-time 5 "http://127.0.0.1:$RECALL_GRAFANA_PORT/api/health" |
  python3 -c 'import json,sys
if json.load(sys.stdin).get("database") != "ok": sys.exit("Grafana storage unhealthy")
print("Grafana storage: ok (WSL)")'

"${stack[@]}" exec -T api python -B - tracking < scripts/recall_report.py
python3 - <<'PY' | while read -r panel query; do
import json
from urllib.parse import quote
with open("monitoring/recall.json", encoding="utf-8") as source:
    for panel in json.load(source)["panels"]:
        for target in panel["targets"]:
            print(panel["id"], quote(target["expr"], safe=""))
PY
  "${stack[@]}" exec -T grafana wget -q -T 5 -O - "http://prometheus:9090/api/v1/query?query=$query" </dev/null |
    python3 -c 'import json, sys
panel = sys.argv[1]
rows = json.load(sys.stdin)["data"]["result"]
if not rows or (panel == "1" and any(r["value"][1] != "1" for r in rows)):
    sys.exit(f"Panel {panel} has no samples or scrape is down")
if panel == "2" and not {"prepare", "rank", "recall"} <= {r["metric"]["stage"] for r in rows}:
    sys.exit("Missing graph steps; run a manual scan and wait for the next scrape")
print(f"Panel {panel}: {len(rows)} series reachable from Grafana")' "$panel"
done

note=$("${stack[@]}" exec -T streamlit python -B - export "$@" < scripts/recall_report.py)
if [[ $note != "---"$'\n'* ]]; then
  echo "No Markdown note returned." >&2
  exit 1
fi
umask 077
folder=$(mktemp -d ./market-export.XXXXXXXX)
printf '%s\n' "$note" > "$folder/research.md"
printf 'Verified fictional note: %s/%s/research.md\n' "$PWD" "${folder#./}"
