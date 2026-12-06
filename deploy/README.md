# Nasadenie na 3 VM (Docker Swarm + overlay sieť)

Plné hodnotenie variantu 2 vyžaduje viac Docker hostiteľov. Každý uzol (A, B, C) beží na vlastnej VM,
kontajnery spolu hovoria cez **overlay sieť** `cluster` (VXLAN tunel medzi VM, Docker Swarm).

| VM | IP (lima:user-v2) | Uzol | UI z Macu |
|---|---|---|---|
| dsd-a (Swarm manager) | 192.168.104.1 | A | http://localhost:18001 |
| dsd-b | 192.168.104.3 | B | http://localhost:18002 |
| dsd-c | 192.168.104.4 | C | http://localhost:18003 |

Logy zo všetkých VM (Dozzle v režime swarm): http://localhost:19999

Dozzle beží na každej VM, ale port 19999 na Mac forwarduje (Lima) len `dsd-a` – na `dsd-b`/`dsd-c` je forward
vypnutý (`portForwards: guestPort 19999, guestIP 0.0.0.0, ignore`, nastavuje `vms.sh`). Inak by port "vyhrala" VM, ktorá naštartovala prvá,
a pri jej páde by zmizli aj logy. Overené: `limactl stop dsd-b` → Dozzle aj uzly A, C fungujú, po
`limactl start dsd-b` sa B sám vráti a dorovná.

## Postup

```bash
brew install lima          # raz
deploy/vms.sh              # vytvorí VM dsd-a|b|c (Ubuntu + Docker), Swarm, labely dsd=a|b|c
deploy/deploy.sh           # zostaví obraz dsd-app:<git commit> na každej VM a nasadí stack.yml
limactl shell dsd-a -- sudo docker service ls    # stĺpec IMAGE ukáže, aký kód beží (napr. dsd-app:abc1234)
```

Značka obrazu je skrátený git commit (necommitnuté zmeny pridajú `-dirty-<hash>`), takže nový kód vždy dostane novú
značku a Swarm vymení kontajnery. `stack.yml` ju číta z premennej `IMAGE_TAG` (nastaví ju `deploy.sh`).
`NODE_TOKEN` sa načíta z `.env` (viď `.env.example`). Premenné `UI_PORT_BASE=18000` a `LOGS_PORT=19999` v `stack.yml`
určujú len porty v odkazoch webového rozhrania.

## Výpadok uzla

```bash
deploy/partition-vm.sh cut b     # VM B zahadzuje overlay prevádzku (UDP 4789)
deploy/partition-vm.sh heal b    # obnovenie
```

Riadenie Swarmu (TCP 2377) beží ďalej, takže Swarm kontajnery uzla B nepreplánuje. Uzol B
pracuje lokálne (UI aj databáza), len sa nedostane k A a C. Pravidlo iptables ostáva na VM aj po reštarte
kontajnerov (`docker service update --force dsd_node-b-db dsd_node-b-worker`), takže B ostáva odpojený.

## Overené

Posledný úplný beh 2026-12-06: `scripts/demo.sh --vm --recovery` 10/10 + oba doplnky PASS, obraz `dsd-app:1bd921b`,
výstup v [docs/dokumentacia/demo-vm-vystup.txt](../docs/dokumentacia/demo-vm-vystup.txt). Staršie overenie (2026-10-24):


- replikačné testy `NODE_A_URL=http://localhost:18001 NODE_B_URL=… NODE_C_URL=… pytest tests/test_replication.py -k 'not peer_down and not already_running and not restart'`
  (ostatné testy používajú lokálny Compose),
- `scripts/demo.sh --vm` – 10 krokov PASS (krok 1 vypíše `docker node ls` a `docker stack ps`),
- `cut b` → zápis na A aj B, `POST /api/sync` na A vráti 503, B má 1 čakajúcu operáciu → `heal b` → zhodný `manifest_hash` na A, B, C,
- `docker service update --force dsd_node-b-db dsd_node-b-api` → dáta zachované (rovnaký hash).

## Zrušenie

```bash
deploy/deploy.sh down      # odstráni stack, volumes ostávajú
deploy/vms.sh stop         # zastaví VM
```
