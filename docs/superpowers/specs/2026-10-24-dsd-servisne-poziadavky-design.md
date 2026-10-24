# Návrh: Distribuovaná evidencia servisných požiadaviek (DSD, variant 2)

Dátum: 2026-10-24 · Termín obhajoby: pondelok 2026-10-26 · Tím: dvojica

## Zámer

Školský projekt z predmetu Distribuované technológie 1, **variant 2 – kontajnerizovaný distribuovaný IS**,
téma **evidencia servisných požiadaviek** (helpdesk: nahlásený problém, priorita, stav, riešiteľ).
Cieľ je **plný počet bodov (40)** podľa jednotného bodovania 1–5 a hladký priebeh jednotného testu
pri obhajobe. Riešenie má byť **jednoduché na vysvetlenie** – každá časť sa dá obhájiť jednou vetou.

## Ciele

- 3 uzly (A, B, C) z rovnakého obrazu, líšia sa len `NODE_ID` a `PEERS`.
- Každý uzol: kontajner `api` (FastAPI + webové rozhranie), kontajner `worker` (synchronizácia),
  kontajner `db` (PostgreSQL 16) s vlastným persistentným volume.
- Online replikácia (automatická každé ~2 s + manuálne tlačidlo „Synchronizovať teraz“).
- Práca počas výpadku, trvalý outbox, automatická synchronizácia po pripojení, idempotencia,
  správne spracovanie nesprávneho poradia, tombstone pri mazaní.
- Stavový panel, health checks, automatický reštart, centralizované logy, testy, skript scenára obhajoby.
- Beh na 1 počítači (Docker Compose) **a** na 3 VM (Docker Swarm + overlay sieť) – plné hodnotenie.

## Ne-ciele

- Prihlasovanie používateľov (školský projekt, nie je v zadaní). Uzly medzi sebou overuje zdieľaný token.
- React / SPA. UI je server-renderované (Jinja2) – menej kódu, ľahšie na obhajobu.
- Riešenie konfliktov súbežných úprav jedného záznamu na dvoch uzloch – nevznikajú (pravidlo vlastníka).

## Anti-ciele (zlyhanie aj keď to „funguje“)

- Kód, ktorý dvojica nevie vysvetliť (žiadne zbytočné vrstvy, ORM mágia, frameworky navyše).
- Duplicity po opakovanej synchronizácii, strata operácie po výpadku alebo reštarte.
- Demo, ktoré pri obhajobe závisí od ručného klikania v presnom poradí – scenár musí ísť skriptom.

## Stack (rozhodnutie: Claude, schválil Samuel)

- Python 3.12, FastAPI, Uvicorn, psycopg 3 (čisté SQL, žiadne ORM), Jinja2, httpx, pytest.
- PostgreSQL 16 (oficiálny obraz), schéma `schema.sql` sa aplikuje pri štarte (`CREATE TABLE IF NOT EXISTS`).
- Docker Compose (1 host), Docker Swarm stack + overlay sieť (3 VM), Dozzle na centralizované logy.

## Dátový model

```sql
tickets(
  id UUID PK,                 -- generuje uzol pri vytvorení (uuid4)
  origin_node TEXT,           -- pôvod záznamu = vlastník
  title TEXT, description TEXT,
  priority TEXT,              -- nizka | stredna | vysoka
  status TEXT,                -- nova | riesi_sa | vyriesena
  assignee TEXT,
  version INT,                -- 1 pri vytvorení, +1 pri každej zmene (mení len vlastník)
  updated_at TIMESTAMPTZ,
  deleted BOOLEAN,            -- tombstone
  checksum TEXT               -- SHA-256 z kanonického JSON polí záznamu
)
outbox(seq BIGSERIAL PK, op_id UUID UNIQUE, ticket_id UUID, op_type TEXT /*CREATE|UPDATE|DELETE*/,
       version INT, payload JSONB /*celý stav záznamu vrátane checksum*/, created_at TIMESTAMPTZ)
outbox_delivery(op_id UUID, target_node TEXT, delivered_at TIMESTAMPTZ NULL,
                attempts INT, last_error TEXT, PK(op_id, target_node))
inbox(op_id UUID PK, source_node TEXT, op_type TEXT, ticket_id UUID, applied BOOLEAN, received_at TIMESTAMPTZ)
```

## Replikácia (jadro)

1. **Lokálna zmena** (create/update/delete) = jedna DB transakcia: zmena v `tickets`, riadok v `outbox`,
   riadky v `outbox_delivery` pre každý peer. Buď všetko, alebo nič.
2. **Pravidlo vlastníka**: update/delete smie len uzol, kde `origin_node == NODE_ID`, inak HTTP 403.
   Vytvárať môže ktorýkoľvek uzol aj počas výpadku.
