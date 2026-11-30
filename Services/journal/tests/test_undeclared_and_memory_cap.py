"""Приёмочные тесты задачи 1.5g, написанные вслепую до реализации.

Отказ необъявленному имени (``undeclared``), потолок хранилища в памяти (``max_rows_per_journal``,
``evicted``), окно ``ts`` писателя (``ts_past_max_sec`` / ``ts_future_max_sec``).
Основание — ``plans/2026-11-27_journal-unified-service/tasks/1.5g.md`` и ``contract-v1.md``, поправки
73 и 78. Ожидаемые значения — литералы задачи. Журнал и хранилище — настоящие; подменены только
проверяющий автора (порт) и часы ``Services.journal.journal.time``.
Всё, что может зависнуть, идёт в daemon-потоке с дедлайном 20 с.
"""

from __future__ import annotations

import importlib
import json
import logging
import re
import threading
import time

import pytest

from Services.journal import make_journal_sink
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import reset_current_journal

MEMORY = {"factory": "Services.journal.memory_storage:make", "config": {}}
SPY_VERIFIER = "Services.journal.tests.test_undeclared_and_memory_cap:make_spy_verifier"
NOW = 1_800_000_000.0

_SEEN_TS: list = []


class _SpyVerifier:
    """Проверяющий автора: запоминает ``ts`` каждого запроса ``verify``."""

    def verify(self, request: dict, /) -> dict:
        _SEEN_TS.append(request["ts"])
        return {"check": "ok"}


def make_spy_verifier(config: dict) -> _SpyVerifier:
    return _SpyVerifier()


class _FixedClock:
    """Замена ``Services.journal.journal.time``: стенные часы стоят, остальное — настоящий ``time``."""

    def time(self) -> float:
        return NOW

    def __getattr__(self, name: str):
        return getattr(time, name)


def _bounded(fn, timeout: float = 20.0):
    """Вызов в daemon-потоке с дедлайном: зависание — это падение теста, а не прогона."""
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


@pytest.fixture
def build():
    """Настоящий журнал из фабрики шва; ``extra`` — ключи верхнего уровня конфига."""
    made: list = []

    def _build(journals: dict, **extra):
        journal = _bounded(
            lambda: make_journal_sink(
                {"default_storage": "mem", "storages": {"mem": MEMORY}, "journals": journals, **extra}
            )
        )
        made.append(journal)
        return journal

    yield _build
    for journal in made:
        _bounded(journal.close)
    reset_current_journal()


@pytest.fixture
def logs(caplog):
    """Строки лога пакетов ``Services.*`` любого уровня."""
    caplog.set_level(logging.DEBUG, logger="Services")

    def _lines() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name.startswith("Services.")]

    return _lines


def _records(journal, name: str) -> list[dict]:
    page = _bounded(lambda: journal.read({"journal": name, "limit": 1000}))
    assert page["error"] is None, page["error"]
    return page["records"]


def _rows(storage, name: str) -> list[dict]:
    page = _bounded(lambda: storage.read({"journal": name, "limit": 1000}))
    assert page["error"] is None, page["error"]
    return page["records"]


def _put(storage, name: str, count: int) -> None:
    """``count`` записей по одной (каждая — своя секция замка хранилища)."""

    def write() -> None:
        for _ in range(count):
            assert storage.write_batch([{"journal": name}]) == 1

    _bounded(write)


# -- undeclared ------------------------------------------------------------------


def test_undeclared_rejected_in_reject_mode(build):
    journal = build({"known": {}}, undeclared="reject")

    assert _bounded(lambda: journal.record("typo_jornal", "x")) == 0
    assert _bounded(lambda: journal.append({"kind": "typo_jornal"})) is False
    assert _bounded(lambda: journal.append_records([{"kind": "typo_jornal"}, {"kind": "known"}])) == 1

    stats = journal.stats()
    assert stats["undeclared_rejected"] == 3
    assert "typo_jornal" not in stats["journals"]
    assert stats["unknown_journal_writes"] == 0
    assert journal.dropped == 0  # DESIGN п. 2: отказ необъявленному — не потеря
    assert len(_records(journal, "known")) == 1  # КОНТРОЛЬ: объявленный сосед по пачке записан
    assert _records(journal, "typo_jornal") == []


