"""Опасные места причины отказа (задача 1.5e, тесты автора реализации).

Гонки отметки «строка уже сказана», строка лога вне замков, чужое исключение с бросающими свойствами,
счётные функции несобранной плоскости, которые не имеют права менять запись аудита.
"""

from __future__ import annotations

import importlib
import logging
import sys
import threading
import time
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers import observability_wiring
from Services.journal.interfaces import StorageFailure, describe_failure
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import make_journal_sink, reset_current_journal

_HERE = "Services.journal.tests.test_failure_diagnostics_hazards"
_FAIL: dict[str, Any] = {}  # "make": фабрика очередного исключения; None — write_batch отдаёт 0


def make_failing(config: dict):
    """Хранилище в памяти, у которого ``write_batch`` всегда отказывает по ``_FAIL``."""
    store = make_memory(config)

    def write_batch(records):
        factory = _FAIL.get("make")
        if factory is None:
            return 0
        raise factory()

    store.write_batch = write_batch
    return store


@pytest.fixture
def build():
    opened: list = []

    def _build(journals: dict):
        journal = make_journal_sink(
            {
                "default_storage": "main",
                "storages": {"main": {"factory": f"{_HERE}:make_failing", "config": {}}},
                "journals": journals,
            }
        )
        opened.append(journal)
        return journal

    yield _build
    for journal in opened:
        journal.close()
    reset_current_journal()
    _FAIL.clear()


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith("Services.") and "не удал" in r.getMessage()]


def _run(targets: list) -> None:
    threads = [threading.Thread(target=target, daemon=True) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30.0)
        assert not thread.is_alive(), "поток не вернулся"


class _SlowClock:
    """``journal.time``: ``monotonic`` спит — расширяет окно между сравнением ключа и отметкой."""

    sleep = staticmethod(time.sleep)
    time = staticmethod(time.time)  # после sleep: имя time в теле класса перекрывает модуль

    @staticmethod
    def monotonic() -> float:
        value = time.monotonic()
        time.sleep(0.005)
        return value


def test_concurrent_same_cause_gives_one_line(build, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger="Services")
    monkeypatch.setattr(importlib.import_module("Services.journal.journal"), "time", _SlowClock)
    _FAIL["make"] = lambda: OSError("boom")
    journal = build({"verdict": {"delivery": "sync"}})
    barrier = threading.Barrier(8)
    results: list = []

    def writer() -> None:
        barrier.wait(10.0)
        for _ in range(5):
            results.append(journal.append({"kind": "verdict"}))

    _run([writer] * 8)
    assert results == [False] * 40
    assert _lines(caplog) == ["журнал 'verdict': запись не удалась: OSError"]
    stats = journal.stats()
    assert stats["journals"]["verdict"]["lost_sink"] == 40
    assert stats["journals"]["verdict"]["last_error"] == stats["storage_errors"]["main"]


def test_concurrent_two_causes_keep_journal_and_storage_errors_equal(build):
    toggle = iter(range(10_000))
    _FAIL["make"] = lambda: StorageFailure("x", action="write_batch", failure_cause=f"C{next(toggle) % 2}")
    journal = build({"verdict": {"delivery": "sync"}})

    def writer() -> None:
        for _ in range(50):
            journal.append({"kind": "verdict"})

    for _ in range(20):
        _run([writer] * 4)
        stats = journal.stats()
        assert stats["journals"]["verdict"]["last_error"] == stats["storage_errors"]["main"]


@pytest.mark.parametrize("passport", [{}, {"collapse_events": ["e"], "collapse_sec": 60}])
def test_failure_line_is_said_outside_journal_locks(build, passport):
    """Обработчик логов пишет в тот же журнал с другого потока и ждёт: под замком имени это тупик."""
    _FAIL["make"] = lambda: OSError("boom")
    journal = build({"verdict": {"delivery": "sync", **passport}})
    seen: list = []

    class Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "не удалась" not in record.getMessage():
                return
            inner = threading.Thread(target=lambda: journal.record("verdict", "e"), daemon=True)
            inner.start()
            inner.join(5.0)
            seen.append(inner.is_alive())

    logger = logging.getLogger("Services")
    handler = Handler()
    logger.addHandler(handler)
    try:
        _run([lambda: journal.record("verdict", "e")])
    finally:
        logger.removeHandler(handler)
    assert seen == [False]


