# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты задачи 1.3f: фаза ``refused`` у команды без обработчика.

Написаны ДО реализации по ``tasks/1.3f.md`` (REDS 1-3) и ``contract-v1.md`` «Дополнения
поправки 86», «Неизвестная команда». ``CommandManager`` и его ``Dispatcher`` настоящие.

Каждое «фазы нет» стоит рядом с положительным контролем тем же наблюдателем: без него
тест прошёл бы код, который не зовёт никого.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager

_WAIT = 5.0


def _bounded(call: Callable[[], Any], timeout: float = _WAIT) -> Any:
    """Вызвать в daemon-потоке со сроком: зависший вызов - красный тест, а не зависший прогон."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - переносится в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box["value"]


class Observer:
    """Наблюдатель-самописец: ``(phase, ctx)`` по порядку."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, phase: str, ctx: dict) -> None:
        self.calls.append((phase, ctx))

    def phases(self) -> list[tuple[str, str, str]]:
        return [(phase, ctx["command"], ctx["refused_by"]) for phase, ctx in self.calls]


def _stand() -> tuple[CommandManager, Observer]:
    cm = CommandManager("unknown-proc")
    assert cm.initialize() is True
    observer = Observer()
    cm.add_observer("obs", observer)
    return cm, observer


def _send(cm: CommandManager, message: dict) -> Any:
    return _bounded(lambda: cm.handle_command(message))


def _no_handler(name: Any) -> dict:
    return {"status": "error", "reason": f"No handler for key '{name}'"}


def test_unknown_command_gives_one_refused_phase() -> None:
    """RED 1: ровно одна фаза ``refused`` с полным ``ctx``; ответ прежний; выключатель действует."""
    cm, observer = _stand()
    message = {"command": "no.such", "data": {"k": 1}, "sender": "s1"}

    assert _send(cm, message) == {"status": "error", "reason": "No handler for key 'no.such'"}
    assert observer.calls == [
        (
            "refused",
            {
                "command": "no.such",
                "phase": "refused",
                "refused_by": "unknown_command",
                "tag": "",
                "sender": "s1",
                "origin": "",
                "data": {"k": 1},
                "result": None,
                "ok": False,
                "dur_ms": 0.0,
                "preempt_repeat": False,
            },
        )
    ]

    cm.set_observers_enabled(False)
    assert _send(cm, message) == {"status": "error", "reason": "No handler for key 'no.such'"}
    assert len(observer.calls) == 1


def test_not_unknown_cases_give_no_phase() -> None:
    """RED 2: чужая ``strategy``, тот же текст из обработчика, ``chain``, пустое и нестроковое имя."""
    cm, observer = _stand()
    ran: list[str] = []

    def echo(data: Any) -> dict:
        ran.append("echo.missing")
        return _no_handler("echo.missing")

    assert cm.register_command("known.cmd", lambda data: {"status": "ok"})
    assert cm.register_command("echo.missing", echo)

    # Контроль: тот же наблюдатель получает фазу неизвестной команды.
    _send(cm, {"command": "no.such"})
    assert observer.phases() == [("refused", "no.such", "unknown_command")]

    # Известная команда с чужой стратегией: ответ «No handler», но обработчик есть.
    assert _send(cm, {"command": "known.cmd", "strategy": "pattern"}) == _no_handler("known.cmd")
    assert len(observer.calls) == 1, observer.phases()

    # Обработчик сам вернул тот же текст.
    assert _send(cm, {"command": "echo.missing"}) == _no_handler("echo.missing")
    assert ran == ["echo.missing"]
    assert len(observer.calls) == 1, observer.phases()

    # strategy chain: текст ответа другой, обработчика тоже нет.
    response = _send(cm, {"command": "nope", "strategy": "chain"})
    assert response["status"] == "error"
    assert response["reason"] != "No handler for key 'nope'"
    assert len(observer.calls) == 1, observer.phases()

    # Пустое имя.
    assert _send(cm, {"command": ""})["status"] == "error"
    assert len(observer.calls) == 1, observer.phases()

    # Имя не str: текст совпадает по форме, но условие «непустая str» не выполнено.
    assert _send(cm, {"command": 5}) == _no_handler(5)
    assert len(observer.calls) == 1, observer.phases()


def test_successful_command_does_no_extra_lookup() -> None:
    """RED 3: у известной команды ``get_handler_info`` зовётся столько же, сколько до 1.3f (один раз).

    Один поиск на вызов с подписчиком - замер на ``b5e349c35`` (поиск режима ``observe``).
    """
    cm, observer = _stand()
    assert cm.register_command("known.ok", lambda data: {"status": "ok"})
    assert cm.register_command("known.fail", lambda data: {"success": False})

    lookups: list[Any] = []
    original = cm.dispatcher.get_handler_info

    def spy(*args: Any, **kwargs: Any) -> Any:
        lookups.append(args)
        return original(*args, **kwargs)

    cm.dispatcher.get_handler_info = spy

    assert _send(cm, {"command": "known.ok"}) == {"status": "ok"}
    assert len(lookups) == 1, lookups

    lookups.clear()
    assert _send(cm, {"command": "known.fail"}) == {"success": False}
    assert len(lookups) == 1, lookups
    assert observer.calls == []

    _send(cm, {"command": "no.such"})
    assert observer.phases() == [("refused", "no.such", "unknown_command")]


def test_lookup_failure_means_not_known_and_keeps_response() -> None:
    """Контракт «поиск под ``try/except``»: сбой поиска - не пометка, ответ команды не меняется.

    Бросает только поиск ПОСЛЕ ``dispatch``: поиск режима до него остаётся настоящим.
    """
    cm, observer = _stand()

    # Контроль: пока поиск исправен, фаза есть.
    _send(cm, {"command": "no.such"})
    assert observer.phases() == [("refused", "no.such", "unknown_command")]

    dispatched = threading.Event()
    failed: list[Any] = []
    dispatch = cm.dispatcher.dispatch
    lookup = cm.dispatcher.get_handler_info

    def dispatch_spy(*args: Any, **kwargs: Any) -> Any:
        try:
            return dispatch(*args, **kwargs)
        finally:
            dispatched.set()

    def broken_lookup(*args: Any, **kwargs: Any) -> Any:
        if dispatched.is_set():
            failed.append(args)
            raise RuntimeError("щуп: поиск сломан")
        return lookup(*args, **kwargs)

    cm.dispatcher.dispatch = dispatch_spy
    cm.dispatcher.get_handler_info = broken_lookup

    assert _send(cm, {"command": "no.other"}) == _no_handler("no.other")
    assert failed, "поиск после dispatch не звался - сбой не проверен"
    assert len(observer.calls) == 1, observer.phases()
