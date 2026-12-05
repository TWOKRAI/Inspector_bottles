"""Hazard-тесты автора 1.5m-fix (B): голос о выключателе наблюдателей и ключ ``commands`` отчёта."""

from __future__ import annotations

from typing import Any

from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    apply_command_observe_switch,
    document_plane_report,
)


class _Refusing:
    """Выключатель бросает; положение остаётся прежним."""

    observers_enabled = True

    def set_observers_enabled(self, enabled: bool) -> None:
        raise RuntimeError("SECRET-EXC")


class _Svc:
    def __init__(self, command_manager: Any) -> None:
        self.name = "seg"
        self.command_manager = command_manager

    def get_config(self, key: str, default: Any = None) -> Any:
        return default


def test_failed_switch_does_not_say_disabled() -> None:
    lines: list[str] = []

    apply_command_observe_switch(_Refusing(), {"observe": False}, warn=lines.append)

    assert lines == ["[observability] commands.observe не применён (RuntimeError)"]
    assert "commands" not in document_plane_report(_Svc(_Refusing()))


def test_report_without_observers_enabled_on_manager_has_no_commands_key() -> None:
    assert "commands" not in document_plane_report(_Svc(object()))
    assert "commands" not in document_plane_report(_Svc(None))
