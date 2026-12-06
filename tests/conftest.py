"""Fixtúry pre integračné testy – bežia proti už spustenému clusteru (`docker compose up -d`)."""
import hashlib
import hmac
import json
import os
import time
from pathlib import Path

import httpx
import pytest

# Testy importujú modul `app` priamo (čisté funkcie); NODE_ID je povinný, preto ho nastavíme pred importom.
os.environ.setdefault("NODE_ID", "A")



def _node_token() -> str:
    """Token uzlov: premenná prostredia, inak NODE_TOKEN z .env (ako ho číta docker compose), inak dev-token."""
    if os.environ.get("NODE_TOKEN"):
        return os.environ["NODE_TOKEN"]
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("NODE_TOKEN="):
                return line.partition("=")[2].strip()
    return "dev-token"


NODE_TOKEN = _node_token()
NODE_URLS = {
    "A": os.environ.get("NODE_A_URL", "http://localhost:8001"),
    "B": os.environ.get("NODE_B_URL", "http://localhost:8002"),
    "C": os.environ.get("NODE_C_URL", "http://localhost:8003"),
}


def target_node(client: httpx.Client) -> str:
    """Ktorý uzol klastra je cieľom klienta (podľa base_url)."""
    return next(n for n, url in NODE_URLS.items() if str(client.base_url).rstrip("/") == url.rstrip("/"))


def sign_headers(body: bytes, node_id: str, ts: int | None = None, token: str | None = None) -> dict:
    """Podpis medziuzlovej požiadavky podľa protokolu (nezávislá implementácia od app/nodeauth.py,
    aby testy zachytili aj odchýlku od dohodnutého formátu)."""
    ts = int(time.time()) if ts is None else ts
    msg = f"{node_id}\n{ts}\n".encode() + body
    sig = hmac.new((NODE_TOKEN if token is None else token).encode(), msg, hashlib.sha256).hexdigest()
    return {"X-Node-Id": node_id, "X-Timestamp": str(ts), "X-Signature": sig, "Content-Type": "application/json"}


def post_signed(client: httpx.Client, path: str, payload: dict, sender: str | None = None, ts: int | None = None,
                token: str | None = None, body: bytes | None = None, headers: dict | None = None) -> httpx.Response:
    """POST s podpísaným telom. Predvolený odosielateľ je A (pre cieľ A uzol B: uzol nesmie volať sám seba).
    `body` umožní podpísať iné bajty, než sa pošlú (test zmeneného tela): potom sa pošle `payload`."""
    sender = sender or ("B" if target_node(client) == "A" else "A")
    raw = json.dumps(payload).encode()
    hdrs = sign_headers(body if body is not None else raw, sender, ts, token)
    return client.post(path, content=raw, headers={**hdrs, **(headers or {})})


def sync_now(client: httpx.Client, timeout: float = 10) -> httpx.Response:
    """POST /api/sync, ktorý pri 409 ("synchronizácia už beží", napr. worker práve drží pg_try_advisory_lock)
    opakuje až `timeout` sekúnd. Ostatné odpovede (200, 503) vráti hneď; po vypršaní vráti poslednú 409."""
    deadline = time.time() + timeout
    while True:
        r = client.post("/api/sync")
        if r.status_code != 409 or time.time() >= deadline:
            return r
        time.sleep(0.3)


def _client(node: str):
    with httpx.Client(base_url=NODE_URLS[node], timeout=10) as client:
        yield client


@pytest.fixture
def node_a():
    yield from _client("A")


@pytest.fixture
def node_b():
    yield from _client("B")


@pytest.fixture
def node_c():
    yield from _client("C")
