#!/usr/bin/env bash
# Automatické nasadenie na 3 VM: zostaví rovnaký obraz dsd-app:1 na každej VM a nasadí stack.
#   deploy/deploy.sh          build + docker stack deploy
#   deploy/deploy.sh down     odstráni stack (dáta vo volumes ostávajú)
# Lima pripája domovský priečinok Macu do VM (len na čítanie), preto VM vidí zdrojáky na rovnakej ceste.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

if [[ "${1:-}" == down ]]; then
  limactl shell dsd-a -- sudo docker stack rm dsd
  exit 0
fi

for n in a b c; do
  echo "== build obrazu na dsd-$n"
  limactl shell "dsd-$n" -- sudo docker build -q -t dsd-app:1 "$ROOT"
done

echo "== docker stack deploy"
limactl shell dsd-a -- sudo env NODE_TOKEN="${NODE_TOKEN:-dev-token}" \
  docker stack deploy --detach=false -c "$ROOT/deploy/stack.yml" dsd

echo "== čakám na /health uzlov (Lima forwarduje porty VM na localhost Macu)"
for port in 18001 18002 18003; do
  for _ in $(seq 60); do
    curl -fs "http://localhost:$port/health" >/dev/null && { echo "localhost:$port OK"; break; }
    sleep 2
  done
done
