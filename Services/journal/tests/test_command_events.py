"""Приёмка задачи 1.3c (слепой RED): отказ команды в журнале.

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.3c.md``, ``contract-v1.md``
(«Отказ команды в журнале», «Дополнения поправки 27»). Написано до реализации.
``CommandManager``, ``KeyedExecutor`` и ``Journal`` настоящие; паспорт журнала с
отказами — ``delivery: queued``. Ожидаемые значения — литералы.

Каждое «записи нет» стоит рядом с положительным контролем «запись есть».
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    unwire_document_sink,
    wire_document_sink,
)
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor
from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

MEMORY_FACTORY = "Services.journal.memory_storage:make"
QUEUED = {"delivery": "queued"}


def _config(journals: dict) -> dict:
    return {
        "default_storage": "mem",
        "storages": {"mem": {"factory": MEMORY_FACTORY, "config": {}}},
        "journals": journals,
    }


def _manager() -> CommandManager:
    cm = CommandManager(manager_name="proc_cmd")
    assert cm.initialize()
    return cm


@pytest.fixture
def stand():
    """``CommandManager`` + ``Journal``, подписанный напрямую (шов проверяет тест фреймворка)."""
    journals: list[Any] = []

    def build(passports: dict) -> tuple[CommandManager, Any]:
        journal = make_journal_sink(_config(passports))
        journals.append(journal)
        cm = _manager()
        cm.add_observer("documents", journal.command_observer)
        return cm, journal

    try:
        yield build
    finally:
        for journal in journals:
            journal.close()
        reset_current_journal()


def _records(journal: Any, name: str = "verdict") -> list[dict]:
    outcome = journal.flush(timeout=5.0)
    assert outcome["pending"] == 0, outcome
    page = journal.read({"journal": name})
    assert page["error"] is None, page
    return page["records"]


def _register(cm: CommandManager, name: str, handler: Any = None, **metadata: Any) -> list[Any]:
    """Команда без исполнителя; вернуть список вызовов обработчика."""
    calls: list[Any] = []

    def run(data: Any) -> Any:
        calls.append(data)
        return {"status": "ok"} if handler is None else handler(data)

    assert cm.register_command(name, run, metadata=metadata)
    return calls


@pytest.fixture(scope="module")
def stopped_executor():
    """Настоящий ``KeyedExecutor`` после ``request_stop``: любой ``submit`` отвечает ``system_stopping``."""
    workers = WorkerManager("wm-command-events")
    workers.initialize()
    executor = KeyedExecutor("stopped", worker_manager=workers)
    executor.request_stop()
    try:
        yield executor
    finally:
        executor.shutdown(time.monotonic() + 2.0)
        workers.shutdown()


def _register_keyed(cm: CommandManager, executor: Any, name: str, **metadata: Any) -> list[Any]:
    """Команда с исполнителем и ключом ``data["robot"]``; без ключа — отказ ``key_missing``."""
    calls: list[Any] = []

    def run(data: Any) -> Any:
        calls.append(data)
        return {"status": "ok"}

    assert cm.register_command(name, run, metadata=metadata, executor=executor, key_from="robot")
    return calls


def _refuse(cm: CommandManager, name: str, data: Any, **message: Any) -> None:
    """Вызвать команду с исполнителем без ключа: отказ ``key_missing``."""
    response = cm.handle_command({"command": name, "data": data, **message})
    assert response == {"success": False, "error": "key_missing", "command": name}


def _picked(record: dict) -> dict:
    return {key: record[key] for key in ("journal", "event", "op", "reason_code", "origin", "subject", "data")}


# ---------------------------------------------------------------------------


def test_refusal_before_handler_written(stopped_executor) -> None:
    """Настоящий шов: ``key_missing`` и отказ исполнителя пишутся ``refuse``; обработчик не вызван."""

    class Svc:
        name = "proc_cmd"

        def __init__(self, cm: CommandManager) -> None:
            self.command_manager = cm
            self.warnings: list[str] = []
            documents = {
                "factory": "Services.journal.wiring:make_journal_sink",
                "config": _config({"verdict": dict(QUEUED)}),
            }
            self._data = {"observability_app": {"documents": documents}}

        def get_config(self, key: str, default: Any = None) -> Any:
            node: Any = self._data
            for part in key.split("."):
                if not isinstance(node, dict) or part not in node:
                    return default
                node = node[part]
            return node

        def _log_info(self, message: Any, **kwargs: Any) -> None:
            return None

        def _log_warning(self, message: Any, **kwargs: Any) -> None:
            self.warnings.append(str(message))

    cm = _manager()
    svc = Svc(cm)
    journal = wire_document_sink(svc)
    assert journal is not None, svc.warnings
    try:
        calls = _register_keyed(cm, stopped_executor, "recipe.apply", observe_tag="verdict")

        # 1. Ключа нет в data.
        _refuse(cm, "recipe.apply", {"subject": "bottle-7", "secret": "не пишется"}, sender="gui")
        # 2. Ключ есть, отказывает исполнитель; sender не задан.
        replies: list[Any] = []
        message = {"command": "recipe.apply", "data": {"robot": "r1"}}
        assert cm.handle_command(message, reply=replies.append) is DEFERRED
        assert [reply["error"] for reply in replies] == ["system_stopping"], replies
        assert calls == []

        records = _records(journal)

        assert [_picked(r) for r in records] == [
            {
                "journal": "verdict",
                "event": "refuse",
                "op": "recipe.apply",
                "reason_code": "key_missing",
                "origin": "system",
                "subject": "bottle-7",
                "data": {"refused_by": "key_missing"},
            },
            {
                "journal": "verdict",
                "event": "refuse",
                "op": "recipe.apply",
                "reason_code": "system_stopping",
                "origin": "system",
                "subject": "",
                "data": {"refused_by": "system_stopping"},
            },
        ]
        assert journal.stats().get("command_untagged") == 0
    finally:
        unwire_document_sink(svc)
        reset_current_journal()


def test_handler_ran_nothing_written(stand, stopped_executor) -> None:
    """Обработчик запускался (ошибка, ``success: False``, исключение, успех; режим ``full``) — записей нет."""
    cm, journal = stand({"verdict": dict(QUEUED)})
    full = {"observe": "full", "observe_tag": "verdict"}

    def boom(data: Any) -> Any:
        raise RuntimeError("обработчик упал")

    ran = [
        _register(cm, "run.status_error", lambda data: {"status": "error", "reason": "нет"}, **full),
        _register(cm, "run.success_false", lambda data: {"success": False, "error": "нет"}, **full),
        _register(cm, "run.raises", boom, **full),
        _register(cm, "run.ok", **full),
    ]
    for name in ("run.status_error", "run.success_false", "run.raises", "run.ok"):
        cm.handle_command({"command": name, "data": {"subject": "S"}})
    assert [len(calls) for calls in ran] == [1, 1, 1, 1]

    # Положительный контроль: отказ того же стенда пишется.
    _register_keyed(cm, stopped_executor, "control.refused", **full)
    _refuse(cm, "control.refused", {})

    assert [(r["event"], r["op"]) for r in _records(journal)] == [("refuse", "control.refused")]
    assert journal.stats().get("command_untagged") == 0


def test_untagged_command_not_written_counted(stand, stopped_executor) -> None:
    """Пустой ``tag`` на фазе ``refused``: записи нет, ``command_untagged`` +1 на каждую."""
    from Services.journal.interfaces import STATS_KEYS

    cm, journal = stand({"verdict": dict(QUEUED)})
    _register_keyed(cm, stopped_executor, "plain.no_tag", observe="full")
    _register_keyed(cm, stopped_executor, "plain.empty_tag", observe="full", observe_tag="")
    _register(cm, "plain.runs", observe="full")
    _register_keyed(cm, stopped_executor, "control.refused", observe="full", observe_tag="verdict")

    _refuse(cm, "plain.no_tag", {})
    _refuse(cm, "plain.empty_tag", {})
    _refuse(cm, "plain.empty_tag", {})
    # received и finished без тега счётчик не растят.
    assert cm.handle_command({"command": "plain.runs", "data": {}}) == {"status": "ok"}
    _refuse(cm, "control.refused", {})

    assert [r["op"] for r in _records(journal)] == ["control.refused"]
    assert journal.stats().get("command_untagged") == 3
    assert "command_untagged" in STATS_KEYS
    stats = journal.stats()
    assert list(stats["journals"]) == ["verdict"], stats["journals"]
    assert stats["bad_records"] == 0


class _SpyData(dict):
    """``data`` команды, считающая обращения к ключу ``subject``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.subject_reads = 0

    def get(self, key: Any, default: Any = None) -> Any:
        if key == "subject":
            self.subject_reads += 1
        return super().get(key, default)

    def __getitem__(self, key: Any) -> Any:
        if key == "subject":
            self.subject_reads += 1
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        if key == "subject":
            self.subject_reads += 1
        return super().__contains__(key)


