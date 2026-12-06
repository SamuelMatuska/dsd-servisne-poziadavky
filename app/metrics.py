"""Metriky uzla v textovom formáte Prometheus (GET /metrics). Čítajú len lokálnu DB, peerov nevolajú,
takže odpoveď je rýchla aj pri výpadku ostatných uzlov."""
from app import config, replication, tickets
from app.integrity import build_manifest

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(conn) -> str:
    manifest = build_manifest(tickets.list_tickets(conn, include_deleted=True))
    pending = replication.pending_counts(conn)
    inbox = conn.execute("SELECT count(*) AS n FROM inbox").fetchone()["n"]
    outbox = conn.execute("SELECT count(*) AS n FROM outbox").fetchone()["n"]
    lines = [
        "# HELP dsd_records Počet záznamov na tomto uzle podľa stavu.",
        "# TYPE dsd_records gauge",
        f'dsd_records{{state="active"}} {manifest["count_active"]}',
        f'dsd_records{{state="deleted"}} {manifest["count_deleted"]}',
        "# HELP dsd_pending_ops Operácie čakajúce v outboxe na doručenie peerovi.",
        "# TYPE dsd_pending_ops gauge",
        *(f'dsd_pending_ops{{peer="{_label(peer)}"}} {n}' for peer, n in sorted(pending.items())),
        "# HELP dsd_inbox_ops_total Počet prijatých (spracovaných) operácií v inboxe.",
        "# TYPE dsd_inbox_ops_total counter",
        f"dsd_inbox_ops_total {inbox}",
        "# HELP dsd_outbox_ops_total Počet operácií vytvorených týmto uzlom (outbox).",
        "# TYPE dsd_outbox_ops_total counter",
        f"dsd_outbox_ops_total {outbox}",
        "# HELP dsd_checksum_errors Počet záznamov, ktorých uložený checksum nezodpovedá obsahu.",
        "# TYPE dsd_checksum_errors gauge",
        f'dsd_checksum_errors {len(manifest["checksum_errors"])}',
        "# HELP dsd_info Informácia o uzle (hodnota je vždy 1).",
        "# TYPE dsd_info gauge",
        f'dsd_info{{node="{_label(config.NODE_ID)}"}} 1',
    ]
    return "\n".join(lines) + "\n"
