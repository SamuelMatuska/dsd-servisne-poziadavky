"""Anti-entropy (pull podľa manifestu): čisté funkcie + integračné testy proti bežiacemu clusteru."""
import json
import os
import subprocess
import sys

import pytest

from app import antientropy, worker
from tests.test_replication import (NEW, ROOT, TOKEN, make_payload, manifest_hash, manifest_item, wait_until)


def records(client, ids, token=TOKEN):
    return client.post("/internal/records", json={"ids": ids}, headers={"X-Node-Token": token})


def psql(node: str, sql: str) -> str:
    """SQL priamo v databáze uzla (simulácia uzla, ktorému záznam chýba alebo je zastaraný)."""
    r = subprocess.run(["docker", "compose", "exec", "-T", f"node-{node}-db", "psql", "-U", "tickets", "-d", "tickets",
                        "-tA", "-c", sql], check=True, capture_output=True, text=True, cwd=ROOT)
    return r.stdout.strip()


def converged(*nodes):
    return len({manifest_hash(n) for n in nodes}) == 1


# ---------------------------------------------------------------- čisté funkcie

def _item(i, version):
    return {"id": i, "origin_node": "A", "version": version, "deleted": False, "checksum": "x"}


def test_wanted_ids_missing_and_lower_version_only():
    remote = [_item("1", 1), _item("2", 2), _item("3", 1), _item("4", 3)]
    local = [_item("2", 2), _item("3", 2), _item("4", 1)]
    # 1 chýba lokálne, 4 má lokálne nižšiu verziu; 2 je rovnaké a 3 má lokálne vyššiu -> nesťahujeme
    assert antientropy.wanted_ids(local, remote) == ["1", "4"]


def test_wanted_ids_empty_local_wants_everything():
    assert antientropy.wanted_ids([], [_item("b", 1), _item("a", 1)]) == ["a", "b"]


def test_record_validity_requires_matching_checksum():
    good = make_payload(1)
    assert antientropy.is_valid_record(good) is True
    assert antientropy.is_valid_record({**good, "title": "podvrhnutý"}) is False
    assert antientropy.is_valid_record({"id": "bez-checksumu"}) is False


# ---------------------------------------------------------------- worker

def test_run_anti_entropy_survives_failing_peer_and_logs_event(monkeypatch, capsys):
    monkeypatch.setattr(worker.config, "PEERS", {"B": "http://b", "C": "http://c"})

    def fake_reconcile(peer, url):
        if peer == "B":
            raise RuntimeError("peer je vypnutý")  # reconcile samo chyby zachytáva; worker sa musí chrániť aj tak
        return {"peer": peer, "pulled": 2, "error": None}

    monkeypatch.setattr(worker.antientropy, "reconcile", fake_reconcile)
    worker.run_anti_entropy()  # nesmie vyhodiť výnimku
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    by_peer = {e["peer"]: e for e in events if e["event"] == "anti_entropy"}
    assert "peer je vypnutý" in by_peer["B"]["error"]
    assert by_peer["C"]["pulled"] == 2 and by_peer["C"]["error"] is None


def test_anti_entropy_interval_default_is_15():
    env = {k: v for k, v in os.environ.items() if k != "ANTI_ENTROPY_INTERVAL"}
    env["NODE_ID"] = "A"
    r = subprocess.run([sys.executable, "-c", "import app.config as c; print(c.ANTI_ENTROPY_INTERVAL)"], cwd=ROOT,
                       env=env, capture_output=True, text=True)
    assert r.stdout.strip() == "15.0"


# ---------------------------------------------------------------- endpoint /internal/records

@pytest.mark.parametrize("token", ["zly-token", ""])
def test_records_bad_token_401(node_b, token):
    assert records(node_b, [], token=token).status_code == 401
    assert node_b.post("/internal/records", json={"ids": []}).status_code == 401


