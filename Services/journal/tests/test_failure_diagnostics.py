"""Причина отказа видна: хранилище, журнал, плоскость (задача 1.5e, слепой RED).

Источник ожиданий — ``tasks/1.5e.md`` и ``contract-v1.md`` («Дополнения поправки 73», «74», «75», части
«Диагностика (1.5e)»; новее — главнее) плана ``plans/2026-11-27_journal-unified-service``. Написано до
реализации. ``StorageFailure`` импортируется внутри теста: пока имени нет, краснеют только тесты, которым
он нужен, и только после контрольной руки.

Хранилище — настоящий SQL в ``tmp_path`` (порядок отказов изображает хранилище в памяти с подменённым
``write_batch``). Отказы — настоящие: чужой ``BEGIN IMMEDIATE``, мусорный файл, затёртый заголовок.
Наблюдение — ``stats()``, значения возврата, записи лога, отчёт плоскости. ``data/`` репозитория не
открывается: cwd — пустой каталог в ``tmp_path``.
"""

from __future__ import annotations

import copy
import importlib
import json
import logging
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers import observability_wiring
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Services.documents.wiring import make_journal_storage
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import make_journal_sink, reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
MEMORY_FACTORY = "Services.journal.memory_storage:make"
_HERE = "Services.journal.tests.test_failure_diagnostics"
_GARBAGE = b"this is not a sqlite database " * 200


# -- инструменты --------------------------------------------------------------


@pytest.fixture(autouse=True)
def _own_cwd(tmp_path, monkeypatch):
    """Пустой cwd: путь по умолчанию ``data/documents.db`` не должен достать ``data/`` репозитория."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)


@pytest.fixture
def opened():
    """Всё, что надо закрыть после теста (журналы, стоки, менеджеры команд)."""
    items: list = []
    yield items
    for item in reversed(items):
        _bounded(item.shutdown if isinstance(item, CommandManager) else item.close)
    reset_current_journal()


@pytest.fixture
def build(opened):
    def _build(storages: dict, journals: dict, default_storage: str = "main"):
        journal = make_journal_sink(
            {"default_storage": default_storage, "storages": copy.deepcopy(storages), "journals": journals}
        )
        opened.append(journal)
        return journal

    return _build


def _bounded(fn, timeout: float = 30.0):
    """Вызов в daemon-потоке с дедлайном: зависание — красный тест, а не вечный прогон."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _sql_storage(path, **config) -> dict:
    return {"factory": SQL_FACTORY, "config": {"db_path": str(path), **config}}


def _garbage_file(path):
    path.write_bytes(_GARBAGE)
    return path


def _locker(path):
    """Чужое соединение с замком записи (``BEGIN IMMEDIATE``); закрытие отпускает замок."""
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=5.0)
    conn.execute("BEGIN IMMEDIATE")
    return closing(conn)


def _failed_lines(caplog) -> list[str]:
    """Строки лога об отказе: «не удалась» (запись, уборка, политика)."""
    return [r.getMessage() for r in caplog.records if r.name.startswith("Services.") and "не удалась" in r.getMessage()]


def _row(journal, name: str) -> dict:
    row = journal.stats()["journals"][name]
    assert "last_error" in row, f"в stats()['journals'][{name!r}] нет ключа last_error: {sorted(row)}"
    return row


def _storage_errors(journal) -> dict:
    stats = journal.stats()
    assert "storage_errors" in stats, f"в stats() нет ключа storage_errors: {sorted(stats)}"
    return stats["storage_errors"]


def _assert_error(error: Any, *, op: str, cause: str, code: str, since: float) -> None:
    assert isinstance(error, dict), error
    assert (error["op"], error["cause"], error["code"]) == (op, cause, code), error
    assert type(error["ts"]) in (int, float), error
    assert since - 1.0 <= error["ts"] <= time.time() + 1.0, error


# -- хранилище со сценарием отказов -------------------------------------------

_SCRIPT: deque = deque()


def make_scripted(config: dict):
    """Хранилище в памяти; ``write_batch`` бросает очередное исключение из ``_SCRIPT``."""
    store = make_memory(config)
    real_write = store.write_batch

    def write_batch(records):
        if _SCRIPT:
            raise _SCRIPT.popleft()
        return real_write(records)

    store.write_batch = write_batch
    return store


