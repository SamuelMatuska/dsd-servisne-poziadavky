"""Worker: na pozadí každých SYNC_INTERVAL sekúnd odošle čakajúce operácie peerom.
Beží z rovnakého obrazu ako api (`python -m app.worker`)."""
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from app import config, replication
from app.db import init_schema

HEARTBEAT = Path("/tmp/worker_heartbeat")  # healthcheck kontajnera kontroluje čas poslednej zmeny súboru
MAX_BACKOFF = 10  # s


def log_event(event: str, **fields) -> None:
    print(json.dumps({"ts": datetime.now(UTC).isoformat(timespec="seconds"), "node": config.NODE_ID,
                      "event": event, **fields}, ensure_ascii=False), flush=True)


def log_result(r: dict) -> None:
    if r["sent"] or r["error"]:  # tichý peer bez práce nelogujeme
        log_event("push", peer=r["peer"], sent=r["sent"], acked=r["acked"], error=r["error"])


def next_delay(current: float | None, ok: bool) -> float:
    """Backoff per peer: po chybe sa čakanie zdvojnásobí (max. MAX_BACKOFF), po úspechu sa vráti na základ."""
    if ok:
        return config.SYNC_INTERVAL
    return min((current or config.SYNC_INTERVAL) * 2, MAX_BACKOFF)


def main() -> None:
    init_schema()
    log_event("start", peers=list(config.PEERS))
    delay = dict.fromkeys(config.PEERS, config.SYNC_INTERVAL)
    due = dict.fromkeys(config.PEERS, 0.0)  # kedy má byť peer znova na rade
    while True:
        HEARTBEAT.touch()
        now = time.monotonic()
        ready = [p for p in config.PEERS if due[p] <= now]
        try:
            outcome = replication.sync_all(only=ready) if ready else {"results": []}
            for r in outcome["results"]:  # ak sync už beží (napr. z /api/sync), nič sa nevracia a skúsime znova o chvíľu
                log_result(r)
                delay[r["peer"]] = next_delay(delay[r["peer"]], r["ok"])
                due[r["peer"]] = time.monotonic() + delay[r["peer"]]
        except Exception as exc:  # napr. databáza je nedostupná – worker nesmie spadnúť
            log_event("error", error=str(exc))
            time.sleep(config.SYNC_INTERVAL)
        time.sleep(min(config.SYNC_INTERVAL, 1))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
