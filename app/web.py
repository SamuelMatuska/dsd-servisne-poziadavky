"""Webové rozhranie uzla (HTML renderované na serveri, bez JavaScript frameworku).

UI je len tenká vrstva nad rovnakými funkciami ako JSON API (`tickets.*`, `replication.*`):
formuláre -> validácia (rovnaké modely ako API) -> zápis do lokálnej DB. Replikácia prebieha na pozadí,
takže používateľ vždy pracuje s lokálnou kópiou dát a UI funguje aj pri výpadku ostatných uzlov."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from app import config, replication, tickets
from app.db import pool
from app.schemas import TicketCreate, TicketUpdate



class CrossOriginError(Exception):
    """POST z formulára cudzej stránky (CSRF); main.py ho zmení na stránku s chybou 403."""


def check_same_origin(request: Request) -> None:
    """Zmeny cez UI povolíme len z vlastnej stránky: ak je hlavička Origin (inak Referer), jej host:port musí
    byť rovnaký ako Host. Bez oboch hlavičiek (curl, testy) požiadavku povolíme. GET/HEAD sa nekontrolujú."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    source = request.headers.get("origin")
    if source is None:
        source = request.headers.get("referer")
    if source is None:
        return
    if urlsplit(source).netloc.lower() != request.headers.get("host", "").lower():
        raise CrossOriginError


router = APIRouter(dependencies=[Depends(check_same_origin)])
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

PEER_STATUS_TIMEOUT = 1  # s – uzol, ktorý neodpovie do 1 s, v paneli považujeme za offline

PRIORITIES = {"nizka": "Nízka", "stredna": "Stredná", "vysoka": "Vysoká"}
STATUSES = {"nova": "Nová", "riesi_sa": "Rieši sa", "vyriesena": "Vyriešená"}


def _fmt_time(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M:%S") + " UTC"


def _count_word(n: int) -> str:
    """Slovenské skloňovanie: 1 operácia čaká, 2-4 operácie čakajú, 5+ operácií čaká."""
    if n == 1:
        return "1 operácia čaká"
    if 2 <= n <= 4:
        return f"{n} operácie čakajú"
    return f"{n} operácií čaká"


def ui_ports(base: int) -> dict[str, int]:
    """Port UI každého uzla: A = základ + 1, B = základ + 2, C = základ + 3."""
    return {name: base + i for i, name in enumerate("ABC", start=1)}


templates.env.globals.update(node=config.NODE_ID, priorities=PRIORITIES, statuses=STATUSES, all_nodes="ABC",
                             ui_ports=ui_ports(config.UI_PORT_BASE), logs_port=config.LOGS_PORT)
templates.env.filters["time"] = _fmt_time


def _page(request: Request, name: str, status_code: int = 200, **context):
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def error_page(request: Request, status_code: int, text: str):
    return _page(request, "error.html", status_code, text=text)



def _ticket_form(title: str, description: str, priority: str, assignee: str, status: str = "nova") -> dict:
    return {"title": title, "description": description, "priority": priority, "assignee": assignee, "status": status}


def _validation_text(exc: ValidationError) -> str:
    return "Formulár obsahuje chyby: " + "; ".join(
        f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())


# ---------------------------------------------------------------- požiadavky

def _index_context() -> dict:
    with pool.connection() as conn:
        return {"tickets": tickets.list_tickets(conn)}


@router.get("/")
def index(request: Request, partial: bool = False):
    # partial=1: len zoznam, ktorý si stránka každé 3 s sama obnovuje (nová požiadavka z iného uzla sa objaví bez reloadu)
    return _page(request, "_list.html" if partial else "index.html", **_index_context(), form={}, error=None)


@router.post("/tickets")
def create(request: Request, title: Annotated[str, Form()] = "", description: Annotated[str, Form()] = "",
           priority: Annotated[str, Form()] = "stredna", assignee: Annotated[str, Form()] = ""):
    form = _ticket_form(title, description, priority, assignee)
    try:
        data = TicketCreate(**form).model_dump()
    except ValidationError as exc:
        return _page(request, "index.html", 422, **_index_context(), form=form, error=_validation_text(exc))
    with pool.connection() as conn:
        tickets.create_ticket(conn, data)
    return RedirectResponse("/", status_code=303)  # POST-redirect-GET: obnovenie stránky nevytvorí duplicitu


@router.get("/tickets/{ticket_id}")
def detail(request: Request, ticket_id: UUID):
    with pool.connection() as conn:
        try:
            ticket = tickets.get_ticket(conn, str(ticket_id))
        except tickets.NotFound:
            return error_page(request, 404, "Požiadavka neexistuje alebo bola zmazaná.")
    return _page(request, "detail.html", ticket=ticket, own=ticket["origin_node"] == config.NODE_ID, error=None)


@router.post("/tickets/{ticket_id}")
def update(request: Request, ticket_id: UUID, title: Annotated[str, Form()] = "",
           description: Annotated[str, Form()] = "", priority: Annotated[str, Form()] = "stredna",
           status: Annotated[str, Form()] = "nova", assignee: Annotated[str, Form()] = ""):
    form = _ticket_form(title, description, priority, assignee, status)
    with pool.connection() as conn:
        try:
            changes = TicketUpdate(**form).model_dump(exclude_none=True)
            tickets.update_ticket(conn, str(ticket_id), changes)
        except ValidationError as exc:
            ticket = {**tickets.get_ticket(conn, str(ticket_id)), **form}  # formulár ostane vyplnený
            return _page(request, "detail.html", 422, ticket=ticket, own=True, error=_validation_text(exc))
        except tickets.NotFound:
            return error_page(request, 404, "Požiadavka neexistuje alebo bola zmazaná.")
        except tickets.NotOwner:
            return error_page(request, 403, "Požiadavku môže meniť len uzol, ktorý ju vytvoril.")
    return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)


