# Distribuovaná evidencia servisných požiadaviek

Projekt z predmetu Distribuované technológie 1, **variant 2 – kontajnerizovaný distribuovaný informačný systém**,
téma **evidencia servisných požiadaviek** (helpdesk: nahlásený problém, priorita, stav, riešiteľ).

Tri rovnocenné uzly **A, B, C** bežia z jedného obrazu a líšia sa len premennými `NODE_ID` a `PEERS`. Každý má vlastnú
databázu s vlastným volume. Zmena na ktoromkoľvek uzle sa automaticky replikuje na ostatné; keď sa uzol odpojí,
pracuje ďalej lokálne a po pripojení sa dorovná. Beží na jednom počítači (Docker Compose) aj na troch VM (Docker Swarm).

Ťahák na obhajobu (čo povedať, otázky a odpovede): [docs/obhajoba.md](docs/obhajoba.md).
Návrh a rozhodnutia: [docs/superpowers/specs/2026-10-24-dsd-servisne-poziadavky-design.md](docs/superpowers/specs/2026-10-24-dsd-servisne-poziadavky-design.md) (len v git repozitári, nie je súčasťou odovzdaného ZIP-u).

## Architektúra

Uzol = tri kontajnery z jedného obrazu: **api** (FastAPI + webové rozhranie), **worker** (posiela čakajúce operácie)
a **db** (PostgreSQL 16 s vlastným volume). Uzly medzi sebou hovoria len cez HTTP (`POST /internal/replicate`,
`POST /internal/records`, podpísané HMAC),
databázu cudzieho uzla nikdy nevidia.

```mermaid
flowchart LR
  user([Používateľ / prehliadač])
  subgraph A["Uzol A"]
    direction TB
    apiA[api :8000] --- dbA[(db_a)]
    wA[worker] --- dbA
  end
  subgraph B["Uzol B"]
    direction TB
    apiB[api :8000] --- dbB[(db_b)]
    wB[worker] --- dbB
  end
  subgraph C["Uzol C"]
    direction TB
    apiC[api :8000] --- dbC[(db_c)]
    wC[worker] --- dbC
  end
  user --> apiA & apiB & apiC
  wA == "POST /internal/replicate" ==> apiB & apiC
  wB == "POST /internal/replicate" ==> apiA & apiC
  wC == "POST /internal/replicate" ==> apiA & apiB
  dozzle[Dozzle: logy všetkých kontajnerov] -.-> A & B & C
```

Siete: **`cluster`** je medziuzlová sieť (v Compose bridge, na VM *overlay*), **`net_a|b|c`** je interná sieť uzla
(api, worker, db). Databáza je len v internej sieti svojho uzla, takže ju z iných uzlov nikto nedosiahne.

### Priebeh jednej replikovanej zmeny (vrátane opakovania)

```mermaid
sequenceDiagram
  participant U as Používateľ
  participant A as api A
  participant DA as db A
  participant W as worker A
  participant B as api B (+ db B)
  U->>A: POST /api/tickets
  A->>DA: 1 transakcia: tickets + outbox + outbox_delivery (B, C)
  A-->>U: 201 (hneď, bez čakania na ostatné)
  loop každé ~2 s
    W->>DA: nedoručené operácie pre B (podľa seq)
    W-xB: POST /internal/replicate (B je odpojený)
    W->>DA: attempts + 1, last_error (operácia ostáva)
  end
  Note over W,B: spojenie sa obnoví
  W->>B: POST /internal/replicate (op_id, payload, checksum)
  B->>B: overí checksum, inbox (op_id už je?), verzia novšia?
  B->>B: upsert záznamu + zápis do inbox (jedna transakcia)
  B-->>W: acked: [op_id]
  W->>DA: delivered_at = now()
  Note over W,B: ak potvrdenie zlyhá, worker pošle op_id znova a B ho vďaka inboxu ignoruje
```

## Dátový model

Súbor [app/schema.sql](app/schema.sql), vzniká pri štarte (`CREATE TABLE IF NOT EXISTS`).

