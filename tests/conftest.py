"""Fixtúry pre integračné testy – bežia proti už spustenému clusteru (`docker compose up -d`)."""
import os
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
