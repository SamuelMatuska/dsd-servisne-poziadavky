"""Fixtúry pre integračné testy – bežia proti už spustenému clusteru (`docker compose up -d`)."""
import os

import httpx
import pytest

# Testy importujú modul `app` priamo (čisté funkcie); NODE_ID je povinný, preto ho nastavíme pred importom.
os.environ.setdefault("NODE_ID", "A")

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