class _Clock:
    """Замена ``Services.journal.journal.time`` (поправка 75): ``monotonic`` двигает тест."""

    def __init__(self) -> None:
        self.now = 1000.0

    def time(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


# -- журнал и хранилище -------------------------------------------------------


def test_locked_file_cause_in_stats_and_log(tmp_path, build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    db = tmp_path / "documents.db"
    journal = build({"main": _sql_storage(db, busy_timeout_sec=0.2)}, {"verdict": {"delivery": "sync"}})
    # КОНТРОЛЬ: без замка запись идёт и строк об отказе нет.
    assert _bounded(lambda: journal.append({"kind": "verdict"})) is True
    assert _failed_lines(caplog) == []
    assert _row(journal, "verdict")["last_error"] is None
    assert _storage_errors(journal) == {"main": None}

    since = time.time()
    with _locker(db):
        assert _bounded(lambda: journal.append({"kind": "verdict"})) is False

    expected = {"op": "write", "cause": "OperationalError", "code": "SQLITE_BUSY", "since": since}
    _assert_error(_row(journal, "verdict")["last_error"], **expected)
    _assert_error(_storage_errors(journal)["main"], **expected)
    # Одна строка на отказ, и это строка журнала (поправка 75).
    assert _failed_lines(caplog) == ["журнал 'verdict': запись не удалась: OperationalError SQLITE_BUSY"]


def test_read_page_detail_names_cause(tmp_path, build):
    db = tmp_path / "documents.db"
    journal = build({"main": _sql_storage(db)}, {"verdict": {"delivery": "sync"}})
    assert _bounded(lambda: journal.append({"kind": "verdict"})) is True
    # КОНТРОЛЬ: до порчи файла чтение отдаёт запись без ошибки.
    page = _bounded(lambda: journal.read({"journal": "verdict"}))
    assert (page["error"], len(page["records"])) == (None, 1)

    with open(db, "r+b") as handle:  # заголовок затирается на ходу
        handle.write(b"x" * 100)

    page = _bounded(lambda: journal.read({"journal": "verdict"}))
    assert page["error"] == {"code": "storage_error", "detail": "DatabaseError SQLITE_NOTADB"}


def test_log_line_repeats_on_change_or_after_an_hour(build, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger="Services")
    clock = _Clock()
    monkeypatch.setattr(importlib.import_module("Services.journal.journal"), "time", clock)
    storages = {"main": {"factory": f"{_HERE}:make_scripted", "config": {}}}
    _SCRIPT.clear()

    def write(journal, errors: list) -> None:
        _SCRIPT.extend(errors)
        for _ in errors:
            assert _bounded(lambda: journal.append({"kind": "verdict"})) is False
        assert not _SCRIPT

    # КОНТРОЛЬ: десять одинаковых отказов — одна строка.
    same = build(storages, {"verdict": {"delivery": "sync"}})
    write(same, [OSError("boom") for _ in range(10)])
    assert len(_failed_lines(caplog)) == 1, _failed_lines(caplog)

    clock.now += 3599.0  # срок не вышел
    write(same, [OSError("boom")])
    assert len(_failed_lines(caplog)) == 1, _failed_lines(caplog)
    clock.now += 2.0  # с прошлой строки 3601 с
    write(same, [OSError("boom")])
    assert len(_failed_lines(caplog)) == 2, _failed_lines(caplog)

    from Services.journal.interfaces import StorageFailure

    caplog.clear()
    changing = build(storages, {"verdict": {"delivery": "sync"}})
    other = StorageFailure("x", action="write_batch", failure_cause="X")
    write(changing, [OSError("boom"), OSError("boom"), other, OSError("boom")])
    lines = _failed_lines(caplog)
    assert len(lines) == 3, lines
    for line, cause in zip(lines, ["OSError", "X", "OSError"]):
        # При пустом code хвост строки спеком не задан — сверяется начало.
        assert line.rstrip() == f"журнал 'verdict': запись не удалась: {cause}", lines


def test_failure_text_carries_no_sql_or_values(tmp_path, build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    db = tmp_path / "documents.db"
    journal = build({"main": _sql_storage(db, busy_timeout_sec=0.2)}, {"verdict": {"delivery": "sync"}})
    record = {"kind": "verdict", "summary": "s3cr3t", "secret": "s3cr3t"}
    with _locker(db):
        assert _bounded(lambda: journal.append(record)) is False

    # Якорь: отказ действительно описан — иначе проверка «нет секрета» пуста.
    assert _failed_lines(caplog), [r.getMessage() for r in caplog.records]
    assert _row(journal, "verdict")["last_error"] is not None

    formatter = logging.Formatter()
    log_text = "\n".join(formatter.format(r) for r in caplog.records if r.name.startswith("Services."))
    stats_text = json.dumps(journal.stats(), ensure_ascii=False)
    for forbidden in ("s3cr3t", "INSERT", "INTO", "[parameters"):
        assert forbidden not in log_text, forbidden
        assert forbidden not in stats_text, forbidden


def test_store_failure_keeps_runtime_error_contract(tmp_path, opened):
    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db), "busy_timeout_sec": 0.2})
    opened.append(store)
    record = {"journal": "verdict", "event": "e", "ts": 1.0}
    # КОНТРОЛЬ: без замка пачка пишется.
    assert _bounded(lambda: store.write_batch([record])) == 1

    with _locker(db):
        with pytest.raises(RuntimeError) as caught:
            _bounded(lambda: store.write_batch([record]))

    error = caught.value
    assert str(error) == "DocumentStore.write_batch: отказ хранилища (OperationalError)"
    assert getattr(error, "failure_code", None) == "SQLITE_BUSY"
    assert getattr(error, "failure_cause", None) == "OperationalError"


