"""Vygeneruje dokumentáciu projektu podľa šablóny predmetu (docs/zadanie/Sablona_DT_semestralna_praca.docx).

Spustenie (z koreňa repa, potrebuje python-docx a šablónu z docs/zadanie/, ktorá v odovzdanom ZIP-e nie je):
    python docs/dokumentacia/src/build_docx.py
Výstup: docs/dokumentacia/Dokumentacia_DT1_servisne_poziadavky.docx
"""
import copy
import os
import re
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_BREAK, WD_COLOR_INDEX
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[3]
DOC_DIR = ROOT / "docs" / "dokumentacia"
IMG = DOC_DIR / "img"
TEMPLATE = ROOT / "docs" / "zadanie" / "Sablona_DT_semestralna_praca.docx"
OUT = DOC_DIR / "Dokumentacia_DT1_servisne_poziadavky.docx"

PROJECT = "Distribuovaná evidencia servisných požiadaviek"
TEXT_WIDTH_CM = 16.0

doc = Document(TEMPLATE)
body = doc.element.body

# ------------------------------------------------------------------ titulná strana
paras = doc.paragraphs
for r in paras[3].runs:
    if "[Názov projektu]" in r.text:
        r.text = r.text.replace("[Názov projektu]", PROJECT)


def highlight_placeholders(p):
    for r in p.runs:
        if "[doplniť]" in r.text:
            r.font.highlight_color = WD_COLOR_INDEX.YELLOW


for r in paras[6].runs:
    r.text = r.text.replace("Mená študentov: [doplniť]", "Mená študentov: Samuel Matuška, Attila Gergely").replace("Študijná skupina: [doplniť]", "Študijná skupina: 4")
highlight_placeholders(paras[6])
for r in paras[7].runs:
    r.text = r.text.replace("[doplniť]", "2026/2027")

# Všetko za titulnou stranou (pokyny, kapitoly so vzorovým textom, tabuľka) zmažeme, sectPr ostáva.
title_end = paras[8]._p
for el in list(body):
    if el.tag == qn("w:sectPr"):
        continue
    if body.index(el) > body.index(title_end):
        body.remove(el)
SECT = body.find(qn("w:sectPr"))


# ------------------------------------------------------------------ pomocníci
def _add(el):
    SECT.addprevious(el)
    return el


def para(style=None):
    p = doc.add_paragraph(style=style)
    SECT.addprevious(p._p)  # doc.add_paragraph pridá na koniec za sectPr? python-docx ho dá pred sectPr, istota
    return p


INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`)")


def rich(p, text):
    """Text s **tučným** a `kódom`."""
    for part in INLINE.split(text):
        if not part:
            continue
        if part.startswith("**"):
            p.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            p.add_run(part[1:-1]).italic = True
        elif part.startswith("`"):
            r = p.add_run(part[1:-1])
            r.font.name = "Consolas"
            r._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
            r.font.size = Pt(9.5)
            r.font.color.rgb = RGBColor(0x8B, 0x1E, 0x3F)
        else:
            p.add_run(part)
    return p


def P(text):
    p = rich(para(), text)
    p.paragraph_format.space_after = Pt(6)
    return p


def H1(text, page_break=False):
    p = para("Heading 1")
    if page_break:
        p.paragraph_format.page_break_before = True
    p.add_run(text)


def H2(text):
    para("Heading 2").add_run(text)


def bullets(items):
    for it in items:
        p = rich(para("List Bullet"), it)
        p.paragraph_format.space_after = Pt(2)


def shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    sh = OxmlElement("w:shd")
    sh.set(qn("w:val"), "clear")
    sh.set(qn("w:color"), "auto")
    sh.set(qn("w:fill"), fill)
    tcPr.append(sh)


def table(header, rows, widths_cm, font=9):
    t = doc.add_table(rows=1 + len(rows), cols=len(header))
    _add(t._tbl)
    t.style = doc.styles["Table Grid"]
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    for row_i, values in enumerate([header] + rows):
        cells = t.rows[row_i].cells
        for i, v in enumerate(values):
            c = cells[i]
            c.width = Cm(widths_cm[i])
            p = c.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            rich(p, v)
            for r in p.runs:
                r.font.size = Pt(font)
                if row_i == 0:
                    r.bold = True
            if row_i == 0:
                shade(c, "D9E2F3")
    # hlavička tabuľky sa opakuje na každej strane
    trPr = t.rows[0]._tr.get_or_add_trPr()
    h = OxmlElement("w:tblHeader")
    h.set(qn("w:val"), "true")
    trPr.append(h)
    para().paragraph_format.space_after = Pt(2)
    return t


def code(text, caption=None):
    lines = text.strip("\n").split("\n")
    for i, line in enumerate(lines):
        p = para()
        pf = p.paragraph_format
        pf.space_after = Pt(0)
        pf.space_before = Pt(0)
        pf.line_spacing = 1.0
        pf.left_indent = Cm(0.3)
        pf.keep_with_next = i < len(lines) - 1
        r = p.add_run(line if line else " ")
        r.font.name = "Consolas"
        r._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
        r.font.size = Pt(8)
        pPr = p._p.get_or_add_pPr()
        sh = OxmlElement("w:shd")
        sh.set(qn("w:val"), "clear")
        sh.set(qn("w:color"), "auto")
        sh.set(qn("w:fill"), "F2F2F2")
        pPr.append(sh)
    if caption:
        cap(caption)
    else:
        para().paragraph_format.space_after = Pt(2)


FIG = [0]
LST = [0]


def cap(text, kind="Ukážka"):
    if kind == "Obrázok":
        FIG[0] += 1
        n = FIG[0]
    else:
        LST[0] += 1
        n = LST[0]
    p = para("Caption")
    p.add_run(f"{kind} {n}: {text}")
    p.paragraph_format.space_after = Pt(10)


def image(name, caption, width_cm=TEXT_WIDTH_CM):
    p = para()
    p.paragraph_format.keep_with_next = True
    p.alignment = 1
    p.add_run().add_picture(str(IMG / name), width=Cm(width_cm))
    cap(caption, "Obrázok")