@router.post("/tickets/{ticket_id}/delete")
def delete(request: Request, ticket_id: UUID):
    with pool.connection() as conn:
        try:
            tickets.delete_ticket(conn, str(ticket_id))
        except tickets.NotFound:
            return error_page(request, 404, "Požiadavka neexistuje alebo už bola zmazaná.")
        except tickets.NotOwner:
            return error_page(request, 403, "Požiadavku môže zmazať len uzol, ktorý ju vytvoril.")
    return RedirectResponse("/", status_code=303)


# ---------------------------------------------------------------- stavový panel

def _fetch_peer_status(url: str) -> dict | None:
    """Stav iného uzla cez jeho /api/status. quick=1 = bez kontroly jeho peerov, aby odpoveď stihla limit 1 s."""
    try:
        r = httpx.get(f"{url}/api/status", params={"quick": 1}, timeout=PEER_STATUS_TIMEOUT)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError):
        return None  # nedostupný uzol = offline


def _status_rows() -> list[dict]:
    """Riadok pre každý uzol. Lokálny uzol sa pýta na vlastný stav, ostatné sa dopytujú paralelne
    (jeden offline uzol tak nespomalí panel o viac než 1 s)."""
    with ThreadPoolExecutor() as ex:
        local_future = ex.submit(replication.node_status)
        remote = {name: ex.submit(_fetch_peer_status, url) for name, url in config.PEERS.items()}
        local = local_future.result()
    rows = []
    for name in "ABC":
        if name == config.NODE_ID:
            row = {"name": name, "self": True, "online": True, "data": local}
        else:
            data = remote[name].result() if name in remote else None
            row = {"name": name, "self": False, "online": data is not None, "data": data}
        peer = local["peers"].get(name, {})  # čo o ňom vie lokálny outbox: čakajúce operácie a posledná chyba
        data = row["data"]
        row.update(
            pending=None if row["self"] else peer.get("pending", 0),
            last_error=None if row["self"] else peer.get("last_error"),
            hash12=data["manifest_hash"][:12] if data else None,
            # zhoda manifest_hash s lokálnym uzlom = oba uzly majú rovnaké dáta (konvergencia)
            match=None if row["self"] or not data else data["manifest_hash"] == local["manifest_hash"],
        )
        rows.append(row)
    return rows


def _status_page(request: Request, partial: bool, sync_messages: list[dict] | None = None):
    return _page(request, "_panel.html" if partial else "status.html", rows=_status_rows(), messages=sync_messages or [])


@router.get("/status")
def status(request: Request, partial: bool = False):
    return _status_page(request, partial)


@router.post("/status/sync")
def sync_now(request: Request):
    """Okamžitá synchronizácia. Výsledok sa zobrazí na stránke; zlyhanie nie je skryté – operácie ostávajú
    v outboxe a doručia sa, keď bude uzol znova dostupný."""
    outcome = replication.sync_all()
    messages = []
    if outcome["already_running"]:
        messages.append({"kind": "info", "text": "Synchronizácia už beží. Skús to o chvíľu."})
    for r in outcome["results"]:
        if not r["ok"]:
            n = r["pending"]
            queue = f", {_count_word(n)} v outboxe" if n else " (v outboxe nič nečaká)"
            messages.append({"kind": "error", "text": f"Synchronizácia zlyhala – uzol {r['peer']} nedostupný{queue}.",
                             "detail": r["error"]})
    if not messages:
        sent = sum(r["acked"] for r in outcome["results"])
        messages.append({"kind": "ok", "text": f"Synchronizácia prebehla v poriadku, doručených operácií: {sent}."})
    return _status_page(request, False, messages)
