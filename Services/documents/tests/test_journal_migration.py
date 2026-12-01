"""Миграция файла документов в таблицу журнала и счётчик ``pos`` (задача 1.4, слепой RED).

Источник ожиданий — ``contract-v1.md`` плана ``plans/2026-11-27_journal-unified-service``:
«Дополнения поправки 48» и «51». «Старый файл» строится литералом DDL из контракта и сырым
``INSERT``, а не сегодняшним писателем. Наблюдение — сторонним соединением ``sqlite3``,
чтением порта и вторыми процессами. Только файлы в ``tmp_path``.
"""

from __future__ import annotations

import multiprocessing
import queue
import sqlite3
import time
from contextlib import closing

import pytest

from Services.documents import wiring

# Литерал контракта: DDL до 1.4 (``1b3e29b48``).
_OLD_DDL = """
CREATE TABLE IF NOT EXISTS "documents" ("doc_id" TEXT PRIMARY KEY, "kind" TEXT NOT NULL, "ts" REAL NOT NULL,
  "source" TEXT DEFAULT '', "summary" TEXT DEFAULT '', "payload_json" TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS "ix_documents_ts" ON "documents" ("ts");
CREATE INDEX IF NOT EXISTS "ix_documents_kind_ts" ON "documents" ("kind", "ts");
"""
_OLD_INSERT = "INSERT INTO documents (doc_id, kind, ts, source, summary, payload_json) VALUES (?, ?, ?, ?, ?, ?)"

# Порядок вставки (rowid) не совпадает с порядком ``ts``; у old-2 и old-3 ``ts`` равны.
_OLD_ROWS = (
    ("old-1", "audit", 300.0, "gui", "first", '{"origin": "gui", "subject": "x", "n": 1}'),
    ("old-2", "audit", 100.0, "cli", "second", '{"n": 2}'),
    ("old-3", "audit", 100.0, "cli", "third", "{}"),
)
# ORDER BY ts, rowid.
_OLD_POS = [("old-1", 3), ("old-2", 1), ("old-3", 2)]

_PROCESSES = 8
_OPENINGS = 5
_PER_WRITER = 50
_DEADLINE = 120.0

# имя колонки → (тип sqlite, умолчание)
_ENVELOPE_COLUMNS = {
    "v": ("INTEGER", 0),
    "process": ("TEXT", ""),
    "boot": ("TEXT", ""),
    "seq": ("INTEGER", 0),
    "event": ("TEXT", ""),
    "level": ("TEXT", ""),
    "level_no": ("INTEGER", 0),
    "repeats": ("INTEGER", 1),
    "node": ("TEXT", ""),
    "origin": ("TEXT", ""),
    "author": ("TEXT", ""),
    "author_check": ("TEXT", ""),
    "author_verified": ("INTEGER", 0),
    "subject": ("TEXT", ""),
    "subject_kind": ("TEXT", ""),
    "op": ("TEXT", ""),
    "job_id": ("TEXT", ""),
    "ref_seq": ("INTEGER", 0),
    "outcome": ("TEXT", ""),
    "reason_code": ("TEXT", ""),
    "reason": ("TEXT", ""),
    "dur_ms": ("REAL", 0.0),
    "pos": ("INTEGER", 0),
    "grp": ("TEXT", ""),
}
_NEW_INDEXES = (
    "ix_documents_kind_pos",
    "ix_documents_kind_subject_ts",
    "ix_documents_kind_event_ts",
    "ix_documents_kind_job_id",
    "ix_documents_kind_grp_pos",
)


# -- инструменты --------------------------------------------------------------


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        rows = conn.execute(query, params).fetchall()
        conn.commit()
        return rows


def _old_file(path, rows=_OLD_ROWS) -> str:
    """Файл версии до 1.4: литерал DDL и сырые ``INSERT`` из шести колонок."""
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(_OLD_DDL)
        conn.executemany(_OLD_INSERT, rows)
        conn.commit()
    return str(path)


def _make(path, **config):
    factory = wiring.make_journal_storage
    return factory({"db_path": str(path), **config})


def _positions(path) -> list[tuple]:
    return _sql(path, "SELECT doc_id, pos FROM documents ORDER BY doc_id")


def _meta(path, key: str):
    rows = _sql(path, "SELECT value FROM journal_meta WHERE key = ?", (key,))
    return str(rows[0][0]) if rows else None