def toc():
    p = para()
    p.add_run("Obsah").bold = True
    p = para()
    r = p.add_run()
    for tag, attr in (("w:fldChar", "begin"), ("w:instrText", None), ("w:fldChar", "separate")):
        el = OxmlElement(tag)
        if attr:
            el.set(qn("w:fldCharType"), attr)
        else:
            el.set(qn("xml:space"), "preserve")
            el.text = 'TOC \\o "1-2" \\h \\z \\u'
        r._r.append(el)
    t = p.add_run("Obsah sa zobrazí po aktualizácii poľa: pravý klik → Aktualizovať pole (alebo F9).")
    t.italic = True
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    p.add_run()._r.append(end)
    # Word sa pri otvorení opýta, či aktualizovať polia -> obsah sa vyplní sám
    # (BEZ_DIALOGU=1: bez otázky, obsah sa aktualizuje cez AppleScript vo Worde)
    if not os.environ.get("BEZ_DIALOGU"):
        settings = doc.settings.element
        upd = OxmlElement("w:updateFields")
        upd.set(qn("w:val"), "true")
        settings.append(upd)


def page_break():
    para().add_run().add_break(WD_BREAK.PAGE)


# ------------------------------------------------------------------ obsah dokumentu
toc()  # šablóna už za titulnou stranou zalamuje stranu

# 1 ---------------------------------------------------------------
H1("1. Variant zadania", page_break=True)
P("Riešenie patrí k **variantu 2 – Kontajnerizovaný distribuovaný informačný systém**. Témou je **evidencia "
  "servisných požiadaviek** (helpdesk), jedna z tém uvedených pri variante 1. Systém tvoria tri rovnocenné uzly "
  "A, B a C. Každý uzol je samostatná skupina kontajnerov s vlastnou databázou a všetky uzly bežia z rovnakého "
  "obrazu aplikácie. Líšia sa len konfiguráciou `NODE_ID` a `PEERS`.")
P("Požiadavky variantu 2 a ich splnenie:")
table(["Požiadavka zo zadania", "Riešenie v projekte"], [
    ["Kontajner webovej aplikácie / REST API", "služba `node-X-api` (FastAPI, REST API aj webové UI)"],
    ["Databázový kontajner", "služba `node-X-db` (PostgreSQL 16)"],
    ["Samostatný synchronizačný worker (voliteľné)", "služba `node-X-worker` (rovnaký obraz, `python -m app.worker`)"],
    ["Vlastný persistentný volume", "volumes `db_a`, `db_b`, `db_c`"],
    ["Docker Compose, rovnaký obraz, iné `NODE_ID`", "`docker-compose.yml`; na 3 VM `deploy/stack.yml` (Docker Swarm)"],
    ["Spustenie troch uzlov z konfigurácie", "`docker compose up -d`, na VM `deploy/deploy.sh`"],
    ["Vlastná databáza pre každý uzol", "každá DB je len v internej sieti svojho uzla (`net_a|b|c`)"],
    ["Automatická alebo manuálna online replikácia", "obe: worker každé 2 s, `POST /api/sync` a tlačidlo *Synchronizovať teraz* v UI"],
    ["Zachovanie údajov po reštarte kontajnera", "dáta aj outbox sú v PostgreSQL na volume"],
    ["Jednoduchý stavový panel uzlov", "stránka `/status` a `GET /api/status`"],
    ["Rozšírenie: odpojenie uzla, lokálna práca", "`scripts/partition.sh`, na VM `deploy/partition-vm.sh`; zápis vždy lokálne"],
    ["Rozšírenie: trvalé neodoslané operácie", "tabuľky `outbox` a `outbox_delivery` (v tej istej transakcii ako zmena)"],
    ["Rozšírenie: automatická sync po pripojení", "worker s opakovaním a spätným odstupom (max. 10 s)"],
    ["Rozšírenie: idempotentné opakovanie", "tabuľka `inbox` podľa `op_id`"],
    ["Rozšírenie: health checks, logy, nasadenie", "healthcheck pre api, worker aj db; Dozzle; `deploy/deploy.sh`"],
    ["Plné hodnotenie: 3 VM / viac Docker hostiteľov", "3 VM (Lima), Docker Swarm, overlay sieť"],
], [7.0, 9.0])
P("Riešenie musí demonštrovať najmä: kontajnerizáciu, perzistenciu, sieť, nasadenie, health checks a obnovu "
  "kontajnerov (hodnotenie variantu 2), ďalej replikáciu, prácu počas výpadku, trvalé neodoslané operácie, "
  "úplnú synchronizáciu, idempotenciu a jednotný test obhajoby (kapitola 9).")

# 2 ---------------------------------------------------------------
H1("2. Všeobecný popis projektu")
P("Aplikácia slúži na evidenciu servisných požiadaviek, napríklad v IT oddelení firmy s viacerými pobočkami. "
  "Používateľ nahlási problém (názov, popis, priorita), požiadavka dostane stav (nová, rieši sa, vyriešená) "
  "a riešiteľa. Každá pobočka má vlastný uzol a pracuje s ním aj vtedy, keď je spojenie s ostatnými prerušené.")
P("**Spracovávané údaje:** servisná požiadavka (`ticket`) s jedinečným ID (UUID), uzlom pôvodu, názvom, popisom, "
  "prioritou, stavom, riešiteľom, verziou, časom zmeny, príznakom zmazania a kontrolným súčtom.")
P("**Hlavné funkcie:**")
bullets([
    "vytvorenie, zobrazenie, úprava a zmazanie požiadavky cez webové rozhranie aj REST API,",
    "automatická replikácia každej zmeny na ostatné uzly a manuálna synchronizácia tlačidlom,",
    "stavový panel uzlov (online/offline, počty záznamov, čakajúce operácie, posledná chyba, `manifest_hash`),",
    "manifest uzla na porovnanie zhody dát (počty, ID, verzie, kontrolné súčty, hash celého manifestu),",
    "centralizované logy všetkých kontajnerov (Dozzle).",
])
P("**Princíp distribuovaného riešenia:** každá zmena sa zapíše len do lokálnej databázy uzla a v tej istej "
  "transakcii sa uloží aj ako operácia do tabuľky *outbox* (vzor transactional outbox). Worker uzla tieto "
  "operácie posiela ostatným uzlom cez HTTP, kým ich nepotvrdia (doručenie *at-least-once*). Príjemca si "
  "spracované operácie pamätá v tabuľke *inbox*, takže opakované doručenie nespôsobí duplicitu. Záznam smie "
  "meniť a mazať len uzol, ktorý ho vytvoril (pravidlo vlastníka), preto nevznikajú konflikty súbežných úprav. "
  "Mazanie je logické (tombstone), aby sa replikovalo ako každá iná zmena. Uzly sa tak po výpadku samy "
  "dorovnajú a zhodu dát overíme porovnaním hashov manifestov.")

