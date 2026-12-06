"""Bezpečnosť a monitoring: HMAC podpis medziuzlových požiadaviek, CSRF, bezpečnostné hlavičky, /metrics.
Čisté testy podpisu bežia lokálne, ostatné proti spustenému clusteru (`docker compose up -d`)."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import sys
import time

import pytest
from fastapi import HTTPException

from app import nodeauth
from tests.conftest import NODE_TOKEN, NODE_URLS, post_signed, sign_headers
from tests.test_replication import ROOT, make_op, make_payload, manifest_item, replicate

ENDPOINTS = [("/internal/replicate", {"ops": []}), ("/internal/records", {"ids": []})]


# ---------------------------------------------------------------- podpis (čisté funkcie)

def test_sign_produces_hmac_over_node_id_timestamp_and_body(monkeypatch):
    monkeypatch.setattr(nodeauth.config, "NODE_ID", "B")
    monkeypatch.setattr(nodeauth.config, "NODE_TOKEN", "tajomstvo")
    body = b'{"ops": []}'
    before = int(time.time())
    h = nodeauth.sign(body)
    assert h["X-Node-Id"] == "B" and before <= int(h["X-Timestamp"]) <= int(time.time())
    expected = hmac.new(b"tajomstvo", f"B\n{h['X-Timestamp']}\n".encode() + body, hashlib.sha256).hexdigest()
    assert h["X-Signature"] == expected


def test_sign_differs_for_different_body(monkeypatch):
    monkeypatch.setattr(nodeauth.config, "NODE_ID", "B")
    monkeypatch.setattr(nodeauth.config, "NODE_TOKEN", "tajomstvo")
    ts = int(time.time())
    assert (nodeauth.compute_signature("tajomstvo", "B", ts, b"a")
            != nodeauth.compute_signature("tajomstvo", "B", ts, b"b"))


class _FakeRequest:
    """Minimum z `fastapi.Request`, ktoré `require_node` číta."""
    def __init__(self, headers: dict, body: bytes = b"{}"):
        self.headers, self._body = headers, body

    async def body(self):
        return self._body


def _check(monkeypatch, *, ts_offset=0, sender="A", token="tajomstvo", skew=None):
    """Spustí require_node pre uzol B (peeri A, C); vráti X-Node-Id alebo HTTPException."""
    monkeypatch.setattr(nodeauth.config, "NODE_ID", "B")
    monkeypatch.setattr(nodeauth.config, "PEERS", {"A": "http://a", "B": "http://b", "C": "http://c"})
    monkeypatch.setattr(nodeauth.config, "NODE_TOKEN", "tajomstvo")
    if skew is not None:
        monkeypatch.setattr(nodeauth.config, "MAX_CLOCK_SKEW", skew)
    ts = int(time.time()) + ts_offset
    sig = nodeauth.compute_signature(token, sender, ts, b"{}")
    req = _FakeRequest({"x-node-id": sender, "x-timestamp": str(ts), "x-signature": sig})
    return asyncio.run(nodeauth.require_node(req))


def test_clock_skew_default_is_300():
    env = {k: v for k, v in os.environ.items() if k != "MAX_CLOCK_SKEW"}
    env["NODE_ID"] = "A"
    r = subprocess.run([sys.executable, "-c", "import app.config as c; print(c.MAX_CLOCK_SKEW)"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert r.stdout.strip() == "300.0"


def test_require_node_respects_configured_window(monkeypatch):
    assert _check(monkeypatch, ts_offset=-200) == "A"  # v predvolenom okne ±300 s
    with pytest.raises(HTTPException):
        _check(monkeypatch, ts_offset=-200, skew=100)  # užšie okno z konfigurácie ho odmietne
    assert _check(monkeypatch, ts_offset=-1000, skew=2000) == "A"


def test_rejections_are_logged_with_reason(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="nodeauth")
    with pytest.raises(HTTPException):
        _check(monkeypatch, ts_offset=-400)
    with pytest.raises(HTTPException):
        _check(monkeypatch, token="iny-kluc")
    with pytest.raises(HTTPException):
        _check(monkeypatch, sender="X")
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("čas mimo okna" in m and re.search(r"-40[0-2] s", m) and "uzla A" in m for m in msgs)
    assert any("zlý podpis" in m and "uzla A" in m for m in msgs)
    assert any("neznámy uzol" in m and "'X'" in m for m in msgs)
    assert not any("tajomstvo" in m or "iny-kluc" in m for m in msgs)  # token ani podpis sa nelogujú


# ---------------------------------------------------------------- podpis (integračné testy)

@pytest.mark.parametrize("path,payload", ENDPOINTS)
def test_valid_signature_accepted(node_b, path, payload):
    assert post_signed(node_b, path, payload).status_code == 200


@pytest.mark.parametrize("path,payload", ENDPOINTS)
def test_wrong_signature_401(node_b, path, payload):
    assert post_signed(node_b, path, payload, token="iny-kluc").status_code == 401


@pytest.mark.parametrize("path,payload", ENDPOINTS)
def test_missing_signature_headers_401(node_b, path, payload):
    assert node_b.post(path, json=payload).status_code == 401
    assert node_b.post(path, json=payload, headers={"X-Node-Token": NODE_TOKEN}).status_code == 401  # holý token už neplatí


@pytest.mark.parametrize("path,payload", ENDPOINTS)
@pytest.mark.parametrize("offset", [-400, 400])  # okno je predvolene ±300 s (MAX_CLOCK_SKEW)
def test_timestamp_outside_window_401(node_b, path, payload, offset):
    assert post_signed(node_b, path, payload, ts=int(time.time()) + offset).status_code == 401


@pytest.mark.parametrize("path,payload", ENDPOINTS)
@pytest.mark.parametrize("offset", [-200, 200])
def test_timestamp_inside_window_accepted(node_b, path, payload, offset):
    """Staré okno ±60 s by tieto požiadavky odmietlo; nové ±300 s toleruje driftujúce hodiny VM."""
    assert post_signed(node_b, path, payload, ts=int(time.time()) + offset).status_code == 200


def test_timestamp_not_a_number_401(node_b):
    h = sign_headers(b"{}", "A")
    assert node_b.post("/internal/replicate", content=b"{}", headers={**h, "X-Timestamp": "vcera"}).status_code == 401


@pytest.mark.parametrize("path,payload", ENDPOINTS)
def test_unknown_node_id_401(node_b, path, payload):
    assert post_signed(node_b, path, payload, sender="X").status_code == 401


@pytest.mark.parametrize("path,payload", ENDPOINTS)
def test_own_node_id_401(node_b, path, payload):
    assert post_signed(node_b, path, payload, sender="B").status_code == 401  # uzol B nepríjme požiadavku "od seba"


@pytest.mark.parametrize("path,payload", ENDPOINTS)
def test_modified_body_401(node_b, path, payload):
    signed_body = json.dumps(payload).encode()
    other = {**payload, "poznamka": "zmenené po podpise"}
    assert post_signed(node_b, path, other, body=signed_body).status_code == 401


def test_signature_valid_for_other_node_id_401(node_b):
    """Podpis A sa nedá vydávať za C: X-Node-Id je súčasťou podpísanej správy."""
    body = json.dumps({"ops": []}).encode()
    h = sign_headers(body, "A")
    assert node_b.post("/internal/replicate", content=body, headers={**h, "X-Node-Id": "C"}).status_code == 401


def test_op_source_node_must_match_signing_node(node_b, node_c):
    payload = make_payload(1)  # origin A, source_node A
    op = make_op(payload)
    r = replicate(node_b, [op], sender="C")  # podpísané ako C, v operácii source_node A
    assert r.status_code == 200 and op["op_id"] not in r.json()["acked"]
    assert manifest_item(node_b, payload["id"]) is None
    assert op["op_id"] in replicate(node_b, [op], sender="A").json()["acked"]  # od skutočného zdroja prejde
    replicate(node_c, [op])  # cluster ostane zhodný (A si záznam dotiahne anti-entropy)


# ---------------------------------------------------------------- CSRF

def _form(client, **headers):
    return client.post("/tickets", data={"title": "CSRF test"}, headers=headers, follow_redirects=False)


def test_foreign_origin_403(node_a):
    r = _form(node_a, Origin="http://evil.example")
    assert r.status_code == 403 and "text/html" in r.headers["content-type"]


def test_foreign_origin_with_other_port_403(node_a):
    assert _form(node_a, Origin="http://localhost:9").status_code == 403


def test_null_origin_403(node_a):
    assert _form(node_a, Origin="null").status_code == 403


def test_own_origin_ok(node_a):
    assert _form(node_a, Origin=NODE_URLS["A"]).status_code == 303


def test_foreign_referer_403_when_origin_missing(node_a):
    assert _form(node_a, Referer="http://evil.example/formular").status_code == 403


def test_own_referer_ok_when_origin_missing(node_a):
    assert _form(node_a, Referer=f"{NODE_URLS['A']}/").status_code == 303


def test_origin_takes_precedence_over_referer(node_a):
    assert _form(node_a, Origin="http://evil.example", Referer=f"{NODE_URLS['A']}/").status_code == 403


def test_no_origin_and_no_referer_allowed(node_a):
    assert _form(node_a).status_code == 303  # curl, testy


def test_csrf_blocks_other_post_routes_and_creates_nothing(node_a):
    before = node_a.get("/api/manifest").json()["manifest_hash"]
    evil = {"Origin": "http://evil.example"}
    assert node_a.post("/status/sync", headers=evil).status_code == 403
    assert node_a.post("/tickets/00000000-0000-0000-0000-000000000000/delete", headers=evil).status_code == 403
    assert node_a.post("/tickets/00000000-0000-0000-0000-000000000000", data={"title": "x"}, headers=evil).status_code == 403
    assert node_a.get("/api/manifest").json()["manifest_hash"] == before


def test_get_pages_not_affected_by_foreign_origin(node_a):
    assert node_a.get("/", headers={"Origin": "http://evil.example"}).status_code == 200


# ---------------------------------------------------------------- bezpečnostné hlavičky

@pytest.mark.parametrize("path", ["/", "/status", "/tickets/00000000-0000-0000-0000-000000000000"])
def test_html_responses_have_security_headers(node_a, path):
    r = node_a.get(path)
    assert "text/html" in r.headers["content-type"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "same-origin"


def test_csrf_rejection_page_has_security_headers(node_a):
    r = _form(node_a, Origin="http://evil.example")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"


# ---------------------------------------------------------------- /metrics

def _metrics(client) -> dict[str, float]:
    r = client.get("/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    out = {}
    for line in r.text.splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.rpartition(" ")
            out[name] = float(value)
    return out


def test_metrics_contains_all_series(node_a):
    m = _metrics(node_a)
    for series in ('dsd_records{state="active"}', 'dsd_records{state="deleted"}', 'dsd_pending_ops{peer="B"}',
                   'dsd_pending_ops{peer="C"}', "dsd_inbox_ops_total", "dsd_outbox_ops_total", "dsd_checksum_errors",
                   'dsd_info{node="A"}'):
        assert series in m, series
    assert m['dsd_info{node="A"}'] == 1 and m["dsd_checksum_errors"] == 0


def test_metrics_has_help_and_type_lines(node_a):
    text = node_a.get("/metrics").text
    assert "# HELP dsd_records" in text and "# TYPE dsd_records gauge" in text
    assert "# TYPE dsd_inbox_ops_total counter" in text


def test_metrics_counts_follow_data(node_a):
    before = _metrics(node_a)
    t = node_a.post("/api/tickets", json={"title": "metriky"}).json()
    mid = _metrics(node_a)
    assert mid['dsd_records{state="active"}'] == before['dsd_records{state="active"}'] + 1
    assert mid["dsd_outbox_ops_total"] == before["dsd_outbox_ops_total"] + 1
    node_a.delete(f"/api/tickets/{t['id']}")
    after = _metrics(node_a)
    assert after['dsd_records{state="deleted"}'] == mid['dsd_records{state="deleted"}'] + 1
    assert after['dsd_records{state="active"}'] == before['dsd_records{state="active"}']


def test_metrics_node_label_per_node(node_b):
    assert 'dsd_info{node="B"}' in _metrics(node_b)
