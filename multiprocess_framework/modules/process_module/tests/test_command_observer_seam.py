# -*- coding: utf-8 -*-
"""Приёмка задачи 1.3c (слепой RED): шов фреймворка подписывает сток на наблюдатель команд.

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.3c.md``, ``contract-v1.md``
(«Наблюдатель команд», «Отказ команды в журнале», «Дополнения поправки 27»). Написано до
реализации. ``Services`` не импортируется: сток — фейк этого файла. ``CommandManager``,
``BuiltinCommands``, ``LoggerManager`` и подметальщик TTL настоящие. Ожидаемые значения —
литералы.

В каждом тесте «фаз нет» стоит рядом с положительным контролем «фазы есть».
"""

from __future__ import annotations

import sys
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.logger_module.configs import LoggerManagerConfig
from multiprocess_framework.modules.logger_module.core.logger_manager import LoggerManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_ttl import sweep_session_ttl
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    DOCUMENT_SINK_ATTR,
    unwire_document_sink,
    wire_document_sink,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockCommandManager

# Фазы команды с ``observe: "full"``, дошедшей до обработчика (contract-v1, «Наблюдатель команд»).
FULL_PHASES = ["received", "finished"]


# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------


class _Cm(CommandManager):
    """Настоящий ``CommandManager``, который помнит вызовы подписки в общий список событий."""

    def __init__(self, events: list[str], add_error: Exception | None = None) -> None:
        super().__init__(manager_name="seg")
        self.events = events
        self.add_error = add_error
        assert self.initialize()

    def add_observer(self, name, callback, /) -> None:
        self.events.append(f"add_observer:{name}")
        if self.add_error is not None:
            raise self.add_error
        super().add_observer(name, callback)

    def remove_observer(self, name, /) -> bool:
        self.events.append(f"remove_observer:{name}")
        return super().remove_observer(name)


class _PlainSink:
    """Старый сток: только ``append`` и ``close``."""

    dropped = 0

    def __init__(self, events: list[str] | None = None) -> None:
        self.events = events if events is not None else []

    def append(self, document: dict) -> bool:
        return True

    def close(self) -> None:
        self.events.append("close")


class _ObserverSink(_PlainSink):
    """Сток с ``bind_process`` и ``command_observer``: помнит, какие фазы ему пришли."""

    def __init__(self, events: list[str] | None = None) -> None:
        super().__init__(events)
        self.phases: list[tuple[str, str]] = []

    def bind_process(self, name: str) -> None:
        self.events.append("bind_process")

    def command_observer(self, phase: str, ctx: dict, /) -> None:
        self.phases.append((phase, ctx["command"]))


def _sink_factory(config: dict) -> Any:
    raise AssertionError("тест не подставил сток: monkeypatch _sink_factory")


def _install_sink(monkeypatch: pytest.MonkeyPatch, sink: Any) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_sink_factory", lambda config: sink)


class _Svc:
    """Дублёр процесса: плоский конфиг с точечной адресацией и списки строк лога."""

    def __init__(
        self,
        command_manager: Any,
        *,
        factory: str = f"{__name__}:_sink_factory",
        commands: dict | None = None,
        logger_manager: Any = None,
    ) -> None:
        self.name = "seg"
        self.command_manager = command_manager
        self.logger_manager = logger_manager
        self.error_manager = None
        self.stats_manager = None
        self.worker_manager = None
        self.router_manager = None
        self._state_proxy = None
        self._heartbeat = None
        app: dict[str, Any] = {"documents": {"factory": factory, "config": {}}}
        if commands is not None:
            app["commands"] = commands
        self._data = {"observability_app": app}
        self.warnings: list[str] = []

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def send_message(self, target: Any, message: Any) -> None:
        return None

    def _log_debug(self, message: Any, **kwargs: Any) -> None:
        return None

    def _log_info(self, message: Any, **kwargs: Any) -> None:
        return None

    def _log_warning(self, message: Any, **kwargs: Any) -> None:
        self.warnings.append(str(message))

    def _log_error(self, message: Any, **kwargs: Any) -> None:
        return None

    log_info = _log_info
    log_debug = _log_debug


