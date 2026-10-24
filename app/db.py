"""Pripojenie na PostgreSQL (psycopg 3, čisté SQL bez ORM) a inicializácia schémy."""
import logging
import time
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import config

log = logging.getLogger("db")

# open=False: pool sa otvorí až v init_schema(), ktorá počká, kým databáza naštartuje.
pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"row_factory": dict_row})

SCHEMA_SQL = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
SCHEMA_LOCK = 727001  # advisory zámok, aby dva procesy (api, worker) nespúšťali schému naraz


def init_schema() -> None:
    """Vytvorí tabuľky. Databáza môže byť pri štarte ešte nedostupná, preto až 30 pokusov po 1 s."""
    pool.open()
    for attempt in range(1, 31):
        try:
            with pool.connection(timeout=2) as conn:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
                conn.execute(SCHEMA_SQL)
            log.info("schéma pripravená")
            return
        except Exception as exc:
            log.warning("databáza nie je pripravená (pokus %d/30): %s", attempt, exc)
            time.sleep(1)
    raise RuntimeError("databáza nie je dostupná ani po 30 pokusoch")
