"""Worker: na pozadí každých SYNC_INTERVAL sekúnd odošle čakajúce operácie peerom
a každých ANTI_ENTROPY_INTERVAL sekúnd si stiahne chýbajúce záznamy (anti-entropy).
Beží z rovnakého obrazu ako api (`python -m app.worker`)."""
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from app import antientropy, config, replication
from app.db import init_schema

HEARTBEAT = Path("/tmp/worker_heartbeat")  # healthcheck kontajnera kontroluje čas poslednej zmeny súboru
MAX_BACKOFF = 10  # s


def log_event(event: str, **fields) -> None:
    print(json.dumps({"ts": datetime.now(UTC).isoformat(timespec="seconds"), "node": config.NODE_ID,
                      "event": event, **fields}, ensure_ascii=False), flush=True)


def log_result(r: dict) -> None:
    if r["sent"] or r["error"]:  # tichý peer bez práce nelogujeme
        log_event("push", peer=r["peer"], sent=r["sent"], acked=r["acked"], error=r["error"])


def run_anti_entropy(skip: set[str] | frozenset[str] = frozenset()) -> None:
    """Pull podľa manifestu od každého peera okrem `skip` (peeri, ktorým posledný push zlyhal: nedostupný peer by
    len zdržiaval timeoutom). Chyba (peer offline...) sa len zaloguje, worker nesmie spadnúť.
    Heartbeat sa obnovuje aj medzi peermi, aby healthcheck nevidel stojaci worker, kým sa čaká na pomalého peera."""
    for peer, url in config.PEERS.items():
        if peer in skip:
            continue
        HEARTBEAT.touch()
        try:
            r = antientropy.reconcile(peer, url)
        except Exception as exc:  # reconcile chyby zachytáva samo; toto je poistka
            r = {"peer": peer, "pulled": 0, "error": f"{type(exc).__name__}: {exc}"}
        if r["pulled"] or r["error"]:  # zhodný manifest nelogujeme
            log_event("anti_entropy", peer=r["peer"], pulled=r["pulled"], error=r["error"])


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
    failed: set[str] = set()  # peeri, ktorým posledný push zlyhal (anti-entropy ich preskočí)
    next_anti_entropy = 0.0  # prvý pull hneď pri štarte (uzol s prázdnou DB sa doplní), potom každých ANTI_ENTROPY_INTERVAL s
    while True:
        HEARTBEAT.touch()
        now = time.monotonic()
        if now >= next_anti_entropy:
            run_anti_entropy(skip=failed)
            next_anti_entropy = time.monotonic() + config.ANTI_ENTROPY_INTERVAL
            now = time.monotonic()
        ready = [p for p in config.PEERS if due[p] <= now]
        try:
            outcome = replication.sync_all(only=ready) if ready else {"results": []}
            for r in outcome["results"]:  # ak sync už beží (napr. z /api/sync), nič sa nevracia a skúsime znova o chvíľu
                log_result(r)
                delay[r["peer"]] = next_delay(delay[r["peer"]], r["ok"])
                if r["ok"]:
                    failed.discard(r["peer"])
                else:
                    failed.add(r["peer"])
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