# 3 ---------------------------------------------------------------
H1("3. Architektúra")
H2("3.1 Použité technológie")
table(["Technológia", "Úloha v projekte"], [
    ["Python 3.12, FastAPI, Uvicorn", "REST API, webové rozhranie a príjem replikácie (`/internal/replicate`)"],
    ["Jinja2 + vlastné CSS a JS", "serverom renderované UI (zoznam, detail, stavový panel), obnova každé 3 s"],
    ["PostgreSQL 16, psycopg 3 + pool", "lokálna databáza uzla, transakcie, zámky riadkov a advisory locks"],
    ["httpx", "HTTP klient workera (odosielanie dávok operácií, health check peerov)"],
    ["Docker, Docker Compose", "kontajnery a spustenie 3 uzlov na jednom počítači"],
    ["Lima (3 VM Ubuntu), Docker Swarm, overlay", "nasadenie na 3 Docker hostiteľov (plné hodnotenie)"],
    ["Dozzle", "centralizované zobrazenie logov všetkých kontajnerov"],
    ["pytest, bash (curl, jq)", "automatické testy (120) a skript jednotného testu `scripts/demo.sh`"],
], [6.0, 10.0])
H2("3.2 Uzly, siete a komunikácia")
P("Uzol tvoria tri kontajnery z jedného obrazu: **api** (FastAPI + UI), **worker** (odosiela čakajúce operácie) "
  "a **db** (PostgreSQL s vlastným volume). Uzly spolu komunikujú výhradne cez HTTP (`POST /internal/replicate`, "
  "`POST /internal/records`), každá požiadavka je podpísaná HMAC; databázu iného uzla nikdy priamo nevidia.")
bullets([
    "`cluster` – medziuzlová sieť, sú v nej len api a worker každého uzla (na VM aj Dozzle). V Compose je to bridge sieť, na 3 VM "
    "Swarm *overlay* sieť (VXLAN, UDP 4789). Odpojením uzla od tejto siete simulujeme výpadok.",
    "`net_a`, `net_b`, `net_c` – interná sieť uzla (api, worker, db). Databáza je len tu, iné uzly ju nedosiahnu.",
])
image("architektura.png", "Schéma architektúry: 3 uzly, interné siete a medziuzlová sieť cluster")
H2("3.3 Štruktúra zdrojových súborov")
code("""app/main.py          REST API (FastAPI), /health, /internal/*, /api/sync, /api/status, /metrics
app/web.py           webové rozhranie (zoznam, detail, úprava, stavový panel)
app/tickets.py       lokálne zápisy: zmena + outbox v jednej transakcii, pravidlo vlastníka
app/replication.py   odoslanie (push_to_peer, sync_all) a príjem operácií (apply_ops), stav uzla
app/worker.py        cyklus na pozadí, spätný odstup pri chybe, anti-entropy, heartbeat pre healthcheck
app/antientropy.py   pull chýbajúcich záznamov podľa manifestu peera (doplnenie prázdneho uzla)
app/nodeauth.py      podpis a overenie medziuzlových požiadaviek (HMAC-SHA256, časové okno)
app/metrics.py       GET /metrics vo formáte Prometheus
app/integrity.py     checksum (SHA-256 kanonického JSON) a manifest uzla
app/db.py, schema.sql  pool spojení a schéma (CREATE TABLE IF NOT EXISTS)
app/templates, static  HTML šablóny, CSS, JS
docker-compose.yml   3 uzly na jednom počítači + Dozzle
deploy/              3 VM: vms.sh, deploy.sh, stack.yml (Swarm), partition-vm.sh
scripts/             demo.sh (jednotný test + doplnky --recovery, --resync), partition.sh (výpadok uzla)
tests/               pytest: checksum, manifest, API, replikácia, UI""", "Štruktúra repozitára")
H2("3.4 Zápis, replikácia a synchronizácia")
P("**Zápis** je jedna transakcia: záznam v `tickets`, operácia v `outbox` a pre každého peera riadok "
  "v `outbox_delivery`. Uloží sa buď všetko, alebo nič, takže zmena sa nikdy nestratí a nikdy sa neodošle "
  "operácia bez zmeny. Používateľ dostane odpoveď hneď, bez čakania na ostatné uzly.")
code('''def create_ticket(conn, data: dict) -> dict:
    ticket = {"id": str(uuid.uuid4()), "origin_node": config.NODE_ID, "version": 1, ...}
    _seal(ticket)                          # checksum z polí záznamu
    with conn.transaction():               # jedna transakcia
        upsert_ticket(conn, ticket)        # tickets
        _enqueue(conn, ticket, "CREATE")   # outbox + outbox_delivery pre každého peera
    return ticket_to_dict(ticket)''', "Zápis zmeny spolu s operáciou v outboxe (app/tickets.py, skrátené)")
P("**Odoslanie:** worker každé 2 s vyberie nedoručené operácie pre každého peera podľa poradia `seq` (dávky "
  "po 100) a pošle ich na `POST /internal/replicate`. Po potvrdení nastaví `delivered_at`. Pri chybe operáciu "
  "nemaže, len zvýši `attempts` a uloží `last_error`; ďalší pokus príde so spätným odstupom (2, 4, 8, max. 10 s). "
  "Worker a manuálna sync sa navzájom vylučujú zámkom `pg_try_advisory_lock`, aby sa tá istá dávka neposlala "
  "dvakrát naraz.")
P("**Príjem** (jedna transakcia na operáciu): príjemca overí checksum a zhodu hlavičky s obsahom, preskočí "
  "operáciu, ktorej `op_id` už je v `inbox` (idempotencia), a záznam prepíše len vtedy, keď je prichádzajúca "
  "verzia vyššia ako lokálna (operácie doručené v nesprávnom poradí sa ignorujú). Nakoniec zapíše `op_id` do "
  "inboxu a operáciu potvrdí.")
