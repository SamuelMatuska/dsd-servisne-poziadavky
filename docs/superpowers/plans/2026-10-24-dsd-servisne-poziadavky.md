# Distribuovaná evidencia servisných požiadaviek – implementačný plán

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 3-uzlový kontajnerizovaný IS (FastAPI + PostgreSQL per uzol) s replikáciou cez outbox/inbox, ktorý prejde jednotným testom obhajoby.

**Architecture:** Každý uzol = `api` + `worker` (rovnaký obraz, iný príkaz) + `db` s vlastným volume. Lokálna zmena zapíše záznam aj operáciu do outboxu v jednej transakcii; worker push-uje nedoručené operácie peerom; príjemca je idempotentný cez inbox a verzie.

**Tech Stack:** Python 3.12, FastAPI, Uvicorn, psycopg[binary,pool] 3, Jinja2, httpx, pytest; PostgreSQL 16; Docker Compose; Docker Swarm (3 VM).

**Spec:** `docs/superpowers/specs/2026-10-24-dsd-servisne-poziadavky-design.md`

## Global Constraints

- Žiadne ORM – čisté SQL cez psycopg 3, parametrizované dotazy. Kód musí byť čitateľný pre študenta (krátke funkcie, slovenské komentáre tam, kde vysvetľujú distribuovaný princíp).
- UI texty po slovensky. Identifikátory v kóde po anglicky.
- Env: `NODE_ID` (A|B|C), `PEERS` (`B=http://node-b-api:8000,C=http://node-c-api:8000`), `DATABASE_URL`, `NODE_TOKEN`, `SYNC_INTERVAL` (default `2`).
- `priority` ∈ `nizka|stredna|vysoka`; `status` ∈ `nova|riesi_sa|vyriesena`.
- Porty hosta: A `8001`, B `8002`, C `8003`, Dozzle `8080`. Kontajner api počúva na `8000`.
- Update/delete len vlastník (`origin_node == NODE_ID`) → inak HTTP 403. Zmazaný záznam (tombstone) nejde upraviť → 404.
- Replikačný endpoint vyžaduje `X-Node-Token == NODE_TOKEN` → inak 401.
- `POST /api/sync`: ak je ľubovoľný peer nedostupný a má čakajúce operácie → HTTP 503, operácie ostávajú v outboxe.
- Každý commit končí riadkom `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **DB ešte nebeží pri štarte api/workera** → proces čaká a skúša znova (nepadne do reštartovacej slučky bez správy). Pokryté `depends_on: service_healthy` + retry v `init_schema` (Task 1).
2. **Worker spadne po odoslaní, pred označením doručenia** → tá istá dávka príde znova; príjemca vráti rovnaké `ack`, žiadna duplicita (test `test_replay_same_batch_is_idempotent`, Task 2).
3. **Jeden peer timeoutuje** → push na ostatných peerov pokračuje (test `test_sync_fails_safely_when_peer_down`, Task 2 – overí, že C dostal dáta, aj keď B je dole).
4. **Úprava zmazaného záznamu / cudzieho záznamu** → 404 / 403, žiadna operácia v outboxe (testy Task 1).
5. **Operácie v nesprávnom poradí (UPDATE v2 pred CREATE v1)** → výsledok je v2, neskorší v1 sa ignoruje (test `test_out_of_order`, Task 2).

---

### Task 1: Uzol – schéma, integrita, lokálne CRUD s outboxom, kontajnery

**Files:**
- Create: `requirements.txt`, `Dockerfile`, `docker-compose.yml`, `.env.example`
- Create: `app/__init__.py`, `app/config.py`, `app/db.py`, `app/schema.sql`, `app/integrity.py`, `app/tickets.py`, `app/main.py`
- Test: `tests/test_integrity.py`, `tests/test_local_api.py`, `tests/conftest.py`

**Interfaces:**
- Produces:
  - `app/config.py`: `NODE_ID: str`, `PEERS: dict[str, str]` (meno → base URL), `DATABASE_URL: str`, `NODE_TOKEN: str`, `SYNC_INTERVAL: float`.
  - `app/db.py`: `pool` (psycopg_pool.ConnectionPool, `row_factory=dict_row`), `init_schema() -> None` (spustí `schema.sql`, retry 30× po 1 s).
  - `app/integrity.py`: `ticket_to_dict(row: dict) -> dict` (UUID → str, `updated_at` → `astimezone(UTC).isoformat(timespec="microseconds")`), `compute_checksum(t: dict) -> str` (SHA-256 hex z `json.dumps({k: t[k] for k in CHECKSUM_FIELDS}, sort_keys=True, ensure_ascii=False)`), `CHECKSUM_FIELDS = ("id","origin_node","title","description","priority","status","assignee","version","deleted","updated_at")`, `build_manifest(rows: list[dict]) -> dict` → `{"node","count_total","count_active","count_deleted","items":[{"id","origin_node","version","deleted","checksum"}] (zoradené podľa id),"manifest_hash"}` kde `manifest_hash` = SHA-256 z `"\n".join(f"{id}|{origin}|{version}|{deleted}|{checksum}")`.
  - `app/tickets.py`: `class NotFound(Exception)`, `class NotOwner(Exception)`; `list_tickets(conn, include_deleted=False) -> list[dict]`, `get_ticket(conn, ticket_id: str) -> dict`, `create_ticket(conn, data: dict) -> dict`, `update_ticket(conn, ticket_id: str, data: dict) -> dict`, `delete_ticket(conn, ticket_id: str) -> dict`. Každá zápisová funkcia v **jednej transakcii** zapíše `tickets` + `outbox` + `outbox_delivery` (riadok pre každý peer z `PEERS`) cez `_enqueue(conn, ticket: dict, op_type: str) -> str` (vráti `op_id`). Operácia v outboxe: `payload` = `ticket_to_dict` celého záznamu vrátane `checksum`.
  - `app/main.py`: FastAPI `app`; `GET /health` → `{"status":"ok","node":NODE_ID}` (503 ak DB nedostupná); `GET/POST /api/tickets`, `GET/PUT/DELETE /api/tickets/{id}` (Pydantic validácia enumov → 422); `GET /api/manifest`. Na štarte `init_schema()`.
  - `docker-compose.yml`: služby `node-a-db|api|worker` … `node-c-*` (worker zatiaľ len `command: python -m app.worker`, súbor vytvorí Task 2 – dovtedy worker službu nechaj zakomentovanú alebo pridaj až v Task 2), volumes `db_a|db_b|db_c`, siete `cluster` + `net_a|net_b|net_c`; api je v `net_X` aj `cluster`, db len v `net_X`; healthchecks (`pg_isready`, `python -c` urllib na `/health`), `restart: unless-stopped`, `depends_on: condition: service_healthy`.

Schéma presne podľa spec (sekcia Dátový model). `outbox.seq BIGSERIAL PRIMARY KEY`.

- [ ] **Step 1: Unit testy integrity** – `tests/test_integrity.py`:
  - `test_checksum_stable_and_key_order_independent`: rovnaký dict v inom poradí kľúčov → rovnaký checksum; zmena `title` → iný checksum.
  - `test_manifest_hash_equal_for_same_rows_in_any_order`: dva zoznamy s rovnakými riadkami v inom poradí → rovnaký `manifest_hash`; `count_deleted` počíta tombstony.
- [ ] **Step 2:** `python -m pytest tests/test_integrity.py -v` → FAIL (modul neexistuje).
- [ ] **Step 3:** Implementuj `app/integrity.py`, `app/config.py`.
- [ ] **Step 4:** `python -m pytest tests/test_integrity.py -v` → PASS.
- [ ] **Step 5: Integračné testy lokálneho API** – `tests/conftest.py` s fixtúrami `node_a`, `node_b`, `node_c` (httpx.Client na `http://localhost:8001|8002|8003`, env `NODE_A_URL` … prepíše). `tests/test_local_api.py`:
  - `test_create_ticket_sets_origin_version_checksum`: POST na A → 201, `origin_node=="A"`, `version==1`, `checksum` má 64 znakov, `id` je UUID.
  - `test_update_increments_version`: PUT `status="riesi_sa"` → `version==2`, checksum sa zmenil.
  - `test_delete_is_tombstone`: DELETE → 200; `GET /api/tickets` ho neobsahuje; `GET /api/manifest` má `count_deleted >= 1` a položku s `deleted: true`.
  - `test_update_foreign_ticket_forbidden`: záznam vytvorený na A, PUT na B → 403 (po Task 2 replikácii; v Task 1 označ `@pytest.mark.skip` s dôvodom a odskipuj v Task 2).
  - `test_update_deleted_ticket_404`, `test_invalid_priority_422`.