| Tabuľka | Účel | Kľúčové stĺpce |
|---|---|---|
| `tickets` | servisné požiadavky | `id` (UUID, vzniká na uzle), `origin_node` (vlastník), `title`, `description`, `priority`, `status`, `assignee`, `version`, `deleted` (tombstone), `checksum` |
| `outbox` | odchádzajúce operácie (CREATE/UPDATE/DELETE) | `seq` (poradie), `op_id` (UUID operácie), `ticket_id`, `version`, `payload` (celý stav záznamu) |
| `outbox_delivery` | stav doručenia každej operácie ku každému peerovi | `op_id`, `target_node`, `delivered_at` (NULL = čaká), `attempts`, `last_error` |
| `inbox` | spracované prijaté operácie | `op_id` (PK), `source_node`, `applied` (false = staršia verzia, ignorovaná) |

## Ako funguje replikácia

Kód: [app/tickets.py](app/tickets.py) (zápis), [app/replication.py](app/replication.py) (odoslanie a príjem),
[app/worker.py](app/worker.py) (cyklus na pozadí).

1. **Lokálna zmena = jedna transakcia**: záznam v `tickets` + riadok v `outbox` + riadky v `outbox_delivery` pre každého
   peera. Buď sa uloží všetko, alebo nič, takže operácia sa nestratí.
2. **Pravidlo vlastníka**: meniť alebo mazať záznam smie len uzol, kde vznikol (`origin_node`), inak HTTP 403. Vytvárať
   môže ktorýkoľvek uzol aj počas výpadku. Preto nevznikajú konflikty súbežných úprav.
3. **Odoslanie**: worker každé 2 s pošle peerom nedoručené operácie podľa `seq` (dávky po 100). Požiadavka je **podpísaná HMAC-SHA256** kľúčom `NODE_TOKEN` (hlavičky `X-Node-Id`, `X-Timestamp`, `X-Signature` nad surovým telom; okno ±300 s), samotný token sa po sieti neposiela ([app/nodeauth.py](app/nodeauth.py)).
   Pri chybe operáciu **nemaže**, len zvýši `attempts` (opakovanie s backoffom do 10 s). Doručenie je teda *at-least-once*.
4. **Príjem** (jedna transakcia na operáciu): už známe `op_id` v `inbox` sa preskočí (idempotencia); nesedí checksum alebo
   pôvod (`source_node` ≠ `origin_node` v zázname, alebo by operácia zmenila pôvod už uloženého záznamu) = odmietnutie
   bez potvrdenia; záznam sa prepíše len ak je prichádzajúca `version` vyššia (staršia = nesprávne poradie, ignoruje sa);
   nakoniec zápis do `inbox` a potvrdenie `op_id`. Kontrola pôvodu je kontrola konzistencie, **nie autentifikácia**
   (kľúč je zdieľaný). Navyše `source_node` operácie musí sedieť s podpísaným `X-Node-Id`.
5. **Manuálna synchronizácia** `POST /api/sync`: okamžite pošle všetko všetkým peerom. Nedostupný peer = HTTP **503**
   (operácie ostávajú v outboxe); platí to aj vtedy, keď pre neho nič nečaká (sync vtedy overí aspoň jeho `/health`
   a nehlási falošný úspech). Ak synchronizácia práve beží = **409**.
6. **Mazanie = tombstone**: `deleted = true` a `version + 1`, replikuje sa ako každá iná zmena.
7. **Anti-entropy** ([app/antientropy.py](app/antientropy.py)): worker pri štarte a potom každých 15 s (`ANTI_ENTROPY_INTERVAL`) porovná svoj `manifest_hash` s každým peerom; pri rozdiele stiahne cez `POST /internal/records` záznamy, ktoré mu chýbajú alebo má staršie (rovnaké pravidlá: checksum, nemenný pôvod, len vyššia verzia). Takto sa doplní aj uzol s úplne novou prázdnou databázou. Robí to aj `POST /api/sync` (pole `pulled` v odpovedi).

