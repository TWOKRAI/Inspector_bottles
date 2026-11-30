"""Hazard-тесты автора 1.3f: проверка «неизвестна» не меняет ответ команды."""

from __future__ import annotations

from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager


class _RaisesOnEq:
    def __eq__(self, other: object) -> bool:
        raise TypeError("щуп: сравнение reason")

    __hash__ = object.__hash__


class _StrRaisesOnEq(str):
    def __eq__(self, other: object) -> bool:
        raise TypeError("щуп: сравнение reason")

    __hash__ = str.__hash__


@pytest.mark.parametrize("reason", [_RaisesOnEq(), _StrRaisesOnEq("r")], ids=["object", "str_subclass"])
def test_reason_that_raises_on_eq_keeps_response(reason: Any) -> None:
    """Чужой ``reason`` с бросающим ``__eq__``: с наблюдателем тот же dict в ответ, без исключения."""
    cm = CommandManager("unknown-hazard")
    assert cm.initialize() is True
    refused: list[str] = []
    cm.add_observer("obs", lambda phase, ctx: refused.append(ctx["command"]))
    response = {"success": False, "reason": reason}
    assert cm.register_command("known.bad", lambda data: response)

    assert cm.handle_command({"command": "known.bad"}) is response
    assert refused == []

    # Контроль: тот же наблюдатель получает фазу неизвестной команды.
    cm.handle_command({"command": "no.such"})
    assert refused == ["no.such"]
