"""Pripojenie na PostgreSQL (psycopg 3, čisté SQL bez ORM) a inicializácia schémy."""
import logging
import time
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import config

log = logging.getLogger("db")

# open=False: pool sa otvorí až v init_schema(), ktorá počká, kým databáza naštartuje.
# check: pred vydaním spojenia z poolu sa overí, že žije; po reštarte samotnej DB sa pokazené spojenia zahodia
# a pool otvorí nové, takže požiadavka nedostane 500.
pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"row_factory": dict_row}, check=ConnectionPool.check_connection)

SCHEMA_SQL = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
SCHEMA_LOCK = 727001  # advisory zámok, aby dva procesy (api, worker) nespúšťali schému naraz


def init_schema(attempts: int = 30) -> None:
    """Vytvorí tabuľky. Databáza môže byť pri štarte ešte nedostupná, preto opakujeme pokusy po 1 s."""
    pool.open()
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            with pool.connection(timeout=2) as conn:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
                conn.execute(SCHEMA_SQL)
            log.info("schéma pripravená")
            return
        except Exception as exc:
            last_exc = exc
            log.warning("databáza nie je pripravená (pokus %d/%d): %s", attempt, attempts, exc)
            time.sleep(1)
    raise RuntimeError(f"databáza nie je dostupná ani po {attempts} pokusoch") from last_exc
