#!/usr/bin/env bash
# Simulácia výpadku uzla na jednom hoste:
#   scripts/partition.sh cut  <a|b|c>   odpojí api a worker uzla od medziuzlovej siete `cluster`
#   scripts/partition.sh heal <a|b|c>   znova ich pripojí
# Databáza a interná sieť uzla (net_X) ostávajú, takže UI uzla (publikovaný port) naďalej funguje
# a uzol prijíma lokálne zmeny; len sa nedostane k ostatným uzlom a ostatné nedosiahnu jeho.
set -euo pipefail
cd "$(dirname "$0")/.."

action="${1:-}"; node="${2:-}"
if [[ ! "$action" =~ ^(cut|heal)$ || ! "$node" =~ ^[abc]$ ]]; then
  echo "Použitie: $0 cut|heal <a|b|c>" >&2
  exit 1
fi

for role in api worker; do
  service="node-${node}-${role}"
  container=$(docker compose ps -q "$service")
  if [[ -z "$container" ]]; then echo "Služba $service nebeží" >&2; exit 1; fi
  project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$container")
  network="${project}_cluster"
  if [[ "$action" == cut ]]; then
    docker network disconnect "$network" "$container" 2>/dev/null || echo "$service už je odpojený"
    echo "odpojené: $service od $network"
  else
    # alias = názov služby, aby ho ostatné uzly našli podľa DNS mena (node-b-api)
    docker network connect --alias "$service" "$network" "$container" 2>/dev/null || echo "$service už je pripojený"
    echo "pripojené: $service k $network"
  fi
done