def test_purged_counts_removed_rows(build):
    journal = build({"main": {"factory": MEMORY_FACTORY, "config": {}}}, {"verdict": {"cap_rows": 3}})
    for _ in range(5):
        assert _bounded(lambda: journal.append({"kind": "verdict"})) is True

    assert _bounded(journal.purge_expired) == 2
    row = journal.stats()["journals"]["verdict"]
    assert row.get("purged") == 2, sorted(row)
    assert _bounded(journal.purge_expired) == 0
    assert journal.stats()["journals"]["verdict"]["purged"] == 2


def test_failed_storage_cause_reaches_read_and_publish(tmp_path, build):
    from Services.journal import policy

    storages = {
        "main": _sql_storage(tmp_path / "documents.db"),
        "hot": _sql_storage(_garbage_file(tmp_path / "hot.db")),
    }
    journals = {"verdict": {"delivery": "sync"}, "heat": {"delivery": "sync", "storage": "hot"}}
    since = time.time()
    journal = build(storages, journals)
    section = {
        "factory": SINK_FACTORY,
        "config": {"default_storage": "main", "storages": storages, "journals": journals},
    }
    published = _bounded(lambda: policy.publish_policy(copy.deepcopy(section)))
    # КОНТРОЛЬ: здоровое хранилище пишет, читается и получает политику.
    assert _bounded(lambda: journal.append({"kind": "verdict"})) is True
    assert _bounded(lambda: journal.read({"journal": "verdict"}))["error"] is None
    assert published["published"] == ["main"]
    assert sorted(published["failed"]) == ["hot"]

    errors = _storage_errors(journal)
    assert sorted(errors) == ["hot", "main"]
    assert errors["main"] is None
    _assert_error(errors["hot"], op="open", cause="DatabaseError", code="SQLITE_NOTADB", since=since)
    page = _bounded(lambda: journal.read({"journal": "heat"}))
    assert page["error"] == {"code": "storage_error", "detail": "DatabaseError SQLITE_NOTADB"}
    assert published["failed"]["hot"] == "DatabaseError SQLITE_NOTADB"


# -- плоскость: шов фреймворка ------------------------------------------------