def test_undeclared_log_and_stats_bounded(build, logs, caplog):
    journal = build({"known": {}}, undeclared="reject")
    caplog.clear()
    long_name = "я" * 300

    def write_long() -> None:
        journal.record(long_name, "x")
        journal.record(long_name, "x")

    _bounded(write_long)

    lines = logs()
    assert len(lines) == 1, f"строк {len(lines)}, ожидалась одна"
    assert "я" * 128 in lines[0]  # DESIGN п. 2: имя в строке — первые 128 символов
    assert "я" * 129 not in lines[0]
    # «Не больше 128 "я"» имени: считаются цепочки от двух подряд, чтобы одиночные «я» русского
    # текста самой строки (например «имя», «объявлен») не попадали в счёт.
    assert sum(len(run) for run in re.findall("я{2,}", lines[0])) <= 128

    def write_many() -> None:
        for index in range(5000):
            journal.record(f"typo_{index}", "x")

    _bounded(write_many)

    assert len(logs()) == 32, f"строк {len(logs())}, ожидалось 32"
    stats = journal.stats()
    assert stats["undeclared_rejected"] == 5002
    assert len(json.dumps(stats)) < 20000


@pytest.mark.parametrize("extra", [{}, {"undeclared": "default"}], ids=["absent", "default"])
def test_default_mode_and_absent_key(build, extra):
    journal = build({"known": {}}, **extra)

    assert _bounded(lambda: journal.record("typo_jornal", "x")) > 0

    assert len(_records(journal, "typo_jornal")) == 1
    stats = journal.stats()
    assert stats["unknown_journal_writes"] == 1
    assert stats["undeclared_rejected"] == 0


@pytest.mark.parametrize(("value", "type_name"), [(5, "int"), ("yes", "str"), (None, "NoneType")])
def test_bad_undeclared_value_means_reject(build, logs, value, type_name):
    journal = build({"known": {}}, undeclared=value)

    lines = logs()  # до записей
    assert len(lines) == 1, lines
    assert re.search(rf"\b{type_name}\b", lines[0]), lines[0]

    assert _bounded(lambda: journal.record("typo_jornal", "x")) == 0
    assert _bounded(lambda: journal.record("known", "x")) > 0  # КОНТРОЛЬ: объявленный пишется


def test_closed_journal_undeclared_creates_no_state(build):
    journal = build({"known": {}}, undeclared="reject")
    _bounded(journal.close)

    assert _bounded(lambda: journal.record("t1", "x")) == 0
    assert _bounded(lambda: journal.append_records([{"kind": "t2"}, {"kind": "known"}])) == 0

    stats = journal.stats()
    assert "t1" not in stats["journals"]
    assert "t2" not in stats["journals"]
    assert stats["undeclared_rejected"] == 2
    assert stats["journals"]["known"]["rejected_closed"] == 1
    assert journal.dropped == 1  # только объявленный: необъявленные в dropped не входят


# -- потолок памяти ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "first_pos", "evicted", "kept"),
    [({}, 6, 5, 100_000), ({"max_rows_per_journal": None}, 1, 0, 100_005)],
    ids=["default_cap", "none_unbounded"],
)
def test_memory_default_cap_keeps_last_100000(config, first_pos, evicted, kept):
    storage = make_memory(config)
    batch = [{"journal": "j"}] * 1000

    def fill() -> list[int]:
        returned = [storage.write_batch(batch) for _ in range(100)]
        returned.append(storage.write_batch(batch[:5]))
        return returned

    assert _bounded(fill) == [1000] * 100 + [5]  # DESIGN п. 3: возврат — длина пачки, не остаток

    page = _bounded(lambda: storage.read({"journal": "j", "limit": 1}))
    assert page["records"][0]["pos"] == first_pos
    assert storage.evicted("j") == evicted
    assert _bounded(lambda: storage.purge("j", keep_last=0)) == kept


@pytest.mark.parametrize(("value", "type_name"), [("3", "str"), (0, "int"), (True, "bool")])
def test_memory_bad_cap_value(logs, value, type_name):
    storage = _bounded(lambda: make_memory({"max_rows_per_journal": value}))

    _put(storage, "j", 4)

    assert len(_rows(storage, "j")) == 4
    lines = logs()
    assert len(lines) == 1, lines
    assert re.search(rf"\b{type_name}\b", lines[0]), lines[0]


