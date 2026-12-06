"""Lokálne operácie so záznamami. Každá zápisová funkcia robí JEDNU transakciu:
zmena v `tickets` + riadok v `outbox` + riadky v `outbox_delivery` pre každý peer.
Buď sa zapíše všetko, alebo nič – operácia sa teda nikdy nestratí a nikdy sa nepošle bez zmeny."""
import uuid
from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from app import config
from app.integrity import compute_checksum, ticket_to_dict

COLUMNS = "id, origin_node, title, description, priority, status, assignee, version, updated_at, deleted, checksum"
EDITABLE = ("title", "description", "priority", "status", "assignee")


class NotFound(Exception):
    """Záznam neexistuje alebo je zmazaný (tombstone)."""


class NotOwner(Exception):
    """Záznam smie meniť len uzol, ktorý ho vytvoril (pravidlo vlastníka)."""


def _now() -> datetime:
    return datetime.now(UTC)


def _seal(ticket: dict) -> dict:
    """Dopočíta checksum z aktuálnych polí záznamu."""
    ticket["checksum"] = compute_checksum(ticket_to_dict(ticket))
    return ticket


def _enqueue(conn, ticket: dict, op_type: str) -> str:
    """Zapíše operáciu do outboxu a pre každý peer riadok doručenia. Volá sa v transakcii zápisu."""
    op_id = str(uuid.uuid4())
    payload = ticket_to_dict(ticket)
    conn.execute(
        "INSERT INTO outbox (op_id, ticket_id, op_type, version, payload) VALUES (%s, %s, %s, %s, %s)",
        (op_id, payload["id"], op_type, payload["version"], Jsonb(payload)),
    )
    for peer in config.PEERS:
        conn.execute("INSERT INTO outbox_delivery (op_id, target_node) VALUES (%s, %s)", (op_id, peer))
    return op_id


def upsert_ticket(conn, ticket: dict) -> None:
    """INSERT nového záznamu alebo UPDATE existujúceho podľa id (používa aj replikácia pri príjme operácie)."""
    conn.execute(
        f"""INSERT INTO tickets ({COLUMNS}) VALUES
            (%(id)s, %(origin_node)s, %(title)s, %(description)s, %(priority)s, %(status)s,
             %(assignee)s, %(version)s, %(updated_at)s, %(deleted)s, %(checksum)s)
            ON CONFLICT (id) DO UPDATE SET
              title = EXCLUDED.title, description = EXCLUDED.description, priority = EXCLUDED.priority,
              status = EXCLUDED.status, assignee = EXCLUDED.assignee, version = EXCLUDED.version,
              updated_at = EXCLUDED.updated_at, deleted = EXCLUDED.deleted, checksum = EXCLUDED.checksum""",
        ticket,
    )


def _lock_own_active(conn, ticket_id: str) -> dict:
    """Načíta a zamkne (FOR UPDATE) záznam, ktorý smie tento uzol meniť. Súbežné zmeny tak nezdvihnú
    verziu dvakrát na tú istú hodnotu."""
    row = conn.execute(f"SELECT {COLUMNS} FROM tickets WHERE id = %s FOR UPDATE", (ticket_id,)).fetchone()
    if row is None or row["deleted"]:
        raise NotFound(ticket_id)
    if row["origin_node"] != config.NODE_ID:
        raise NotOwner(ticket_id)
    return row


def list_tickets(conn, include_deleted: bool = False) -> list[dict]:
    where = "" if include_deleted else "WHERE NOT deleted"
    rows = conn.execute(f"SELECT {COLUMNS} FROM tickets {where} ORDER BY updated_at DESC, id").fetchall()
    return [ticket_to_dict(r) for r in rows]


def get_records(conn, ids: list[str]) -> list[dict]:
    """Plné záznamy podľa ID vrátane zmazaných (tombstone); neznáme ID sa preskočia."""
    rows = conn.execute(f"SELECT {COLUMNS} FROM tickets WHERE id = ANY(%s::uuid[]) ORDER BY id", (ids,)).fetchall()
    return [ticket_to_dict(r) for r in rows]


def get_ticket(conn, ticket_id: str) -> dict:
    row = conn.execute(f"SELECT {COLUMNS} FROM tickets WHERE id = %s", (ticket_id,)).fetchone()
    if row is None or row["deleted"]:
        raise NotFound(ticket_id)
    return ticket_to_dict(row)


def create_ticket(conn, data: dict) -> dict:
    ticket = {
        "id": str(uuid.uuid4()),
        "origin_node": config.NODE_ID,
        "title": data["title"],
        "description": data.get("description", ""),
        "priority": data.get("priority", "stredna"),
        "status": data.get("status", "nova"),
        "assignee": data.get("assignee", ""),
        "version": 1,
        "updated_at": _now(),
        "deleted": False,
    }
    _seal(ticket)
    with conn.transaction():
        upsert_ticket(conn, ticket)
        _enqueue(conn, ticket, "CREATE")
    return ticket_to_dict(ticket)


def update_ticket(conn, ticket_id: str, data: dict) -> dict:
    with conn.transaction():
        ticket = _lock_own_active(conn, ticket_id)
        changes = {k: v for k, v in data.items() if k in EDITABLE and ticket[k] != v}
        if not changes:
            return ticket_to_dict(ticket)  # nič sa nemení: bez novej verzie a bez operácie v outboxe
        ticket.update(changes)
        ticket["version"] += 1
        ticket["updated_at"] = _now()
        _seal(ticket)
        upsert_ticket(conn, ticket)
        _enqueue(conn, ticket, "UPDATE")
    return ticket_to_dict(ticket)


def delete_ticket(conn, ticket_id: str) -> dict:
    """Mazanie = tombstone (deleted=true, verzia +1), aby sa zmazanie replikovalo ako každá iná zmena."""
    with conn.transaction():
        ticket = _lock_own_active(conn, ticket_id)
        ticket["deleted"] = True
        ticket["version"] += 1
        ticket["updated_at"] = _now()
        _seal(ticket)
        upsert_ticket(conn, ticket)
        _enqueue(conn, ticket, "DELETE")
    return ticket_to_dict(ticket)