**Integrita a overenie zhody** ([app/integrity.py](app/integrity.py)): `checksum` = SHA-256 z kanonického JSON polí záznamu.
`GET /api/manifest` vráti počty (aktívne/zmazané), zoznam `id, origin_node, version, deleted, checksum` zoradený podľa `id`
a `manifest_hash` (SHA-256 celého zoznamu). Zhodné uzly majú zhodný `manifest_hash`. Checksum v manifeste sa **prepočíta**
z polí záznamu (nie z uloženého stĺpca): ak niekto zmení riadok priamo v databáze, jeho ID sa objaví v `checksum_errors`
(stavový panel ukáže počet červeno) a `manifest_hash` takého uzla sa líši od ostatných.

## Spustenie

### Lokálne (Docker Compose, 1 počítač)

```bash
cp .env.example .env                # raz; v .env zmeň NODE_TOKEN (zdieľané tajomstvo uzlov), .env sa necommituje
docker compose up -d --build        # postaví obraz a spustí A, B, C + Dozzle
docker compose ps                   # api, worker a db majú byť (healthy); Dozzle healthcheck nemá
```

| Čo | Adresa |
|---|---|
| Uzol A / B / C (webové UI aj API) | http://localhost:8001 / http://localhost:8002 / http://localhost:8003 |
| Stavový panel (všetky 3 uzly) | http://localhost:8001/status (rovnaký je na každom uzle) |
| Centralizované logy (Dozzle) | http://localhost:9999 (len z tohto počítača, port je viazaný na 127.0.0.1) |

Zastavenie: `docker compose down` (dáta ostávajú vo volumes), `docker compose down -v` zmaže aj dáta.
Výpadok uzla: `scripts/partition.sh cut b` a `scripts/partition.sh heal b`.

### Na 3 virtuálnych strojoch (Lima + Docker Swarm + overlay sieť)

```bash
brew install lima                   # raz
deploy/vms.sh                       # VM dsd-a|b|c (Ubuntu + Docker) a Swarm
deploy/deploy.sh                    # build obrazu dsd-app:<git commit> na každej VM + docker stack deploy
```

UI uzlov http://localhost:18001 / 18002 / 18003, stavový panel http://localhost:18001/status, Dozzle (logy zo všetkých VM)
http://localhost:19999. Výpadok uzla: `deploy/partition-vm.sh cut b` / `heal b`. Podrobnosti: [deploy/README.md](deploy/README.md).