def _page(storage, journal: str = "audit", **query) -> dict:
    page = storage.read({"journal": journal, **query})
    assert page["error"] is None, page["error"]
    return page


def _envelope(summary: str, **fields) -> dict:
    return {"v": 1, "journal": "audit", "ts": 400.0, "summary": summary, **fields}


def _columns(path) -> list[tuple]:
    """``(имя, тип, notnull, значение умолчания)`` по порядку колонок."""
    out = []
    for _, name, kind, notnull, default, _pk in _sql(path, 'PRAGMA table_info("documents")'):
        value = None if default is None else _sql(path, f"SELECT {default}")[0][0]
        out.append((name, kind.upper(), notnull, value))
    return out


def _indexes(path) -> dict:
    names = [row[1] for row in _sql(path, 'PRAGMA index_list("documents")')]
    return {name: [row[2] for row in _sql(path, f'PRAGMA index_info("{name}")')] for name in names}


# -- старый файл --------------------------------------------------------------


def test_old_file_integrity_ok(tmp_path):
    path = _old_file(tmp_path / "old.db")
    _make(path).close()
    assert _sql(path, "PRAGMA integrity_check") == [("ok",)]
    assert _positions(path) == _OLD_POS
    assert _meta(path, "pos") == "3"
    epoch = _meta(path, "epoch")
    assert len(epoch) == 32
    assert set(epoch) <= set("0123456789abcdef")
    # Миграция только добавляет: шесть старых колонок не тронуты.
    kept = _sql(path, "SELECT doc_id, kind, ts, source, summary, payload_json FROM documents ORDER BY doc_id")
    assert kept == list(_OLD_ROWS)
    indexes = _indexes(path)
    assert set(_NEW_INDEXES) <= set(indexes)
    assert indexes["ix_documents_kind_pos"] == ["kind", "pos"]
    assert indexes["ix_documents_ts"] == ["ts"]
    assert indexes["ix_documents_kind_ts"] == ["kind", "ts"]


def test_fresh_and_migrated_schema_equal(tmp_path):
    fresh = tmp_path / "fresh.db"
    migrated = _old_file(tmp_path / "old.db")
    _make(fresh).close()
    _make(migrated).close()

    assert _columns(fresh) == _columns(migrated)
    assert _indexes(fresh) == _indexes(migrated)

    by_name = {name: (kind, notnull, default) for name, kind, notnull, default in _columns(migrated)}
    assert len(by_name) == 30
    assert {name: by_name[name] for name in _ENVELOPE_COLUMNS} == {
        name: (kind, 1, default) for name, (kind, default) in _ENVELOPE_COLUMNS.items()
    }
    assert list(by_name)[:6] == ["doc_id", "kind", "ts", "source", "summary", "payload_json"]


def test_read_through_new_index_finds_old_rows(tmp_path):
    path = _old_file(tmp_path / "old.db")
    store = _make(path)
    try:
        for where in ({"subject": ""}, {"event": ""}, {"job_id": ""}):
            assert len(_page(store, where=where)["records"]) == 3, where
        records = _page(store)["records"]
        assert [r["summary"] for r in records] == ["second", "third", "first"]
        assert [r["pos"] for r in records] == [1, 2, 3]
        example = {name: value for name, value in records[2].items() if name != "cursor"}
        assert example == {
            "v": 0,
            "journal": "audit",
            "ts": 300.0,
            "process": "",
            "source": "gui",
            "boot": "",
            "seq": 0,
            "event": "",
            "level": "",
            "level_no": 0,
            "repeats": 1,
            "node": "",
            "summary": "first",
            "origin": "",
            "author": "",
            "author_check": "",
            "author_verified": False,
            "subject": "",
            "subject_kind": "",
            "op": "",
            "job_id": "",
            "ref_seq": 0,
            "outcome": "",
            "reason_code": "",
            "reason": "",
            "dur_ms": 0.0,
            "data": {"origin": "gui", "subject": "x", "n": 1},
            "group": "",
            "pos": 3,
        }
        assert records[2]["author_verified"] is False
    finally:
        store.close()
    # Каждый новый индекс сам видит все старые строки.
    for index in _NEW_INDEXES:
        count = _sql(path, f"SELECT COUNT(*) FROM documents INDEXED BY {index} WHERE kind = 'audit'")
        assert count == [(3,)], index
    by_subject = "SELECT COUNT(*) FROM documents INDEXED BY ix_documents_kind_subject_ts WHERE kind=? AND subject=?"
    assert _sql(path, by_subject, ("audit", "")) == [(3,)]