code('''def _apply_one(conn, op: dict) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (op["ticket_id"],))
    if conn.execute("SELECT 1 FROM inbox WHERE op_id = %s", (op["op_id"],)).fetchone():
        return                              # už spracované -> len znova potvrdíme
    local = conn.execute("SELECT version, origin_node FROM tickets WHERE id = %s FOR UPDATE", ...)
    if local is not None and local["origin_node"] != payload["origin_node"]:
        raise ValueError("pôvod záznamu sa nesmie meniť")
    applied = local is None or payload["version"] > local["version"]   # len novšia verzia
    if applied:
        tickets.upsert_ticket(conn, payload)
    conn.execute("INSERT INTO inbox (op_id, source_node, op_type, ticket_id, applied) ...")''',
     "Idempotentný príjem operácie (app/replication.py, skrátené)")
P("**Anti-entropy:** outbox doručí operácie, ktoré na uzle vznikli, ale uzol s novou prázdnou databázou by sa "
  "z neho nedoplnil. Worker preto pri štarte a potom každých 15 s porovná svoj `manifest_hash` s každým peerom. "
  "Pri rozdiele nájde v manifeste peera ID, ktoré lokálne chýbajú alebo majú nižšiu verziu, stiahne ich cez "
  "`POST /internal/records` a aplikuje podľa rovnakých pravidiel ako príjem operácie (platný checksum, nemenný "
  "pôvod, len vyššia verzia). Stiahnutý záznam sa ďalej nešíri ani nezapisuje do inboxu. To isté spraví aj "
  "manuálna synchronizácia `POST /api/sync`; tlačidlo v UI (`POST /status/sync`) len odošle čakajúce operácie.")
H2("3.5 Konflikty, duplicity a výpadky")
table(["Situácia", "Riešenie"], [
    ["Súbežná úprava toho istého záznamu na dvoch uzloch", "nemôže nastať: meniť a mazať smie len vlastník (`origin_node`), inde HTTP 403. "
     "Na uzle vlastníka úpravy serializuje zámok riadku (`SELECT … FOR UPDATE`), každá zvýši verziu o 1."],
    ["Kolízia ID", "ID je UUID v4 vytvorené na uzle, kolízia je prakticky vylúčená"],
    ["Opakované doručenie (stratené potvrdenie)", "`inbox` podľa `op_id`: druhé doručenie sa len potvrdí, nič sa nezmení"],
    ["Nesprávne poradie operácií", "prijme sa len vyššia verzia; staršia sa zapíše do inboxu ako `applied = false`"],
    ["Zmazanie počas výpadku", "tombstone (`deleted = true`, verzia + 1) sa replikuje ako bežná zmena"],
    ["Výpadok peera", "operácie ostávajú v outboxe na volume, worker ich opakuje; sync vráti 503"],
    ["Strata celej databázy uzla", "anti-entropy: uzol porovná manifest s peermi a stiahne všetky chýbajúce záznamy (doplnok `demo.sh --resync`)"],
    ["Reštart DB alebo workera", "outbox je v DB, pool zahodí pokazené spojenia, kontajnery majú `restart` politiku"],
    ["Poškodené dáta", "checksum sa pri príjme prepočíta a nesúhlasná operácia sa odmietne; manifest hlási `checksum_errors`"],
], [5.0, 11.0])
H2("3.6 Nasadenie")
P("Na jednom počítači definuje celé nasadenie `docker-compose.yml` (3 × api, worker, db + Dozzle). Na plné "
  "hodnotenie beží ten istý obraz na **troch virtuálnych strojoch** `dsd-a`, `dsd-b`, `dsd-c` (Lima, Ubuntu, Docker). "
  "VM sú spojené do Docker Swarmu (`dsd-a` je manager) a uzly komunikujú cez overlay sieť. Skript `deploy/deploy.sh` "
  "zostaví obraz označený git commitom na každej VM a spustí `docker stack deploy` podľa `deploy/stack.yml`; "
  "uzol X je obmedzením umiestnenia pripnutý na VM X.")
code('''node-a-api:
  build: .
  restart: unless-stopped
  environment:
    NODE_ID: A
    PEERS: "B=http://node-b-api:8000,C=http://node-c-api:8000"
    DATABASE_URL: postgresql://tickets:<heslo>@node-a-db:5432/tickets
    NODE_TOKEN: ${NODE_TOKEN}
  healthcheck: {test: [... urlopen('http://localhost:8000/health') ...], interval: 5s}
  depends_on: {node-a-db: {condition: service_healthy}}
  networks: [net_a, cluster]''', "Definícia api uzla A v docker-compose.yml (skrátené)")

# 4 ---------------------------------------------------------------
H1("4. Dátový model a rozhrania")
H2("4.1 Databázové tabuľky")
P("Každý uzol má rovnakú schému (`app/schema.sql`). Vytvára sa pri štarte príkazmi `CREATE TABLE IF NOT EXISTS`, "
  "preto netreba samostatné migrácie a reštart dáta nemaže.")
table(["Tabuľka", "Účel", "Kľúčové stĺpce"], [
    ["`tickets`", "servisné požiadavky", "`id` UUID PK, `origin_node` (vlastník), `title`, `description`, `priority` "
     "(nizka/stredna/vysoka), `status` (nova/riesi_sa/vyriesena), `assignee`, `version`, `updated_at`, `deleted` "
     "(tombstone), `checksum` (SHA-256)"],
    ["`outbox`", "odchádzajúce operácie", "`seq` BIGSERIAL (poradie), `op_id` UUID UNIQUE, `ticket_id`, `op_type` "
     "(CREATE/UPDATE/DELETE), `version`, `payload` JSONB (celý stav záznamu)"],
    ["`outbox_delivery`", "doručenie operácie každému peerovi", "PK (`op_id`, `target_node`), FK `op_id` → outbox, "
     "`delivered_at` (NULL = čaká), `attempts`, `last_error`; čiastočný index na nedoručené"],
    ["`inbox`", "spracované prijaté operácie", "`op_id` PK, `source_node`, `op_type`, `ticket_id`, `applied` "
     "(false = staršia verzia, ignorovaná), `received_at`"],
], [3.0, 3.8, 9.2])
P("**Identifikátory a vzťahy:** záznam má globálne jedinečné `id` (UUID) a pôvod `origin_node`. Každá operácia má "
  "vlastné `op_id`, ktoré sa prenáša medzi uzlami a slúži na idempotenciu. `outbox` 1 : N `outbox_delivery` "
  "(jeden riadok na peera). Operácia nesie celý stav záznamu (state-based replikácia), takže na aplikovanie "
  "nie je potrebná história predchádzajúcich operácií, stačí porovnať verzie.")
