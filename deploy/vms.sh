#!/usr/bin/env bash
# Vytvorí 3 VM (Lima, Ubuntu + Docker) a spojí ich do Docker Swarmu.
#   deploy/vms.sh          vytvorí/spustí VM dsd-a, dsd-b, dsd-c a swarm
#   deploy/vms.sh stop     zastaví VM
# Požiadavky: macOS + `brew install lima`.
set -euo pipefail
VMS=(a b c)

if [[ "${1:-}" == stop ]]; then
  for n in "${VMS[@]}"; do limactl stop "dsd-$n" || true; done
  exit 0
fi

for n in "${VMS[@]}"; do
  if limactl list -q | grep -qx "dsd-$n"; then
    limactl start "dsd-$n" 2>/dev/null || true
  else
    # docker-rootful: Swarm overlay sieť v rootless Dockeri nefunguje
    # lima:user-v2: VM sa navzájom vidia na spoločnej sieti 192.168.104.0/24
    # Dozzle (port 19999) beží na každej VM, ale port na Mac smie forwardovať len jedna VM.
    # Necháme to na dsd-a, inak by pri páde VM, ktorá port "vyhrala", zmizli aj logy.
    extra=()
    # guestIP 0.0.0.0: Dozzle počúva na všetkých adresách (bez toho by pravidlo platilo len pre 127.0.0.1)
    [[ "$n" != a ]] && extra=(--set '.portForwards += [{"guestPort":19999,"guestIP":"0.0.0.0","ignore":true}]')
    limactl start --name "dsd-$n" --tty=false --network=lima:user-v2 \
      --cpus 2 --memory 2 --disk 15 "${extra[@]}" template:docker-rootful
  fi
done

ip_of() { limactl shell "dsd-$1" -- ip -4 -o addr show eth0 | awk '{print $4}' | cut -d/ -f1; }
A_IP=$(ip_of a)

# Swarm: dsd-a je manager, dsd-b a dsd-c sú workery
if ! limactl shell dsd-a -- sudo docker info --format '{{.Swarm.LocalNodeState}}' | grep -q active; then
  limactl shell dsd-a -- sudo docker swarm init --advertise-addr "$A_IP"
fi
TOKEN=$(limactl shell dsd-a -- sudo docker swarm join-token -q worker)
for n in b c; do
  if ! limactl shell "dsd-$n" -- sudo docker info --format '{{.Swarm.LocalNodeState}}' | grep -q active; then
    limactl shell "dsd-$n" -- sudo docker swarm join --token "$TOKEN" "$A_IP:2377"
  fi
done

# Label dsd=a|b|c určuje, na ktorej VM beží ktorý uzol (placement constraint v stack.yml)
for n in "${VMS[@]}"; do
  host=$(limactl shell "dsd-$n" -- hostname)
  limactl shell dsd-a -- sudo docker node update --label-add "dsd=$n" "$host" >/dev/null
done
limactl shell dsd-a -- sudo docker node ls