def test_old_query_over_migrated_rows_unchanged(tmp_path):
    path = _old_file(tmp_path / "old.db")
    store = _make(path)
    try:
        assert store.query(kind="audit", since=200.0) == [
            {
                "doc_id": "old-1",
                "kind": "audit",
                "ts": 300.0,
                "source": "gui",
                "summary": "first",
                "origin": "gui",
                "subject": "x",
                "n": 1,
            }
        ]
        assert store.count("audit") == 3
    finally:
        store.close()


def test_old_row_with_broken_or_odd_payload(tmp_path):
    broken = "not json {" + "x" * 300
    truncated = '{"_truncated": true, "_original_len": 9000, "_head": "abc"}'
    path = _old_file(
        tmp_path / "old.db",
        (
            ("b", "audit", 1.0, "s", "broken", broken),
            ("l", "audit", 2.0, "s", "list", "[1, 2]"),
            ("t", "audit", 3.0, "s", "truncated", truncated),
        ),
    )
    store = _make(path)
    try:
        first, second, third = _page(store)["records"]
    finally:
        store.close()
    assert first["data"] == {"_payload_error": "invalid_json", "_raw": "not json {" + "x" * 190}
    assert second["data"] == {"_payload_error": "not_a_dict", "_raw": "[1, 2]"}
    assert third["data"] == {"_truncated": True, "_original_len": 9000, "_head": "abc"}


def test_old_null_source_and_summary_read_filter_and_order_as_empty(tmp_path):
    path = _old_file(
        tmp_path / "old.db",
        (
            ("e", "audit", 10.0, "", "", "{}"),
            ("n", "audit", 20.0, None, None, "{}"),
            ("a", "audit", 30.0, "a", "a", "{}"),
        ),
    )
    store = _make(path)
    try:
        records = _page(store)["records"]
        assert [(r["source"], r["summary"]) for r in records] == [("", ""), ("", ""), ("a", "a")]
        assert [r["ts"] for r in _page(store, where={"source": ""})["records"]] == [10.0, 20.0]
        assert [r["ts"] for r in _page(store, where={"summary": ""})["records"]] == [10.0, 20.0]
        for field in ("source", "summary"):
            for direction, expected in (("asc", [10.0, 20.0, 30.0]), ("desc", [30.0, 20.0, 10.0])):
                seen, query = [], {"order": [[field, direction]], "limit": 1}
                for _ in range(10):
                    page = _page(store, **query)
                    seen += [r["ts"] for r in page["records"]]
                    if not page["has_more"]:
                        break
                    query["after"] = page["next"]
                assert seen == expected, (field, direction)
    finally:
        store.close()


# -- нумерация, переоткрытие --------------------------------------------------


def test_rows_written_by_old_version_renumbered(tmp_path):
    path = _old_file(tmp_path / "old.db")
    store = _make(path)
    cursor = _page(store)["next"]
    store.close()

    # Откат на старую версию: она пишет шесть колонок и о ``pos`` не знает.
    _sql(path, _OLD_INSERT, ("late-b", "audit", 50.0, "cli", "late-b", "{}"))
    _sql(path, _OLD_INSERT, ("late-a", "audit", 20.0, "cli", "late-a", "{}"))

    store = _make(path)
    try:
        assert _positions(path) == [("late-a", 4), ("late-b", 5), *_OLD_POS]
        assert _meta(path, "pos") == "5"
        page = _page(store, after=cursor)
        assert ([r["summary"] for r in page["records"]], page["lost"]) == (["late-a", "late-b"], False)
    finally:
        store.close()

    # Нумеровать нечего — счётчик и номера не меняются.
    _make(path).close()
    assert _meta(path, "pos") == "5"
    assert _positions(path) == [("late-a", 4), ("late-b", 5), *_OLD_POS]


