"""init_schema: pri trvalej chybe musí vyhodiť RuntimeError s pôvodnou príčinou."""
import logging

import pytest

from app import db


def test_init_schema_final_failure_chains_last_error_and_logs_attempts(monkeypatch, caplog):
    monkeypatch.setattr(db.time, "sleep", lambda s: None)

    def fail(*a, **kw):
        raise ConnectionError("db je dole")

    monkeypatch.setattr(db.pool, "connection", fail)
    monkeypatch.setattr(db.pool, "open", lambda: None)
    with caplog.at_level(logging.WARNING, logger="db"):
        with pytest.raises(RuntimeError) as exc:
            db.init_schema(attempts=3)
    assert isinstance(exc.value.__cause__, ConnectionError)
    assert sum("db je dole" in r.getMessage() for r in caplog.records) == 3
