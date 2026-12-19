#!/usr/bin/env bash
# Owner terminal only. Never overwrite a password or reinitialize an existing Grafana.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 1 || ! $1 =~ ^lab-r2p-[a-z0-9_-]+$ || ! -t 0 ]]; then
  echo "Usage from a local terminal: bash scripts/prepare-supervised-grafana.sh lab-r2p-<test-project>" >&2
  exit 2
fi
file=.secrets/supervised_grafana_password
if [[ -L .secrets || -e $file || -L $file ]]; then
  echo "Existing file or symlink. Do not reset an existing Grafana login." >&2
  exit 1
fi

# Compose may allocate an empty volume before rejecting a missing bind mount.
volume="${1}_supervised_grafana"
existing=$(docker volume ls -q --filter "name=^${volume}$")
if [[ -n $existing ]]; then
  owner=$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$volume")
  attached=$(docker ps -aq --filter "volume=$volume")
  if [[ $owner != "$1" || -n $attached ]]; then
    echo "Refusing a foreign or attached Grafana volume." >&2
    exit 1
  fi
  if ! docker run --rm --network none --pull never --read-only --cap-drop ALL \
      --security-opt no-new-privileges:true \
      --mount "type=volume,source=$volume,destination=/check,readonly,volume-nocopy" \
      --entrypoint /bin/sh grafana/grafana:13.4.0 -ec 'entries=$(ls -A /check); test -z "$entries"'; then
    echo "Could not verify an empty Grafana volume. Stop and recover the original login." >&2
    exit 1
  fi
fi

umask 077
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
if [[ $(stat -c '%a:%g' "$file") != "640:$(id -g)" ]]; then
  echo "Expected mode 640 and the owner's private primary group. Stop before startup." >&2
  exit 1
fi
echo "Local password file prepared. Start only the supervised Grafana service."
