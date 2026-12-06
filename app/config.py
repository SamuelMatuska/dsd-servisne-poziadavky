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
# Anti-entropy: ako často (s) worker porovná manifest s peermi a stiahne chýbajúce alebo staršie záznamy.
ANTI_ENTROPY_INTERVAL: float = float(os.environ.get("ANTI_ENTROPY_INTERVAL", "15"))
# Povolený rozdiel hodín (s) medzi odosielateľom a príjemcom medziuzlovej požiadavky. Zopakovanie zachytenej
# požiadavky v tomto okne je neškodné (operácie sú idempotentné), široké okno však toleruje driftujúce hodiny VM.
MAX_CLOCK_SKEW: float = float(os.environ.get("MAX_CLOCK_SKEW", "300"))
# Porty, na ktorých je UI uzlov a logy dostupné z prehliadača (len na odkazy v päte stránky a v navigácii):
# uzly A, B, C = UI_PORT_BASE + 1, 2, 3. Compose: 8000 a 9999; Swarm stack: 18000 a 19999.
UI_PORT_BASE: int = int(os.environ.get("UI_PORT_BASE", "8000"))
LOGS_PORT: int = int(os.environ.get("LOGS_PORT", "9999"))
