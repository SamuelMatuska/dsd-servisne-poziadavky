#!/usr/bin/env bash
# Výpadok uzla pri nasadení na 3 VM: na VM uzla zahodíme VXLAN prevádzku overlay siete (UDP 4789).
# Kontajnery uzla sa tak nedostanú k ostatným uzlom (a naopak), ale:
#   - riadenie Swarmu (TCP 2377) beží ďalej, takže Swarm uzol nepreplánuje,
#   - UI uzla (publikovaný port na VM) a jeho databáza fungujú – uzol pracuje lokálne.
#   deploy/partition-vm.sh cut  <a|b|c>
#   deploy/partition-vm.sh heal <a|b|c>
set -euo pipefail
action="${1:-}"; node="${2:-}"
if [[ ! "$action" =~ ^(cut|heal)$ || ! "$node" =~ ^[abc]$ ]]; then
  echo "Použitie: $0 cut|heal <a|b|c>" >&2; exit 1
fi
vm="dsd-$node"
rules=("INPUT -p udp --dport 4789 -j DROP" "OUTPUT -p udp --dport 4789 -j DROP")
for r in "${rules[@]}"; do
  if [[ "$action" == cut ]]; then
    limactl shell "$vm" -- sudo iptables -C $r 2>/dev/null || limactl shell "$vm" -- sudo iptables -I $r
  else
    while limactl shell "$vm" -- sudo iptables -C $r 2>/dev/null; do limactl shell "$vm" -- sudo iptables -D $r; done
  fi
done
echo "$action: $vm (overlay UDP 4789)"
