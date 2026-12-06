"""FastAPI aplikácia uzla: lokálne CRUD API, manifest a health check."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import antientropy, config, metrics, nodeauth, replication, tickets, web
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

SECURITY_HEADERS = {"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """HTML odpovede nesmie vložiť cudzia stránka do rámu (clickjacking) ani sa nemá uhádnuť iný typ obsahu."""
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers.update(SECURITY_HEADERS)
    return response


@app.exception_handler(web.CrossOriginError)
async def cross_origin_handler(request: Request, exc: web.CrossOriginError):
    return web.error_page(request, 403, "Požiadavka z cudzej stránky bola odmietnutá (hlavička Origin sa nezhoduje).")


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


NodeId = Annotated[str, Depends(nodeauth.require_node)]  # X-Node-Id overený HMAC podpisom (inak 401)


@app.post("/internal/replicate")
def replicate(body: ReplicateBody, sender: NodeId):
    """Príjem operácií od iného uzla. Chránené HMAC podpisom (len uzly klastra smú zapisovať);
    operácia sa potvrdí, len ak jej source_node zodpovedá podpísanému uzlu."""
    with pool.connection() as conn:
        return {"acked": replication.apply_ops(conn, body.ops, sender)}


class RecordsBody(BaseModel):
    ids: list[UUID] = Field(max_length=500)  # horný limit ako pri replikácii


@app.post("/internal/records")
def internal_records(body: RecordsBody, sender: NodeId):
    """Anti-entropy: vydá plné záznamy (aj zmazané, s checksumom) pre uzol, ktorému chýbajú alebo sú staršie.
    Čítanie, ale tiež len pre uzly klastra (podpis). Neznáme ID sa preskočia."""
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


@app.get("/metrics")
def get_metrics():
    """Metriky v textovom formáte Prometheus (len lokálna DB, bez volania peerov)."""
    with pool.connection() as conn:
        return Response(metrics.render(conn), media_type=metrics.CONTENT_TYPE)


@app.get("/api/status")
def status(quick: bool = False):
    return replication.node_status(check_peers=not quick)
