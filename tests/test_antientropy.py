"""Anti-entropy (pull podľa manifestu): čisté funkcie + integračné testy proti bežiacemu clusteru."""
import json
import os
import subprocess
import sys

import pytest

from app import antientropy, worker
from tests.conftest import post_signed, sync_now
from tests.test_replication import (NEW, ROOT, converged, make_payload, manifest_hash, manifest_item, wait_until)


def records(client, ids, token=None):
    return post_signed(client, "/internal/records", {"ids": ids}, token=token)


def psql(node: str, sql: str) -> str:
    """SQL priamo v databáze uzla (simulácia uzla, ktorému záznam chýba alebo je zastaraný)."""
    r = subprocess.run(["docker", "compose", "exec", "-T", f"node-{node}-db", "psql", "-U", "tickets", "-d", "tickets",
                        "-tA", "-c", sql], check=True, capture_output=True, text=True, cwd=ROOT)
    return r.stdout.strip()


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


# ---------------------------------------------------------------- reconcile: každý záznam je vlastná commitnutá transakcia

class _FakeConn:
    """Model spojenia z poolu: zápisy sú viditeľné (`committed`) až po commit(); výnimka pri výstupe z pool.connection()
    zahodí všetko necommitnuté (ako rollback). `transaction()` je savepoint, ak už beží implicitná transakcia
    (po SELECT-e), a samostatná commitnutá transakcia, ak nie."""
    def __init__(self):
        self.committed, self.pending, self.in_tx = [], [], False

    def commit(self):
        self.committed += self.pending
        self.pending, self.in_tx = [], False

    def transaction(self):
        conn = self

        class Tx:
            def __enter__(self):
                self.outer = conn.in_tx
                self.mark = len(conn.pending)
                conn.in_tx = True

            def __exit__(self, exc_type, *_):
                if exc_type:
                    del conn.pending[self.mark:]  # rollback savepointu / transakcie
                if not self.outer:
                    conn.commit() if not exc_type else conn.pending.clear()
                    conn.in_tx = False
                return False
        return Tx()


class _FakePool:
    def __init__(self, conn):
        self.conn = conn

    def connection(self):
        conn = self.conn

        class Ctx:
            def __enter__(self):
                return conn

            def __exit__(self, exc_type, *_):
                if exc_type:
                    conn.pending.clear()  # rollback všetkého, čo nebolo commitnuté
                else:
                    conn.commit()
                return False
        return Ctx()


def test_reconcile_keeps_first_batch_when_second_batch_fails(monkeypatch):
    conn = _FakeConn()
    remote_items = [{"id": f"id{i}", "origin_node": "A", "version": 1, "deleted": False, "checksum": "x"}
                    for i in range(4)]

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"manifest_hash": "cudzi", "items": remote_items}

    def fake_list_tickets(c, include_deleted=False):
        c.in_tx = True  # SELECT otvorí implicitnú transakciu (rovnako ako psycopg)
        return []

    def fake_pull(url, ids):
        if "id2" in ids:
            raise ConnectionError("peer spadol počas druhej dávky")
        return [{"id": i} for i in ids]

    def fake_apply(c, rec):
        c.pending.append(rec["id"])
        return True

    monkeypatch.setattr(antientropy, "PULL_BATCH", 2)
    monkeypatch.setattr(antientropy, "pool", _FakePool(conn))
    monkeypatch.setattr(antientropy.httpx, "get", lambda *a, **kw: Resp())
    monkeypatch.setattr(antientropy.tickets, "list_tickets", fake_list_tickets)
    monkeypatch.setattr(antientropy, "is_valid_record", lambda rec: True)
    monkeypatch.setattr(antientropy, "_pull", fake_pull)
    monkeypatch.setattr(antientropy, "_apply_record", fake_apply)

    r = antientropy.reconcile("B", "http://b")
    assert "ConnectionError" in r["error"]
    assert r["pulled"] == 2  # počet zodpovedá tomu, čo sa naozaj uložilo
    assert conn.committed == ["id0", "id1"]  # záznamy z 1. dávky prežili chybu 2. dávky


# ---------------------------------------------------------------- worker

def test_run_anti_entropy_survives_failing_peer_and_logs_event(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(worker, "HEARTBEAT", tmp_path / "hb")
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


def test_run_anti_entropy_skips_failed_peers_and_touches_heartbeat_between_peers(monkeypatch, tmp_path):
    touches, called = [], []

    class Heartbeat:
        def touch(self):
            touches.append(list(called))  # kolko peerov už bolo spracovaných pri každom touch()

    monkeypatch.setattr(worker, "HEARTBEAT", Heartbeat())
    monkeypatch.setattr(worker.config, "PEERS", {"A": "http://a", "B": "http://b", "C": "http://c"})
    monkeypatch.setattr(worker.antientropy, "reconcile",
                        lambda peer, url: called.append(peer) or {"peer": peer, "pulled": 0, "error": None})
    worker.run_anti_entropy(skip={"B"})  # posledný push na B zlyhal: nečakáme na jeho timeout
    assert called == ["A", "C"]
    assert touches == [[], ["A"]]  # heartbeat pred každým spracovaným peerom, nielen na začiatku slučky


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
    assert node_b.post("/internal/records", json={"ids": []}).status_code == 401  # bez podpisu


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
    r = sync_now(node_b)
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
    assert sync_now(node_c).status_code == 200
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
    sync_now(node_b)
    wait_until(lambda: manifest_item(node_b, t["id"]) is not None, timeout=20)
    assert psql("b", "SELECT count(*) FROM outbox") == outbox_before
    assert psql("b", "SELECT count(*) FROM inbox") == inbox_before
    assert psql("b", f"SELECT count(*) FROM tickets WHERE id = '{t['id']}'") == "1"


def test_sync_response_contains_pulled(node_a):
    r = sync_now(node_a)
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["pulled"], int)
    assert {x["peer"] for x in body["anti_entropy"]} == {"B", "C"}
    assert all(x["error"] is None for x in body["anti_entropy"])
