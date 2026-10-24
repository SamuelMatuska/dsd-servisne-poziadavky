"""Unit testy čistých funkcií integrity (bez databázy a bez bežiaceho clusteru)."""
from app.integrity import build_manifest, compute_checksum


def _ticket(**override):
    t = {
        "id": "11111111-1111-1111-1111-111111111111",
        "origin_node": "A",
        "title": "Nefunguje tlačiareň",
        "description": "Zasekáva papier",
        "priority": "stredna",
        "status": "nova",
        "assignee": "",
        "version": 1,
        "deleted": False,
        "updated_at": "2026-10-24T10:00:00.000000+00:00",
    }
    t.update(override)
    t["checksum"] = compute_checksum(t)
    return t


def test_checksum_stable_and_key_order_independent():
    t = _ticket()
    reordered = dict(reversed(list(t.items())))
    assert compute_checksum(t) == compute_checksum(reordered)
    assert len(compute_checksum(t)) == 64
    assert compute_checksum(t) != compute_checksum({**t, "title": "Iný názov"})


def test_manifest_hash_equal_for_same_rows_in_any_order():
    rows = [_ticket(id=f"00000000-0000-0000-0000-00000000000{i}") for i in range(1, 4)]
    m1 = build_manifest(rows)
    m2 = build_manifest(list(reversed(rows)))
    assert m1["manifest_hash"] == m2["manifest_hash"]
    assert [i["id"] for i in m1["items"]] == sorted(r["id"] for r in rows)


def test_manifest_counts_tombstones():
    rows = [
        _ticket(id="00000000-0000-0000-0000-000000000001"),
        _ticket(id="00000000-0000-0000-0000-000000000002", deleted=True, version=2),
    ]
    m = build_manifest(rows)
    assert (m["count_total"], m["count_active"], m["count_deleted"]) == (2, 1, 1)
    assert m["items"][1]["deleted"] is True


def test_manifest_detects_tampered_row_and_hashes_recomputed_checksum():
    good = _ticket(id="00000000-0000-0000-0000-000000000001")
    tampered = {**_ticket(id="00000000-0000-0000-0000-000000000002"), "title": "zmenené priamo v DB"}  # checksum je starý
    m = build_manifest([good, tampered])
    assert m["checksum_errors"] == [tampered["id"]]
    # v manifeste je prepočítaný checksum (nie uložený), takže poškodený uzol má iný hash než zdravý
    item = next(i for i in m["items"] if i["id"] == tampered["id"])
    assert item["checksum"] == compute_checksum(tampered) != tampered["checksum"]
    assert m["manifest_hash"] != build_manifest([good, _ticket(id=tampered["id"])])["manifest_hash"]


def test_manifest_without_tampering_has_no_checksum_errors():
    assert build_manifest([_ticket()])["checksum_errors"] == []
