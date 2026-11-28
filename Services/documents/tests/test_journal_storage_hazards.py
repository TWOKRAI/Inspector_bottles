"""Края SQL-хранилища журнала, которых нет в наборе и у тестера (задача 1.4, тесты автора).

- вхождение в список больше предела параметров SQLite (32766) — один параметр на список;
- бесконечность во вхождении — список уходит JSON-текстом, ``Infinity`` SQLite обязан разобрать;
- повтор ``PRAGMA journal_mode=WAL``: только при «database is locked» и только до ``busy_timeout_sec``.
"""

from __future__ import annotations

import copy
import sqlite3
import threading
import time

import pytest

from Services.documents import wiring
from Services.journal.interfaces import ENVELOPE_V1_FIELDS

_DEADLINE_S = 20.0


def _envelope(summary: str, /, **fields) -> dict:
    record = copy.deepcopy(ENVELOPE_V1_FIELDS)
    record.update(v=1, journal="j", ts=100.0, process="p1", source="p1", boot="b1", event="e", summary=summary)
    record.update(fields)
    return record


@pytest.fixture
def storage(tmp_path):
    made = wiring.make_journal_storage({"db_path": str(tmp_path / "journal.db")})
    yield made
    made.close()


def test_membership_list_above_sqlite_parameter_limit(storage):
    storage.write_batch([_envelope(f"r{i}", seq=i) for i in range(200)])
    values = list(range(100000, 140000)) + [7, 199]
    box: dict = {}
    reader = threading.Thread(
        target=lambda: box.update(page=storage.read({"journal": "j", "where": {"seq": values}})), daemon=True
    )
    reader.start()
    reader.join(_DEADLINE_S)
    assert not reader.is_alive(), "вхождение в список из 40002 значений не вернулось за 20 с"
    assert box["page"]["error"] is None, box["page"]["error"]
    assert [r["seq"] for r in box["page"]["records"]] == [7, 199]


def test_membership_list_with_infinity_and_bool(storage):
    storage.write_batch(
        [_envelope("a", dur_ms=1.5), _envelope("b", dur_ms=2.0, author_verified=True), _envelope("c", dur_ms=3.0)]
    )
    page = storage.read({"journal": "j", "where": {"dur_ms": [float("inf"), 2, 1.5]}})
    assert page["error"] is None, page["error"]
    assert [r["summary"] for r in page["records"]] == ["a", "b"]
    page = storage.read({"journal": "j", "where": {"author_verified": [True]}})
    assert [r["summary"] for r in page["records"]] == ["b"]


class _LockedThenWal:
    """Двойник адаптера: ``PRAGMA journal_mode=WAL`` падает «database is locked» ``failures`` раз."""

    def __init__(self, failures: int, error: Exception) -> None:
        self.failures = failures
        self.error = error
        self.calls = 0

    def query(self, sql, params=None):
        self.calls += 1
        if self.calls <= self.failures:
            failure = RuntimeError("обёртка драйвера")
            failure.orig = self.error  # так SQLAlchemy кладёт отказ DBAPI
            raise failure
        return [{"journal_mode": "wal"}]


def test_wal_pragma_retried_while_database_is_locked():
    adapter = _LockedThenWal(3, sqlite3.OperationalError("database is locked"))
    assert wiring._enable_wal(adapter, 5.0) == "wal"
    assert adapter.calls == 4


def test_wal_pragma_retry_is_bounded_by_busy_timeout():
    adapter = _LockedThenWal(10**9, sqlite3.OperationalError("database is locked"))
    box: dict = {}

    def run() -> None:
        started = time.monotonic()
        try:
            wiring._enable_wal(adapter, 0.3)
        except RuntimeError as failure:
            box["failure"] = failure
        box["elapsed"] = time.monotonic() - started

    worker = threading.Thread(target=run, daemon=True)  # без предела повтор не вернётся никогда
    worker.start()
    worker.join(_DEADLINE_S)
    assert not worker.is_alive(), "повтор прагмы WAL не ограничен busy_timeout_sec"
    assert "failure" in box, "повтор кончился без отказа"
    assert 0.3 <= box["elapsed"] < 3.0, box["elapsed"]
    assert adapter.calls > 1


def test_wal_pragma_other_failure_is_not_retried():
    adapter = _LockedThenWal(1, sqlite3.DatabaseError("file is not a database"))
    with pytest.raises(RuntimeError):
        wiring._enable_wal(adapter, 5.0)
    assert adapter.calls == 1