def _register_probe_command(cm: CommandManager) -> None:
    assert cm.register_command("probe.cmd", lambda data: {"status": "ok"}, metadata={"observe": "full"})


def _run_probe(cm: CommandManager) -> None:
    assert cm.handle_command({"command": "probe.cmd", "data": {}}) == {"status": "ok"}


class _Recorder:
    """Сторонний наблюдатель: показывает, действует ли выключатель менеджера."""

    def __init__(self, cm: CommandManager) -> None:
        self.phases: list[str] = []
        cm.add_observer("test_probe", self)

    def __call__(self, phase: str, ctx: dict) -> None:
        if ctx["command"] == "probe.cmd":
            self.phases.append(phase)

    def after_one_command(self, cm: CommandManager) -> list[str]:
        self.phases.clear()
        _run_probe(cm)
        return list(self.phases)


class _Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def reloadable(tmp_path):
    """Процесс с настоящими командами ``config.reload``, живым логгером и управляемыми часами."""
    logger = LoggerManager(
        config=LoggerManagerConfig(app_name="obs_seam", log_directory=str(tmp_path), enable_batching=False)
    )
    cm = _Cm([])
    svc = _Svc(cm, factory="", logger_manager=logger)
    BuiltinCommands(svc)._register_observability_commands()
    clock = _Clock()
    process_observability_layers(svc).clock = clock
    _register_probe_command(cm)
    try:
        yield svc, cm, clock
    finally:
        logger.shutdown()


def _reload(cm: CommandManager, observe: bool, ttl: float | None = None) -> dict:
    data: dict[str, Any] = {"observability": {"commands": {"observe": observe}}}
    if ttl is not None:
        data["ttl"] = ttl
    return cm.handle_command({"command": "config.reload", "data": data})


# ---------------------------------------------------------------------------
# Подписка и снятие
# ---------------------------------------------------------------------------


def test_wire_subscribes_unwire_removes(monkeypatch: pytest.MonkeyPatch) -> None:
    """``add_observer("documents")`` после ``bind_process``; ``remove_observer`` до ``close``."""
    events: list[str] = []
    cm = _Cm(events)
    _register_probe_command(cm)
    sink = _ObserverSink(events)
    _install_sink(monkeypatch, sink)
    svc = _Svc(cm)

    assert wire_document_sink(svc) is sink

    assert events == ["bind_process", "add_observer:documents"]
    _run_probe(cm)
    assert sink.phases == [("received", "probe.cmd"), ("finished", "probe.cmd")]

    unwire_document_sink(svc)

    assert events == ["bind_process", "add_observer:documents", "remove_observer:documents", "close"]
    sink.phases.clear()
    _run_probe(cm)
    assert sink.phases == []


def test_observer_subscribe_failure_keeps_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    """``add_observer`` бросил: WARNING, сток поднят и подключён к аудиту."""
    events: list[str] = []
    cm = _Cm(events, add_error=RuntimeError("подписка отказала"))
    sink = _ObserverSink(events)
    _install_sink(monkeypatch, sink)
    svc = _Svc(cm)

    result = wire_document_sink(svc)

    assert events == ["bind_process", "add_observer:documents"]
    assert len(svc.warnings) >= 1, "сбой add_observer прошёл молча"
    assert result is sink
    assert getattr(svc, DOCUMENT_SINK_ATTR, None) is sink
    assert process_observability_layers(svc).audit.sink == sink.append


