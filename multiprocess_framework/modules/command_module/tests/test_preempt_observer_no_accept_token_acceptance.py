# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты F1g: служебный номер приёма ``_preempt_accept`` не виден наблюдателям команд.

Написаны по критериям приёмки до исправления кода. Обвязка — настоящий ``Stand`` из test_preempt_stop.py
(``CommandManager``, ``KeyedExecutor``, ``ExecutorManager``, ``WorkerManager``). Наблюдатель получает ``ctx``
(11 ключей), поэтому ключ ищется рекурсивно по всему ``ctx`` (в том числе в ``ctx["data"]``, который у команды с
``expects_full_message`` может оказаться самим сообщением). Проверяется КАЖДЫЙ вызов наблюдателя; число вызовов
перед проверкой обязано быть больше нуля. Всё, что может зависнуть, идёт в daemon-потоке с дедлайном.
"""

from __future__ import annotations

import copy
import time
from collections.abc import Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.tests.test_preempt_stop import (
    STOP_OK,
    Observer,
    Reply,
    Stand,
    bounded,
)

_TOKEN = "_preempt_accept"
_WAIT_S = 3.0
_CTX_KEYS = [
    "command",
    "data",
    "dur_ms",
    "ok",
    "origin",
    "phase",
    "preempt_repeat",
    "refused_by",
    "result",
    "sender",
    "tag",
]


def _leaks(obj: Any, path: str = "ctx", _seen: set[int] | None = None) -> list[str]:
    """Пути, по которым в ``obj`` (dict/list/tuple/set, рекурсивно) лежит ключ ``_preempt_accept``."""
    seen = _seen if _seen is not None else set()
    if id(obj) in seen:
        return []
    found: list[str] = []
    if isinstance(obj, dict):
        seen.add(id(obj))
        for key, value in list(obj.items()):
            if key == _TOKEN:
                found.append(f"{path}[{key!r}]")
            found.extend(_leaks(value, f"{path}[{key!r}]", seen))
    elif isinstance(obj, (list, tuple, set, frozenset)):
        seen.add(id(obj))
        for index, value in enumerate(list(obj)):
            found.extend(_leaks(value, f"{path}[{index}]", seen))
    return found


def _wait_phase(observer: Observer, phase: str, count: int = 1) -> None:
    """Дождаться, пока фаза встретилась ``count`` раз (``finished`` может прийти после ``reply``)."""
    deadline = time.monotonic() + _WAIT_S
    while time.monotonic() < deadline:
        if sum(1 for p, _ctx in list(observer.calls) if p == phase) >= count:
            return
        time.sleep(0.01)
    raise AssertionError(f"фаза {phase!r} не встретилась {count} раз за {_WAIT_S} с: {[p for p, _ in observer.calls]}")


def _assert_no_token(observer: Observer) -> None:
    calls = list(observer.calls)
    assert len(calls) > 0, "наблюдатель не вызван ни разу: проверка была бы пустой"
    for index, (phase, ctx) in enumerate(calls):
        found = _leaks(ctx)
        assert found == [], f"вызов #{index} фаза {phase!r} команда {ctx['command']!r}: служебный номер виден: {found}"


class _Rig(Stand):
    def __init__(self) -> None:
        super().__init__()
        self.executor("io", max_workers=2)
        self.executor("stop_ex", max_workers=1)
        self.records: list[dict[str, Any]] = []
        self.observer = Observer()
        self.cm.add_observer("f1g-accept", self.observer)
        assert self.cm.register_command(
            "safe_all",
            self._safe_all,
            expects_full_message=True,
            executor="stop_ex",
            targets="all",
            preempts="io",
            metadata={"observe": "full"},
        )

    def _safe_all(self, message: dict) -> dict:
        record: dict[str, Any] = {
            "has_key": _TOKEN in message,
            "token": message.get(_TOKEN),
            "outcome": "<не вычислен>",
        }
        self.records.append(record)
        try:
            record["outcome"] = self.cm.stopped_after(message, "io", "D")
        except ValueError as exc:
            record["outcome"] = f"ValueError: {exc}"
        return {"success": True, "devices": {"D": record["outcome"]}}

    def common(self, message: dict | None = None) -> Reply:
        reply = Reply()
        msg = message if message is not None else {"command": "safe_all", "data": {}}
        assert bounded(lambda: self.cm.handle_command(msg, reply=reply)) is DEFERRED
        return reply

    def stop_full(self) -> None:
        """``stop`` с ключом ``device_id``, наблюдаемый целиком (received/finished и у повтора)."""
        ok = self.cm.register_command(
            "stop",
            lambda message: STOP_OK,
            expects_full_message=True,
            preempts="io",
            key_from="device_id",
            metadata={"observe": "full"},
        )
        assert ok is True


@pytest.fixture
def rig() -> Iterator[_Rig]:
    value = _Rig()
    try:
        yield value
    finally:
        value.close()


# ---------------------------------------------------------------------------
# Критерий 1: общая команда, наблюдатель не видит номер ни в одной фазе
# ---------------------------------------------------------------------------


def test_c1_common_command_observer_never_sees_token(rig: _Rig) -> None:
    reply = rig.common()
    assert reply.wait() == [{"success": True, "devices": {"D": False}}]
    _wait_phase(rig.observer, "received")
    _wait_phase(rig.observer, "finished")

    phases = {phase for phase, _ctx in rig.observer.calls}
    assert {"received", "finished"} <= phases
    # сценарий настоящий: сам обработчик номер получил, иначе отсутствие у наблюдателя ничего не доказывало бы
    assert [r["has_key"] for r in rig.records] == [True]
    _assert_no_token(rig.observer)


def test_c1_refused_phase_has_no_token(rig: _Rig) -> None:
    """Фаза ``refused``: исполнитель общей команды остановлен, обработчик не запускался."""
    rig.executors["stop_ex"].request_stop()
    reply = Reply()
    bounded(lambda: rig.cm.handle_command({"command": "safe_all", "data": {}}, reply=reply))
    _wait_phase(rig.observer, "refused")

    assert rig.records == []
    assert [p for p, _ in rig.observer.calls].count("refused") >= 1
    _assert_no_token(rig.observer)


# ---------------------------------------------------------------------------
# Критерий 2: повторный путь
# ---------------------------------------------------------------------------


def test_c2_repeat_path_observer_never_sees_token(rig: _Rig) -> None:
    """Стоп D прошёл (со своим повтором), общая команда приходит после него и ещё раз."""
    rig.stop_full()
    rig.ordinary("status")
    rig.running("status", "D")  # прибор занят: стоп ставит свой повтор
    assert rig.call("stop", "D") == STOP_OK
    rig.release_all()
    rig.drain("io")
    first = rig.common()
    assert first.wait() == [{"success": True, "devices": {"D": False}}]
    second = rig.common()
    assert second.wait() == [{"success": True, "devices": {"D": False}}]
    _wait_phase(rig.observer, "finished", count=2 + 2)  # stop: сам и повтор; safe_all: две общие

    marks = [(p, ctx["command"], ctx["preempt_repeat"]) for p, ctx in rig.observer.calls]
    assert ("received", "stop", True) in marks, f"повтор стоп-команды не наблюдался: {marks}"
    assert marks.count(("received", "safe_all", False)) == 2
    assert [r["has_key"] for r in rig.records] == [True, True]
    _assert_no_token(rig.observer)


# ---------------------------------------------------------------------------
# Критерий 3: обработчик ключ получает как раньше
# ---------------------------------------------------------------------------


def test_c3_handler_gets_token_and_stopped_after_false_without_stop(rig: _Rig) -> None:
    reply = rig.common()
    assert reply.wait() == [{"success": True, "devices": {"D": False}}]
    assert [r["outcome"] for r in rig.records] == [False]
    assert [type(r["token"]) for r in rig.records] == [int]


def test_c3_handler_stopped_after_true_when_stop_after_accept(rig: _Rig) -> None:
    rig.stop_full()
    release = rig.occupy("stop_ex")
    common = rig.common()
    assert rig.call("stop", "D") == STOP_OK
    release.set()

    assert common.wait() == [{"success": True, "devices": {"D": True}}]
    assert [r["outcome"] for r in rig.records] == [True]
    _wait_phase(rig.observer, "finished")
    _assert_no_token(rig.observer)


# ---------------------------------------------------------------------------
# Критерий 4: сообщение вызывающего не меняется
# ---------------------------------------------------------------------------


def test_c4_callers_message_untouched(rig: _Rig) -> None:
    message = {"command": "safe_all", "data": {"note": "x", "nested": {"a": 1}}, "sender": "gui"}
    literal = {"command": "safe_all", "data": {"note": "x", "nested": {"a": 1}}, "sender": "gui"}
    original_data = message["data"]

    reply = rig.common(message)
    assert reply.wait() == [{"success": True, "devices": {"D": False}}]
    _wait_phase(rig.observer, "finished")

    assert message == literal
    assert _TOKEN not in message
    assert _TOKEN not in message["data"]
    assert message["data"] is original_data
    assert copy.deepcopy(message) == literal
    assert [r["has_key"] for r in rig.records] == [True]  # сценарий настоящий: номер ставился в копию


# ---------------------------------------------------------------------------
# Критерий 5: подсунутый извне номер
# ---------------------------------------------------------------------------


def test_c5_spoofed_token_not_seen_by_observer_and_not_used_by_handler(rig: _Rig) -> None:
    rig.stop_full()
    release = rig.occupy("stop_ex")
    message = {"command": "safe_all", "data": {}, _TOKEN: 10_000_000}
    common = rig.common(message)
    assert rig.call("stop", "D") == STOP_OK
    release.set()

    assert common.wait() == [{"success": True, "devices": {"D": True}}]
    _wait_phase(rig.observer, "finished")
    assert len(rig.records) == 1
    token = rig.records[0]["token"]
    assert type(token) is int
    assert token != 10_000_000, "обработчик получил подсунутый номер"
    assert message[_TOKEN] == 10_000_000  # вызывающий свой словарь получил назад как был
    _assert_no_token(rig.observer)


# ---------------------------------------------------------------------------
# Критерий 6: обычная команда
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("with_executor", [False, True])
def test_c6_ordinary_command_unchanged_for_observer(rig: _Rig, with_executor: bool) -> None:
    seen: list[dict] = []

    def handler(message: dict) -> dict:
        seen.append(dict(message))
        return {"success": True, "did": "plain"}

    kwargs: dict[str, Any] = {"executor": "io", "key_from": "device_id"} if with_executor else {}
    assert rig.cm.register_command("plain", handler, expects_full_message=True, metadata={"observe": "full"}, **kwargs)
    message = {"command": "plain", "data": {"device_id": "D"}, "sender": "gui", "extra": 7}
    reply = Reply()
    answer = bounded(lambda: rig.cm.handle_command(message, reply=reply))
    if with_executor:
        assert answer is DEFERRED
        assert reply.wait() == [{"success": True, "did": "plain"}]
    else:
        assert answer == {"success": True, "did": "plain"}
    _wait_phase(rig.observer, "finished")

    assert seen == [{"command": "plain", "data": {"device_id": "D"}, "sender": "gui", "extra": 7}]
    calls = [(p, ctx) for p, ctx in rig.observer.calls if ctx["command"] == "plain"]
    assert [p for p, _ in calls] == ["received", "finished"]
    for _phase, ctx in calls:
        assert sorted(ctx) == _CTX_KEYS
        assert ctx["data"] == {"device_id": "D"} or ctx["data"] == message
    assert message == {"command": "plain", "data": {"device_id": "D"}, "sender": "gui", "extra": 7}
    _assert_no_token(rig.observer)


# ---------------------------------------------------------------------------
# Критерий 7: стоп-команда
# ---------------------------------------------------------------------------


def test_c7_stop_command_observer_never_sees_token(rig: _Rig) -> None:
    rig.stop_full()
    rig.ordinary("status")
    rig.running("status", "D")  # прибор занят: стоп ставит свой повтор
    assert rig.call("stop", "D") == STOP_OK
    rig.release_all()
    rig.drain("io")
    _wait_phase(rig.observer, "finished", count=2)  # стоп и его повтор

    stop_calls = [(p, ctx) for p, ctx in rig.observer.calls if ctx["command"] == "stop"]
    assert [(p, ctx["preempt_repeat"]) for p, ctx in stop_calls] == [
        ("received", False),
        ("finished", False),
        ("received", True),
        ("finished", True),
    ]
    _assert_no_token(rig.observer)


def test_c7_stop_with_common_pending_observer_never_sees_token(rig: _Rig) -> None:
    """Стоп принят, пока общая команда ждёт исполнителя: оба наблюдаются, номера нет ни у одной."""
    rig.stop_full()
    release = rig.occupy("stop_ex")
    common = rig.common()
    assert rig.call("stop", "D") == STOP_OK
    release.set()
    assert common.wait() == [{"success": True, "devices": {"D": True}}]
    _wait_phase(rig.observer, "finished", count=2)

    commands = {ctx["command"] for _p, ctx in rig.observer.calls}
    assert {"stop", "safe_all"} <= commands
    _assert_no_token(rig.observer)


def test_scanner_finds_token_at_any_depth() -> None:
    """Сам сторож ловит ключ: верхний уровень, вложенный dict, список, сообщение внутри ``data``."""
    assert _leaks({"command": "x"}) == []
    assert _leaks({_TOKEN: 1}) == ["ctx['_preempt_accept']"]
    assert _leaks({"data": {_TOKEN: 1}}) == ["ctx['data']['_preempt_accept']"]
    assert _leaks({"data": [{"a": 1}, {_TOKEN: 0}]}) == ["ctx['data'][1]['_preempt_accept']"]
    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic
    assert _leaks(cyclic) == []
