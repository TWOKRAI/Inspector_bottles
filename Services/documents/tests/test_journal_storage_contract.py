"""SQL-хранилище журнала (``DocumentStore``) против общего набора порта (задача 1.4, слепой RED).

Свойства порта — в ``Services/journal/tests/storage_contract.py``; здесь подключение SQL на файле в
``tmp_path`` и то, чем SQL отличается от памяти (``contract-v1.md`` плана
``plans/2026-11-27_journal-unified-service``: «Дополнения поправки 48» и «51»). Ожидаемые значения —
литералы из контракта. Фабрика берётся атрибутом модуля при вызове: пока её нет, красный —
``AttributeError`` в тесте, а не ошибка сбора.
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
from Services.documents.store import DocumentStore
from Services.journal.interfaces import ENVELOPE_V1_FIELDS, IJournalStorage

pytest.register_assert_rewrite("Services.journal.tests.storage_contract")

from Services.journal.tests.storage_contract import StorageContractSuite  # noqa: E402 — после переписи assert

_SECRET = "SECRET-VALUE-7731"


def _envelope(summary: str, /, **fields) -> dict:
    record = copy.deepcopy(ENVELOPE_V1_FIELDS)
    record.update(v=1, journal="j", ts=100.0, process="p1", source="p1", boot="b1", event="e", summary=summary)
    record.update(fields)
    return record


def _make(path, **config):
    factory = wiring.make_journal_storage
    return factory({"db_path": str(path), **config})


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    """Запрос сторонним соединением: что на самом деле записано в файл."""
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        rows = conn.execute(query, params).fetchall()
        conn.commit()
        return rows


def _counter(path) -> str:
    ((value,),) = _sql(path, "SELECT value FROM journal_meta WHERE key = 'pos'")
    return str(value)


def _summaries(storage, **query) -> list[str]:
    page = storage.read({"journal": "j", **query})
    assert page["error"] is None, page["error"]
    return [record["summary"] for record in page["records"]]


class TestSqlStorageContract(StorageContractSuite):
    @pytest.fixture(autouse=True)
    def _files(self, tmp_path):
        self._tmp = tmp_path
        self._made = []
        yield
        for made in self._made:
            made.close()

    def make_storage(self) -> IJournalStorage:
        made = _make(self._tmp / f"journal_{len(self._made)}.db")
        self._made.append(made)
        return made


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "journal.db"


@pytest.fixture
def storage(db_path):
    made = _make(db_path)
    yield made
    made.close()


# -- флаги и типы ------------------------------------------------------------


def test_sql_flags_and_types(storage):
    assert isinstance(storage, DocumentStore)
    assert isinstance(storage, IJournalStorage)
    caps = storage.capabilities()
    flags = ("shared", "durable", "text", "data_filter", "count", "cap", "retention")
    assert {name: caps[name] for name in flags} == {
        "shared": True,
        "durable": True,
        "text": False,
        "data_filter": False,
        "count": False,
        "cap": True,
        "retention": True,
    }

    storage.write_batch(
        [
            _envelope("yes", author_verified=True, seq=7, level_no=13, repeats=3, ref_seq=5, ts=12.5, dur_ms=1.5),
            _envelope("no", author_verified=False),
        ]
    )
    yes, no = storage.read({"journal": "j"})["records"]
    assert yes["author_verified"] is True
    assert no["author_verified"] is False
    got = {name: (type(yes[name]), yes[name]) for name in ("v", "seq", "level_no", "repeats", "ref_seq")}
    assert got == {"v": (int, 1), "seq": (int, 7), "level_no": (int, 13), "repeats": (int, 3), "ref_seq": (int, 5)}
    assert (type(yes["ts"]), yes["ts"]) == (float, 12.5)
    assert (type(yes["dur_ms"]), yes["dur_ms"]) == (float, 1.5)
    assert type(yes["pos"]) is int
    assert type(yes["cursor"]) is str


# -- значения, которых SQLite не вмещает -------------------------------------


@pytest.mark.parametrize("field", ["seq", "level_no", "ref_seq", "ts"])
@pytest.mark.parametrize("value", [9223372036854775808, -9223372036854775809], ids=["above", "below"])
def test_int_outside_int64_rejects_whole_batch(storage, db_path, field, value):
    with pytest.raises(ValueError):
        storage.write_batch([_envelope("good"), _envelope("bad", **{field: value})])
    assert _summaries(storage) == []
    assert _counter(db_path) == "0"


def test_int64_boundaries_are_written_and_read_back(storage):
    storage.write_batch([_envelope("edge", seq=9223372036854775807, ref_seq=-9223372036854775808)])
    (record,) = storage.read({"journal": "j", "where": {"seq": 9223372036854775807}})["records"]
    assert (record["seq"], record["ref_seq"]) == (9223372036854775807, -9223372036854775808)


@pytest.mark.parametrize(
    "extra",
    [
        {"where": {"seq": 9223372036854775808}},
        {"where": {"seq": [1, -9223372036854775809]}},
        {"where": {"seq": {"gte": 9223372036854775808}}},
        {"where": {"ts": 9223372036854775808}},
        {"since": 9223372036854775808},
        {"until": -9223372036854775809},
    ],
    ids=["where_scalar", "where_list", "where_op", "where_ts", "since", "until"],
)
def test_int_outside_int64_in_query_is_bad_query(storage, extra):
    storage.write_batch([_envelope("a")])
    page = storage.read({"journal": "j", **extra})
    assert page["error"] is not None, page["records"]
    assert (page["error"]["code"], page["records"]) == ("bad_query", [])


@pytest.mark.parametrize(
    "record",
    [
        {"subject": "a\ud800"},
        {"journal": "j\udfff"},
        {"data": {"k": "\ud800"}},
        {"data": {"k": [{"\udc00": 1}]}},
        {"serial": "\ud800"},
    ],
    ids=["envelope_field", "journal", "data_value", "data_nested_key", "extra_key"],
)
def test_lone_surrogate_rejects_whole_batch(storage, db_path, record):
    with pytest.raises(ValueError):
        storage.write_batch([_envelope("good"), {**_envelope("bad"), **record}])
    assert _sql(db_path, "SELECT COUNT(*) FROM documents") == [(0,)]
    assert _counter(db_path) == "0"


@pytest.mark.parametrize(
    "where",
    [{"subject": "\ud800"}, {"subject": ["a", "\ud800"]}, {"subject": {"gte": "\ud800"}}],
    ids=["scalar", "list", "op"],
)
def test_lone_surrogate_in_where_is_bad_query(storage, where):
    storage.write_batch([_envelope("a")])
    page = storage.read({"journal": "j", "where": where})
    assert page["error"] is not None, page["records"]
    assert (page["error"]["code"], page["records"]) == ("bad_query", [])


# Курсор непрозрачен для клиента; подделать его можно только зная форму (JSON с ``epoch``, ``key``,
# ``pos``; строка в ``key`` — список кодовых точек), которая переносится из памяти без смены.
@pytest.mark.parametrize(
    "order, part, value",
    [
        ([["pos", "asc"]], "pos", 9223372036854775808),
        ([["seq", "asc"]], "pos", 9223372036854775808),
        ([["seq", "asc"]], "key", [9223372036854775808]),
        ([["subject", "asc"]], "key", [[55296]]),
    ],
    ids=["pos_order_big_pos", "field_order_big_pos", "big_int_in_key", "surrogate_in_key"],
)
def test_forged_cursor_value_is_bad_query(storage, order, part, value):
    storage.write_batch([_envelope("a", subject="s", seq=1), _envelope("b", subject="t", seq=2)])
    cursor = json.loads(storage.read({"journal": "j", "order": order, "limit": 1})["next"])
    assert {"epoch", "key", "pos"} <= set(cursor), "форма курсора изменилась — тест надо переписать"
    cursor[part] = value
    after = json.dumps(cursor)
    page = storage.read({"journal": "j", "order": order, "after": after})
    assert page["error"] is not None, page["records"]
    assert (page["error"]["code"], page["records"], page["next"]) == ("bad_query", [], after)


# -- ключи записи и старый query ---------------------------------------------


def test_old_column_names_in_record_go_to_data(storage, db_path):
    storage.write_batch([{**_envelope("a"), "doc_id": "mine", "kind": "other", "payload_json": "{}"}])
    (record,) = storage.read({"journal": "j"})["records"]
    assert record["data"] == {"doc_id": "mine", "kind": "other", "payload_json": "{}"}
    assert record["journal"] == "j"
    ((doc_id, kind),) = _sql(db_path, "SELECT doc_id, kind FROM documents")
    assert kind == "j"
    assert doc_id != "mine"
    assert len(doc_id) == 32
    assert set(doc_id) <= set("0123456789abcdef")


def test_old_query_over_batch_rows_keeps_old_shape(storage):
    storage.write_batch([_envelope("s1", origin="gui", seq=4, data={"n": 1})])
    (document,) = storage.query(kind="j")
    doc_id = document.pop("doc_id")
    assert len(doc_id) == 32
    assert document == {"kind": "j", "ts": 100.0, "source": "p1", "summary": "s1", "n": 1}


def test_old_query_data_key_overrides_column(storage):
    storage.write_batch([_envelope("column", data={"summary": "from data", "ts": 7})])
    (document,) = storage.query(kind="j")
    assert (document["summary"], document["ts"]) == ("from data", 7)


# -- общий файл, уборка -------------------------------------------------------


def test_second_instance_shares_records_cursor_policy_and_purge(storage, db_path):
    other = _make(db_path)
    try:
        storage.write_batch([_envelope("a"), _envelope("b")])
        first = storage.read({"journal": "j", "limit": 1})["next"]
        page = other.read({"journal": "j", "after": first})
        assert ([r["summary"] for r in page["records"]], page["lost"]) == (["b"], False)

        storage.set_policy({"rev": "r1", "journals": {}})
        assert other.policy() == {"rev": "r1", "journals": {}}

        other.write_batch([_envelope("c")])
        assert [r["pos"] for r in storage.read({"journal": "j"})["records"]] == [1, 2, 3]

        assert other.purge("j", keep_last=1) == 2
        page = storage.read({"journal": "j", "after": first})
        assert ([r["summary"] for r in page["records"]], page["lost"]) == (["c"], True)
    finally:
        other.close()


def test_purged_mark_never_decreases(storage):
    storage.write_batch([_envelope("a", ts=100.0), _envelope("b", ts=10.0)])
    after_a = storage.read({"journal": "j", "limit": 1})["next"]
    assert storage.purge("j", older_than_ts=50.0) == 1  # удалена pos 2
    assert storage.purge("j", older_than_ts=200.0) == 1  # удалена pos 1: отметка остаётся 2
    assert storage.read({"journal": "j", "after": after_a})["lost"] is True


def test_purge_returns_free_pages_to_the_file(storage, db_path):
    storage.write_batch([_envelope(str(i), data={"blob": "x" * 16000}) for i in range(60)])
    ((before,),) = _sql(db_path, "PRAGMA page_count")
    assert storage.purge("j", keep_last=0) == 60
    ((after,),) = _sql(db_path, "PRAGMA page_count")
    assert _sql(db_path, "PRAGMA freelist_count") == [(0,)]
    assert after < before // 2


# -- close ---------------------------------------------------------------


def test_old_append_after_close_is_refused_and_counted(storage):
    storage.write_batch([_envelope("a")])
    storage.close()
    dropped = storage.dropped
    assert storage.append({"kind": "j", "ts": 1.0, "summary": "late"}) is False
    assert storage.dropped == dropped + 1
    assert _summaries(storage) == ["a"]


def test_purge_after_close_still_removes(storage, db_path):
    storage.write_batch([_envelope("a"), _envelope("b")])
    storage.close()
    assert storage.purge("j", keep_last=1) == 1
    assert _sql(db_path, "SELECT summary FROM documents") == [("b",)]


# -- отказы -------------------------------------------------------------------


def _assert_only_class_name(text: str) -> None:
    for leak in (_SECRET, "no such table", "database is locked", "[SQL", "[parameters", "INSERT", "SELECT"):
        assert leak not in text, text
    assert "OperationalError" in text, text


def test_storage_failure_text_has_only_exception_class(storage, db_path):
    _sql(db_path, "DROP TABLE documents")
    with pytest.raises(Exception) as write_failure:  # noqa: B017 — класс порт не называет
        storage.write_batch([_envelope(_SECRET)])
    _assert_only_class_name(str(write_failure.value))
    assert _counter(db_path) == "0"  # всё или ничего: счётчик откатился вместе с пачкой

    try:
        page = storage.read({"journal": "j", "where": {"subject": _SECRET}})
    except Exception as failure:  # noqa: BLE001 — отказ чтения: исключение либо страница с ошибкой
        _assert_only_class_name(str(failure))
    else:
        assert page["error"]["code"] == "storage_error"
        _assert_only_class_name(page["error"]["detail"])


def test_busy_timeout_from_config_bounds_a_locked_write(db_path):
    made = _make(db_path, busy_timeout_sec=0.3)
    outcome: list = []

    def write() -> None:
        started = time.monotonic()
        try:
            made.write_batch([_envelope(_SECRET)])
        except Exception as failure:  # noqa: BLE001
            outcome.append((time.monotonic() - started, str(failure)))
        else:
            outcome.append((time.monotonic() - started, None))

    try:
        with closing(sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            thread = threading.Thread(target=write, daemon=True)
            thread.start()
            thread.join(20.0)
            holder.execute("ROLLBACK")
        assert not thread.is_alive(), "запись под чужим замком не вернулась за 20 с"
        ((elapsed, text),) = outcome
        assert text is not None, "запись прошла под чужим замком"
        assert elapsed < 4.0, f"busy_timeout_sec=0.3 не применён: {elapsed:.2f} с"
        _assert_only_class_name(text)
        assert _summaries(made) == []
    finally:
        made.close()


def test_open_failure_raises(tmp_path):
    factory = wiring.make_journal_storage
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a database file " * 200)
    with pytest.raises(Exception):  # noqa: B017
        factory({"db_path": str(broken)})
    assert broken.read_bytes() == b"this is not a database file " * 200


# -- фабрика ------------------------------------------------------------------


def test_default_db_path_is_data_documents_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # относительный путь по умолчанию — только внутри tmp_path
    factory = wiring.make_journal_storage
    made = factory({})
    try:
        made.write_batch([_envelope("a")])
    finally:
        made.close()
    assert _sql(tmp_path / "data" / "documents.db", "SELECT summary FROM documents") == [("a",)]


def test_new_file_has_wal_and_incremental_auto_vacuum(storage, db_path):
    storage.write_batch([_envelope("a")])
    assert _sql(db_path, "PRAGMA journal_mode") == [("wal",)]
    assert _sql(db_path, "PRAGMA auto_vacuum") == [(2,)]


def test_factory_does_not_read_retention_key(db_path):
    made = _make(db_path, retention_sec={"audit": 1.0})
    try:
        assert made.append({"kind": "audit", "ts": 1.0, "summary": "old"}) is True
        assert made.purge_expired(now=1000.0) == 0
        assert made.count("audit") == 1
    finally:
        made.close()


class _AdapterWithoutConnection:
    """Адаптер без ``connection`` — форма двойников ``test_store_auto_vacuum.py``."""

    def execute(self, sql, params=None):
        return 0

    def query(self, sql, params=None):
        return []


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.write_batch([_envelope("a")]),
        lambda s: s.read({"journal": "j"}),
        lambda s: s.purge("j", keep_last=0),
        lambda s: s.policy(),
        lambda s: s.set_policy({}),
    ],
    ids=["write_batch", "read", "purge", "policy", "set_policy"],
)
def test_port_on_adapter_without_connection_raises_runtime_error(call):
    made = DocumentStore(_AdapterWithoutConnection())
    with pytest.raises(RuntimeError):
        call(made)