class _WiringSvc:
    """Дублёр процесса для сшивки (копия стенда ``test_journal_seam.py`` плюс голоса плагина)."""

    def __init__(self, documents: dict | None, command_manager: Any = None) -> None:
        self.name = "camera_proc"
        self.warnings: list[str] = []
        self.command_manager = command_manager
        self._data = {"observability_app": {} if documents is None else {"documents": documents}}

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        self.warnings.append(str(message))

    def _log_info(self, message: str, **kwargs: Any) -> None:
        return None

    def log_debug(self, message: str, **kwargs: Any) -> None:
        return None

    log_info = log_debug
    log_warning = log_debug
    log_error = log_debug
    log_critical = log_debug


def make_no_append(config: dict):
    """Фабрика стока, отдающая объект без ``append``."""
    return object()


def _documents_section(db) -> dict:
    """Конфиг поправки 74 («Литералы тестов»)."""
    return {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {"main": {"factory": SQL_FACTORY, "config": {"db_path": str(db)}}},
            "journals": {"verdict": {"delivery": "sync"}},
        },
    }


def _wire(opened: list, documents: dict | None, command_manager: Any = None) -> _WiringSvc:
    svc = _WiringSvc(documents, command_manager)
    sink = _bounded(lambda: observability_wiring.wire_document_sink(svc))
    if sink is not None:
        opened.append(sink)
    return svc


def _plane(svc) -> dict:
    return observability_wiring.document_plane_report(svc)["documents"]


def _audit(svc, key: str) -> dict:
    audit = process_observability_layers(svc).audit
    return _bounded(lambda: audit.record("touch", origin="test", key=key))


def _break_counter(monkeypatch) -> list:
    """Подменить ``note_document_without_sink`` бросающей функцией (поправка 75); список — её вызовы."""
    calls: list = []

    def boom(svc, kind, source):
        calls.append((kind, source))
        raise RuntimeError("счёт отказал")

    monkeypatch.setattr(observability_wiring, "note_document_without_sink", boom)
    return calls


def test_plane_report_names_factory_failure(tmp_path, opened):
    # КОНТРОЛЬ: здоровый сток — ключа sink_error нет.
    healthy = _wire(opened, _documents_section(tmp_path / "healthy.db"))
    assert _plane(healthy)["declared"] is True
    assert "sink_error" not in _plane(healthy)

    since = time.time()
    svc = _wire(opened, _documents_section(_garbage_file(tmp_path / "documents.db")))
    report = _plane(svc)
    assert "sink_error" in report, report
    error = report["sink_error"]
    assert (error["stage"], error["class"], error["cause"], error["code"]) == (
        "factory",
        "DatabaseError",
        "DatabaseError",
        "SQLITE_NOTADB",
    ), error
    assert type(error["ts"]) in (int, float), error
    assert since - 1.0 <= error["ts"] <= time.time() + 1.0, error

    context = PluginContext(services=svc, plugin_name="inspector")
    assert _bounded(lambda: context.write_document("verdict", "брак")) is False
    assert _plane(svc)["without_sink"] == 1
    lines = [line for line in svc.warnings if "писать некуда" in line]
    assert len(lines) == 1, svc.warnings
    assert "плоскость не собрана (DatabaseError DatabaseError SQLITE_NOTADB)" in lines[0]
    assert "не объявлена" not in lines[0]


def test_unassembled_plane_counts_audit_records(tmp_path, opened, monkeypatch):
    # КОНТРОЛЬ: плоскость не объявлена — аудит не считается.
    undeclared = _wire(opened, None)
    _audit(undeclared, "k0")
    assert _plane(undeclared)["without_sink"] == 0

    db = _garbage_file(tmp_path / "documents.db")
    svc = _wire(opened, _documents_section(db))
    entries = [_audit(svc, key) for key in ("k1", "k2", "k3")]
    assert _plane(svc)["without_sink"] == 3
    for entry in entries:
        assert "document_failed" not in entry, entry
    lines = [line for line in svc.warnings if "писать некуда" in line]
    assert len(lines) == 1, svc.warnings
    assert "'audit'" in lines[0] and "плоскость не собрана" in lines[0], lines

    broken = _wire(opened, _documents_section(db))
    calls = _break_counter(monkeypatch)
    entry = _audit(broken, "k4")
    assert len(calls) == 1, calls  # якорь: счёт действительно звался и бросил
    assert "document_failed" not in entry, entry
    assert "document_error" not in entry, entry


