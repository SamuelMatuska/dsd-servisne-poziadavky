"""Integračné testy replikácie – bežia proti spustenému clusteru (`docker compose up -d`)."""
import subprocess
import time
from pathlib import Path
import uuid
from datetime import UTC, datetime

import httpx
import pytest

from app.integrity import compute_checksum
from tests.conftest import NODE_TOKEN, NODE_URLS

ROOT = Path(__file__).resolve().parent.parent
TOKEN = NODE_TOKEN  # rovnaký ako NODE_TOKEN uzlov (.env, predvolene dev-token)
NEW = {"title": "Replikovaná požiadavka", "priority": "stredna"}


def wait_until(fn, timeout=15):
    """Replikácia je asynchrónna (worker beží raz za SYNC_INTERVAL), preto na výsledok čakáme."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return
        time.sleep(0.3)
    raise AssertionError("podmienka nenastala v limite")


def manifest_item(client, ticket_id):
    items = client.get("/api/manifest").json()["items"]
    return next((i for i in items if i["id"] == ticket_id), None)


def manifest_hash(client):
    return client.get("/api/manifest").json()["manifest_hash"]


def make_payload(version, title="ručne zostavený", ticket_id=None):
    """Platný stav záznamu s vlastným checksumom (ako by ho poslal uzol A)."""
    p = {
        "id": ticket_id or str(uuid.uuid4()), "origin_node": "A", "title": title, "description": "",
        "priority": "stredna", "status": "nova", "assignee": "", "version": version, "deleted": False,
        "updated_at": datetime.now(UTC).isoformat(timespec="microseconds"),
    }
    p["checksum"] = compute_checksum(p)
    return p


def make_op(payload, op_type="CREATE"):
    return {"op_id": str(uuid.uuid4()), "op_type": op_type, "ticket_id": payload["id"],
            "version": payload["version"], "source_node": "A", "payload": payload}


def replicate(client, ops, token=TOKEN):
    return client.post("/internal/replicate", json={"ops": ops}, headers={"X-Node-Token": token})


def partition(action, node):
    subprocess.run([str(ROOT / "scripts/partition.sh"), action, node], check=True, capture_output=True, cwd=ROOT)


def test_create_replicates_to_all(node_a, node_b, node_c):
    t = node_a.post("/api/tickets", json=NEW).json()
    for node in (node_b, node_c):
        wait_until(lambda: manifest_item(node, t["id"]) is not None)
        assert manifest_item(node, t["id"])["checksum"] == t["checksum"]


def test_update_and_delete_replicate(node_a, node_b, node_c):
    t = node_a.post("/api/tickets", json=NEW).json()
    node_a.put(f"/api/tickets/{t['id']}", json={"status": "riesi_sa"})
    for node in (node_b, node_c):
        wait_until(lambda: (manifest_item(node, t["id"]) or {}).get("version") == 2)
    deleted = node_a.delete(f"/api/tickets/{t['id']}").json()
    for node in (node_b, node_c):
        wait_until(lambda: (manifest_item(node, t["id"]) or {}).get("deleted") is True)
        item = manifest_item(node, t["id"])
        assert (item["version"], item["checksum"]) == (3, deleted["checksum"])
        assert node.get(f"/api/tickets/{t['id']}").status_code == 404


def test_replay_same_batch_is_idempotent(node_a, node_b):
    t = node_a.post("/api/tickets", json=NEW).json()
    op = make_op(t)
    first = replicate(node_b, [op])
    assert first.status_code == 200 and op["op_id"] in first.json()["acked"]
    hash_after_first = manifest_hash(node_b)
    second = replicate(node_b, [op])
    assert op["op_id"] in second.json()["acked"]
    assert manifest_hash(node_b) == hash_after_first


def test_out_of_order(node_a, node_b, node_c):
    base = make_payload(1)
    v1 = make_op(base, "CREATE")
    v2 = make_op({**make_payload(2, "po úprave", base["id"])}, "UPDATE")
    # Na B príde najprv v2 a až potom v1: výsledná verzia musí byť 2 (staršia sa ignoruje).
    assert v2["op_id"] in replicate(node_b, [v2]).json()["acked"]
    assert v1["op_id"] in replicate(node_b, [v1]).json()["acked"]
    assert manifest_item(node_b, base["id"])["version"] == 2
    # Rovnaký záznam doručíme aj na A a C, aby cluster ostal zhodný pre ostatné testy.
    for node in (node_a, node_c):
        replicate(node, [v1, v2])


def test_bad_checksum_rejected(node_b):
    payload = make_payload(1)
    payload["title"] = "podvrhnutý názov"  # checksum už nesedí
    op = make_op(payload)
    r = replicate(node_b, [op])
    assert r.status_code == 200
    assert op["op_id"] not in r.json()["acked"]
    assert manifest_item(node_b, payload["id"]) is None


@pytest.mark.parametrize("token", ["zly-token", ""])
def test_bad_token_401(node_b, token):
    assert replicate(node_b, [], token=token).status_code == 401
    assert node_b.post("/internal/replicate", json={"ops": []}).status_code == 401


def test_sync_with_empty_outbox_still_fails_when_peer_down(node_a, node_b, node_c):
    wait_until(lambda: len({manifest_hash(n) for n in (node_a, node_b, node_c)}) == 1)
    assert node_c.post("/api/sync").status_code == 200  # všetko doručené, peeri žijú
    partition("cut", "b")
    try:
        r = node_c.post("/api/sync")  # C nemá čo poslať, ale B je nedostupný -> nesmie hlásiť úspech
        assert r.status_code == 503
        result_b = next(x for x in r.json()["results"] if x["peer"] == "B")
        assert result_b["ok"] is False and result_b["pending"] == 0 and "nič nečaká" in result_b["error"]
        result_a = next(x for x in r.json()["results"] if x["peer"] == "A")
        assert result_a["ok"] is True  # A žije, nemá nič čakajúce
    finally:
        partition("heal", "b")
    wait_until(lambda: len({manifest_hash(n) for n in (node_a, node_b, node_c)}) == 1, timeout=25)


def test_sync_ok_and_status_when_all_up(node_a):
    r = node_a.post("/api/sync")
    assert r.status_code == 200
    assert {x["peer"] for x in r.json()["results"]} == {"B", "C"}
    status = node_a.get("/api/status").json()
    assert status["node"] == "A"
    assert set(status["peers"]) == {"B", "C"}
    assert status["peers"]["B"]["online"] is True
    assert len(status["manifest_hash"]) == 64


def test_sync_fails_safely_when_peer_down(node_a, node_b, node_c):
    partition("cut", "b")
    try:
        ta = node_a.post("/api/tickets", json=NEW).json()
        tb = node_b.post("/api/tickets", json=NEW).json()  # B funguje lokálne aj počas výpadku
        r = node_a.post("/api/sync")
        assert r.status_code == 503
        result_b = next(x for x in r.json()["results"] if x["peer"] == "B")
        assert result_b["ok"] is False and result_b["pending"] > 0
        assert node_a.get("/api/status").json()["peers"]["B"]["pending"] > 0
        wait_until(lambda: manifest_item(node_c, ta["id"]) is not None)  # C záznam z A dostal
        assert manifest_item(node_c, tb["id"]) is None  # záznam z B sa k nim nedostal
    finally:
        partition("heal", "b")
    wait_until(lambda: len({manifest_hash(n) for n in (node_a, node_b, node_c)}) == 1, timeout=25)
    assert manifest_item(node_a, tb["id"]) is not None
    hash_before = manifest_hash(node_a)
    assert node_a.post("/api/sync").status_code == 200
    assert manifest_hash(node_a) == hash_before


# ---------------------------------------------------------------- opravy z review (Task 2)

def test_replicate_rejects_more_than_500_ops(node_b):
    assert replicate(node_b, [{}] * 501).status_code == 422
    r = replicate(node_b, [{}] * 500)  # na limite: nevalidné operácie sa len nepotvrdia
    assert r.status_code == 200 and r.json()["acked"] == []


def test_sync_when_already_running_returns_quickly_and_keeps_pool(node_a):
    """Keď synchronizáciu drží iný proces (zámok 42 v DB uzla A), /api/sync nesmie čakať ani držať spojenie z poolu."""
    holder = subprocess.Popen(
        ["docker", "compose", "exec", "-T", "node-a-db", "psql", "-U", "tickets", "-d", "tickets", "-c",
         "SELECT pg_advisory_lock(42); SELECT pg_sleep(5);"],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(2)  # zámok je držaný
        started = time.time()
        for _ in range(15):  # viac pokusov než veľkosť poolu (10): spojenia sa musia vracať
            r = node_a.post("/api/sync")
            assert r.status_code == 409 and r.json()["already_running"] is True
        assert time.time() - started < 4
        assert node_a.get("/health").status_code == 200
    finally:
        holder.wait(timeout=20)  # zámok sa uvoľní skončením session
    assert node_a.post("/api/sync").status_code == 200


class _FakeConn:
    """Minimálna náhrada spojenia: pg_try_advisory_lock vždy uspeje."""
    def execute(self, sql, params=()):
        class Result:
            def fetchone(self):
                return {"ok": True}
        return Result()


class _FakePool:
    def connection(self):
        class Ctx:
            def __enter__(self):
                return _FakeConn()

            def __exit__(self, *exc):
                return False
        return Ctx()


def test_sync_all_continues_after_unexpected_error(monkeypatch):
    from app import replication

    def fake_push(peer, url):
        if peer == "B":
            raise ValueError("zlá odpoveď peera")  # nie HTTP chyba
        return {"peer": peer, "ok": True, "sent": 1, "acked": 1, "pending": 0, "error": None}

    monkeypatch.setattr(replication, "pool", _FakePool())
    monkeypatch.setattr(replication.config, "PEERS", {"B": "http://b", "C": "http://c"})
    monkeypatch.setattr(replication, "push_to_peer", fake_push)
    monkeypatch.setattr(replication, "_pending_or_none", lambda peer: 3)
    outcome = replication.sync_all()
    by_peer = {r["peer"]: r for r in outcome["results"]}
    assert outcome["already_running"] is False
    assert by_peer["B"]["ok"] is False and "zlá odpoveď" in by_peer["B"]["error"] and by_peer["B"]["pending"] == 3
    assert by_peer["C"]["ok"] is True  # ostatní peeri pokračujú


# ---------------------------------------------------------------- kontrola pôvodu pri príjme (N2)
# Je to kontrola konzistencie, nie autentifikácia: token je zdieľaný, uzol sa môže vydávať za iný.

def test_op_with_source_node_different_from_payload_origin_not_acked(node_b):
    payload = make_payload(1)  # origin_node = A
    op = {**make_op(payload), "source_node": "C"}  # posiela sa ako od C
    r = replicate(node_b, [op])
    assert op["op_id"] not in r.json()["acked"]
    assert manifest_item(node_b, payload["id"]) is None


def test_op_changing_origin_of_existing_ticket_not_acked(node_b):
    first = make_payload(1)  # vlastník A
    op_first = make_op(first)
    assert op_first["op_id"] in replicate(node_b, [op_first]).json()["acked"]
    for url in (NODE_URLS["A"], NODE_URLS["C"]):  # aby cluster ostal zhodný pre ostatné testy
        with httpx.Client(base_url=url, timeout=10) as c:
            replicate(c, [op_first])
    hijack = {**first, "origin_node": "C", "version": 2, "title": "cudzí vlastník"}
    hijack["checksum"] = compute_checksum(hijack)
    op = {**make_op(hijack, "UPDATE"), "source_node": "C"}  # checksum aj hlavička sedia, ale pôvod sa mení
    r = replicate(node_b, [op])
    assert op["op_id"] not in r.json()["acked"]
    item = manifest_item(node_b, first["id"])
    assert (item["origin_node"], item["version"]) == ("A", 1)


def test_op_with_origin_equal_to_receiving_node_is_accepted(node_a):
    """Uzol A smie dostať záznam s pôvodom A (napr. opakované doručenie); kontrola sa týka len source_node vs. origin."""
    payload = make_payload(1)
    op = make_op(payload)
    assert op["op_id"] in replicate(node_a, [op]).json()["acked"]
    # vyrovnanie: rovnaký záznam aj na B a C, aby cluster ostal zhodný
    for url in (NODE_URLS["B"], NODE_URLS["C"]):
        with httpx.Client(base_url=url, timeout=10) as c:
            replicate(c, [op])


def test_node_survives_database_restart(node_b):
    """Pool zahodí pokazené spojenia (check_connection): po reštarte samotnej DB musí API hneď odpovedať 200."""
    subprocess.run(["docker", "compose", "restart", "node-b-db"], check=True, capture_output=True, cwd=ROOT)
    assert node_b.get("/api/tickets").status_code == 200