P("**Integrita:** `checksum` = SHA-256 z kanonického JSON polí záznamu. `GET /api/manifest` vráti počty "
  "(aktívne a zmazané), zoznam (`id`, `origin_node`, `version`, `deleted`, `checksum`) zoradený podľa `id` a "
  "`manifest_hash` – SHA-256 celého zoznamu. Rovnaký hash na dvoch uzloch znamená rovnaké dáta. Checksum "
  "v manifeste sa prepočítava z polí, takže ručná zmena riadku v DB sa prejaví v `checksum_errors`.")
H2("4.2 REST API")
table(["Metóda a cesta", "Popis", "Odpovede"], [
    ["`GET /health`", "zdravie uzla vrátane spojenia s DB (healthcheck)", "200, 503"],
    ["`GET /api/tickets`", "zoznam aktívnych požiadaviek", "200"],
    ["`POST /api/tickets`", "vytvorenie (`title`, `description`, `priority`, `status`, `assignee`)", "201, 422"],
    ["`GET /api/tickets/{id}`", "detail požiadavky", "200, 404, 422 (zlé ID)"],
    ["`PUT /api/tickets/{id}`", "čiastočná úprava (len vlastník)", "200, 403, 404, 422"],
    ["`DELETE /api/tickets/{id}`", "zmazanie = tombstone (len vlastník)", "200, 403, 404, 422 (zlé ID)"],
    ["`GET /api/manifest`", "manifest uzla a `manifest_hash`", "200"],
    ["`POST /api/sync`", "okamžitá synchronizácia so všetkými peermi", "200, 503 (peer nedostupný), 409 (sync beží)"],
    ["`GET /api/status`", "stav uzla a peerov pre stavový panel", "200"],
    ["`POST /internal/replicate`", "príjem dávky operácií (max. 500) od iného uzla, podpísané HMAC", "200 `{acked: [...]}`, 401, 422 (viac ako 500)"],
    ["`POST /internal/records`", "plné záznamy podľa zoznamu ID (max. 500) pre anti-entropy, podpísané HMAC", "200 `{records: [...]}`, 401, 422"],
    ["`GET /metrics`", "metriky uzla vo formáte Prometheus", "200"],
], [4.6, 7.4, 4.0])
P("**Autentifikácia uzlov:** každá požiadavka na `/internal/*` nesie hlavičky `X-Node-Id`, `X-Timestamp` a "
  "`X-Signature` = HMAC-SHA256 kľúčom `NODE_TOKEN` nad ID uzla, časom a surovým telom (`app/nodeauth.py`). "
  "Príjemca podpis overí v konštantnom čase (`hmac.compare_digest`), odmietne požiadavku s časom mimo okna ±5 minút "
  "(ochrana proti zopakovaniu), neznámy alebo vlastný `X-Node-Id` a operáciu, ktorej `source_node` nesedí "
  "s podpísaným uzlom. Kľúč sa po sieti neposiela a zmenené telo neprejde.")
P("**Používateľské rozhranie** je bez prihlasovania (určené pre dôveryhodnú internú sieť). Proti CSRF chráni "
  "kontrola hlavičky `Origin` (alebo `Referer`) pri POST formulároch – cudzí pôvod dostane 403 – a HTML odpovede "
  "majú bezpečnostné hlavičky `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` a `Referrer-Policy`.")
P("**Spracovanie chýb:** vstupy validuje Pydantic (`app/schemas.py`: názov 1–200 znakov, popis max. 5000, "
  "povolené hodnoty priority a stavu) → 422. Neexistujúci alebo zmazaný záznam → 404, cudzí záznam → 403, chybný podpis uzla → 401. "
  "Pri replikácii sa neplatná operácia nepotvrdí (odosielateľ ju zopakuje) a chyba jednej operácie nezruší "
  "ostatné, lebo každá má vlastnú transakciu.")

# 5 ---------------------------------------------------------------
H1("5. Prevádzka")
H2("5.1 Konfigurácia")
table(["Premenná", "Význam", "Príklad"], [
    ["`NODE_ID`", "identita uzla (povinná, A/B/C; inak sa uzol nespustí)", "`A`"],
    ["`PEERS`", "ostatné uzly a ich adresy", "`B=http://node-b-api:8000,C=http://node-c-api:8000`"],
    ["`DATABASE_URL`", "pripojenie k lokálnej DB uzla", "`postgresql://tickets:…@node-a-db:5432/tickets`"],
    ["`NODE_TOKEN`", "zdieľaný kľúč na podpis HMAC medziuzlových požiadaviek (zo súboru `.env`)", "nastaviť vlastné"],
    ["`SYNC_INTERVAL`", "interval workera v sekundách", "`2`"],
    ["`ANTI_ENTROPY_INTERVAL`", "ako často worker porovná manifest s peermi (s)", "`15`"],
    ["`MAX_CLOCK_SKEW`", "povolený rozdiel hodín pri overení podpisu (±s)", "`300`"],
    ["`UI_PORT_BASE`, `LOGS_PORT`", "porty UI a Dozzle pre odkazy v rozhraní (uzol A = základ + 1)", "Compose `8000`, `9999`; VM `18000`, `19999`"],
], [3.2, 6.8, 6.0])
P("Súbor `.env` sa vytvorí z `.env.example` a necommituje sa. V repozitári sú len vývojové predvolené hodnoty "
  "(heslo DB `tickets`, záložný token `dev-token`), ktoré sa v ostrej prevádzke nahradia vlastnými cez `.env`. "
  "`SYNC_INTERVAL`, `ANTI_ENTROPY_INTERVAL` a `MAX_CLOCK_SKEW` majú predvolené hodnoty v `app/config.py`; "
  "zmeniť sa dajú v sekcii `environment` služby.")
