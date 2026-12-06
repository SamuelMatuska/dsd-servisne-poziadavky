"""Replikácia medzi uzlami (at-least-once + idempotentný príjem).

Princíp: každá zmena sa najprv bezpečne uloží do outboxu (v tej istej transakcii ako zmena dát).
Odosielateľ ju posiela peerom, kým nedostane potvrdenie (ack). Príjemca si pamätá spracované op_id
v inboxe, takže opakované doručenie nespôsobí duplicitu. Takto uzly konvergujú aj po výpadku."""
import logging
from concurrent.futures import ThreadPoolExecutor

import httpx

from app import config, nodeauth, tickets
from app.db import pool
from app.integrity import build_manifest, compute_checksum

log = logging.getLogger("replication")

BATCH_SIZE = 100       # max. počet operácií v jednej požiadavke
PUSH_TIMEOUT = 3       # s – čakanie na odpoveď peera
HEALTH_TIMEOUT = 1     # s – kontrola, či peer žije
SYNC_LOCK = 42         # pg_advisory_lock: worker a /api/sync nepošlú tú istú dávku naraz


# ---------------------------------------------------------------- príjem

def _is_valid(op: dict) -> bool:
    """Operácia je dôveryhodná, len ak checksum zodpovedá obsahu a hlavička súhlasí s payloadom.
    Uzly posielajú len vlastné záznamy priamo (bez sprostredkovania), preto source_node == origin_node.
    Je to kontrola konzistencie; odosielateľa overuje podpis požiadavky (app/nodeauth.py), jeho zhodu
    s source_node kontroluje apply_ops."""
    try:
        p = op["payload"]
        return (compute_checksum(p) == p["checksum"]
                and p["id"] == op["ticket_id"] and p["version"] == op["version"]
                and op["source_node"] == p["origin_node"])
    except (KeyError, TypeError):
        return False


def _apply_one(conn, op: dict) -> None:
    """Spracuje jednu operáciu v rámci transakcie volajúceho."""
    payload = op["payload"]
    # Zámok na ticket_id aj pre záznam, ktorý ešte neexistuje (FOR UPDATE by nemal čo zamknúť).
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (op["ticket_id"],))
    if conn.execute("SELECT 1 FROM inbox WHERE op_id = %s", (op["op_id"],)).fetchone():
        return  # už spracované -> idempotencia, len znova potvrdíme
    local = conn.execute("SELECT version, origin_node FROM tickets WHERE id = %s FOR UPDATE",
                         (op["ticket_id"],)).fetchone()
    if local is not None and local["origin_node"] != payload["origin_node"]:
        raise ValueError(f"pôvod záznamu {op['ticket_id']} sa nesmie meniť ({local['origin_node']} -> {payload['origin_node']})")
    # Prijmeme len novšiu verziu; staršia znamená, že operácie prišli v nesprávnom poradí.
    applied = local is None or payload["version"] > local["version"]
    if applied:
        tickets.upsert_ticket(conn, payload)
    conn.execute(
        "INSERT INTO inbox (op_id, source_node, op_type, ticket_id, applied) VALUES (%s, %s, %s, %s, %s)",
        (op["op_id"], op["source_node"], op["op_type"], op["ticket_id"], applied),
    )


def apply_ops(conn, ops: list[dict], sender: str) -> list[str]:
    """Aplikuje prijaté operácie a vráti op_id, ktoré môže odosielateľ považovať za doručené.
    `sender` je X-Node-Id z overeného podpisu: operácia s iným source_node sa nepotvrdí.
    Každá operácia má vlastnú transakciu, aby chyba jednej nezrušila ostatné."""
    acked = []
    for op in ops:
        if not isinstance(op, dict) or op.get("source_node") != sender:
            log.warning("operácia %s odmietnutá: source_node nezodpovedá podpísanému uzlu %s",
                        op.get("op_id") if isinstance(op, dict) else None, sender)
            continue  # nepotvrdíme
        if not _is_valid(op):
            log.warning("operácia %s odmietnutá: neplatný checksum alebo hlavička", op.get("op_id"))
            continue  # nepotvrdíme -> odosielateľ ju skúsi znova
        try:
            with conn.transaction():
                _apply_one(conn, op)
            acked.append(op["op_id"])
        except Exception as exc:
            log.error("operáciu %s sa nepodarilo spracovať alebo bola odmietnutá: %s", op.get("op_id"), exc)
    return acked


# ---------------------------------------------------------------- odoslanie

def _fetch_batch(conn, peer: str) -> list[dict]:
    rows = conn.execute(
        """SELECT o.op_id::text AS op_id, o.op_type, o.ticket_id::text AS ticket_id, o.version, o.payload
           FROM outbox o JOIN outbox_delivery d USING (op_id)
           WHERE d.target_node = %s AND d.delivered_at IS NULL
           ORDER BY o.seq LIMIT %s""",
        (peer, BATCH_SIZE),
    ).fetchall()
    return [{**r, "source_node": config.NODE_ID} for r in rows]


def _mark_delivered(conn, peer: str, op_ids: list[str]) -> None:
    conn.execute(
        "UPDATE outbox_delivery SET delivered_at = now(), last_error = NULL "
        "WHERE target_node = %s AND op_id = ANY(%s::uuid[])",
        (peer, op_ids),
    )


def _mark_failed(conn, peer: str, op_ids: list[str], error: str) -> None:
    """Operácia ostáva v outboxe (nikdy sa nemaže pri chybe); zaznamenáme len pokus a dôvod."""
    conn.execute(
        "UPDATE outbox_delivery SET attempts = attempts + 1, last_error = %s "
        "WHERE target_node = %s AND op_id = ANY(%s::uuid[])",
        (error, peer, op_ids),
    )


