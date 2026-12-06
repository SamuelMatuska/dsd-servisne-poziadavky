#!/usr/bin/env bash
# Automatické nasadenie na 3 VM: zostaví rovnaký obraz dsd-app:<značka> na každej VM a nasadí stack.
#   deploy/deploy.sh          build + docker stack deploy
#   deploy/deploy.sh down     odstráni stack (dáta vo volumes ostávajú)
# Značka obrazu = skrátený git commit (+ "-dirty-<hash>" pri necommitnutých zmenách). Nový kód tak vždy dostane
# novú značku a Swarm vymení kontajnery; `docker service ls` ukazuje, ktorá verzia beží.
# Lima pripája domovský priečinok Macu do VM (len na čítanie), preto VM vidí zdrojáky na rovnakej ceste.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ "${1:-}" == down ]]; then
  limactl shell dsd-a -- sudo docker stack rm dsd
  exit 0
fi

if [[ -f .env ]]; then set -a; source .env; set +a; fi   # NODE_TOKEN (viď .env.example)

# Bez gitu (napr. rozbalený ZIP) je značka "local".
IMAGE_TAG=$(git rev-parse --short HEAD 2>/dev/null || echo local)
if git rev-parse --git-dir >/dev/null 2>&1 && [[ -n $(git status --porcelain --untracked-files=no -- app Dockerfile requirements.txt) ]]; then
  IMAGE_TAG="$IMAGE_TAG-dirty-$(git diff HEAD -- app Dockerfile requirements.txt | shasum | cut -c1-6)"
fi
echo "== obraz dsd-app:$IMAGE_TAG"

for n in a b c; do
  echo "== build obrazu na dsd-$n"
  limactl shell "dsd-$n" -- sudo docker build -q -t "dsd-app:$IMAGE_TAG" "$ROOT"
done

echo "== docker stack deploy"
limactl shell dsd-a -- sudo env IMAGE_TAG="$IMAGE_TAG" NODE_TOKEN="${NODE_TOKEN:-dev-token}" \
  docker stack deploy --detach=false -c "$ROOT/deploy/stack.yml" dsd

echo "== čakám na /health uzlov (Lima forwarduje porty VM na localhost Macu)"
for port in 18001 18002 18003; do
  for _ in $(seq 60); do
    curl -fs "http://localhost:$port/health" >/dev/null && { echo "localhost:$port OK"; break; }
    sleep 2
  done
done
