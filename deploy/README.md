# Nasadenie na 3 VM (Docker Swarm + overlay sieť)

Plné hodnotenie variantu 2 vyžaduje viac Docker hostiteľov. Každý uzol (A, B, C) beží na vlastnej VM,
kontajnery spolu hovoria cez **overlay sieť** `cluster` (VXLAN tunel medzi VM, Docker Swarm).

| VM | IP (lima:user-v2) | Uzol | UI z Macu |
|---|---|---|---|
| dsd-a (Swarm manager) | 192.168.104.1 | A | http://localhost:18001 |
| dsd-b | 192.168.104.3 | B | http://localhost:18002 |
| dsd-c | 192.168.104.4 | C | http://localhost:18003 |

Logy zo všetkých VM (Dozzle v režime swarm): http://localhost:19999

## Postup

```bash
brew install lima          # raz
deploy/vms.sh              # vytvorí VM dsd-a|b|c (Ubuntu + Docker), Swarm, labely dsd=a|b|c
deploy/deploy.sh           # zostaví obraz dsd-app:1 na každej VM a nasadí stack.yml
```

## Výpadok uzla

```bash
deploy/partition-vm.sh cut b     # VM B zahadzuje overlay prevádzku (UDP 4789)
deploy/partition-vm.sh heal b    # obnovenie
```

Riadenie Swarmu (TCP 2377) beží ďalej, takže Swarm kontajnery uzla B nepreplánuje. Uzol B
pracuje lokálne (UI aj databáza), len sa nedostane k A a C.

## Overené (2026-10-24)

- replikačné testy `NODE_A_URL=http://localhost:18001 NODE_B_URL=… NODE_C_URL=… pytest tests/test_replication.py` – 10 prešlo,
- `cut b` → zápis na A aj B, `POST /api/sync` na A vráti 503, B má 1 čakajúcu operáciu → `heal b` → zhodný `manifest_hash` na A, B, C,
- `docker service update --force dsd_node-b-db dsd_node-b-api` → dáta zachované (rovnaký hash).

## Zrušenie

```bash
deploy/deploy.sh down      # odstráni stack, volumes ostávajú
deploy/vms.sh stop         # zastaví VM
```
