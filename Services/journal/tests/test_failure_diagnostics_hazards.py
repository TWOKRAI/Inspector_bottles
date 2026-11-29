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

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers import observability_wiring
from Services.documents.store import DocumentStore
from Services.documents.wiring import make_journal_storage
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


# -- отметка каждого вида отказа (дыры матрицы поломок) ------------------------


def make_broken(config: dict):
    """Хранилище в памяти, у которого метод ``config["broken"]`` бросает ``OSError``."""
    store = make_memory({})

    def broken(*args: Any, **kwargs: Any):
        raise OSError("boom")

    setattr(store, config["broken"], broken)
    if config.get("shared"):  # общее хранилище: уборка идёт по policy()
        caps = {**store.capabilities(), "shared": True}
        store.capabilities = lambda: dict(caps)
    return store


@pytest.fixture
def build_broken():
    opened: list = []

    def _build(**config: Any):
        journal = make_journal_sink(
            {
                "default_storage": "main",
                "storages": {"main": {"factory": f"{_HERE}:make_broken", "config": config}},
                "journals": {"verdict": {"delivery": "sync", "cap_rows": 1}},
            }
        )
        opened.append(journal)
        return journal

    yield _build
    for journal in opened:
        journal.close()
    reset_current_journal()


def _what(error: dict) -> tuple:
    return error["op"], error["cause"], error["code"]