class _CommandLog:
    """Слот ``logger`` у ``CommandManager``: копит предупреждения."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: Any, **kwargs: Any) -> None:
        self.warnings.append(str(message() if callable(message) else message))

    def debug(self, message: Any, **kwargs: Any) -> None:
        return None

    info = debug
    error = debug
    critical = debug


class _BusyExecutor:
    """Исполнитель, который отказывает, не запуская обработчик."""

    name = "busy"

    def submit(self, action, key, reply) -> None:
        reply({"success": False, "error": "executor_busy"})


def _command_manager(opened: list) -> tuple[CommandManager, _CommandLog, list]:
    log = _CommandLog()
    manager = CommandManager("camera_proc", managers={"logger": log})
    assert manager.initialize() is True
    opened.append(manager)
    handled: list = []

    def handler(data):
        handled.append(data)
        return {"success": True}

    assert manager.register_command("job.keyed", handler, executor=_BusyExecutor(), key_from="k") is True
    assert manager.register_command("job.full", handler, metadata={"observe": "full"}) is True
    return manager, log, handled


def _two_refusals(manager: CommandManager) -> None:
    """Два отказа до обработчика (``key_missing`` и отказ исполнителя); ответы — литералы."""
    answer = _bounded(lambda: manager.handle_command({"command": "job.keyed", "data": {}}))
    assert answer == {"success": False, "error": "key_missing", "command": "job.keyed"}
    replies: list = []
    message = {"command": "job.keyed", "data": {"k": "a"}}
    assert _bounded(lambda: manager.handle_command(message, reply=replies.append)) is DEFERRED
    assert replies == [{"success": False, "error": "executor_busy"}]


def test_unassembled_plane_counts_command_refusals(tmp_path, opened, monkeypatch):
    # КОНТРОЛЬ: плоскость не объявлена — отказы не считаются.
    manager, _, _ = _command_manager(opened)
    undeclared = _wire(opened, None, manager)
    _two_refusals(manager)
    assert _plane(undeclared)["without_sink"] == 0

    db = _garbage_file(tmp_path / "documents.db")
    manager, _, handled = _command_manager(opened)
    svc = _wire(opened, _documents_section(db), manager)
    _two_refusals(manager)
    assert handled == []
    assert _plane(svc)["without_sink"] == 2
    lines = [line for line in svc.warnings if "писать некуда" in line]
    assert len(lines) == 1, svc.warnings
    assert "'command_refused'" in lines[0] and "'job.keyed'" in lines[0], lines
    # Фазы received/finished успешной команды в режиме full не считаются.
    assert _bounded(lambda: manager.handle_command({"command": "job.full"})) == {"success": True}
    assert _plane(svc)["without_sink"] == 2

    manager, log, _ = _command_manager(opened)
    _wire(opened, _documents_section(db), manager)
    calls = _break_counter(monkeypatch)
    _two_refusals(manager)
    assert len(calls) == 2, calls  # якорь: счёт действительно звался и бросил
    assert [w for w in log.warnings if "Command observer 'documents' failed" in w] == []

    # Якорь захвата: строка о сбое наблюдателя в этот лог попадает.
    def failing(phase, ctx):
        raise RuntimeError("probe")

    manager.add_observer("probe", failing)
    _two_refusals(manager)
    assert [w for w in log.warnings if "Command observer 'probe' failed" in w], log.warnings


def test_sink_without_append_reported(opened):
    since = time.time()
    svc = _wire(opened, {"factory": f"{_HERE}:make_no_append", "config": {}})
    report = _plane(svc)
    # КОНТРОЛЬ: объект без append плоскостью не считается.
    assert (report["declared"], report["without_sink"]) == (False, 0)

    assert "sink_error" in report, report
    error = report["sink_error"]
    assert (error["stage"], error["class"], error["cause"], error["code"]) == ("shape", "NoAppend", "", ""), error
    assert type(error["ts"]) in (int, float), error
    assert since - 1.0 <= error["ts"] <= time.time() + 1.0, error

    entry = _audit(svc, "k1")
    assert _plane(svc)["without_sink"] == 1
    assert "document_failed" not in entry, entry
