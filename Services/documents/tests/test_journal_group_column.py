"""Колонка ``grp``, её индекс и миграция старого файла (задача 1.8a, RED до кода).

Источник ожиданий — ``contract-v1.md`` плана ``plans/2026-11-27_journal-unified-service``:
«Дополнения поправки 86» («Отбор ``prefix``», «Колонка ``grp`` и миграция») и «Дополнения поправки 94»
(раздел «1.8a»). Старые файлы строятся литералами DDL и сырым ``sqlite3``, а не сегодняшним писателем.
Только файлы в ``tmp_path``.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
from contextlib import closing

import pytest

from Services.documents import wiring
from Services.journal.interfaces import ENVELOPE_V1_FIELDS

# DDL файла до 1.4 (``1b3e29b48``): шесть колонок и два индекса.
_OLD_DDL = """
CREATE TABLE IF NOT EXISTS "documents" ("doc_id" TEXT PRIMARY KEY, "kind" TEXT NOT NULL, "ts" REAL NOT NULL,
  "source" TEXT DEFAULT '', "summary" TEXT DEFAULT '', "payload_json" TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS "ix_documents_ts" ON "documents" ("ts");
CREATE INDEX IF NOT EXISTS "ix_documents_kind_ts" ON "documents" ("kind", "ts");
"""
_OLD_INSERT = "INSERT INTO documents (doc_id, kind, ts, source, summary, payload_json) VALUES (?, ?, ?, ?, ?, ?)"

# Форма файла до 1.8a: поверх шести колонок — 23 ``ADD COLUMN``, ``journal_meta``, четыре индекса журнала.
_PRE_18A_COLUMNS = (
    '"v" INTEGER NOT NULL DEFAULT 0',
    "\"process\" TEXT NOT NULL DEFAULT ''",
    "\"boot\" TEXT NOT NULL DEFAULT ''",
    '"seq" INTEGER NOT NULL DEFAULT 0',
    "\"event\" TEXT NOT NULL DEFAULT ''",
    "\"level\" TEXT NOT NULL DEFAULT ''",
    '"level_no" INTEGER NOT NULL DEFAULT 0',
    '"repeats" INTEGER NOT NULL DEFAULT 1',
    "\"node\" TEXT NOT NULL DEFAULT ''",
    "\"origin\" TEXT NOT NULL DEFAULT ''",
    "\"author\" TEXT NOT NULL DEFAULT ''",
    "\"author_check\" TEXT NOT NULL DEFAULT ''",
    '"author_verified" INTEGER NOT NULL DEFAULT 0',
    "\"subject\" TEXT NOT NULL DEFAULT ''",
    "\"subject_kind\" TEXT NOT NULL DEFAULT ''",
    "\"op\" TEXT NOT NULL DEFAULT ''",
    "\"job_id\" TEXT NOT NULL DEFAULT ''",
    '"ref_seq" INTEGER NOT NULL DEFAULT 0',
    "\"outcome\" TEXT NOT NULL DEFAULT ''",
    "\"reason_code\" TEXT NOT NULL DEFAULT ''",
    "\"reason\" TEXT NOT NULL DEFAULT ''",
    '"dur_ms" REAL NOT NULL DEFAULT 0.0',
    '"pos" INTEGER NOT NULL DEFAULT 0',
)
_PRE_18A_REST = """
CREATE TABLE "journal_meta" ("key" TEXT PRIMARY KEY, "value" TEXT);
CREATE INDEX "ix_documents_kind_pos" ON "documents" ("kind", "pos");
CREATE INDEX "ix_documents_kind_subject_ts" ON "documents" ("kind", "subject", "ts");
CREATE INDEX "ix_documents_kind_event_ts" ON "documents" ("kind", "event", "ts");
CREATE INDEX "ix_documents_kind_job_id" ON "documents" ("kind", "job_id");
"""
_EPOCH = "0123456789abcdef0123456789abcdef"

_ROWS = (
    ("r1", "audit", 100.0, "gui", "first", "{}"),
    ("r2", "audit", 200.0, "gui", "second", "{}"),
    ("r3", "audit", 300.0, "gui", "third", "{}"),
)


def _old_file(path) -> str:
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(_OLD_DDL)
        conn.executemany(_OLD_INSERT, _ROWS)
        conn.commit()
    return str(path)


def _pre_18a_file(path) -> str:
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(_OLD_DDL)
        for column in _PRE_18A_COLUMNS:
            conn.execute(f'ALTER TABLE "documents" ADD COLUMN {column}')
        conn.executescript(_PRE_18A_REST)
        conn.executemany("INSERT INTO journal_meta (key, value) VALUES (?, ?)", (("epoch", _EPOCH), ("pos", "3")))
        conn.executemany(_OLD_INSERT, _ROWS)
        conn.executemany("UPDATE documents SET pos = ? WHERE doc_id = ?", ((1, "r1"), (2, "r2"), (3, "r3")))
        conn.commit()
    return str(path)


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        rows = conn.execute(query, params).fetchall()
        conn.commit()
        return rows


def _make(path):
    return wiring.make_journal_storage({"db_path": str(path)})


def _envelope(summary: str, /, **fields) -> dict:
    record = copy.deepcopy(ENVELOPE_V1_FIELDS)
    record.update(v=1, journal="j", ts=100.0, process="p1", source="p1", boot="b1", event="e", summary=summary)
    record.update(fields)
    return record


def _page(storage, journal: str = "j", **query) -> dict:
    page = storage.read({"journal": journal, **query})
    assert page["error"] is None, page["error"]
    return page


def _column_names(path) -> list[str]:
    return [row[1] for row in _sql(path, 'PRAGMA table_info("documents")')]


def _table_info(path) -> list[tuple]:
    """``(имя, тип, notnull, значение умолчания)`` по порядку колонок."""
    out = []
    for _, name, kind, notnull, default, _pk in _sql(path, 'PRAGMA table_info("documents")'):
        value = None if default is None else _sql(path, f"SELECT {default}")[0][0]
        out.append((name, kind.upper(), notnull, value))
    return out


def test_old_file_gets_grp_column(tmp_path):
    path = _old_file(tmp_path / "old.db")
    store = _make(path)
    try:
        records = _page(store, "audit")["records"]
    finally:
        store.close()
    assert "grp" in _column_names(path)
    assert _sql(path, "PRAGMA integrity_check") == [("ok",)]
    assert [r["group"] for r in records] == ["", "", ""]


def test_current_form_file_gets_grp_column(tmp_path):
    path = _pre_18a_file(tmp_path / "pre.db")
    fresh = tmp_path / "fresh.db"
    _make(fresh).close()
    store = _make(path)
    try:
        cursor = json.dumps({"epoch": _EPOCH, "key": [1], "pos": 1})
        tail = _page(store, "audit", after=cursor)
        records = _page(store, "audit")["records"]
    finally:
        store.close()
    assert _sql(path, "SELECT value FROM journal_meta WHERE key = 'epoch'") == [(_EPOCH,)]
    assert _sql(path, "SELECT doc_id, pos FROM documents ORDER BY doc_id") == [("r1", 1), ("r2", 2), ("r3", 3)]
    assert ([r["summary"] for r in tail["records"]], tail["lost"]) == (["second", "third"], False)
    assert [r["group"] for r in records] == ["", "", ""]
    assert _table_info(path) == _table_info(fresh)
    assert _sql(path, "PRAGMA integrity_check") == [("ok",)]


def test_group_index_exists(tmp_path):
    fresh = tmp_path / "fresh.db"
    migrated = _old_file(tmp_path / "old.db")
    for path in (fresh, migrated):
        _make(path).close()
        columns = [row[2] for row in _sql(path, 'PRAGMA index_info("ix_documents_kind_grp_pos")')]
        assert columns == ["kind", "grp", "pos"], path


def test_group_written_and_read_back(tmp_path):
    path = tmp_path / "journal.db"
    store = _make(path)
    try:
        store.write_batch([_envelope("a", group="a.b"), _envelope("b")])
        records = _page(store)["records"]
    finally:
        store.close()
    assert [r["group"] for r in records] == ["a.b", ""]
    assert _sql(path, "SELECT summary, grp FROM documents ORDER BY pos") == [("a", "a.b"), ("b", "")]


def test_order_by_group_then_pos(tmp_path):
    store = _make(tmp_path / "journal.db")
    try:
        for summary, group in (("1", "b"), ("2", "a"), ("3", "b"), ("4", "a"), ("5", "")):
            store.write_batch([_envelope(summary, group=group)])
        query = {"order": [["group", "asc"], ["pos", "desc"]], "limit": 3}
        first = _page(store, **query)
        second = _page(store, after=first["next"], **query)
    finally:
        store.close()
    assert ([r["summary"] for r in first["records"]], first["has_more"]) == (["5", "4", "2"], True)
    assert ([r["summary"] for r in second["records"]], second["has_more"]) == (["3", "1"], False)


def test_two_openers_migrate_once(tmp_path):
    path = _old_file(tmp_path / "old.db")
    barrier = threading.Barrier(2)
    stores: dict = {}
    errors: list = []

    def open_store(number: int) -> None:
        try:
            barrier.wait(timeout=10.0)
            stores[number] = _make(path)
        except BaseException as failure:  # noqa: BLE001 — отчёт в главный поток
            errors.append(f"{type(failure).__name__}: {failure}")

    threads = [threading.Thread(target=open_store, args=(n,), daemon=True) for n in (0, 1)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20.0)
        assert errors == []
        assert [thread.is_alive() for thread in threads] == [False, False]
        assert _column_names(path).count("grp") == 1
        assert _sql(path, "PRAGMA integrity_check") == [("ok",)]
        stores[0].write_batch([_envelope("from_0", group="a")])
        stores[1].write_batch([_envelope("from_1", group="b")])
        for number in (0, 1):
            records = _page(stores[number])["records"]
            assert [(r["summary"], r["group"]) for r in records] == [("from_0", "a"), ("from_1", "b")]
    finally:
        for store in stores.values():
            store.close()


@pytest.mark.parametrize("below_slash", ["-1", " 2", "!"], ids=["hyphen", "space", "bang"])
def test_prefix_excludes_neighbours_sorting_between_prefix_and_slash(tmp_path, below_slash):
    """Сверх REDS карточки: знаки меньше ``/`` попадают в ``[p, p + '/')``, но не в поддерево ``p``."""
    store = _make(tmp_path / "journal.db")
    try:
        for source in ("cam", f"cam{below_slash}", "cam.x"):
            store.write_batch([_envelope(source, source=source)])
        records = _page(store, where={"source": {"prefix": "cam"}})["records"]
    finally:
        store.close()
    assert [r["summary"] for r in records] == ["cam", "cam.x"]
