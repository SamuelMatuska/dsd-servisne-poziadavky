"""Autentifikácia medziuzlových požiadaviek: HMAC-SHA256 podpis namiesto posielania holého NODE_TOKEN.

Odosielateľ podpíše `f"{node_id}\\n{timestamp}\\n"` + telo požiadavky kľúčom NODE_TOKEN a pošle hlavičky
X-Node-Id, X-Timestamp a X-Signature (hex). Token sa tak po sieti nikdy neprenáša, podpis je viazaný na
konkrétne telo (zmenené telo = neplatný podpis) a na čas (okno ±60 s obmedzuje opakovanie zachytenej požiadavky).
X-Node-Id musí byť známy peer a nie vlastný uzol. Stále ide o zdieľaný kľúč: uzol so znalosťou tokenu sa môže
podpísať ako ktorýkoľvek iný peer, ale operácia v tele musí s X-Node-Id súhlasiť (kontroluje replication.apply_ops)."""
import hashlib
import hmac
import json
import time

from fastapi import HTTPException, Request

from app import config

MAX_SKEW = 60  # s – povolený rozdiel medzi časom odosielateľa a príjemcu


def compute_signature(token: str, node_id: str, timestamp: int, body: bytes) -> str:
    message = f"{node_id}\n{timestamp}\n".encode() + body
    return hmac.new(token.encode(), message, hashlib.sha256).hexdigest()


def sign(body: bytes) -> dict[str, str]:
    """Hlavičky podpisu pre telo, ktoré sa pošle presne v týchto bajtoch."""
    ts = int(time.time())
    return {"X-Node-Id": config.NODE_ID, "X-Timestamp": str(ts),
            "X-Signature": compute_signature(config.NODE_TOKEN, config.NODE_ID, ts, body)}


def signed_request(payload: dict) -> tuple[bytes, dict[str, str]]:
    """Telo (JSON v bajtoch) a hlavičky pre `httpx.post(content=..., headers=...)`: podpísané sú tie isté bajty."""
    body = json.dumps(payload, ensure_ascii=False).encode()
    return body, {**sign(body), "Content-Type": "application/json"}


def _unauthorized(reason: str) -> HTTPException:
    return HTTPException(401, f"Neplatný podpis uzla: {reason}")


async def require_node(request: Request) -> str:
    """Závislosť FastAPI: overí podpis nad surovým telom a vráti X-Node-Id odosielateľa, inak 401."""
    node_id = request.headers.get("x-node-id", "")
    signature = request.headers.get("x-signature", "")
    try:
        ts = int(request.headers.get("x-timestamp", ""))
    except ValueError:
        raise _unauthorized("chýbajúci alebo nečíselný čas") from None
    if node_id not in config.PEERS or node_id == config.NODE_ID:
        raise _unauthorized("neznámy odosielateľ")
    if abs(time.time() - ts) > MAX_SKEW:
        raise _unauthorized("čas mimo povoleného okna")
    expected = compute_signature(config.NODE_TOKEN, node_id, ts, await request.body())
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise _unauthorized("podpis nesedí")
    return node_id
