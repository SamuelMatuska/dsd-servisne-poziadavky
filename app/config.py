"""Konfigurácia uzla z premenných prostredia. Všetky uzly bežia z rovnakého obrazu,
líšia sa len NODE_ID a PEERS."""
import os


def _parse_peers(raw: str) -> dict[str, str]:
    """'B=http://node-b-api:8000,C=http://node-c-api:8000' -> {'B': 'http://...', 'C': 'http://...'}"""
    peers = {}
    for part in raw.split(","):
        part = part.strip()
        if part:
            name, _, url = part.partition("=")
            peers[name.strip()] = url.strip().rstrip("/")
    return peers


def _require_node_id() -> str:
    """NODE_ID je povinný (A, B alebo C): uzol bez identity by vytváral záznamy s nesprávnym pôvodom."""
    node_id = os.environ.get("NODE_ID", "")
    if node_id not in ("A", "B", "C"):
        raise SystemExit(f"Chýba alebo je neplatná premenná NODE_ID (hodnota {node_id!r}); povolené sú A, B, C.")
    return node_id


NODE_ID: str = _require_node_id()
PEERS: dict[str, str] = _parse_peers(os.environ.get("PEERS", ""))
DATABASE_URL: str = os.environ.get("DATABASE_URL", "postgresql://tickets:tickets@localhost:5432/tickets")
NODE_TOKEN: str = os.environ.get("NODE_TOKEN", "dev-token")
SYNC_INTERVAL: float = float(os.environ.get("SYNC_INTERVAL", "2"))