def test_queued_short_write_is_named(build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    journal = build({"verdict": {"delivery": "queued"}})
    assert journal.append({"kind": "verdict"}) is True
    journal.flush(5.0)
    error = journal.stats()["journals"]["verdict"]["last_error"]
    assert (error["op"], error["cause"], error["code"]) == ("write", "ShortWrite", "")
    assert _lines(caplog) == ["журнал 'verdict': запись не удалась: ShortWrite"]


# -- чужое исключение ---------------------------------------------------------


def _raising(self):
    raise RuntimeError("свойство бросает")


class _Hostile(Exception):
    failure_cause = property(_raising)
    failure_code = property(_raising)
    orig = property(_raising)
    sqlite_errorname = property(_raising)
    __cause__ = property(_raising)
    __context__ = property(_raising)

    def __str__(self) -> str:
        raise AssertionError("текст исключения читать нельзя")


class _NamelessMeta(type):
    __name__ = property(_raising)


class _Nameless(Exception, metaclass=_NamelessMeta):
    pass


class _LyingStr(str):
    def __str__(self) -> str:
        raise AssertionError("метод подкласса str звать нельзя")


def test_describe_failure_never_raises():
    assert describe_failure(_Hostile()) == ("_Hostile", "")
    assert describe_failure(_Nameless()) == ("Exception", "")
    odd = StorageFailure("m", action="a", failure_cause=_LyingStr("Cause"), failure_code="not a code")
    cause, code = describe_failure(odd)
    assert (type(cause), cause, code) == (str, "Cause", "")
    free_text = StorageFailure("m", action="a", failure_cause="INSERT INTO x", failure_code="SQLITE_BUSY")
    assert describe_failure(free_text) == ("StorageFailure", "")


def test_hostile_exception_from_storage_is_counted_and_named(build):
    _FAIL["make"] = _Hostile
    journal = build({"verdict": {"delivery": "sync"}})
    assert journal.append({"kind": "verdict"}) is False
    stats = journal.stats()["journals"]["verdict"]
    assert (stats["lost_sink"], stats["last_error"]["cause"], stats["last_error"]["code"]) == (1, "_Hostile", "")


# -- плоскость ----------------------------------------------------------------


class _Svc:
    def __init__(self, documents: dict) -> None:
        self.name = "proc"
        self.command_manager = None
        self._app = {"documents": documents} if documents else {}

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._app if key == "observability_app" else default

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        return None

    _log_info = log_debug = _log_warning


def test_counting_sink_does_not_change_audit_record():
    def recorded(documents: dict) -> tuple[dict, _Svc]:
        svc = _Svc(documents)
        assert observability_wiring.wire_document_sink(svc) is None
        entry = process_observability_layers(svc).audit.record("touch", origin="test", key="k")
        return {key: value for key, value in entry.items() if key != "ts"}, svc

    plain, plain_svc = recorded({})
    counted, counted_svc = recorded({"factory": f"{_HERE}:make_not_a_sink"})
    assert counted == plain
    assert observability_wiring.document_plane_report(counted_svc)["documents"]["without_sink"] == 1
    assert observability_wiring.document_plane_report(plain_svc)["documents"]["without_sink"] == 0


def make_not_a_sink(config: dict):
    return object()


def test_concurrent_losses_are_all_counted_and_said_once():
    """Пишут без стока сразу несколько потоков (плагины, аудит, команды): счёт не занижается, строка одна."""
    said: list = []

    class Svc(_Svc):
        def _log_warning(self, message: str, **kwargs: Any) -> None:
            said.append(message)

    svc = Svc({})
    barrier = threading.Barrier(8)

    def writer() -> None:
        barrier.wait(10.0)
        for _ in range(5000):
            observability_wiring.note_document_without_sink(svc, "audit", "x")

    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # GIL отдаётся почти на каждом вызове: без замка инкременты теряются
    try:
        _run([writer] * 8)
    finally:
        sys.setswitchinterval(before)
    assert observability_wiring.document_plane_report(svc)["documents"]["without_sink"] == 40_000
    assert len(said) == 1, len(said)
