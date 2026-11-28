"""Края SQL-хранилища журнала, которых нет в наборе и у тестера (задача 1.4, тесты автора).

- вхождение в список больше предела параметров SQLite (32766) — один параметр на список;
- бесконечность во вхождении — список уходит JSON-текстом, ``Infinity`` SQLite обязан разобрать;
- повтор ``PRAGMA journal_mode=WAL``: только при «database is locked» и только до ``busy_timeout_sec``.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
import time
from contextlib import closing

import pytest

from Services.documents import wiring
from Services.journal.interfaces import ENVELOPE_V1_FIELDS
from Services.journal.memory_storage import MemoryStorage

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


# -- ревью стадии 5 (поправка 56) ----------------------------------------------

_OLD_DDL = """
CREATE TABLE IF NOT EXISTS "documents" ("doc_id" TEXT PRIMARY KEY, "kind" TEXT NOT NULL, "ts" REAL NOT NULL,
  "source" TEXT DEFAULT '', "summary" TEXT DEFAULT '', "payload_json" TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS "ix_documents_ts" ON "documents" ("ts");
CREATE INDEX IF NOT EXISTS "ix_documents_kind_ts" ON "documents" ("kind", "ts");
"""


def _old_wal_file(path) -> str:
    """Файл до 1.4, как его оставила старая фабрика: WAL, версия схемы проставлена (VACUUM не нужен)."""
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(_OLD_DDL)
        conn.execute("INSERT INTO documents VALUES ('d1', 'audit', 1.0, 's', 'm', '{}')")
        conn.commit()
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA user_version = {wiring.SCHEMA_VERSION}")
    return str(path)


def _in_thread(call) -> dict:
    """``call()`` в daemon-потоке со сроком: ``{"value"|"error", "elapsed"}``."""
    box: dict = {}

    def run() -> None:
        started = time.monotonic()
        try:
            box["value"] = call()
        except Exception as failure:  # noqa: BLE001 — отчёт тесту
            box["error"] = failure
        box["elapsed"] = time.monotonic() - started

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    assert not worker.is_alive(), f"вызов не вернулся за {_DEADLINE_S} с"
    return box


def _hold_immediate(path, seconds: float) -> threading.Thread:
    """Сосед держит замок записи (``BEGIN IMMEDIATE``) ``seconds`` секунд; замок взят до возврата."""
    taken = threading.Event()

    def hold() -> None:
        with closing(sqlite3.connect(str(path), timeout=10.0, isolation_level=None)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            taken.set()
            time.sleep(seconds)
            holder.execute("ROLLBACK")

    worker = threading.Thread(target=hold, daemon=True)
    worker.start()
    assert taken.wait(10.0), "сосед не взял замок"
    return worker


def test_migrated_file_opens_under_foreign_write_lock(tmp_path):
    path = str(tmp_path / "journal.db")
    wiring.make_journal_storage({"db_path": path}).close()
    holder = _hold_immediate(path, 3.0)
    box = _in_thread(lambda: wiring.make_document_sink({"db_path": path, "busy_timeout_sec": 0.3}))
    holder.join(_DEADLINE_S)
    assert "error" not in box, repr(box.get("error"))
    assert box["elapsed"] < 2.0, box["elapsed"]
    box["value"].close()


def test_migration_waits_for_neighbour_longer_than_busy_timeout(tmp_path):
    path = _old_wal_file(tmp_path / "old.db")
    holder = _hold_immediate(path, 1.5)
    box = _in_thread(lambda: wiring.make_journal_storage({"db_path": path, "busy_timeout_sec": 0.3}))
    holder.join(_DEADLINE_S)
    assert "error" not in box, repr(box.get("error"))
    store = box["value"]
    try:
        assert box["elapsed"] >= 1.0, box["elapsed"]
        assert [r["pos"] for r in store.read({"journal": "audit"})["records"]] == [1]
    finally:
        store.close()


def test_migration_lock_beyond_schema_wait_raises(tmp_path, monkeypatch):
    from Services.documents import store as store_module

    monkeypatch.setattr(store_module, "SCHEMA_WAIT_SEC", 0.5)
    path = _old_wal_file(tmp_path / "old.db")
    holder = _hold_immediate(path, 6.0)
    box = _in_thread(lambda: wiring.make_journal_storage({"db_path": path, "busy_timeout_sec": 0.3}))
    holder.join(_DEADLINE_S)
    assert "error" in box, "открытие прошло под чужим замком"
    assert "OperationalError" in str(box["error"]), str(box["error"])
    assert box["elapsed"] < 4.0, box["elapsed"]


def test_wal_pragma_waits_for_neighbour_on_new_file(tmp_path):
    """Расхождение J13 матрицы: повтор прагмы WAL на настоящем файле, не на двойнике.

    Новый файл без таблиц в режиме ``delete``. Версия схемы проставлена, поэтому фабрика не зовёт
    ``VACUUM``: он ждёт замок через ``busy_timeout`` и поглотил бы ожидание соседа. Прагма WAL под
    чужим ``BEGIN IMMEDIATE`` отказывает сразу, ``busy_timeout`` её не ждёт.
    """
    path = str(tmp_path / "fresh.db")
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"PRAGMA user_version = {wiring.SCHEMA_VERSION}")
        conn.commit()
    assert _sql_one(path, "PRAGMA journal_mode") == "delete"
    holder = _hold_immediate(path, 1.0)
    box = _in_thread(lambda: wiring.make_journal_storage({"db_path": path, "busy_timeout_sec": 5.0}))
    holder.join(_DEADLINE_S)
    assert "error" not in box, repr(box.get("error"))
    box["value"].close()
    assert _sql_one(path, "PRAGMA journal_mode") == "wal"


def _sql_one(path: str, query: str):
    with closing(sqlite3.connect(path, timeout=10.0)) as conn:
        return conn.execute(query).fetchone()[0]


_PURGE_CASES = [
    (float("nan"), 5),
    (float("nan"), None),
    (10**400, None),
    (-(10**400), None),
    (None, 10**20),
    (float("inf"), 3),
    (25.0, 10**20),
]


@pytest.mark.parametrize("older, keep", _PURGE_CASES, ids=[f"{o}-{k}"[:40] for o, k in _PURGE_CASES])
def test_purge_edge_bounds_match_memory(storage, older, keep):
    memory = MemoryStorage()
    records = [_envelope(f"r{i}", ts=float(i * 10)) for i in range(10)]
    memory.write_batch(copy.deepcopy(records))
    storage.write_batch(copy.deepcopy(records))
    expected = memory.purge("j", older_than_ts=older, keep_last=keep)
    assert storage.purge("j", older_than_ts=older, keep_last=keep) == expected
    left = [r["summary"] for r in storage.read({"journal": "j"})["records"]]
    assert left == [r["summary"] for r in memory.read({"journal": "j"})["records"]]


def test_surrogate_in_journal_name_is_bad_query(storage):
    page = storage.read({"journal": "a\ud800"})
    assert page["error"] is not None, page
    assert (page["error"]["code"], page["records"]) == ("bad_query", [])


def test_order_with_repeated_field_pages_through(storage):
    storage.write_batch([_envelope("c", ts=3.0), _envelope("a", ts=1.0), _envelope("b", ts=2.0)])
    query = {"journal": "j", "order": [["ts", "asc"]] * 400, "limit": 1}
    seen = []
    for _ in range(5):
        page = storage.read(query)
        assert page["error"] is None, page["error"]
        seen += [r["summary"] for r in page["records"]]
        if not page["has_more"]:
            break
        assert len(json.loads(page["next"])["key"]) == 400
        query["after"] = page["next"]
    assert seen == ["a", "b", "c"]


def test_read_in_progress_does_not_block_append(storage, monkeypatch):
    from Services.documents import store as store_module

    storage.write_batch([_envelope("a")])
    entered, release = threading.Event(), threading.Event()
    real_text = store_module.text

    def slow_text(sql, *args, **kwargs):
        if 'WHERE "kind" = :journal' in sql and sql.startswith("SELECT") and not entered.is_set():
            entered.set()
            release.wait(10.0)  # запрос страницы «идёт долго»
        return real_text(sql, *args, **kwargs)

    monkeypatch.setattr(store_module, "text", slow_text)
    reader = threading.Thread(target=lambda: storage.read({"journal": "j"}), daemon=True)
    reader.start()
    try:
        assert entered.wait(10.0), "чтение не дошло до запроса"
        box = _in_thread(lambda: storage.append({"kind": "audit", "ts": 1.0, "summary": "x"}))
        assert box.get("value") is True, box
        assert box["elapsed"] < 2.0, f"append ждал чтения того же объекта {box['elapsed']:.2f} с"
    finally:
        release.set()
        reader.join(_DEADLINE_S)
    assert not reader.is_alive()


def test_wal_pragma_other_failure_is_not_retried():
    adapter = _LockedThenWal(1, sqlite3.DatabaseError("file is not a database"))
    with pytest.raises(RuntimeError):
        wiring._enable_wal(adapter, 5.0)
    assert adapter.calls == 1