def _post_batch(url: str, ops: list[dict]) -> list[str]:
    content, headers = nodeauth.signed_request({"ops": ops})  # podpísané sú presne tie bajty, ktoré sa pošlú
    r = httpx.post(f"{url}/internal/replicate", content=content, headers=headers, timeout=PUSH_TIMEOUT)
    r.raise_for_status()
    return r.json()["acked"]


def pending_counts(conn) -> dict[str, int]:
    """Počet nedoručených operácií per peer (0 aj pre peerov bez čakajúcich operácií)."""
    counts = dict.fromkeys(config.PEERS, 0)
    rows = conn.execute("SELECT target_node, count(*) AS n FROM outbox_delivery "
                        "WHERE delivered_at IS NULL GROUP BY target_node").fetchall()
    counts.update({r["target_node"]: r["n"] for r in rows})
    return counts


def push_to_peer(peer: str, url: str) -> dict:
    """Pošle peerovi všetky čakajúce operácie po dávkach (podľa seq). Pri chybe operácie ostanú v outboxe."""
    sent = acked_total = 0
    error = None
    with pool.connection() as conn:
        while True:
            batch = _fetch_batch(conn, peer)
            if not batch:
                # Nič nečaká: bez kontroly by sync "uspel" aj s odpojeným peerom, preto overíme aspoň jeho dostupnosť.
                if sent == 0 and not _is_online(url):
                    error = "uzol nedostupný (nič nečaká)"
                break
            ids = [op["op_id"] for op in batch]
            sent += len(batch)
            try:
                acked = _post_batch(url, batch)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                _mark_failed(conn, peer, ids, error)
                conn.commit()
                break
            _mark_delivered(conn, peer, acked)
            conn.commit()  # potvrdenie zapíšeme hneď; keby proces spadol, najviac sa dávka pošle znova (idempotencia)
            acked_total += len(acked)
            if len(acked) < len(ids):
                error = f"peer nepotvrdil {len(ids) - len(acked)} operácií"
                _mark_failed(conn, peer, [i for i in ids if i not in acked], error)
                conn.commit()
                break
            if len(batch) < BATCH_SIZE:
                break
        pending = pending_counts(conn).get(peer, 0)
    return {"peer": peer, "ok": error is None, "sent": sent, "acked": acked_total,
            "pending": pending, "error": error}


def _pending_or_none(peer: str) -> int | None:
    """Počet čakajúcich operácií pre peera; None, ak ho nevieme zistiť (napr. databáza práve zlyhala)."""
    try:
        with pool.connection() as conn:
            return pending_counts(conn).get(peer, 0)
    except Exception:
        return None


def sync_all(only: list[str] | None = None) -> dict:
    """Pošle čakajúce operácie všetkým peerom (alebo len vybraným).

    Zámok (pg_try_advisory_lock) zabráni súbehu workera a /api/sync, aby sa tá istá dávka neposlala naraz.
    Používame NEčakajúci variant: ak synchronizácia už beží, hneď to oznámime a nedržíme spojenie z poolu
    (opakované klikanie na tlačidlo tak nevyčerpá pool). Chyba jedného peera neblokuje ostatných.
    Vráti {"already_running": bool, "results": [výsledok per peer]}."""
    results = []
    with pool.connection() as lock_conn:
        if not lock_conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (SYNC_LOCK,)).fetchone()["ok"]:
            return {"already_running": True, "results": []}
        try:
            for peer, url in config.PEERS.items():
                if only is not None and peer not in only:
                    continue
                try:
                    results.append(push_to_peer(peer, url))
                except Exception as exc:  # chyba DB, nečakaná odpoveď... nesmie zastaviť ostatných peerov
                    log.error("synchronizácia s uzlom %s zlyhala: %s", peer, exc)
                    results.append({"peer": peer, "ok": False, "sent": 0, "acked": 0,
                                    "pending": _pending_or_none(peer), "error": f"{type(exc).__name__}: {exc}"})
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (SYNC_LOCK,))
    return {"already_running": False, "results": results}


# ---------------------------------------------------------------- stav

def _is_online(url: str) -> bool:
    try:
        return httpx.get(f"{url}/health", timeout=HEALTH_TIMEOUT).status_code == 200
    except httpx.HTTPError:
        return False


def _last_errors(conn) -> dict[str, str | None]:
    rows = conn.execute(
        "SELECT DISTINCT ON (target_node) target_node, last_error FROM outbox_delivery "
        "WHERE delivered_at IS NULL AND last_error IS NOT NULL ORDER BY target_node, attempts DESC"
    ).fetchall()
    return {r["target_node"]: r["last_error"] for r in rows}


def node_status(check_peers: bool = True) -> dict:
    """Stav tohto uzla a jeho peerov pre stavový panel. check_peers=False preskočí kontrolu dostupnosti
    peerov (rýchla odpoveď, keď sa nás pýta iný uzol a stačia mu naše údaje)."""
    with pool.connection() as conn:
        pending = pending_counts(conn)
        errors = _last_errors(conn)
        manifest = build_manifest(tickets.list_tickets(conn, include_deleted=True))
    with ThreadPoolExecutor() as ex:  # health checky naraz: offline uzol tak nespomalí panel viac než o 1 s
        online = dict(zip(config.PEERS, ex.map(_is_online, config.PEERS.values()) if check_peers else []))
    peers = {
        name: {"url": url, "online": online.get(name), "pending": pending[name], "last_error": errors.get(name)}
        for name, url in config.PEERS.items()
    }
    return {"node": config.NODE_ID, "peers": peers, "manifest_hash": manifest["manifest_hash"],
            "count_active": manifest["count_active"], "count_deleted": manifest["count_deleted"],
            "checksum_errors": len(manifest["checksum_errors"])}