def test_disabled_journal_nothing_written(stand, stopped_executor) -> None:
    """Журнал ``tag`` выключен: ``record`` не зовётся (``disabled`` == 0), поля не собираются."""
    cm, journal = stand({"off": {"delivery": "queued", "enabled": False}, "verdict": dict(QUEUED)})
    _register_keyed(cm, stopped_executor, "off.refused", observe="full", observe_tag="off")
    _register_keyed(cm, stopped_executor, "control.refused", observe="full", observe_tag="verdict")

    data = _SpyData(subject="S-off")
    _refuse(cm, "off.refused", data)
    _refuse(cm, "control.refused", {"subject": "S-on"})

    assert [(r["op"], r["subject"]) for r in _records(journal)] == [("control.refused", "S-on")]
    assert _records(journal, "off") == []
    assert journal.stats()["journals"]["off"]["disabled"] == 0
    assert journal.stats()["journals"]["off"]["accepted"] == 0
    assert data.subject_reads == 0
    assert journal.stats().get("command_untagged") == 0


def test_subject_bounded_and_string_only(stand, stopped_executor) -> None:
    """``subject`` — только ``str`` из ``dict``, первые 256 символов; иначе пусто."""
    cm, journal = stand({"verdict": dict(QUEUED)})
    _register_keyed(cm, stopped_executor, "recipe.apply", observe="full", observe_tag="verdict")
    cases: list[tuple[Any, str]] = [
        ({"subject": "S-1"}, "S-1"),
        ({"subject": "c" * 256}, "c" * 256),
        ({"subject": "d" * 256 + "e"}, "d" * 256),
        ({"subject": "a" * 256 + "b" * 44}, "a" * 256),
        ({"subject": 42}, ""),
        ({"subject": None}, ""),
        ({"subject": ["S"]}, ""),
        ({"subject": {"id": "S"}}, ""),
        ({"subject": b"S"}, ""),
        ({}, ""),
        (None, ""),
        ("subject", ""),
        (["subject"], ""),
    ]

    for data, _expected in cases:
        _refuse(cm, "recipe.apply", data)

    records = _records(journal)
    assert [r["subject"] for r in records] == [expected for _data, expected in cases]
    assert [r["data"] for r in records] == [{"refused_by": "key_missing"}] * 13
    assert journal.stats()["bad_field_values"] == 0