class _WritingHandler(logging.Handler):
    """Обработчик логов, который на каждую строку ``Services.*`` пишет в то же хранилище (журнал ``h``).

    ``handle`` без замка обработчика: если запись зависнет, застрявший daemon-поток не удержит замок,
    который берёт ``logging.shutdown`` на выходе интерпретатора.
    """

    def __init__(self, storage) -> None:
        super().__init__(logging.DEBUG)
        self.storage = storage
        self.lines: list[str] = []

    def handle(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("Services."):
            self.lines.append(record.getMessage())
            if len(self.lines) == 1:  # без рекурсии, если строк окажется больше одной
                self.storage.write_batch([{"journal": "h"}])
        return True


def test_memory_cap_per_journal_not_global(caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    storage = make_memory({"max_rows_per_journal": 10})
    handler = _WritingHandler(storage)
    logger = logging.getLogger("Services")
    logger.addHandler(handler)
    try:
        _put(storage, "a", 15)  # пять вытеснений подряд, строка одна — «раз на журнал»
        _put(storage, "b", 3)
    finally:
        logger.removeHandler(handler)

    assert len(_rows(storage, "a")) == 10
    assert len(_rows(storage, "b")) == 3
    assert len(handler.lines) == 1, handler.lines
    assert len(_rows(storage, "h")) == 1  # обработчик записал и вернулся: строка сказана вне замка

    assert storage.evicted("a") == 5
    assert storage.evicted("b") == 0
    assert storage.evicted("never_written") == 0
    # DESIGN п. 3: evicted считает только вытесненное потолком, не purge.
    assert _bounded(lambda: storage.purge("a", keep_last=0)) == 10
    assert storage.evicted("a") == 5


def test_memory_eviction_marks_cursor_lost():
    storage = make_memory({"max_rows_per_journal": 3})
    _put(storage, "j", 3)
    first = _bounded(lambda: storage.read({"journal": "j", "limit": 2}))
    assert [r["pos"] for r in first["records"]] == [1, 2]
    cursor = first["next"]

    _put(storage, "j", 1)  # вытеснена pos 1 — курсор (pos 2) ничего не пропустил
    page = _bounded(lambda: storage.read({"journal": "j", "after": cursor}))
    assert page["lost"] is False
    assert [r["pos"] for r in page["records"]] == [3, 4]

    _put(storage, "j", 2)  # вытеснены pos 2 и 3 — pos 3 курсор не видел
    page = _bounded(lambda: storage.read({"journal": "j", "after": cursor}))
    assert page["lost"] is True
    assert [r["pos"] for r in page["records"]] == [4, 5, 6]


# -- окно ts писателя --------------------------------------------------------------


@pytest.fixture
def fixed_clock(monkeypatch):
    monkeypatch.setattr(importlib.import_module("Services.journal.journal"), "time", _FixedClock())


def _write_zero_ts(journal) -> float:
    """Записать ``ts=0.0`` и вернуть ``ts``, оказавшийся в записи."""
    assert _bounded(lambda: journal.record("known", "x", ts=0.0)) > 0
    [record] = _records(journal, "known")
    return record["ts"]


def test_writer_ts_window(build, logs, caplog, fixed_clock):
    journal = build({"known": {}}, ts_past_max_sec=604800, ts_future_max_sec=300)

    def write() -> None:
        # Три входа записи — record, append, пачка: замена одна на всех (DESIGN п. 4, в _accept).
        assert journal.record("known", "zero", ts=0.0) > 0
        assert journal.append({"kind": "known", "event": "future", "ts": 1_800_000_301.0}) is True
        assert journal.append_records([{"kind": "known", "event": "past", "ts": 1_799_395_199.0}]) == 1
        assert journal.record("known", "past_edge", ts=1_799_395_200.0) > 0
        assert journal.record("known", "future_edge", ts=1_800_000_300.0) > 0

    _bounded(write)

    assert {r["event"]: r["ts"] for r in _records(journal, "known")} == {
        "zero": 1_800_000_000.0,
        "future": 1_800_000_000.0,
        "past": 1_800_000_000.0,
        "past_edge": 1_799_395_200.0,
        "future_edge": 1_800_000_300.0,
    }
    assert journal.stats()["bad_field_values"] == 3

    # Без ключей правило выключено.
    plain = build({"known": {}})
    assert _write_zero_ts(plain) == 0.0
    assert plain.stats()["bad_field_values"] == 0

    # Негодное значение ключа — правило выключено и одна строка лога.
    caplog.clear()
    broken = build({"known": {}}, ts_past_max_sec="x")
    assert _write_zero_ts(broken) == 0.0
    lines = logs()
    assert len(lines) == 1, lines
    assert "ts_past_max_sec" in lines[0], lines[0]
    assert re.search(r"\bstr\b", lines[0]), lines[0]


def test_verify_sees_writer_ts_before_replacement(build, fixed_clock):
    _SEEN_TS.clear()
    journal = build(
        {"known": {}},
        author_verifier={"factory": SPY_VERIFIER, "config": {}},
        ts_past_max_sec=604800,
        ts_future_max_sec=300,
    )

    assert _bounded(lambda: journal.record("known", "x", ts=0.0)) > 0

    assert _SEEN_TS == [0.0]
    [record] = _records(journal, "known")
    assert record["author_check"] == "ok"  # КОНТРОЛЬ: проверял именно подменный проверяющий
    assert record["ts"] == 1_800_000_000.0