- [ ] **Step 6:** `docker compose up -d --build` a `python -m pytest tests/test_local_api.py -v` → PASS (okrem skip).
- [ ] **Step 7: Perzistencia** – `docker compose restart node-a-db node-a-api`, po healthy `GET /api/manifest` na A má rovnaký `manifest_hash` ako pred reštartom.
- [ ] **Step 8:** Commit `feat: uzol – schéma, integrita, CRUD s outboxom, compose`.

### Task 2: Replikácia – príjem, push, worker, manuálna synchronizácia, stav

**Files:**
- Create: `app/replication.py`, `app/worker.py`, `scripts/partition.sh`
- Modify: `app/main.py` (endpointy), `docker-compose.yml` (worker služby v `net_X` + `cluster`)
- Test: `tests/test_replication.py`, odskipovať `test_update_foreign_ticket_forbidden`

**Interfaces:**
- Consumes: všetko z Task 1.
- Produces:
  - `app/replication.py`: `apply_ops(conn, ops: list[dict]) -> list[str]` (vráti potvrdené `op_id`; logika presne podľa spec bod 4 – inbox, checksum, `SELECT ... FOR UPDATE`, upsert iba ak `incoming.version > local.version`, zápis do `inbox` s `applied`); op formát `{"op_id","op_type","ticket_id","version","source_node","payload"}`; `push_to_peer(peer: str, url: str) -> dict` → `{"peer","ok":bool,"sent":int,"acked":int,"pending":int,"error":str|None}` (dávka max 100 podľa `seq`, timeout 3 s, pri chybe `attempts+=1`, `last_error`); `sync_all() -> list[dict]` (pod `pg_advisory_lock(42)`, volá `push_to_peer` pre každý peer, chyba jedného neblokuje ostatných); `pending_counts(conn) -> dict[str,int]`; `node_status() -> dict` → `{"node","peers":{meno:{"url","online":bool,"pending":int,"last_error"}},"manifest_hash","count_active","count_deleted"}` (online = `GET {url}/health` s timeoutom 1 s).
  - `app/main.py`: `POST /internal/replicate` (body `{"ops":[...]}`, hlavička `X-Node-Token`, 401 pri zlom tokene) → `{"acked":[...]}`; `POST /api/sync` → 200 `{"results":[...]}` alebo 503 ak niektorý výsledok `ok==False` a `pending>0`; `GET /api/status` → `node_status()`.
  - `app/worker.py`: `main()` – nekonečná slučka `sync_all()` každých `SYNC_INTERVAL` s; pri chybe peera backoff (zdvojnásobenie do 10 s per peer); loguje JSON riadky na stdout (`{"ts","node","event","peer","sent","acked","error"}`).
  - `scripts/partition.sh cut|heal <a|b|c>`: `docker network disconnect|connect <projekt>_cluster` pre `node-X-api` a `node-X-worker` (názvy kontajnerov zisti cez `docker compose ps -q`).