@pytest.mark.parametrize(
    "sink_attrs",
    [{}, {"command_observer": "не функция"}, None],
    ids=["no_observer", "observer_not_callable", "manager_without_add_observer"],
)
def test_sink_without_command_observer_still_wired(monkeypatch: pytest.MonkeyPatch, sink_attrs: dict | None) -> None:
    """Сторож (зелёный до и после): без стороны подписки всё по-старому, без WARNING."""
    events: list[str] = []
    if sink_attrs is None:
        # У менеджера команд нет ни add_observer, ни set_observers_enabled, у стока наблюдатель есть.
        cm: Any = MockCommandManager()
        sink: Any = _ObserverSink(events)
        expected_events = ["bind_process", "close"]
    else:
        cm = _Cm(events)
        sink = _PlainSink(events)
        for attr, value in sink_attrs.items():
            setattr(sink, attr, value)
        expected_events = ["close"]
    _install_sink(monkeypatch, sink)
    svc = _Svc(cm)

    assert wire_document_sink(svc) is sink
    assert process_observability_layers(svc).audit.sink == sink.append
    unwire_document_sink(svc)

    assert [e for e in events if not e.startswith("remove_observer")] == expected_events
    assert "add_observer:documents" not in events
    assert svc.warnings == []


# ---------------------------------------------------------------------------
# Выключатель observability.commands.observe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("factory", ["sink", "empty"])
def test_boot_observe_false_no_phases(monkeypatch: pytest.MonkeyPatch, factory: str) -> None:
    """``commands.observe: false`` действует с запуска, и при пустой фабрике тоже."""
    factory_path = f"{__name__}:_sink_factory" if factory == "sink" else ""
    # Контроль: без ключа (умолчание True) фазы идут.
    default_cm = _Cm([])
    _register_probe_command(default_cm)
    default_probe = _Recorder(default_cm)
    _install_sink(monkeypatch, _ObserverSink())
    wire_document_sink(_Svc(default_cm, factory=factory_path))
    assert default_probe.after_one_command(default_cm) == FULL_PHASES

    cm = _Cm([])
    _register_probe_command(cm)
    probe = _Recorder(cm)
    sink = _ObserverSink()
    _install_sink(monkeypatch, sink)
    svc = _Svc(cm, factory=factory_path, commands={"observe": False})

    wire_document_sink(svc)

    assert probe.after_one_command(cm) == []
    assert sink.phases == []
    # Выключатель снимает вызовы, а не подписки: после включения фазы идут.
    cm.set_observers_enabled(True)
    assert probe.after_one_command(cm) == FULL_PHASES
    if factory == "sink":
        assert sink.phases == [("received", "probe.cmd"), ("finished", "probe.cmd")]


def test_reload_switch_off_stops_phases(reloadable) -> None:
    """``config.reload`` выключает и включает фазы; readback — ``command.observe``."""
    _svc, cm, _clock = reloadable
    probe = _Recorder(cm)
    assert probe.after_one_command(cm) == FULL_PHASES

    off = _reload(cm, False)

    assert off.get("success") is True, off
    assert probe.after_one_command(cm) == []
    assert off["effective"]["command"]["observe"] is False, off["effective"]["command"]

    on = _reload(cm, True)

    assert on.get("success") is True, on
    assert probe.after_one_command(cm) == FULL_PHASES
    assert on["effective"]["command"]["observe"] is True, on["effective"]["command"]


def test_ttl_expiry_restores_switch(reloadable) -> None:
    """По истечении срока сессионной правки подметальщик возвращает выключатель."""
    svc, cm, clock = reloadable
    probe = _Recorder(cm)
    assert probe.after_one_command(cm) == FULL_PHASES

    off = _reload(cm, False, ttl=30)

    assert off.get("success") is True, off
    assert probe.after_one_command(cm) == []
    clock.now += 29
    assert sweep_session_ttl(svc) is None, "возврат наступил раньше срока"
    assert probe.after_one_command(cm) == []

    clock.now += 2
    report = sweep_session_ttl(svc)

    assert report is not None and report["success"] is True, report
    assert probe.after_one_command(cm) == FULL_PHASES