def test_records_returns_full_records_including_deleted(node_a, node_b):
    t = node_a.post("/api/tickets", json=NEW).json()
    gone = node_a.post("/api/tickets", json=NEW).json()
    node_a.delete(f"/api/tickets/{gone['id']}")
    wait_until(lambda: (manifest_item(node_b, gone["id"]) or {}).get("deleted") is True
               and manifest_item(node_b, t["id"]) is not None)
    r = records(node_b, [t["id"], gone["id"]])
    assert r.status_code == 200
    by_id = {x["id"]: x for x in r.json()["records"]}
    assert set(by_id) == {t["id"], gone["id"]}
    assert by_id[t["id"]]["checksum"] == t["checksum"] and by_id[t["id"]]["title"] == NEW["title"]
    assert by_id[gone["id"]]["deleted"] is True and by_id[gone["id"]]["version"] == 2
    assert all(antientropy.is_valid_record(x) for x in by_id.values())


def test_records_skips_unknown_ids_and_rejects_bad_input(node_b):
    assert records(node_b, ["00000000-0000-0000-0000-000000000000"]).json() == {"records": []}
    assert records(node_b, ["nie-uuid"]).status_code == 422
    assert records(node_b, ["00000000-0000-0000-0000-000000000000"] * 501).status_code == 422


# ---------------------------------------------------------------- scenáre reconcile

def test_node_missing_record_gets_it_after_reconcile(node_a, node_b, node_c):
    t = node_a.post("/api/tickets", json=NEW).json()
    wait_until(lambda: manifest_item(node_b, t["id"]) is not None and manifest_item(node_c, t["id"]) is not None)
    psql("b", f"DELETE FROM tickets WHERE id = '{t['id']}'")  # B o záznam "prišiel"; outbox A ho už nepošle
    assert manifest_item(node_b, t["id"]) is None
    r = node_b.post("/api/sync")
    assert r.status_code == 200 and isinstance(r.json()["pulled"], int)  # worker mohol byť rýchlejší, počet nerozhoduje
    wait_until(lambda: manifest_item(node_b, t["id"]) is not None, timeout=20)
    assert manifest_item(node_b, t["id"])["checksum"] == t["checksum"]
    wait_until(lambda: converged(node_a, node_b, node_c))


def test_node_with_lower_version_and_tombstone_catches_up(node_a, node_b, node_c):
    t = node_a.post("/api/tickets", json=NEW).json()
    node_a.put(f"/api/tickets/{t['id']}", json={"status": "riesi_sa"})
    wait_until(lambda: all((manifest_item(n, t["id"]) or {}).get("version") == 2 for n in (node_b, node_c)))
    node_a.delete(f"/api/tickets/{t['id']}")
    wait_until(lambda: all((manifest_item(n, t["id"]) or {}).get("version") == 3 for n in (node_b, node_c)))
    # C vrátime na verziu 1 (priamo v DB): má nižšiu verziu než peeri, tombstone v3 musí dotiahnuť pull
    psql("c", f"UPDATE tickets SET version = 1, deleted = false WHERE id = '{t['id']}'")
    assert manifest_item(node_c, t["id"])["version"] == 1
    assert node_c.post("/api/sync").status_code == 200
    wait_until(lambda: (manifest_item(node_c, t["id"]) or {}).get("version") == 3, timeout=20)
    item = manifest_item(node_c, t["id"])
    assert item["deleted"] is True and item["checksum"] == manifest_item(node_a, t["id"])["checksum"]
    wait_until(lambda: converged(node_a, node_b, node_c))


def test_reconcile_does_not_write_outbox_or_inbox(node_a, node_b):
    t = node_a.post("/api/tickets", json=NEW).json()
    wait_until(lambda: manifest_item(node_b, t["id"]) is not None)
    psql("b", f"DELETE FROM tickets WHERE id = '{t['id']}'")
    outbox_before = psql("b", "SELECT count(*) FROM outbox")
    inbox_before = psql("b", "SELECT count(*) FROM inbox")
    node_b.post("/api/sync")
    wait_until(lambda: manifest_item(node_b, t["id"]) is not None, timeout=20)
    assert psql("b", "SELECT count(*) FROM outbox") == outbox_before
    assert psql("b", "SELECT count(*) FROM inbox") == inbox_before
    assert psql("b", f"SELECT count(*) FROM tickets WHERE id = '{t['id']}'") == "1"


def test_sync_response_contains_pulled(node_a):
    r = node_a.post("/api/sync")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["pulled"], int)
    assert {x["peer"] for x in body["anti_entropy"]} == {"B", "C"}
    assert all(x["error"] is None for x in body["anti_entropy"])