- [ ] **Step 1: Testy replikácie** – `tests/test_replication.py` (pomocná `wait_until(fn, timeout=15)`):
  - `test_create_replicates_to_all`: POST na A → do 15 s je záznam na B aj C s rovnakým `checksum`.
  - `test_update_and_delete_replicate`: PUT a DELETE na A → B a C majú rovnakú `version` a `deleted`.
  - `test_replay_same_batch_is_idempotent`: zober op z outboxu A (cez POST priamo na `/internal/replicate` B s ručne zostaveným op – `payload` z `GET /api/tickets/{id}` na A, `op_id` nový uuid), pošli 2× → obe odpovede obsahujú `op_id` v `acked`, manifest B sa po druhom volaní nezmení.
  - `test_out_of_order`: zostav pre neexistujúci ticket op v2 (`UPDATE`) a op v1 (`CREATE`) s platnými checksumami, pošli v2, potom v1 na B → B má `version==2`.
  - `test_bad_checksum_rejected`: op so zmeneným `title` bez prepočtu checksum → `op_id` nie je v `acked`, ticket na B neexistuje.
  - `test_bad_token_401`.
  - `test_sync_fails_safely_when_peer_down`: `scripts/partition.sh cut b`; vytvor na A aj na B; `POST /api/sync` na A → 503 a `pending` pre B > 0; C má záznam z A; `heal b`; do 20 s majú A, B, C rovnaký `manifest_hash`; opakovaný `POST /api/sync` → 200 a hash sa nezmení.