def test_reopen_keeps_pos_epoch_policy(tmp_path):
    path = tmp_path / "journal.db"
    policy = {"rev": "r1", "journals": {"audit": {"retention_sec": 60.0, "cap_rows": 10}}}
    store = _make(path)
    assert _meta(path, "pos") == "0"
    store.write_batch([_envelope("a"), _envelope("b"), _envelope("c")])
    after_a = _page(store, limit=1)["next"]
    after_c = _page(store)["next"]
    store.set_policy(policy)
    epoch = _meta(path, "epoch")
    assert store.purge("audit", keep_last=0) == 3
    store.close()

    store = _make(path)
    try:
        assert _meta(path, "epoch") == epoch
        assert store.policy() == {"rev": "r1", "journals": {"audit": {"retention_sec": 60.0, "cap_rows": 10}}}
        store.write_batch([_envelope("d")])
        assert [(r["summary"], r["pos"]) for r in _page(store)["records"]] == [("d", 4)]
        assert _meta(path, "pos") == "4"
        assert _page(store, after=after_c)["lost"] is False
        assert _page(store, after=after_a)["lost"] is True  # отметка уборки пережила переоткрытие
    finally:
        store.close()


def test_old_append_after_migration_visible_to_new_read(tmp_path):
    path = _old_file(tmp_path / "old.db")
    store = _make(path)
    try:
        cursor = _page(store)["next"]
        assert (
            store.append({"kind": "audit", "ts": 50.0, "source": "s", "summary": "appended", "origin": "cli"}) is True
        )
        page = _page(store, after=cursor)
        assert [(r["summary"], r["pos"], r["data"]) for r in page["records"]] == [("appended", 4, {"origin": "cli"})]
        assert _meta(path, "pos") == "4"
        # Пачка берёт номера подряд из того же счётчика в порядке входа.
        store.write_batch([_envelope("p", ts=9.0), _envelope("q", ts=8.0), _envelope("r", ts=7.0)])
        assert [(r["summary"], r["pos"]) for r in _page(store, after=page["next"])["records"]] == [
            ("p", 5),
            ("q", 6),
            ("r", 7),
        ]
        assert _meta(path, "pos") == "7"
    finally:
        store.close()


def test_document_sink_migrates_and_numbers_its_appends(tmp_path):
    path = _old_file(tmp_path / "old.db")
    sink = wiring.make_document_sink({"db_path": path})
    try:
        assert sink.append({"kind": "audit", "ts": 500.0, "summary": "sink"}) is True
    finally:
        sink.close()
    assert _sql(path, "PRAGMA integrity_check") == [("ok",)]
    assert _sql(path, "SELECT summary, pos FROM documents ORDER BY pos") == [
        ("second", 1),
        ("third", 2),
        ("first", 3),
        ("sink", 4),
    ]


def test_old_purge_expired_writes_no_purged_mark(tmp_path):
    path = _old_file(tmp_path / "old.db")
    reader = _make(path)
    sink = wiring.make_document_sink({"db_path": path, "retention_sec": {"audit": 10.0}})
    try:
        after_first = _page(reader, limit=1)["next"]
        assert sink.purge_expired(now=10_000.0) == 3
        assert _meta(path, "purged:audit") is None
        assert _page(reader, after=after_first)["lost"] is False  # ограничение 1.0
    finally:
        sink.close()
        reader.close()


# -- диалект и url ------------------------------------------------------------


def test_dialect_url_kept_without_server(tmp_path):
    factory = wiring.make_journal_storage
    by_url = tmp_path / "by_url.db"
    by_path = tmp_path / "by_path.db"
    store = factory({"dialect": "sqlite", "url": f"sqlite:///{by_url.as_posix()}", "db_path": str(by_path)})
    try:
        store.write_batch([_envelope("a")])
    finally:
        store.close()
    assert _sql(by_url, "SELECT summary, pos FROM documents") == [("a", 1)]
    assert not by_path.exists()

    with pytest.raises(ValueError):
        factory({"dialect": "postgresql", "db_path": str(tmp_path / "pg.db")})
    assert not (tmp_path / "pg.db").exists()


# -- процессы -----------------------------------------------------------------


def _open_rounds(paths: list[str], barrier, results, number: int) -> None:
    """Дочерний процесс: по барьеру открыть каждый файл по очереди."""
    errors = []
    try:
        for path in paths:
            barrier.wait(timeout=_DEADLINE)
            try:
                _make(path, busy_timeout_sec=30.0).close()
            except BaseException as failure:  # noqa: BLE001 — отчёт родителю
                errors.append(f"{path[-12:]}: {type(failure).__name__}: {failure}"[:300])
    except BaseException as failure:  # noqa: BLE001
        errors.append(f"барьер: {type(failure).__name__}: {failure}"[:300])
    results.put((number, errors))


