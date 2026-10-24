"""FastAPI aplikácia uzla: lokálne CRUD API, manifest a health check."""
import logging
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from app import config, tickets
from app.db import init_schema, pool
from app.integrity import build_manifest

logging.basicConfig(level=logging.INFO, format='{"time":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}')

Priority = Literal["nizka", "stredna", "vysoka"]
Status = Literal["nova", "riesi_sa", "vyriesena"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class TicketCreate(BaseModel):
    title: Title
    description: str = Field(default="", max_length=5000)
    priority: Priority = "stredna"
    status: Status = "nova"
    assignee: str = Field(default="", max_length=100)


class TicketUpdate(BaseModel):
    """Čiastočná úprava: pošlú sa len polia, ktoré sa menia."""
    title: Title | None = None
    description: str | None = Field(default=None, max_length=5000)
    priority: Priority | None = None
    status: Status | None = None
    assignee: str | None = Field(default=None, max_length=100)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_schema()
    yield
    pool.close()


app = FastAPI(title=f"Servisné požiadavky – uzol {config.NODE_ID}", lifespan=lifespan)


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
