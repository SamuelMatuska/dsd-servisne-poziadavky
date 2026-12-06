"""Anti-entropy: uzol si sám dotiahne to, čo mu chýba (pull podľa manifestu).

Push cez outbox doručí zmeny, ktoré vznikli, kým uzol existoval. Uzol s novou prázdnou databázou alebo
s prekrytou stratou dát by sa tak nikdy nedoplnil. Preto uzol periodicky porovná manifest peera so svojím
a stiahne záznamy, ktoré mu lokálne chýbajú alebo majú nižšiu verziu. Pravidlá príjmu sú rovnaké ako pri
replikácii (platný checksum, nemenný pôvod, len vyššia verzia), ale bez inboxu a bez outboxu:
stiahnutý záznam sa ďalej nešíri, každý uzol si ho dotiahne priamo od peera."""
import logging

import httpx

from app import nodeauth, tickets
from app.db import pool
from app.integrity import build_manifest, compute_checksum

log = logging.getLogger("antientropy")

PULL_BATCH = 100       # max. počet ID v jednej požiadavke na /internal/records (limit endpointu je 500)
# Čítanie smie trvať 10 s (manifest môže byť veľký), ale spojenie sa musí nadviazať do 2 s: na nedostupného peera
# (napr. iptables DROP) by inak worker čakal celých 10 s a stál.
MANIFEST_TIMEOUT = httpx.Timeout(10, connect=2)
PULL_TIMEOUT = httpx.Timeout(10, connect=2)


def wanted_ids(local_items: list[dict], remote_items: list[dict]) -> list[str]:
    """ID, ktoré lokálne chýbajú alebo majú nižšiu verziu než u peera (zoradené, aby bol postup deterministický)."""
    local = {i["id"]: i["version"] for i in local_items}
    return sorted(i["id"] for i in remote_items if i["id"] not in local or i["version"] > local[i["id"]])


def is_valid_record(rec: dict) -> bool:
    """Záznam je dôveryhodný, len ak checksum zodpovedá jeho obsahu (kontrola konzistencie, nie autentifikácia)."""
    try:
        return compute_checksum(rec) == rec["checksum"]
    except (KeyError, TypeError):
        return False


def _apply_record(conn, rec: dict) -> bool:
    """Aplikuje jeden stiahnutý záznam v transakcii volajúceho; vráti True, ak sa zapísal."""
    # Rovnaký zámok ako pri príjme operácie (_apply_one): pull sa nepreplietne s pushom toho istého záznamu.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (rec["id"],))
    local = conn.execute("SELECT version, origin_node FROM tickets WHERE id = %s FOR UPDATE", (rec["id"],)).fetchone()
    if local is not None and local["origin_node"] != rec["origin_node"]:
        raise ValueError(f"pôvod záznamu {rec['id']} sa nesmie meniť ({local['origin_node']} -> {rec['origin_node']})")
    if local is not None and rec["version"] <= local["version"]:
        return False
    tickets.upsert_ticket(conn, rec)
    return True


def _pull(url: str, ids: list[str]) -> list[dict]:
    content, headers = nodeauth.signed_request({"ids": ids})  # podpísané sú presne tie bajty, ktoré sa pošlú
    r = httpx.post(f"{url}/internal/records", content=content, headers=headers, timeout=PULL_TIMEOUT)
    r.raise_for_status()
    return r.json()["records"]


def reconcile(peer: str, url: str) -> dict:
    """Porovná manifest peera s lokálnym a stiahne chýbajúce alebo novšie záznamy. Nikdy nevyhodí výnimku:
    chybu (peer offline, nečakaná odpoveď) vráti v `error`. Vráti {"peer", "pulled", "error"}."""
    pulled = 0
    try:
        r = httpx.get(f"{url}/api/manifest", timeout=MANIFEST_TIMEOUT)
        r.raise_for_status()
        remote = r.json()
        with pool.connection() as conn:
            local = build_manifest(tickets.list_tickets(conn, include_deleted=True))
            # list_tickets otvorilo implicitnú transakciu, takže `conn.transaction()` by bol len savepoint a všetko by
            # sa commitlo až na konci (zámky by sa držali počas ďalších HTTP dávok a chyba neskoršej dávky by
            # zahodila aj predošlé). Commit ju ukončí: každý záznam je potom vlastná commitnutá transakcia.
            conn.commit()
            if remote["manifest_hash"] == local["manifest_hash"]:
                return {"peer": peer, "pulled": 0, "error": None}
            wanted = wanted_ids(local["items"], remote["items"])
            for start in range(0, len(wanted), PULL_BATCH):
                batch = wanted[start:start + PULL_BATCH]
                for rec in _pull(url, batch):
                    if rec.get("id") not in batch or not is_valid_record(rec):
                        log.warning("záznam %s od uzla %s odmietnutý: neočakávané ID alebo neplatný checksum",
                                    rec.get("id"), peer)
                        continue
                    try:
                        with conn.transaction():
                            pulled += _apply_record(conn, rec)
                    except Exception as exc:  # jeden zlý záznam (napr. zmena pôvodu) nesmie zastaviť ostatné
                        log.error("záznam %s od uzla %s sa nepodarilo aplikovať: %s", rec.get("id"), peer, exc)
    except Exception as exc:
        return {"peer": peer, "pulled": pulled, "error": f"{type(exc).__name__}: {exc}"}
    return {"peer": peer, "pulled": pulled, "error": None}