def _write_rows(path: str, barrier, results, number: int) -> None:
    """Дочерний процесс: ``_PER_WRITER`` записей по одной; процессы 6 и 7 — старым ``append``."""
    errors = []
    store = None
    try:
        try:
            store = _make(path, busy_timeout_sec=30.0)
        except BaseException as failure:  # noqa: BLE001
            errors.append(f"открытие: {type(failure).__name__}: {failure}"[:300])
        barrier.wait(timeout=_DEADLINE)
        for i in range(_PER_WRITER):
            if store is None:
                break
            summary = f"w{number}-{i:02d}"
            try:
                if number < 6:
                    store.write_batch([_envelope(summary)])
                elif store.append({"kind": "audit", "ts": 400.0, "summary": summary}) is not True:
                    errors.append(f"append {summary} -> отказ")
            except BaseException as failure:  # noqa: BLE001
                errors.append(f"{summary}: {type(failure).__name__}: {failure}"[:300])
        if store is not None:
            store.close()
    except BaseException as failure:  # noqa: BLE001
        errors.append(f"{type(failure).__name__}: {failure}"[:300])
    results.put((number, errors))


def _run_processes(target, first_arg) -> dict:
    """Запустить ``_PROCESSES`` процессов; ``{номер: ошибки}``. С крайним сроком, зависших добить."""
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(_PROCESSES)
    results = context.Queue()
    processes = [
        context.Process(target=target, args=(first_arg, barrier, results, n), daemon=True) for n in range(_PROCESSES)
    ]
    for process in processes:
        process.start()
    deadline = time.monotonic() + _DEADLINE
    reports: dict = {}
    try:
        while len(reports) < _PROCESSES and time.monotonic() < deadline:
            try:
                number, errors = results.get(timeout=0.5)
                reports[number] = errors
            except queue.Empty:
                if all(process.exitcode is not None for process in processes) and results.empty():
                    break
        for process in processes:
            process.join(max(0.1, deadline - time.monotonic()))
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join(10.0)
    assert [process.exitcode for process in processes] == [0] * _PROCESSES
    return reports


def _first_errors(reports: dict) -> list[str]:
    return [f"p{number}: {errors[0]}" for number, errors in sorted(reports.items()) if errors]


_NO_ERRORS = {number: [] for number in range(_PROCESSES)}


def _assert_schema_and_positions(path: str, rows: int) -> None:
    names = [row[1] for row in _sql(path, 'PRAGMA table_info("documents")')]
    assert len(names) == len(set(names)) == 30, names
    positions = [row[0] for row in _sql(path, "SELECT pos FROM documents ORDER BY pos")]
    assert positions == list(range(1, rows + 1))
    assert _meta(path, "pos") == str(rows)
    assert _sql(path, "PRAGMA integrity_check") == [("ok",)]


def test_add_column_race_processes(tmp_path):
    """8 процессов × 5 открытий; каждое открытие — новый старый файл, то есть новая гонка миграции."""
    rows = tuple((f"d{i:03d}", "audit", float(i), "s", "m", "{}") for i in range(200))
    paths = [_old_file(tmp_path / f"old_{n}.db", rows) for n in range(_OPENINGS)]
    reports = _run_processes(_open_rounds, paths)
    assert reports == _NO_ERRORS, _first_errors(reports)
    for path in paths:
        _assert_schema_and_positions(path, 200)


def test_open_race_on_fresh_file_processes(tmp_path):
    """Поправка 51: 5 раундов, в каждом новый файл и 8 процессов по барьеру."""
    paths = [str(tmp_path / f"fresh_{n}.db") for n in range(_OPENINGS)]
    reports = _run_processes(_open_rounds, paths)
    assert reports == _NO_ERRORS, _first_errors(reports)
    for path in paths:
        _assert_schema_and_positions(path, 0)
        assert _sql(path, "PRAGMA journal_mode") == [("wal",)]


def test_eight_writers_no_duplicate_pos(tmp_path):
    path = str(tmp_path / "writers.db")
    _make(path).close()
    reports = _run_processes(_write_rows, path)
    assert reports == _NO_ERRORS, _first_errors(reports)
    _assert_schema_and_positions(path, 400)
    written = [row[0] for row in _sql(path, "SELECT summary FROM documents ORDER BY pos")]
    assert len(set(written)) == 400
    for number in range(_PROCESSES):  # у каждого писателя номера растут в порядке его записи
        own = [summary for summary in written if summary.startswith(f"w{number}-")]
        assert own == [f"w{number}-{i:02d}" for i in range(_PER_WRITER)]
