"""Testy webového rozhrania – HTTP proti spustenému clusteru (HTML odpovede)."""
import uuid

import httpx
import pytest

from tests.conftest import NODE_URLS
from tests.test_replication import manifest_hash, partition, wait_until


def unique_title():
    return f"Web test {uuid.uuid4().hex[:8]}"


def create_via_form(client, title, **extra):
    return client.post("/tickets", data={"title": title, **extra}, follow_redirects=False)


def ticket_id_by_title(client, title):
    return next(t["id"] for t in client.get("/api/tickets").json() if t["title"] == title)


def test_index_renders_form_and_node_identity(node_a):
    r = node_a.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "uzol A" in r.text and 'name="title"' in r.text and "Vytvoriť požiadavku" in r.text
    assert node_a.get("/static/style.css").status_code == 200
    assert "<html" not in node_a.get("/?partial=1").text  # fragment pre auto-refresh


def test_create_on_a_appears_on_b_within_5s(node_a, node_b):
    title = unique_title()
    r = create_via_form(node_a, title, priority="vysoka", description="popis")
    assert r.status_code == 303 and r.headers["location"] == "/"
    wait_until(lambda: title in node_b.get("/?partial=1").text, timeout=5)


def test_create_validation_error_shows_message(node_a):
    r = create_via_form(node_a, "   ")
    assert r.status_code == 422 and "Formulár obsahuje chyby" in r.text


def test_edit_and_delete_own_ticket(node_a):
    title = unique_title()
    create_via_form(node_a, title)
    tid = ticket_id_by_title(node_a, title)
    page = node_a.get(f"/tickets/{tid}")
    assert "Uložiť zmeny" in page.text and "Naozaj zmazať" in page.text
    r = node_a.post(f"/tickets/{tid}", data={"title": title + " upravené", "description": "", "priority": "nizka",
                                             "status": "riesi_sa", "assignee": "Jana"}, follow_redirects=False)
    assert r.status_code == 303
    t = node_a.get(f"/api/tickets/{tid}").json()
    assert (t["status"], t["priority"], t["assignee"], t["version"]) == ("riesi_sa", "nizka", "Jana", 2)
    bad = node_a.post(f"/tickets/{tid}", data={"title": "", "description": "", "priority": "nizka",
                                               "status": "nova", "assignee": ""})
    assert bad.status_code == 422 and node_a.get(f"/api/tickets/{tid}").json()["version"] == 2
    assert node_a.post(f"/tickets/{tid}/delete", follow_redirects=False).status_code == 303
    assert node_a.get(f"/tickets/{tid}").status_code == 404


def test_foreign_ticket_is_read_only_on_b(node_a, node_b):
    title = unique_title()
    create_via_form(node_a, title)
    tid = ticket_id_by_title(node_a, title)
    wait_until(lambda: node_b.get(f"/tickets/{tid}").status_code == 200)
    page = node_b.get(f"/tickets/{tid}").text
    assert "Upravovať môže len vlastník (uzol A)" in page
    assert "Uložiť zmeny" not in page and "/delete" not in page
    assert node_b.post(f"/tickets/{tid}", data={"title": "hack"}).status_code == 403
    assert node_b.post(f"/tickets/{tid}/delete").status_code == 403


def test_unknown_ticket_page_404(node_a):
    assert node_a.get(f"/tickets/{uuid.uuid4()}").status_code == 404


def test_status_page_lists_three_nodes_and_matches(node_a, node_b, node_c):
    wait_until(lambda: len({manifest_hash(n) for n in (node_a, node_b, node_c)}) == 1)
    page = node_a.get("/status").text
    assert "Synchronizovať teraz" in page and "(tento uzol)" in page
    panel = node_a.get("/status?partial=1").text
    assert panel.count("zhoduje sa") == 2 and "offline" not in panel
    sync = node_a.post("/status/sync")
    assert sync.status_code == 200 and "Synchronizácia prebehla v poriadku" in sync.text


def test_status_panel_and_sync_button_show_offline_node(node_a, node_b, node_c):
    wait_until(lambda: len({manifest_hash(n) for n in (node_a, node_b, node_c)}) == 1)
    partition("cut", "b")
    try:
        create_via_form(node_a, unique_title())
        panel = node_a.get("/status?partial=1").text
        assert 'state off">offline' in panel and 'class="warn"' in panel  # B offline, čakajúce operácie
        r = node_a.post("/status/sync")
        assert r.status_code == 200
        assert "Synchronizácia zlyhala – uzol B nedostupný" in r.text and "v outboxe" in r.text
        assert 'class="msg error"' in r.text
    finally:
        partition("heal", "b")
    wait_until(lambda: len({manifest_hash(n) for n in (node_a, node_b, node_c)}) == 1, timeout=25)
    wait_until(lambda: node_a.get("/status?partial=1").text.count("zhoduje sa") == 2)


def test_status_panel_shows_checksum_errors_column(node_a):
    assert node_a.get("/api/status?quick=true").json()["checksum_errors"] == 0
    panel = node_a.get("/status?partial=1").text
    assert "Chyby checksumu" in panel and "cserr" not in panel  # červeno len pri chybe


def test_ui_ports_follow_base_port():
    from app.web import ui_ports
    assert ui_ports(8000) == {"A": 8001, "B": 8002, "C": 8003}
    assert ui_ports(18000) == {"A": 18001, "B": 18002, "C": 18003}


def test_footer_links_use_configured_ports(node_a):
    page = node_a.get("/").text
    assert ":8001/" in page and ":8002/" in page and ":8003/" in page and ":9999/" in page


def test_sync_button_with_nothing_pending_but_peer_down_reports_unreachable(node_a, node_b, node_c):
    wait_until(lambda: len({manifest_hash(n) for n in (node_a, node_b, node_c)}) == 1)
    partition("cut", "b")
    try:
        r = node_c.post("/status/sync")  # C nemá pre B nič čakajúce, ale B nie je dostupný
        assert "uzol B nedostupný" in r.text and "nič nečaká" in r.text and 'class="msg error"' in r.text
    finally:
        partition("heal", "b")
    wait_until(lambda: node_c.get("/status?partial=1").text.count("zhoduje sa") == 2, timeout=25)
