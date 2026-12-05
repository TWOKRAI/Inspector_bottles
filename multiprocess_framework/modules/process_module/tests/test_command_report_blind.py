"""Слепая приёмка 1.5m-fix, B1 и B2: отчёт плоскости и голос о выключателе наблюдателей команд.

Тесты написаны до реализации по файлу приёмки. Всё, что может зависнуть, идёт в daemon-потоке.
"""

from __future__ import annotations

import threading
from typing import Any

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    apply_command_observe_switch,
    document_plane_report,
)


def _bounded(call, timeout: float = 5.0) -> Any:
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не завершился за {timeout} с"
    if "error" in result:
        raise result["error"]
    return result.get("value")


class _Svc:
    def __init__(self, command_manager: Any) -> None:
        self.name = "seg"
        self.command_manager = command_manager
        self.logger_manager = None
        self.error_manager = None
        self.stats_manager = None
        self.worker_manager = None
        self.router_manager = None
        self._state_proxy = None
        self._heartbeat = None

    def get_config(self, key: str, default: Any = None) -> Any:
        return default

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        return None

    def _log_error(self, message: str, **kwargs: Any) -> None:
        return None

    def _log_info(self, message: str, **kwargs: Any) -> None:
        return None

    def _log_debug(self, message: str, **kwargs: Any) -> None:
        return None


class _SlottedCommands:
    """Дублёр с ``__slots__``: выключатель есть, посторонний атрибут записать нельзя."""

    __slots__ = ("calls",)

    def __init__(self) -> None:
        self.calls: list[bool] = []

    def set_observers_enabled(self, enabled: bool) -> None:
        self.calls.append(enabled)


def _manager() -> CommandManager:
    manager = CommandManager(manager_name="seg")
    assert manager.initialize()
    return manager


def test_b1_report_drops_commands_key_after_observers_enabled_again() -> None:
    manager = _manager()
    svc = _Svc(manager)
    _bounded(lambda: apply_command_observe_switch(manager, {"observe": False}, warn=lambda _line: None))
    before = _bounded(lambda: document_plane_report(svc))
    assert before["commands"]["observe"] is False, before

    _bounded(lambda: manager.set_observers_enabled(True))

    after = _bounded(lambda: document_plane_report(svc))
    assert "commands" not in after, after


def test_b2_slotted_manager_gets_one_disabled_line_and_no_failure_line() -> None:
    commands = _SlottedCommands()
    lines: list[str] = []

    _bounded(lambda: apply_command_observe_switch(commands, {"observe": False}, warn=lines.append))

    assert commands.calls == [False]
    assert len([line for line in lines if "наблюдатели команд выключены" in line]) == 1, lines
    assert not [line for line in lines if "не применён" in line], lines
