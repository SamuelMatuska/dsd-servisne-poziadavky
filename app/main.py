"""FastAPI aplikácia uzla: lokálne CRUD API, manifest a health check."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

import secrets

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import antientropy, config, replication, tickets, web
from app.db import init_schema, pool
from app.integrity import build_manifest
from app.schemas import TicketCreate, TicketUpdate

logging.basicConfig(level=logging.INFO, format='{"time":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}')


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_schema()
    yield
    pool.close()


app = FastAPI(title=f"Servisné požiadavky – uzol {config.NODE_ID}", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.include_router(web.router)  # HTML rozhranie (/, /tickets, /status)


@app.get("/health")
def health():
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
    except Exception:
        return JSONResponse({"status": "error", "node": config.NODE_ID, "detail": "databáza nie je dostupná"},
                            status_code=503)
    return {"status": "ok", "node": config.NODE_ID}


def _not_found():
    return HTTPException(404, "Požiadavka neexistuje alebo bola zmazaná")


def _forbidden():
    return HTTPException(403, f"Požiadavku môže meniť len uzol, ktorý ju vytvoril (nie {config.NODE_ID})")


@app.get("/api/tickets")
def list_tickets():
    with pool.connection() as conn:
        return tickets.list_tickets(conn)


@app.post("/api/tickets", status_code=201)
def create_ticket(body: TicketCreate):
    with pool.connection() as conn:
        return tickets.create_ticket(conn, body.model_dump())


@app.get("/api/tickets/{ticket_id}")
def get_ticket(ticket_id: UUID):
    with pool.connection() as conn:
        try:
            return tickets.get_ticket(conn, str(ticket_id))
        except tickets.NotFound:
            raise _not_found()


@app.put("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: UUID, body: TicketUpdate):
    with pool.connection() as conn:
        try:
            return tickets.update_ticket(conn, str(ticket_id), body.model_dump(exclude_none=True))
        except tickets.NotFound:
            raise _not_found()
        except tickets.NotOwner:
            raise _forbidden()


@app.delete("/api/tickets/{ticket_id}")
def delete_ticket(ticket_id: UUID):
    with pool.connection() as conn:
        try:
            return tickets.delete_ticket(conn, str(ticket_id))
        except tickets.NotFound:
            raise _not_found()
        except tickets.NotOwner:
            raise _forbidden()


@app.get("/api/manifest")
def manifest():
    with pool.connection() as conn:
        return build_manifest(tickets.list_tickets(conn, include_deleted=True))


class ReplicateBody(BaseModel):
    ops: list[dict] = Field(max_length=500)  # horný limit: príjemca nespracúva neobmedzené dávky


def _require_node_token(x_node_token: str | None) -> None:
    """Interné endpointy smú volať len uzly klastra (zdieľaný token)."""
    if not secrets.compare_digest((x_node_token or "").encode(), config.NODE_TOKEN.encode()):
        raise HTTPException(401, "Neplatný token uzla")


@app.post("/internal/replicate")
def replicate(body: ReplicateBody, x_node_token: Annotated[str | None, Header()] = None):
    """Príjem operácií od iného uzla. Chránené zdieľaným tokenom (len uzly klastra smú zapisovať)."""
    _require_node_token(x_node_token)
    with pool.connection() as conn:
        return {"acked": replication.apply_ops(conn, body.ops)}


class RecordsBody(BaseModel):
    ids: list[UUID] = Field(max_length=500)  # horný limit ako pri replikácii


@app.post("/internal/records")
def internal_records(body: RecordsBody, x_node_token: Annotated[str | None, Header()] = None):
    """Anti-entropy: vydá plné záznamy (aj zmazané, s checksumom) pre uzol, ktorému chýbajú alebo sú staršie.
    Čítanie, ale tiež len pre uzly klastra. Neznáme ID sa preskočia."""
    _require_node_token(x_node_token)
    with pool.connection() as conn:
        return {"records": tickets.get_records(conn, [str(i) for i in body.ids])}


@app.post("/api/sync")
def sync_now():
    """Manuálna synchronizácia: okamžitý push všetkým peerom. Ak peer nie je dostupný (aj keď preň nič nečaká),
    vrátime 503 – čakajúce operácie ostávajú v outboxe a doručia sa neskôr (bezpečné zlyhanie)."""
    outcome = replication.sync_all()
    if outcome["already_running"]:
        return JSONResponse({"detail": "Synchronizácia už beží", **outcome}, status_code=409)
    results = outcome["results"]
    # Po pushi aj pull (anti-entropy), ale len od peerov, ktorí práve odpovedali; nedostupný by len zdržiaval.
    anti = [antientropy.reconcile(r["peer"], config.PEERS[r["peer"]]) for r in results if r["ok"]]
    extra = {"pulled": sum(a["pulled"] for a in anti), "anti_entropy": anti}
    failed = [r["peer"] for r in results if not r["ok"]]
    if failed:
        return JSONResponse({"detail": f"Uzly nedostupné: {', '.join(failed)} (čakajúce operácie ostávajú vo fronte)",
                             "results": results, **extra}, status_code=503)
    return {"results": results, **extra}


@app.get("/api/status")
def status(quick: bool = False):
    return replication.node_status(check_peers=not quick)