## Testy

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt     # raz
.venv/bin/python -m pytest tests                                           # 120 testov, cluster musí bežať (Compose)
```

Čisté funkcie (checksum, manifest, konfigurácia) sa testujú samostatne; ostatné testy idú proti bežiacim uzlom:
replikácia, idempotencia (rovnaká dávka 2×), nesprávne poradie, tombstone, pravidlo vlastníka (403), zlý podpis (401),
zlý checksum a nesúhlasný pôvod, bezpečné zlyhanie `/api/sync` (503), prežitie reštartu databázy, webové UI. Testy
čítajú `NODE_TOKEN` z prostredia alebo z `.env`. Proti VM ide len replikačná časť, ktorá nepotrebuje Docker na tomto
počítači: `NODE_A_URL=http://localhost:18001 NODE_B_URL=http://localhost:18002 NODE_C_URL=http://localhost:18003
.venv/bin/python -m pytest tests/test_replication.py -k 'not peer_down and not already_running and not restart'`
(ostatné testy odpájajú uzol cez `scripts/partition.sh` a reštartujú kontajnery cez lokálny Compose).

## Demo (jednotný test obhajoby)

```bash
scripts/demo.sh            # lokálne (Compose)
scripts/demo.sh --vm       # na 3 VM
scripts/demo.sh --pause    # čaká na Enter pred každým krokom (obhajoba); dá sa spojiť s --vm
scripts/demo.sh --recovery # po 10 krokoch navyše zabije api a worker uzla B a čaká, kým sa obnovia, a spustí aj --resync
scripts/demo.sh --resync   # doplnok: zmaže databázu uzla B aj s volume a čaká, kým sa B sám doplní (anti-entropy)
```

Vyžaduje `curl` a `jq`. Skript prejde 10 krokov v poradí zo zadania a pri každej kontrole vypíše PASS/FAIL; pri chybe
skončí s kódom 1. Dáta nemaže, a ak by skončil uprostred výpadku, uzol B znova pripojí.

| # | Krok zo zadania | Čo skript robí |
|---|---|---|
| 1 | Spustí uzly A, B, C | `docker compose up -d --build` (na VM čaká na `/health` a vypíše `docker node ls` a `docker stack ps` ako dôkaz 3 hostiteľov) |
| 2 | Údaj na A, replikácia | `POST /api/tickets` na A (záznamy T1 a T0), čaká kým sú na B aj C |
| 3 | Odpojí B | `scripts/partition.sh cut b` (VM: `deploy/partition-vm.sh`) |
| 4 | Rozdielne údaje na A aj B | A: nový záznam, úprava T1 (v2), zmazanie T0 (tombstone v2); B: nový záznam a `PUT` cudzieho T1 vráti 403 (pravidlo vlastníka) |
| 5 | Sync počas výpadku zlyhá | `POST /api/sync` vráti 503, outbox ostáva plný; reštart `db` a `worker` uzla B (B ostáva odpojený): počet čakajúcich operácií je pred aj po rovnaký a `GET /api/tickets` na B hneď vráti 200 |
| 6 | Obnoví spojenie | `heal b`, čaká na `peers.B.online == true` na A |
| 7 | Doplnenie chýbajúcich operácií | čaká na zhodu `manifest_hash`, kontroluje záznamy, tombstone T0 (404 + `deleted: true`, verzia 2 na všetkých uzloch) aj prázdny outbox |
| 8 | Opakovaná sync | simulácia stratenej potvrdenky (v outboxe A sa zruší `delivered_at` u operácií T0–T2), 2× `POST /api/sync` na každom uzle: A pošle operácie znova, B a C ich podľa inboxu len potvrdia (inbox sa nezväčší), počty a hash sa nezmenia |
| 9 | Porovná manifesty | tabuľka: počty, `manifest_hash`, ID a verzie, zhoda checksumov, `checksum_errors` prázdne |
| 10 | Reštart uzla | reštart api+db+worker uzla B, rovnaký hash po štarte |

## Mapovanie na bodovanie (kde to je v kóde a ako to ukázať)

### Jednotné bodovanie úlohy 1–5

| Oblasť | Body | Kde v projekte | Ako ukázať |
|---|---|---|---|
| Funkčná aplikácia a vhodný dátový model | 3 | [app/main.py](app/main.py) (REST API), [app/web.py](app/web.py) + [app/templates/](app/templates) (UI), [app/tickets.py](app/tickets.py), [app/schema.sql](app/schema.sql) | UI `http://localhost:8001`; demo krok 2 |
| Tri uzly s vlastnou perzistenciou | 5 | [docker-compose.yml](docker-compose.yml): `node-a|b|c-db` s volumes `db_a|b|c`; [deploy/stack.yml](deploy/stack.yml) | `docker compose ps`, `docker volume ls`; demo kroky 1 a 10 |
| Replikácia počas normálnej prevádzky | 7 | [app/replication.py](app/replication.py) (`push_to_peer`, `apply_ops`), [app/worker.py](app/worker.py), `POST /internal/replicate`, `POST /api/sync` | zápis na A sa objaví na B a C do ~2 s; demo krok 2 |
| Jedinečné ID, pôvod záznamu a integrita | 2 | UUID a `origin_node` v [app/tickets.py](app/tickets.py), `checksum` a manifest v [app/integrity.py](app/integrity.py), `GET /api/manifest` | demo krok 9 (hashe, verzie, checksumy) |
| Dokumentácia, nasadenie a prezentácia | 3 | tento README, [docs/obhajoba.md](docs/obhajoba.md), [scripts/demo.sh](scripts/demo.sh), [deploy/](deploy) | `scripts/demo.sh --pause` |
| **Základ spolu** | **20** | | |
| Autonómna práca počas výpadku | 4 | zápis ide vždy do lokálnej DB ([app/tickets.py](app/tickets.py)), replikácia je asynchrónna; [scripts/partition.sh](scripts/partition.sh), [deploy/partition-vm.sh](deploy/partition-vm.sh) | demo kroky 3–4 (B ďalej vytvára záznamy) |
| Trvalá evidencia neodoslaných operácií | 4 | tabuľky `outbox` a `outbox_delivery` v Postgrese na volume ([app/schema.sql](app/schema.sql)), zápis v jednej transakcii so zmenou | demo kroky 4, 5 (reštart db a workera počas výpadku, počet čakajúcich rovnaký); stavový panel ukazuje čakajúce operácie |
| Úplná synchronizácia po obnovení spojenia | 5 | opakovanie s backoffom v [app/worker.py](app/worker.py) (`next_delay`), dávky podľa `seq`, každý uzol posiela všetkým priamo + anti-entropy podľa manifestu ([app/antientropy.py](app/antientropy.py)) doplní aj uzol s novou prázdnou DB | demo kroky 6–7 (zhoda `manifest_hash`), doplnok `--resync` |
| Idempotencia, aktualizácie, mazanie a konflikty | 4 | `inbox` podľa `op_id` a kontrola `version` v `_apply_one`, tombstone v `delete_ticket`, pravidlo vlastníka (`NotOwner` → 403) | demo krok 8; testy `test_replay_same_batch_is_idempotent`, `test_out_of_order`, `test_update_foreign_ticket_forbidden` |
| Monitoring, testy, bezpečnosť a elegancia | 3 | stavový panel `/status` + `GET /api/status`, healthchecks, Dozzle, metriky `GET /metrics` (Prometheus), [tests/](tests) (120 testov), podpis HMAC medziuzlových požiadaviek s časovým oknom ([app/nodeauth.py](app/nodeauth.py)), CSRF kontrola Origin a bezpečnostné hlavičky v UI, validácia vstupov ([app/schemas.py](app/schemas.py)), overenie checksumu | `/status`, `/metrics`, `http://localhost:9999`, `pytest` |
| **Rozšírenie spolu** | **20** | | |
| **Celkom** | **40** | | |

