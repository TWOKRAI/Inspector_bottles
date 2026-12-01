# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты задачи F1c, приёмка 7 (Д4): ``preempts`` в хуке ``command_options`` плагина.

Написаны ДО реализации по ``plans/2026-11-30_device-signal-foundation/tasks/F1c.md``.
``CommandManager``, ``ExecutorManager``, ``KeyedExecutor`` и ``WorkerManager`` настоящие; двойник — только
контекст плагина (``command_manager`` и ``log_*``).

Строку ERROR «опции не из белого списка» сегодняшний код пишет и сам, поэтому одного счёта ERROR мало:
тесты требуют ещё отсутствия INFO («ERROR вместо INFO») и того, что ``preempts`` в чужие опции не попал.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.plugins.base import ProcessModulePlugin
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor


class _Log:
    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def of(self, level: str) -> list[str]:
        return [text for lvl, text in self.records if lvl == level]


class _Ctx:
    def __init__(self, command_manager: Any, log: _Log) -> None:
        self.command_manager = command_manager
        for level in ("debug", "info", "warning", "error"):
            setattr(self, f"log_{level}", lambda msg, *_a, _l=level.upper(), **_k: log.records.append((_l, str(msg))))


class _Plugin(ProcessModulePlugin):
    name = "stopper"
    commands = {"halt": "cmd_halt"}
    options: dict = {}

    def configure(self, ctx: Any) -> None:
        pass

    def process(self, data: Any) -> Any:
        return data

    def cmd_halt(self, data: dict) -> dict:
        return {"ok": True}

    def command_options(self, command_name: str) -> Any:
        return dict(self.options)


def _register(options: dict, cm: CommandManager) -> _Log:
    plugin = _Plugin()
    plugin.options = options
    log = _Log()
    plugin._auto_register_commands(_Ctx(cm, log))
    return log


def _bounded(fn: Any) -> Any:
    box: dict[str, Any] = {}
    thread = threading.Thread(target=lambda: box.update(ret=fn()), daemon=True)
    thread.start()
    thread.join(5.0)
    assert not thread.is_alive(), "вызов не вернулся (зависание)"
    return box.get("ret")


@pytest.fixture
def real() -> Iterator[tuple[CommandManager, CommandManager]]:
    """``(менеджер с реестром, где есть io; менеджер без реестра)``."""
    wm = WorkerManager("f1c-plugin-wm")
    wm.initialize()
    registry = ExecutorManager("f1c-plugin-executors", worker_manager=wm)
    registry.initialize()
    io = KeyedExecutor("io", worker_manager=wm)
    registry.register("io", io)
    with_registry = CommandManager("f1c-plugin", executors=registry)
    without_registry = CommandManager("f1c-plugin-noreg")
    assert with_registry.initialize() is True
    assert without_registry.initialize() is True
    try:
        yield with_registry, without_registry
    finally:
        for step in (
            lambda: io.shutdown(time.monotonic() + 2.0),
            registry.shutdown,
            wm.shutdown,
            with_registry.shutdown,
            without_registry.shutdown,
        ):
            _bounded(step)


@pytest.mark.parametrize("has_registry", [True, False], ids=["unknown_executor_name", "no_registry"])
def test_refused_preempts_logs_one_error(real: tuple, has_registry: bool) -> None:
    """Приёмка 7: регистрация с ``preempts`` отказана — одна ERROR вместо INFO, запасная синхронная регистрация."""
    cm = real[0] if has_registry else real[1]
    name = "missing" if has_registry else "io"

    log = _register({"preempts": name, "key_from": "device_id", "metadata": {"description": "d"}}, cm)

    assert len(log.of("ERROR")) == 1, log.records
    assert log.of("INFO") == [], log.records
    metadata = cm.get_command_info("halt")["metadata"]
    assert metadata == {"description": "d"}
    assert _bounded(lambda: cm.handle_command({"command": "halt", "data": {}})) == {"ok": True}


def test_acc07_refused_targets_all_with_own_executor(real: tuple) -> None:
    """Приёмка 7: отказ варианта ``targets="all"`` + свой исполнитель — запасной путь без исполнителя."""
    cm = real[0]

    log = _register(
        {"preempts": "missing", "targets": "all", "executor": "io", "metadata": {"description": "d"}},
        cm,
    )

    assert len(log.of("ERROR")) == 1, log.records
    assert log.of("INFO") == [], log.records
    assert cm.get_command_info("halt")["metadata"] == {"description": "d"}
    assert _bounded(lambda: cm.handle_command({"command": "halt", "data": {}})) == {"ok": True}


def test_acc07_accepted_preempts_reaches_command_manager(real: tuple) -> None:
    """Приёмка 7 / Д4: ``preempts`` в белом списке опций — доходит до ``CommandManager``, ERROR и INFO нет."""
    cm = real[0]

    log = _register({"preempts": "io", "key_from": "device_id", "metadata": {"description": "d"}}, cm)

    assert log.records == []
    assert cm.get_command_info("halt")["metadata"] == {"description": "d", "preempts": "io"}


def test_acc07_refused_without_preempts_no_error(real: tuple) -> None:
    """Приёмка 7: отказ опций без ``preempts`` — ERROR нет, одна строка INFO (поведение не меняется)."""
    cm = real[0]

    log = _register({"executor": "missing", "key_from": "device_id", "metadata": {"description": "d"}}, cm)

    assert log.of("ERROR") == []
    assert len(log.of("INFO")) == 1, log.records
    assert cm.get_command_info("halt")["metadata"] == {"description": "d"}
