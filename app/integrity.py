"""Integrita dát: checksum záznamu a manifest uzla (čisté funkcie, bez databázy)."""
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from app import config

# Polia, z ktorých sa počíta checksum (poradie nehrá rolu, JSON sa zoraďuje podľa kľúčov).
CHECKSUM_FIELDS = (
    "id", "origin_node", "title", "description", "priority",
    "status", "assignee", "version", "deleted", "updated_at",
)


def ticket_to_dict(row: dict) -> dict:
    """Riadok z DB -> JSON-kompatibilný dict (UUID ako text, čas ako ISO s mikrosekundami v UTC).
    Pevný formát času je dôležitý: checksum sa počíta z textu, musí byť na všetkých uzloch rovnaký."""
    out = dict(row)
    if isinstance(out.get("id"), UUID):
        out["id"] = str(out["id"])
    if isinstance(out.get("updated_at"), datetime):
        out["updated_at"] = out["updated_at"].astimezone(UTC).isoformat(timespec="microseconds")
    return out


def compute_checksum(t: dict) -> str:
    """SHA-256 z kanonického JSON (zoradené kľúče) vybraných polí záznamu."""
    canonical = json.dumps({k: t[k] for k in CHECKSUM_FIELDS}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_manifest(rows: list[dict]) -> dict:
    """Manifest uzla: počty + zoznam (id, origin, version, deleted, checksum) zoradený podľa id
    a manifest_hash z celého zoznamu. Zhodné uzly majú zhodný manifest_hash.

    Checksum sa tu PREPOČÍTA z polí záznamu (nie z uloženého stĺpca). Ak niekto zmení riadok priamo v DB,
    jeho uložený checksum prestane sedieť: ID takého záznamu sa objaví v `checksum_errors`
    a hash uzla sa líši od zdravých uzlov."""
    items, checksum_errors = [], []
    for r in rows:
        actual = compute_checksum(r)
        if actual != r["checksum"]:
            checksum_errors.append(r["id"])
        items.append({"id": r["id"], "origin_node": r["origin_node"], "version": r["version"],
                      "deleted": r["deleted"], "checksum": actual})
    items.sort(key=lambda i: i["id"])
    lines = [f"{i['id']}|{i['origin_node']}|{i['version']}|{i['deleted']}|{i['checksum']}" for i in items]
    deleted = sum(1 for i in items if i["deleted"])
    return {
        "node": config.NODE_ID,
        "count_total": len(items),
        "count_active": len(items) - deleted,
        "count_deleted": deleted,
        "checksum_errors": sorted(checksum_errors),
        "items": items,
        "manifest_hash": hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest(),
    }