### Variant 2: čo sa hodnotí najmä

| Oblasť | Kde v projekte | Ako ukázať |
|---|---|---|
| Kontajnerizácia | [Dockerfile](Dockerfile) (jeden obraz pre api aj worker), [docker-compose.yml](docker-compose.yml) | `docker compose ps` |
| Perzistencia | volumes `db_a|b|c`, schéma `IF NOT EXISTS` | demo krok 10 (hash po reštarte rovnaký) |
| Sieť | sieť `cluster` (medziuzlová) a `net_a|b|c` (interná); na VM overlay sieť v [deploy/stack.yml](deploy/stack.yml) | `docker network ls`; výpadok `partition.sh cut b` |
| Nasadenie | Compose (1 host), Swarm stack + [deploy/deploy.sh](deploy/deploy.sh) (3 VM), [deploy/vms.sh](deploy/vms.sh) | `deploy/deploy.sh`, `docker stack services dsd` |
| Health checks | `/health` (api), `pg_isready` (db), heartbeat súbor (worker) v compose aj stack.yml; `depends_on: service_healthy` | `docker compose ps` ukazuje `(healthy)` |
| Obnova kontajnerov | `restart: unless-stopped` (Compose), `restart_policy: any` (Swarm); worker aj api počkajú na DB v `init_schema`; worker má `init: true` (rýchle ukončenie) | Compose: `docker compose exec node-b-api python -c "import os,signal; os.kill(1, signal.SIGTERM)"` (rovnako `node-b-worker`) a `docker compose ps`; Swarm: `docker kill` kontajnera (úlohu nahradí Swarm); alebo `scripts/demo.sh --recovery` (doplnok mimo 10 krokov). Pozor: `docker kill` v Compose kontajner **neobnoví**, `unless-stopped` ho berie ako ručné zastavenie |