3. **Odoslanie (push)**: worker každé `SYNC_INTERVAL` (2 s) pre každý peer vyberie nedoručené operácie
   podľa `seq` (dávka do 100), pošle `POST /internal/replicate` s hlavičkou `X-Node-Token`.
   Pri úspechu označí potvrdené `op_id` ako doručené; pri chybe `attempts += 1`, `last_error`.
   Operácie sa nikdy nemažú pri chybe → **at-least-once**, trvalé v Postgrese na volume.
4. **Príjem**: v jednej transakcii pre každú operáciu:
   - `op_id` už v `inbox` → preskoč (idempotencia, vráti sa ako potvrdená),
   - over checksum payloadu → nesedí = odmietni operáciu (nepotvrdí sa, odosielateľ skúsi znova, zaloguje sa),
   - `SELECT ... FOR UPDATE` lokálnej verzie; ak záznam neexistuje alebo `incoming.version > local.version`
     → upsert celého stavu, inak ignoruj (staršia verzia = nesprávne poradie),
   - zapíš do `inbox` (aj ak bola ignorovaná ako staršia, `applied=false`).
   Odpoveď: zoznam potvrdených `op_id`.
5. **Manuálna synchronizácia** `POST /api/sync`: okamžite spustí push na všetky peery a vráti výsledok
   per peer. Ak je peer nedostupný a sú preň čakajúce operácie → HTTP 503 so správou,
   operácie ostávajú v outboxe (**bezpečné zlyhanie** – krok scenára obhajoby).
6. Súbežnosť workera a `/api/sync` rieši `pg_advisory_lock` (a aj bez neho by idempotencia zabránila duplicitám).
7. Keďže každý uzol posiela svoje operácie všetkým priamo a opakuje do potvrdenia, po obnovení spojenia
   dostane B všetko, čo zmeškal, a ostatní dostanú všetko z B → **úplná synchronizácia**.

## Integrita a overenie zhody

- `checksum` = SHA-256 z kanonického JSON (zoradené kľúče) polí `id, origin_node, title, description,
  priority, status, assignee, version, deleted, updated_at`.
- **Manifest** `GET /api/manifest`: počet záznamov (aktívne / tombstone), zoznam `id, origin_node, version,
  deleted, checksum` zoradený podľa `id`, a `manifest_hash` = SHA-256 celého zoznamu.
  Zhodné uzly majú zhodný `manifest_hash`.

## Rozhranie

- Web: `/` zoznam + formulár novej požiadavky, `/tickets/{id}` detail/úprava/zmazanie, `/status` stavový panel
  (všetky 3 uzly: online/offline, počty, čakajúce operácie per peer, posledná chyba, manifest_hash, zhoda áno/nie,
  tlačidlo „Synchronizovať teraz“). Každý uzol má viditeľne svoje `NODE_ID` a farbu.
- API: `GET/POST /api/tickets`, `GET/PUT/DELETE /api/tickets/{id}`, `GET /api/manifest`, `GET /api/status`,
  `POST /api/sync`, `GET /health` (DB dostupná), `POST /internal/replicate`.

## Nasadenie

- `docker-compose.yml`: 3 uzly × (api, worker, db) + Dozzle; volumes `db_a`, `db_b`, `db_c`;
  sieť `cluster` (medziuzlová) + interná sieť každého uzla; healthchecks (db: `pg_isready`, api: `/health`),
  `restart: unless-stopped`, `depends_on: condition: service_healthy`. Porty: A 8001, B 8002, C 8003, Dozzle 8080.
- Výpadok na 1 hoste: `docker network disconnect` api+worker uzla B zo siete `cluster`; UI uzla B ostáva
  dostupné (overené spike-om 2026-10-24 na Docker 29.4: publikovaný port cez internú sieť funguje,
  medziuzlová komunikácia je odrezaná, po `network connect` sa obnoví).
- 3 VM (Lima alebo Multipass): Docker Swarm, overlay sieť, stack s placement constraints (uzol X na VM X),
  skript `deploy/deploy.sh` (automatické nasadenie). Výpadok = firewall na VM B (blokovanie overlay prevádzky).

## Testy a demo

- `pytest`: checksum/manifest (čisté funkcie), integračné testy proti bežiacemu clusteru: replikácia,
  idempotencia (rovnaká operácia 2×), nesprávne poradie (v2 pred v1), tombstone, pravidlo vlastníka (403),
  zlý token (401), zlý checksum (odmietnutie).
- `scripts/demo.sh`: celý jednotný test obhajoby krok za krokom s pauzami a farebným výpisom PASS/FAIL.

## Dokumentácia

- `README.md` (SK): architektúra s diagramom, dátový model, replikácia, **tabuľka mapovania na bodovanie**,
  spustenie, scenár obhajoby.
- `docs/obhajoba.md`: ťahák pre dvojicu – čo povedať pri každom kroku, otázky a odpovede.

## Ponechané na builderovi

Rozdelenie kódu do modulov, vzhľad UI (jednoduchý, čistý, 3 farby uzlov), formát logov (JSON na stdout),
presné časovanie retry (rozumný backoff do ~10 s).