H2("5.2 Kontrola dostupnosti a obnova")
bullets([
    "**api:** healthcheck volá `/health` (overí aj spojenie s DB), každých 5 s,",
    "**db:** `pg_isready`, každé 3 s; api a worker štartujú až po `service_healthy` databázy,",
    "**worker:** nemá HTTP, preto healthcheck kontroluje čerstvosť heartbeat súboru (< 30 s),",
    "`docker compose ps` ukazuje stav `(healthy)`; stavový panel `/status` ukazuje dostupnosť peerov,",
    "obnova: `restart: unless-stopped` (Compose), `restart_policy: any` (Swarm). Compose kontajner reštartuje po páde "
    "procesu; kontajner, ktorý beží, ale je `unhealthy`, nahradí až Swarm (na 3 VM). Worker beží s `init: true`, "
    "aby sa po signáli ukončil hneď.",
])
H2("5.3 Logy, databázy, zastavenie a reset")
table(["Úloha", "Príkaz / adresa"], [
    ["Centralizované logy", "Dozzle http://localhost:9999 (na VM :19999) zobrazuje stdout všetkých kontajnerov; worker píše JSON, api prístupový log uvicornu; "
     "v Compose Docker logy rotuje (`max-size` 10 MB, 3 súbory)"],
    ["Logy jednej služby", "`docker compose logs -f node-a-worker`"],
    ["Prístup k databáze uzla", "`docker compose exec node-a-db psql -U tickets -d tickets`"],
    ["Čakajúce operácie", "`SELECT target_node, count(*) FROM outbox_delivery WHERE delivered_at IS NULL GROUP BY 1;`"],
    ["Zastavenie (dáta ostávajú)", "`docker compose down`; VM: `deploy/deploy.sh down`, `deploy/vms.sh stop`"],
    ["Reset údajov (zmaže volumes)", "`docker compose down -v && docker compose up -d --build`"],
    ["Reset údajov na VM", "`deploy/deploy.sh down`, potom na každej VM `sudo docker volume rm dsd_db_a` (b, c) a `deploy/deploy.sh`"],
    ["Výpadok uzla", "`scripts/partition.sh cut b` / `heal b`; VM: `deploy/partition-vm.sh cut b` / `heal b`"],
], [4.5, 11.5])

# 6 ---------------------------------------------------------------
H1("6. Vývoj")
P("Projekt sme vyvíjali vo dvojici v gite (repozitár na GitHube). Najprv sme spísali návrh (dátový model, "
  "replikačný protokol, scenár testu), potom sme implementovali po krokoch: lokálne CRUD operácie, outbox, "
  "worker a príjem operácií, stavový panel, výpadok uzla, nasadenie na 3 VM. Každý krok sme overili testami "
  "proti bežiacim uzlom.")
P("**Automatické testy** (`tests/`, pytest, **120 testov**): čisté funkcie (checksum, manifest, konfigurácia) a "
  "integračné testy proti bežiacim trom uzlom – replikácia, idempotencia (rovnaká dávka 2×), nesprávne poradie "
  "verzií, tombstone, pravidlo vlastníka (403), podpis HMAC (zlý podpis, starý čas, cudzí uzol → 401), CSRF (403), anti-entropy (doplnenie chýbajúceho záznamu), `/metrics`, zlý checksum a nesúhlasný pôvod, bezpečné "
  "zlyhanie `/api/sync` (503), prežitie reštartu databázy a webové UI.")
code("$ .venv/bin/python -m pytest tests -q\n" +
     (DOC_DIR / "testy-vystup.txt").read_text().strip(), "Výsledok automatických testov (2026-12-06)")
P("**Používateľská časť** je serverom renderované HTML (Jinja2) z toho istého FastAPI procesu ako REST API, "
  "takže UI a API zdieľajú rovnakú logiku (`app/tickets.py`) aj validáciu (`app/schemas.py`). Formuláre "
  "posielajú POST na `/tickets…`, zoznam a stavový panel sa obnovujú každé 3 s (fragmenty `_list.html` a "
  "`_panel.html`). Farba a písmeno v hlavičke ukazujú, na ktorom uzle sa používateľ nachádza.")

# 7 ---------------------------------------------------------------
H1("7. Rýchly štart projektu")
P("**Softvérové požiadavky:** Docker (Docker Desktop alebo OrbStack) s Compose v2, `curl` a `jq` (pre demo "
  "skript), Python 3.12 (len pre testy). Pre 3 VM: macOS a `brew install lima`.")
H2("7.1 Lokálne (jeden počítač)")
code("""cp .env.example .env              # raz; v .env nastaviť NODE_TOKEN
docker compose up -d --build      # postaví obraz a spustí uzly A, B, C + Dozzle
docker compose ps                 # api, worker a db musia byť (healthy)""")
P("Overenie: http://localhost:8001, :8002, :8003 (UI uzlov A, B, C), stavový panel http://localhost:8001/status "
  "ukazuje všetky uzly online a rovnaký `manifest_hash`; `curl localhost:8001/health` vráti `{\"status\":\"ok\",\"node\":\"A\"}`.")
H2("7.2 Tri virtuálne stroje (Docker Swarm)")
code("""deploy/vms.sh                     # vytvorí/spustí VM dsd-a, dsd-b, dsd-c a Swarm
deploy/deploy.sh                  # build obrazu na každej VM + docker stack deploy
limactl shell dsd-a -- sudo docker stack ps dsd   # každý uzol beží na inej VM""")
P("Overenie: UI http://localhost:18001–18003, panel http://localhost:18001/status, logy http://localhost:19999.")
H2("7.3 Testy a jednotný test")
code("""python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests     # 120 testov, cluster musí bežať
scripts/demo.sh --recovery           # jednotný test lokálne + obnova kontajnerov (--vm na 3 VM, --pause na obhajobu)""")

# 8 ---------------------------------------------------------------
H1("8. Návod na používanie aplikácie")
P("Každý uzol má vlastné webové rozhranie (A: port 8001, B: 8002, C: 8003). Používateľ pracuje vždy so svojím "
  "uzlom; požiadavky z ostatných uzlov sa mu v zozname objavia samy do niekoľkých sekúnd. Stĺpec **Uzol** "
  "ukazuje, kde požiadavka vznikla (vlastník).")