### Variant 2: minimálne požiadavky

| Požiadavka | Kde | Ako ukázať |
|---|---|---|
| Kontajner web aplikácie / REST API | služba `node-X-api` ([app/main.py](app/main.py)) | `curl localhost:8001/api/tickets` |
| Databázový kontajner | služba `node-X-db` (`postgres:16`) | `docker compose ps` |
| Samostatný synchronizačný worker | služba `node-X-worker` (`python -m app.worker`) | `docker compose logs node-a-worker` |
| Vlastný persistentný volume | `db_a`, `db_b`, `db_c` | `docker volume ls` |
| Docker Compose, rovnaký obraz, odlišný `NODE_ID` | `docker-compose.yml` (`NODE_ID`, `PEERS`); `NODE_ID` je povinný ([app/config.py](app/config.py)) | `docker compose config` |
| Spustenie troch uzlov z konfigurácie | `docker compose up -d`; na VM `deploy/deploy.sh` | demo krok 1 |
| Vlastná databáza pre každý uzol | `db_a`, `db_b`, `db_c` v oddelených sieťach `net_a|b|c` | demo krok 4 (B nevidí A) |
| Online replikácia (automatická aj manuálna) | worker každé 2 s; `POST /api/sync` (push + stiahnutie chýbajúcich), tlačidlo „Synchronizovať teraz“ (push) | demo krok 2, `/status` |
| Zachovanie údajov po reštarte | volumes | demo krok 10 |
| Jednoduchý stavový panel uzlov | `/status` ([app/templates/status.html](app/templates/status.html)): online/offline, počty, čakajúce operácie, posledná chyba, hash, zhoda | `http://localhost:8001/status` |

### Variant 2: rozšírené riešenie

| Požiadavka | Kde | Ako ukázať |
|---|---|---|
| Odpojenie jedného uzla od siete | [scripts/partition.sh](scripts/partition.sh) (`docker network disconnect`), na VM [deploy/partition-vm.sh](deploy/partition-vm.sh) (iptables, UDP 4789) | demo krok 3, panel ukáže B offline |
| Lokálne pokračovanie práce | UI aj API uzla fungujú bez ostatných (zápis len do lokálnej DB) | demo krok 4 |
| Trvalé uloženie neodoslaných operácií | `outbox` + `outbox_delivery` na volume | demo krok 5 (reštart db a workera počas výpadku) |
| Automatická synchronizácia po pripojení | worker so spätným odstupom, bez zásahu človeka | demo krok 7 |
| Idempotentné opakovanie operácií | `inbox` podľa `op_id` | demo krok 8 (stratená potvrdenka, opätovné doručenie), test `test_replay_same_batch_is_idempotent` |
| Health checks | viď vyššie | `docker compose ps` |
| Centralizované logovanie | Dozzle (Compose: port 9999; Swarm: global služba, port 19999) zobrazuje logy všetkých kontajnerov (worker píše JSON, api prístupový log uvicornu; v Compose rotácia 10 MB × 3) | `http://localhost:9999` |
| Automatické nasadenie | [deploy/deploy.sh](deploy/deploy.sh), `docker compose up -d` | `deploy/deploy.sh` |
| Tri VM (plné hodnotenie) | Lima VM `dsd-a|b|c`, Swarm, overlay sieť | `scripts/demo.sh --vm` |

## Štruktúra

```
app/            kód uzla (main.py API, web.py UI, tickets.py zápis, replication.py, antientropy.py, nodeauth.py HMAC,
                metrics.py, worker.py, integrity.py, db.py, schema.sql)
tests/          pytest (checksum, manifest, API, replikácia, UI)
scripts/        demo.sh (scenár obhajoby), partition.sh (výpadok uzla na 1 hoste)
deploy/         3 VM: vms.sh, deploy.sh, stack.yml, partition-vm.sh
docker-compose.yml, Dockerfile
docs/           ťahák na obhajobu, návrh a plán
```
