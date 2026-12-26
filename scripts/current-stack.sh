#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
project=lab-current-research
file="$(pwd -P)/compose.current.yaml"
action=${1-status}
fail() { echo "$1" >&2; exit 1; }
usage() { fail 'Usage: scripts/current-stack.sh [config|start|status|stop]'; }
(( $# <= 1 )) || usage
case "$action" in
    config|start|stop|status) ;;
    *) usage ;;
esac

unset COMPOSE_ENV_FILES COMPOSE_PROFILES COMPOSE_COMPATIBILITY
export COMPOSE_DISABLE_ENV_FILE=1 COMPOSE_REMOVE_ORPHANS=0
compose() { docker compose --env-file /dev/null -p "$project" -f "$file" "$@"; }
if [[ $action == config || $action == start ]]; then
    [[ ${R2P_TAG-} =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$ && $R2P_TAG != latest ]] ||
        fail 'Set R2P_TAG to an explicit local candidate tag.'
    compose config --quiet >/dev/null 2>&1 || fail 'Check Compose and required owner inputs.'
    if [[ $action == config ]]; then exit 0; fi
    hashes=$(compose config --hash '*' 2>/dev/null) || fail 'Cannot check service definitions.'
fi

# Status and stop must work even after the owner unsets the startup inputs.
declare -A ids=() states=()
collision() { fail 'Refusing a foreign or mismatched current research resource.'; }
containers=$(docker ps -a --no-trunc --format '{{.ID}} {{.Names}} {{.Label "com.docker.compose.project"}}' 2>/dev/null) ||
    fail 'Cannot list containers.'
while read -r id name owner; do
    [[ $owner == "$project" || $name == "$project"-* || $name == "$project"_* ]] || continue
    [[ $owner == "$project" ]] || collision
    metadata=$(docker container inspect --format \
        '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{index .Config.Labels "com.docker.compose.config-hash"}} {{index .Config.Labels "com.docker.compose.project.config_files"}}' \
        "$id" 2>/dev/null) || collision
    read -r service state hash source_file <<<"$metadata"
    case "$service" in research-db|api|node-red) ;; *) collision ;; esac
    [[ $name == "$project-$service-1" && $source_file == "$file" ]] || collision
    if [[ $action == start ]]; then
        grep -Fxq "$service $hash" <<<"$hashes" || collision
    fi
    ids[$service]=$id
    states[$service]=$state
done <<<"$containers"

check_users() {
    local id
    for id in "$@"; do
        [[ $id == "${ids[research-db]-}" || $id == "${ids[api]-}" || $id == "${ids[node-red]-}" ]] || collision
    done
}

if [[ $action == start ]]; then
    networks=$(docker network ls --format '{{.Name}}' 2>/dev/null) ||
        fail 'Cannot list networks.'
    while read -r network; do
        [[ $network == "$project"_* ]] || continue
        properties=$(docker network inspect --format '{{index .Labels "com.docker.compose.project"}} {{.Internal}} {{range $id, $_ := .Containers}}{{$id}} {{end}}' "$network" 2>/dev/null) || collision
        read -r owner internal members <<<"$properties"
        [[ $owner == "$project" && $internal == true ]] || collision
        check_users $members
    done <<<"$networks"
    volumes=$(docker volume ls -q 2>/dev/null) || fail 'Cannot list volumes.'
    for volume in "$project-data" "${project}_"{research_socket,operator_auth,viewer_auth}; do
        if ! grep -Fxq "$volume" <<<"$volumes"; then
            [[ $volume != "$project-data" ]] || fail 'Missing owner-initialized data volume.'
            continue
        fi
        properties=$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}} {{.Driver}} {{index .Labels "com.docker.compose.volume"}} {{if .Options}}{{index .Options "type"}}{{end}}' "$volume" 2>/dev/null) || collision
        read -r owner driver key kind <<<"$properties"
        [[ $owner == "$project" && $driver == local ]] || collision
        if [[ $volume != "$project-data" ]]; then
            [[ $key == "${volume#*_}" && $kind == tmpfs ]] || collision
        fi
        users=$(docker ps -a --no-trunc -q --filter "volume=$volume" 2>/dev/null) || collision
        check_users $users
    done
    compose up --wait --wait-timeout 120 --no-build --pull never --no-recreate research-db api node-red >/dev/null 2>&1 ||
        fail 'Start failed or services did not become healthy. Check status and local images.'
    echo 'Services healthy. Run status separately to check local research readiness.'
    exit 0
fi

healthy=true
for service in node-red api research-db; do
    if [[ $action == status ]]; then
        health=unavailable
        if [[ ${states[$service]-} == running ]]; then
            health=$(docker container inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}unavailable{{end}}' "${ids[$service]}") ||
                fail 'Cannot inspect service health.'
        fi
        [[ $health == healthy ]] || healthy=false
        echo "$service: ${states[$service]-absent} ($health)"
    elif [[ -n ${ids[$service]-} ]]; then
        docker stop "${ids[$service]}" >/dev/null 2>&1 || fail "Cannot stop $service."
    fi
done
if [[ $action == stop ]]; then exit 0; fi

# Probe only the verified worker, not an unrelated process on a host port.
if [[ ${states[api]-} != running ]]; then
    printf '%s: unavailable\n' /health /ready
    exit 1
fi
docker exec -i "${ids[api]}" python -I -B - 2>/dev/null <<'PY'
import http.client
import json

ok = True
for path in ("/health", "/ready"):
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        print(f"{path}: HTTP {response.status}")
        data = json.loads(response.read(16384))
        ok &= response.status == 200 and data.get("live_orders_enabled") is False
        if path == "/health":
            ok &= data.get("status") == "alive" and data.get("mode") == "current-research"
        else:
            for key in ("storage", "session_grants", "bank", "reader_configuration", "credential_mounts"):
                passed = data.get("checks", {}).get(key) is True
                print(f"  {key}: {passed}")
                ok &= passed
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        print(f"{path}: unavailable or invalid")
        ok = False
    finally:
        conn.close()
raise SystemExit(0 if ok else 1)
PY
[[ $healthy == true ]]