image("ui-zoznam.png", "Uzol A: formulár novej požiadavky a zoznam požiadaviek zo všetkých uzlov", 15.0)
bullets([
    "**Vytvorenie:** vyplniť názov, prioritu, riešiteľa a popis, kliknúť *Vytvoriť požiadavku*. Funguje aj počas výpadku.",
    "**Úprava a zmazanie:** v detaile vlastnej požiadavky (vytvorenej na tomto uzle) zmeniť polia a uložiť, "
    "prípadne zmazať. Každá zmena zvýši verziu.",
    "**Cudzia požiadavka:** detail je len na čítanie, upravovať ju môže len uzol, ktorý ju vytvoril.",
    "**Stav uzlov:** záložka *Stav uzlov* ukazuje dostupnosť peerov, počty, čakajúce operácie, poslednú chybu a "
    "zhodu `manifest_hash`. Tlačidlo *Synchronizovať teraz* hneď odošle čakajúce operácie všetkým peerom.",
    "**Logy:** záložka *Logy (Dozzle)* otvorí logy všetkých kontajnerov.",
    "**Výpadok uzla:** v rozhraní sa uzol neodpája; slúži na to `scripts/partition.sh cut b` a `heal b` "
    "(na VM `deploy/partition-vm.sh`). Počas výpadku sa s uzlom B pracuje ďalej cez jeho vlastné UI na porte 8002.",
])
image("ui-detail-vlastny.png", "Detail vlastnej požiadavky na uzle A: úprava a zmazanie", 13.5)
image("ui-detail.png", "Detail požiadavky z uzla B zobrazený na uzle A: len na čítanie (pravidlo vlastníka)", 13.5)
P("Snímky stavového panela (obr. 5 až 8) sú z čistého samostatného behu, preto majú iné počty záznamov a iný "
  "`manifest_hash` než tabuľka jednotného testu v kapitole 9.")
image("status-ok.png", "Stavový panel: všetky uzly online, nič nečaká, rovnaký manifest_hash")
image("status-vypadok.png", "Uzol B odpojený: A vidí B offline, čakajúcu operáciu a dôvod chyby")
image("status-vypadok-b.png", "Ten istý výpadok z pohľadu uzla B: pracuje ďalej lokálne, operácie čakajú")
image("status-po-obnove.png", "Po obnovení spojenia: outboxy prázdne, všetky uzly majú rovnaký manifest_hash")
P("Rovnaké operácie sú dostupné cez REST API, napr.:")
code("""curl -X POST localhost:8001/api/tickets -H 'content-type: application/json' \\
     -d '{"title":"Nefunguje tlačiareň","priority":"vysoka","assignee":"Peter"}'
curl localhost:8002/api/tickets            # o ~2 s je požiadavka aj na uzle B
curl localhost:8003/api/manifest | jq .manifest_hash""")

# 9 ---------------------------------------------------------------
H1("9. Jednotný test")
H2("9.1 Očakávané vlastnosti systému (invarianty)")
bullets([
    "**I1 – konvergencia:** po obnovení spojenia a doručení všetkých operácií majú všetky uzly rovnaký `manifest_hash`.",
    "**I2 – žiadna strata:** potvrdená zmena je uložená spolu s operáciou v outboxe; operácia sa zmaže "
    "z fronty len po potvrdení príjemcom (prežije výpadok aj reštart).",
    "**I3 – žiadne duplicity:** každé ID je v manifeste práve raz; opakované doručenie operácie (rovnaké `op_id`) nič nezmení.",
    "**I4 – jediný pisateľ:** záznam mení a maže len jeho vlastník (`origin_node`), verzie rastú po jednej.",
    "**I5 – nezávislosť od poradia:** staršia verzia nikdy neprepíše novšiu.",
    "**I6 – zmazanie je trvalé:** tombstone sa replikuje a opakované doručenie starších operácií ho neobnoví.",
    "**I7 – perzistencia:** po reštarte kontajnerov uzla ostávajú dáta aj neodoslané operácie.",
    "**I8 – bezpečné zlyhanie:** synchronizácia s nedostupným uzlom vráti chybu (503) a nič nestratí.",
])
H2("9.2 Priebeh jednotného testu")
demo_txt = (DOC_DIR / "demo-vystup.txt").read_text()
started = re.search(r"Spustené: (.+)", demo_txt).group(1)
P(f"Test vykonáva skript `scripts/demo.sh`, ktorý prejde kroky v poradí zo zadania a pri každej kontrole vypíše "
  f"PASS/FAIL. Nižšie je skutočný beh na troch uzloch v Docker Compose zo dňa **{started}** (úplný výstup je "
  f"v súbore `docs/dokumentacia/demo-vystup.txt`). Výsledok: **všetkých 10 krokov PASS** a PASS aj v doplnkoch "
  f"(`--recovery`): obnova kontajnerov a doplnenie uzla so zmazanou databázou. Záznamy: T1 a T0 vytvorené na A, T2 vytvorený na A počas výpadku, TB (vo výstupe skriptu T3) vytvorený na B počas výpadku.")