- [ ] **Step 2:** testy → FAIL.
- [ ] **Step 3:** Implementuj `replication.py`, endpointy, `worker.py`, worker služby v compose, `partition.sh`.
- [ ] **Step 4:** `docker compose up -d --build && python -m pytest tests -v` → všetko PASS.
- [ ] **Step 5:** Commit `feat: replikácia outbox/inbox, worker, manuálna sync, stav uzlov`.

### Task 3: Webové rozhranie a stavový panel + centralizované logy

**Files:**
- Create: `app/templates/base.html`, `app/templates/index.html`, `app/templates/detail.html`, `app/templates/status.html`, `app/static/style.css`
- Modify: `app/main.py` (HTML routy), `docker-compose.yml` (služba `dozzle`, `amir20/dozzle:latest`, port `8080`, mount `/var/run/docker.sock:ro`)

**Interfaces:**
- Consumes: `tickets.*`, `replication.node_status()`, `replication.sync_all()`.
- Produces: `GET /` (zoznam + formulár), `POST /tickets` (redirect 303), `GET /tickets/{id}`, `POST /tickets/{id}` (úprava), `POST /tickets/{id}/delete`, `GET /status`, `POST /status/sync` (výsledok zobrazí na stránke, pri zlyhaní červené hlásenie „Synchronizácia zlyhala – uzol X nedostupný, N operácií čaká v outboxe“).

UI: čisté, bez frameworku, hlavička s `NODE_ID` a farbou uzla (A modrá `#2563eb`, B oranžová `#ea580c`, C zelená `#16a34a`). Pri cudzom zázname sú tlačidlá úpravy/zmazania skryté s textom „Upravovať môže len vlastník (uzol X)“. Stavový panel: tabuľka 3 uzlov (online, aktívne, zmazané, čakajúce operácie, posledná chyba, `manifest_hash` skrátený na 12 znakov, zhoda ✔/✘ voči lokálnemu uzlu – stav ostatných uzlov načítaj cez ich `/api/status`), tlačidlo „Synchronizovať teraz“, auto-refresh 3 s.

- [ ] **Step 1:** Implementuj šablóny a routy (pred dokončením UI spusti skill `web-design-guidelines`).
- [ ] **Step 2:** Over v prehliadači: vytvorenie na A sa do 5 s zobrazí na B; panel na A ukazuje zhodu; po `partition.sh cut b` panel ukáže B offline a čakajúce operácie; tlačidlo sync ukáže chybu.
- [ ] **Step 3:** `python -m pytest tests -v` → PASS. Commit `feat: webové rozhranie, stavový panel, Dozzle`.

### Task 4: Scenár obhajoby, dokumentácia