def test_sync_short_write_is_named(build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    journal = build({"verdict": {"delivery": "sync"}})  # _FAIL пуст: write_batch отдаёт 0 без исключения
    assert journal.append({"kind": "verdict"}) is False
    assert _what(journal.stats()["journals"]["verdict"]["last_error"]) == ("write", "ShortWrite", "")
    assert _lines(caplog) == ["журнал 'verdict': запись не удалась: ShortWrite"]


def test_read_failure_is_noted(build_broken, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    journal = build_broken(broken="read")
    for _ in range(2):  # вторая такая же причина строки не даёт
        assert journal.read({"journal": "verdict"})["error"] == {"code": "storage_error", "detail": "OSError"}
    stats = journal.stats()
    assert _what(stats["journals"]["verdict"]["last_error"]) == ("read", "OSError", "")
    assert _what(stats["storage_errors"]["main"]) == ("read", "OSError", "")
    assert _lines(caplog) == ["журнал 'verdict': чтение не удалось: OSError"]


def test_purge_failure_is_noted(build_broken, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    journal = build_broken(broken="purge")
    assert journal.append({"kind": "verdict"}) is True
    assert journal.purge_expired() == 0
    row = journal.stats()["journals"]["verdict"]
    assert _what(row["last_error"]) == ("purge", "OSError", "")
    assert row["purged"] == 0
    assert _lines(caplog) == ["журнал 'verdict': уборка не удалась: OSError"]


def test_sweep_policy_failure_is_noted_on_storage(build_broken, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    journal = build_broken(broken="policy", shared=True)
    assert journal.purge_expired() == 0
    stats = journal.stats()
    assert _what(stats["storage_errors"]["main"]) == ("policy", "OSError", "")
    assert stats["journals"]["verdict"]["last_error"] is None
    assert _lines(caplog) == ["хранилище журнала 'main': политика не удалась: OSError"]


def test_closed_store_names_store_closed(tmp_path):
    store = make_journal_storage({"db_path": str(tmp_path / "documents.db")})
    store.close()
    for call in (
        lambda: store.write_batch([{"journal": "verdict", "event": "e", "ts": 1.0}]),
        lambda: store.set_policy({}),
    ):
        with pytest.raises(StorageFailure) as caught:
            call()
        assert (caught.value.failure_cause, caught.value.failure_code) == ("StoreClosed", "")


class _NoPortAdapter:
    """Адаптер без ``connection``: таблица документов есть, порта журнала нет."""

    def execute(self, *args: Any, **kwargs: Any) -> None:
        return None


def test_store_without_port_names_no_port():
    store = DocumentStore(_NoPortAdapter())
    with pytest.raises(StorageFailure) as caught:
        store.capabilities()
    assert (caught.value.failure_cause, caught.value.failure_code) == ("NoPort", "")


# -- плоскость: флаг «сказано» и повторная сшивка ------------------------------


def test_two_threads_without_sink_say_one_line():
    """Чтение флага «уже сказали» отдаёт GIL: проверка и установка вне замка дали бы две строки."""
    said: list = []
    reads: list = []

    class Svc(_Svc):
        flag = False

        def _log_warning(self, message: str, **kwargs: Any) -> None:
            said.append(message)

    def read_flag(self) -> bool:
        value = self.flag
        reads.append(value)
        time.sleep(0.05)
        return value

    def write_flag(self, value: bool) -> None:
        self.flag = value

    setattr(Svc, observability_wiring._DOCS_WARNED_NO_SINK_ATTR, property(read_flag, write_flag))
    svc = Svc({})
    barrier = threading.Barrier(2)

    def writer() -> None:
        barrier.wait(10.0)
        observability_wiring.note_document_without_sink(svc, "audit", "x")

    _run([writer] * 2)
    assert len(reads) == 2, reads  # якорь: флаг читается через свойство дублёра
    assert len(said) == 1, said


_SINKS: list = []  # что отдаёт make_next_sink по очереди


def make_next_sink(config: dict):
    return _SINKS.pop(0)


class _AppendOnly:
    def append(self, record: dict) -> bool:
        return True


def test_successful_rewiring_drops_sink_error():
    _SINKS[:] = [object(), _AppendOnly()]  # сначала без append, затем годный сток
    svc = _Svc({"factory": f"{_HERE}:make_next_sink"})
    assert observability_wiring.wire_document_sink(svc) is None
    assert "sink_error" in observability_wiring.document_plane_report(svc)["documents"]
    assert observability_wiring.wire_document_sink(svc) is not None
    report = observability_wiring.document_plane_report(svc)["documents"]
    assert report["declared"] is True
    assert "sink_error" not in report


# -- правки по ревью стадии 5 --------------------------------------------------


class _BusyExecutor:
    name = "busy"

    def submit(self, action, key, reply) -> None:
        reply({"success": False, "error": "executor_busy"})


def test_rewiring_after_failure_stops_counting_refusals():
    """Отказ сборки, затем годный сток без ``command_observer`` на том же объекте: отказы больше не потери."""
    manager = CommandManager("proc")
    assert manager.initialize() is True
    assert manager.register_command("job.keyed", lambda data: {}, executor=_BusyExecutor(), key_from="k") is True
    _SINKS[:] = [object(), _AppendOnly()]
    svc = _Svc({"factory": f"{_HERE}:make_next_sink"})
    svc.command_manager = manager

    def two_refusals() -> int:
        for _ in range(2):
            assert manager.handle_command({"command": "job.keyed", "data": {}})["error"] == "key_missing"
        return observability_wiring.document_plane_report(svc)["documents"]["without_sink"]

    try:
        assert observability_wiring.wire_document_sink(svc) is None
        assert two_refusals() == 2  # якорь: пока сток не собран, отказы считаются
        assert observability_wiring.wire_document_sink(svc) is not None
        assert two_refusals() == 2
    finally:
        manager.shutdown()


def test_other_storage_reason_is_said_when_default_fails(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    storages = {}
    for name in ("hot", "main"):  # прочее хранилище строится раньше default
        path = tmp_path / f"{name}.db"
        path.write_bytes(b"this is not a sqlite database " * 200)
        storages[name] = {"factory": "Services.documents.wiring:make_journal_storage", "config": {"db_path": str(path)}}
    with pytest.raises(Exception, match="not a database"):
        make_journal_sink({"default_storage": "main", "storages": storages, "journals": {}})
    assert _lines(caplog) == ["хранилище журнала 'hot': открытие не удалось: DatabaseError SQLITE_NOTADB"]


def test_alternating_write_and_read_failures_say_two_lines(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    db = tmp_path / "documents.db"
    journal = make_journal_sink(
        {
            "default_storage": "main",
            "storages": {
                "main": {"factory": "Services.documents.wiring:make_journal_storage", "config": {"db_path": str(db)}}
            },
            "journals": {"verdict": {"delivery": "sync"}},
        }
    )
    try:
        assert journal.append({"kind": "verdict"}) is True
        with open(db, "r+b") as handle:  # заголовок затирается на ходу
            handle.write(b"x" * 100)
        for _ in range(20):
            assert journal.append({"kind": "verdict"}) is False
            assert journal.read({"journal": "verdict"})["error"]["code"] == "storage_error"
        assert _lines(caplog) == [
            "журнал 'verdict': запись не удалась: DatabaseError SQLITE_NOTADB",
            "журнал 'verdict': чтение не удалось: DatabaseError SQLITE_NOTADB",
        ]
    finally:
        journal.close()
        reset_current_journal()


def test_alternating_storage_operations_say_one_line_each(caplog):
    """У хранилища чередуются ``policy`` (такт уборки) и ``read`` имени, которого журнал не видел."""
    caplog.set_level(logging.DEBUG, logger="Services")
    journal = make_journal_sink(
        {
            "default_storage": "main",
            "storages": {"main": {"factory": f"{_HERE}:make_broken", "config": {"broken": "policy", "shared": True}}},
            "journals": {"verdict": {"delivery": "sync", "cap_rows": 1}},
        }
    )

    def broken_read(query):
        raise OSError("boom")

    journal._storages["main"].read = broken_read
    try:
        for _ in range(3):
            assert journal.purge_expired() == 0
            assert journal.read({"journal": "unseen"})["error"]["detail"] == "OSError"
        assert _lines(caplog) == [
            "хранилище журнала 'main': политика не удалась: OSError",
            "хранилище журнала 'main': чтение не удалось: OSError",
        ]
    finally:
        journal.close()
        reset_current_journal()
