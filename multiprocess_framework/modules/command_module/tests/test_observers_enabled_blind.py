"""Слепая приёмка 1.5m-fix, B3: ``CommandManager.observers_enabled``.

Тесты написаны до реализации по файлу приёмки. Всё, что может зависнуть, идёт в daemon-потоке.
"""

from __future__ import annotations

import threading
from typing import Any

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager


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


def _manager() -> CommandManager:
    manager = CommandManager(manager_name="seg")
    assert manager.initialize()
    return manager


def test_b3_observers_enabled_is_true_by_default() -> None:
    manager = _manager()

    assert _bounded(lambda: manager.observers_enabled) is True


def test_b3_observers_enabled_is_false_after_switch_off() -> None:
    manager = _manager()

    _bounded(lambda: manager.set_observers_enabled(False))

    assert _bounded(lambda: manager.observers_enabled) is False