**Files:**
- Create: `scripts/demo.sh`, `README.md`, `docs/obhajoba.md`

**Interfaces:**
- Consumes: HTTP API (Task 1–2), `scripts/partition.sh`.

`scripts/demo.sh` (bash + curl + `jq`): 10 krokov jednotného testu presne v poradí zo zadania (spustenie A/B/C → vytvorenie na A a overenie na B, C → `cut b` → vytvorenie na A aj B (+ úprava existujúceho na A) → `POST /api/sync` musí vrátiť 503 → `heal b` → čakanie na zhodu → opakovaná sync 2× → tabuľka manifestov: počty, `manifest_hash`, ID+verzie → `docker compose restart node-b-api node-b-db node-b-worker` a overenie rovnakého hashu). Každý krok vypíše nadpis, čo sa deje, a zelené PASS / červené FAIL; prepínač `--pause` čaká na Enter medzi krokmi (na obhajobu); exit 1 pri ktoromkoľvek FAIL.

`README.md` (SK): čo to je, diagram architektúry (mermaid), dátový model, ako funguje replikácia (6 bodov zo spec), **tabuľka bodovania → kde je to v kóde** (všetky riadky bodovania 1–5 + body variantu 2: kontajnerizácia, perzistencia, sieť, nasadenie, health checks, obnova kontajnerov), spustenie, testy, demo, nasadenie na 3 VM (odkaz na `deploy/`).

`docs/obhajoba.md`: ťahák pre dvojicu – pre každý krok scenára 1–2 vety „čo poviem“, a 12 pravdepodobných otázok s krátkou odpoveďou (prečo outbox, prečo inbox, at-least-once vs exactly-once, prečo nevznikajú konflikty, čo pri súbežnej úprave, ako funguje tombstone, prečo verzie, čo ak spadne worker uprostred, ako overíte integritu, prečo vlastná DB per uzol, čo je overlay sieť, čo robí healthcheck).

- [ ] **Step 1:** Napíš `demo.sh`; spusti na čistom stave (`docker compose down -v && docker compose up -d --build`) → všetkých 10 krokov PASS.
- [ ] **Step 2:** Napíš `README.md` a `docs/obhajoba.md` (všetky odkazy na súbory musia existovať).
- [ ] **Step 3:** Commit `docs: scenár obhajoby, README, ťahák`.

### Task 5: Nasadenie na 3 VM (Docker Swarm + overlay)

**Files:**
- Create: `deploy/stack.yml`, `deploy/vms.sh`, `deploy/deploy.sh`, `deploy/partition-vm.sh`, `deploy/README.md`

`deploy/vms.sh`: vytvorí 3 VM (Lima `limactl`, šablóna `docker`, mená `dsd-a|b|c`, 2 GB RAM, sieť `lima:user-v2` pre vzájomnú dostupnosť). `deploy/deploy.sh`: `docker swarm init` na `dsd-a`, join `dsd-b|c`, labely `node.labels.dsd=a|b|c`, build obrazu `dsd-app:1` na každej VM (alebo `docker save | load`), `docker stack deploy -c stack.yml dsd`. `stack.yml`: overlay sieť `cluster` (attachable), služby ako v compose, `deploy.placement.constraints: [node.labels.dsd == X]`, `restart_policy`, healthchecks, volumes lokálne na VM, publikované porty 8001–8003 (mode host). `partition-vm.sh cut|heal b`: na VM B iptables DROP UDP 4789 a TCP/UDP 7946 voči ostatným VM (heal = zmazanie pravidiel).

- [ ] **Step 1:** Vytvor VM a nasaď; `NODE_A_URL=... python -m pytest tests/test_replication.py -v` proti VM (bez testu partition, ten vyžaduje compose skript) → PASS.
- [ ] **Step 2:** `partition-vm.sh cut b` → sync na A vráti 503; `heal b` → zhoda manifestov.
- [ ] **Step 3:** Commit `feat: nasadenie na 3 VM cez Docker Swarm overlay`.
