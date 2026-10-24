"""Integračné testy lokálneho API jedného uzla (bez replikácie)."""
import shutil
import subprocess
import time
import uuid

import pytest

NEW = {"title": "Nefunguje tlačiareň", "description": "Zasekáva papier", "priority": "vysoka"}


def _wait_until(fn, timeout=15):
    """Počká, kým podmienka platí (replikácia je asynchrónna)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return
        time.sleep(0.3)
    raise AssertionError("podmienka nenastala v limite")


def _create(client, **override):
    r = client.post("/api/tickets", json={**NEW, **override})
    assert r.status_code == 201, r.text
    return r.json()


def test_health(node_a):
    r = node_a.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "node": "A"}


def test_create_ticket_sets_origin_version_checksum(node_a):
    t = _create(node_a)
    assert t["origin_node"] == "A"
    assert t["version"] == 1
    assert len(t["checksum"]) == 64
    assert str(uuid.UUID(t["id"])) == t["id"]
    assert (t["status"], t["deleted"]) == ("nova", False)


def test_update_increments_version(node_a):
    t = _create(node_a)
    r = node_a.put(f"/api/tickets/{t['id']}", json={"status": "riesi_sa"})
    assert r.status_code == 200
    updated = r.json()
    assert updated["version"] == 2
    assert updated["status"] == "riesi_sa"
    assert updated["title"] == t["title"]  # nezmenené polia ostávajú
    assert updated["checksum"] != t["checksum"]


def test_delete_is_tombstone(node_a):
    t = _create(node_a)
    r = node_a.delete(f"/api/tickets/{t['id']}")
    assert r.status_code == 200
    assert r.json()["deleted"] is True

    assert t["id"] not in [x["id"] for x in node_a.get("/api/tickets").json()]
    manifest = node_a.get("/api/manifest").json()
    assert manifest["count_deleted"] >= 1
    item = next(i for i in manifest["items"] if i["id"] == t["id"])
    assert item["deleted"] is True


def test_manifest_lists_created_ticket(node_a):
    t = _create(node_a)
    manifest = node_a.get("/api/manifest").json()
    assert manifest["node"] == "A"
    assert manifest["count_total"] == manifest["count_active"] + manifest["count_deleted"]
    assert len(manifest["manifest_hash"]) == 64
    item = next(i for i in manifest["items"] if i["id"] == t["id"])
    assert item["checksum"] == t["checksum"]


def test_update_foreign_ticket_forbidden(node_a, node_b):
    t = _create(node_a)
    _wait_until(lambda: node_b.get(f"/api/tickets/{t['id']}").status_code == 200)
    r = node_b.put(f"/api/tickets/{t['id']}", json={"status": "vyriesena"})
    assert r.status_code == 403


def test_update_deleted_ticket_404(node_a):
    t = _create(node_a)
    node_a.delete(f"/api/tickets/{t['id']}")
    r = node_a.put(f"/api/tickets/{t['id']}", json={"status": "vyriesena"})
    assert r.status_code == 404
    assert node_a.get(f"/api/tickets/{t['id']}").status_code == 404


def test_unknown_ticket_404(node_a):
    assert node_a.get(f"/api/tickets/{uuid.uuid4()}").status_code == 404


@pytest.mark.parametrize("field,value", [("priority", "kriticka"), ("status", "hotovo"), ("title", "")])
def test_invalid_values_422(node_a, field, value):
    r = node_a.post("/api/tickets", json={**NEW, field: value})
    assert r.status_code == 422


def test_invalid_priority_422_on_update(node_a):
    t = _create(node_a)
    r = node_a.put(f"/api/tickets/{t['id']}", json={"priority": "kriticka"})
    assert r.status_code == 422


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker nie je dostupný")
def test_write_enqueues_outbox_for_every_peer(node_a):
    """Jedna zmena = 1 riadok v outboxe + 1 riadok doručenia na každý peer (B, C)."""
    t = _create(node_a)
    sql = (
        "SELECT o.op_type, o.version, d.target_node FROM outbox o "
        "JOIN outbox_delivery d USING (op_id) "
        f"WHERE o.ticket_id = '{t['id']}' ORDER BY d.target_node"
    )
    out = subprocess.run(
        ["docker", "compose", "exec", "-T", "node-a-db", "psql", "-U", "tickets", "-d", "tickets",
         "-At", "-F", ",", "-c", sql],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert out == ["CREATE,1,B", "CREATE,1,C"]


def test_stored_checksum_matches_recomputed_after_roundtrip(node_a):
    """Čas v DB (mikrosekundy) a v odpovedi musí dať rovnaký checksum – inak by replikácia odmietala operácie."""
    from app.integrity import compute_checksum
    t = _create(node_a)
    node_a.put(f"/api/tickets/{t['id']}", json={"assignee": "Peter"})
    fetched = node_a.get(f"/api/tickets/{t['id']}").json()
    assert compute_checksum(fetched) == fetched["checksum"]


def test_malformed_ticket_id_422(node_a):
    assert node_a.get("/api/tickets/nie-je-uuid").status_code == 422


@pytest.mark.parametrize("body", [{}, {"status": "nova"}, {"title": NEW["title"], "priority": "vysoka"}])
def test_update_without_change_keeps_version_and_outbox(node_a, body):
    """PUT, ktorý nič nemení (prázdne telo / rovnaké hodnoty), nezvýši verziu ani nevytvorí operáciu."""
    t = _create(node_a)
    r = node_a.put(f"/api/tickets/{t['id']}", json=body)
    assert r.status_code == 200
    assert r.json() == t
    if shutil.which("docker"):
        sql = f"SELECT count(*) FROM outbox WHERE ticket_id = '{t['id']}'"
        out = subprocess.run(
            ["docker", "compose", "exec", "-T", "node-a-db", "psql", "-U", "tickets", "-d", "tickets", "-At", "-c", sql],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert out == "1"  # iba pôvodné CREATE