table(["Testovací krok", "Očakávaný výsledok", "Skutočný výsledok", "Dôkaz / stav"], [
    ["1. Spustenie uzlov A, B, C (`docker compose up -d --build`)", "všetky kontajnery bežia a sú zdravé",
     "A, B, C odpovedajú na `/health` 200", "PASS; výstup kroku 1 (`/health`)"],
    ["2. Vytvorenie údaja na A a replikácia", "T1 a T0 sa objavia na B a C s verziou 1",
     "T1 aj T0 sú na B aj C (v1), replikácia trvala ~3 s", "PASS; `GET /api/tickets/{id}` na B a C"],
    ["3. Odpojenie uzla B (`partition.sh cut b`)", "B beží lokálne, A ho vidí offline",
     "B odpovedá na `/health`, `peers.B.online = false` na A", "PASS; stavový panel (obr. 6)"],
    ["4. Rozdielne údaje na A aj B", "A: nový záznam, úprava T1 (v2), zmazanie T0; B: nový záznam; úprava cudzieho T1 na B zakázaná",
     "A: T1 v2, T0 tombstone v2 (404); B: nový TB; PUT T1 na B → 403; outbox A: 6, B: 2 čakajúce", "PASS; I4"],
    ["5. Sync počas výpadku", "bezpečné zlyhanie, operácie ostanú vo fronte, prežijú reštart",
     "`POST /api/sync` na B aj A → 503; čakajúce operácie B pred reštartom db+worker 2, po reštarte 2", "PASS; I2, I7, I8"],
    ["6. Obnovenie spojenia (`partition.sh heal b`)", "B je znova online",
     "`peers.B.online = true` na A, bez ručného zásahu", "PASS"],
    ["7. Doplnenie chýbajúcich operácií", "worker sám doručí všetko, manifesty sa zhodujú",
     "zhoda `manifest_hash` na A, B, C po ~5 s; T2 a T1 v2 na B a C, TB na A a C; T0 zmazaný na všetkých (404, tombstone v2); outboxy prázdne",
     "PASS; I1, I6 (obr. 8)"],
    ["8. Opakovaná synchronizácia", "žiadne duplicity, nič sa nezmení",
     "simulované stratené potvrdenie 10 doručení; A poslal 10 operácií znova, B a C ich len potvrdili; inbox B/C 51/1029 → 51/1029; 2. kolo poslané 0",
     "PASS; I3; každé ID v manifeste práve raz"],
    ["9. Porovnanie manifestov, počtov, ID, verzií, checksumov", "zhodné počty, hash, verzie a checksumy",
     "A, B, C: 758 záznamov (624 aktívnych, 134 zmazaných), hash c3c046b2bbc3; T0 v2 T, T1 v2, T2 v1, TB v1 zhodné; `checksum_errors` prázdne",
     "PASS; `GET /api/manifest`"],
    ["10. Reštart uzla B (api, db, worker)", "dáta ostanú, hash rovnaký",
     "hash B pred aj po reštarte c3c046b2bbc3; TB z výpadku existuje; A = B = C", "PASS; I7"],
    ["Doplnok: pád procesu api a workera B", "kontajner sa sám obnoví, dáta ostanú",
     "api aj worker B nahradené automaticky, B zdravý, hash A = B = C", "PASS; `restart: unless-stopped`"],
    ["Doplnok: strata celej databázy uzla B (`--resync`)", "B sa sám doplní z ostatných uzlov (anti-entropy)",
     "DB uzla B zmazaná aj s volume, B štartuje prázdny; worker B stiahol od A všetkých 758 záznamov, hash A = B = C", "PASS; log `anti_entropy` workera B"],
], [3.4, 3.8, 5.6, 3.2], font=8)
vm_file = DOC_DIR / "demo-vm-vystup.txt"
vm_txt = vm_file.read_text() if vm_file.exists() else ""
VM_OK = "všetkých 10 krokov PASS" in vm_txt
if VM_OK:
    vm_started = re.search(r"Spustené: (.+)", vm_txt).group(1)
    P(f"**Beh na troch VM:** rovnaký scenár (`scripts/demo.sh --vm --recovery`) sme spustili aj na troch "
      f"virtuálnych strojoch v Docker Swarme dňa **{vm_started}** s výsledkom **všetkých 10 krokov PASS** a PASS v oboch doplnkoch "
      f"(výstup `docs/dokumentacia/demo-vm-vystup.txt`). Výpadok uzla B sa tam simuluje zahodením overlay "
      f"prevádzky (UDP 4789) firewallom na VM `dsd-b`, reštart uzla cez `docker service update --force`.")
else:
    P("**Beh na troch VM:** rovnaký scenár spúšťa `scripts/demo.sh --vm`; výpadok uzla B sa simuluje zahodením "
      "overlay prevádzky (UDP 4789) firewallom na VM `dsd-b`.")
P("Dôkaz, že uzly bežia na troch rôznych hostiteľoch, je v kroku 1 výstupu `demo-vm-vystup.txt`: `docker node ls` "
  "(3 uzly Swarmu) a `docker stack ps dsd` (stĺpec NODE: uzol A na `lima-dsd-a`, B na `lima-dsd-b`, C na `lima-dsd-c`). "
  "Na obhajobe ho doplníme naživo cez `limactl list` a hostname, jadro a IP adresu každej VM (postup v `docs/obhajoba.md`).")

# 10 --------------------------------------------------------------
H1("10. Záver")
P("Zadanie variantu 2 je splnené v základnom aj rozšírenom rozsahu: tri uzly z jedného obrazu s vlastnou "
  "databázou a volume, automatická aj manuálna replikácia, stavový panel, práca počas výpadku, trvalý outbox, "
  "automatická synchronizácia po pripojení, doplnenie prázdneho uzla (anti-entropy), idempotentné opakovanie, "
  "podpísaná medziuzlová komunikácia, health checks, centralizované logy, metriky, "
  "automatické nasadenie a beh na troch VM cez Docker Swarm s overlay sieťou. Jednotný test prešiel vo všetkých "
  "10 krokoch " + ("lokálne aj na troch VM" if VM_OK else "lokálne") + " a 120 automatických testov prechádza.")
P("**Obmedzenia riešenia:**")
bullets([
    "bez prihlasovania používateľov (rozhranie pre dôveryhodnú sieť; proti CSRF chráni kontrola `Origin`),",
    "uzly podpisujú požiadavky jedným zdieľaným kľúčom a prevádzka nie je šifrovaná; v ostrej prevádzke by sme pridali TLS a kľúč pre každý uzol,",
    "konflikty sa nerozhodujú, ale vylučujú pravidlom vlastníka; cudzí záznam nemožno upraviť ani počas výpadku vlastníka,",
    "úplná replikácia bez shardingu – každý uzol drží všetky dáta,",
    "záznamy, ktoré sa stratili s databázou uzla skôr, než ich uzol odoslal, obnoviť nemožno (iný uzol ich nemá),",
    "outbox a inbox sa nečistia (rastú s počtom operácií) a operácia, ktorú príjemca trvalo odmieta, sa opakuje bez limitu,",
    "v Compose sa reštartuje len spadnutý kontajner, nie `unhealthy`; to robí až Swarm,",
    "Dozzle logy len zobrazuje, neuchováva ich (po odstránení kontajnera zmiznú).",
])
P("**Možnosti ďalšieho rozvoja:** efektívnejšia anti-entropy (Merkle strom namiesto celého manifestu), "
  "čistenie potvrdených operácií, TLS a kľúč per uzol, prihlasovanie používateľov a roly, slučovanie súbežných "
  "zmien (napr. pole po poli alebo CRDT) namiesto pravidla vlastníka a Grafana nad existujúcim `/metrics`.")

# Číslo strany v päte (titulná strana bez čísla)
sec = doc.sections[0]
sec.different_first_page_header_footer = True
fp = sec.footer.paragraphs[0] if sec.footer.paragraphs else sec.footer.add_paragraph()
fp.alignment = 1
for kind, text in (("begin", None), (None, " PAGE "), ("separate", None), (None, "1"), ("end", None)):
    r = fp.add_run()
    if kind:
        fc = OxmlElement("w:fldChar"); fc.set(qn("w:fldCharType"), kind); r._r.append(fc)
    elif text.strip() == "PAGE":
        it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve"); it.text = text; r._r.append(it)
    else:
        r.text = text

doc.save(OUT)
print(f"uložené: {OUT}")
