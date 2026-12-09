# -*- coding: utf-8 -*-
"""Task F1p-R — слепые приёмочные литералы H1-H6: «приём закрыт» (``hold`` / ``release``) у ``KeyedExecutor``.

Написаны ДО реализации по ``plans/2026-11-30_device-signal-foundation/tasks/F1p-R.md`` (разделы «Контракт»,
«Стенд приёмки», «LITERALS»). Исполнитель эти тесты не правит.

Настоящие ``WorkerManager``, ``KeyedExecutor``, ``ExecutorManager``. Каждый вызов публичного метода — в
daemon-потоке со сроком ``join``; каждое ожидание со сроком; блокеры отпускаются и всё закрывается в уборке.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor

PREEMPTED = {"success": False, "error": "preempted"}
SYSTEM_STOPPING = {"success": False, "error": "system_stopping"}

A = frozenset({"a"})
B = frozenset({"b"})
AB = frozenset({"a", "b"})

WAIT_S = 3.0  # срок ожидания события
CALL_S = 5.0  # срок вызова публичного метода
HOLD_S = 20.0  # предохранитель блокера
QUIET_S = 0.3  # время на лишний ответ / лишний вызов операции


def bounded(fn: Callable[[], Any], timeout: float = CALL_S) -> Any:
    """``fn`` в daemon-потоке; не уложилась в срок — провал, а не зависание. Исключение пробрасывается."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в поток теста
            box["exc"] = exc

    thread = threading.Thread(target=target, name="f1pr-hold-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с (зависание)"
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


class Reply:
    """Приёмник ``reply``: копит все ответы; по заказу пишет метку в общий журнал порядка."""

    def __init__(self, journal: list[str] | None = None, mark: str = "") -> None:
        self.payloads: list[Any] = []
        self._called = threading.Event()
        self._journal = journal
        self._mark = mark

    def __call__(self, payload: Any) -> None:
        self.payloads.append(payload)
        if self._journal is not None:
            self._journal.append(self._mark)
        self._called.set()

    def wait(self) -> Any:
        assert self._called.wait(WAIT_S), "reply не пришёл за отведённое время"
        return self.payloads[0]


class Op:
    """Операция-счётчик: пишет метку в журнал и возвращает её."""

    def __init__(self, mark: str = "op", journal: list[str] | None = None) -> None:
        self.mark = mark
        self.calls = 0
        self.journal = journal

    def __call__(self) -> str:
        self.calls += 1
        if self.journal is not None:
            self.journal.append(self.mark)
        return self.mark


class Blocker(Op):
    """Операция, которая сообщает о старте и держится до ``release``; метку пишет ПОСЛЕ удержания."""

    def __init__(self, mark: str = "current", journal: list[str] | None = None) -> None:
        super().__init__(mark, journal)
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self) -> str:
        self.started.set()
        self.release.wait(HOLD_S)
        return super().__call__()


class Stand:
    def __init__(self) -> None:
        self.wm = WorkerManager("f1pr-hold-wm")
        self.wm.initialize()
        self.registry = ExecutorManager("f1pr-hold-executors", worker_manager=self.wm)
        self.registry.initialize()
        self.direct: list[KeyedExecutor] = []
        self.blockers: list[Blocker] = []

    def executor(self, name: str, **kwargs: Any) -> KeyedExecutor:
        executor = KeyedExecutor(name, worker_manager=self.wm, **kwargs)
        self.direct.append(executor)
        return executor

    def blocker(self, mark: str = "current", journal: list[str] | None = None) -> Blocker:
        blocker = Blocker(mark, journal)
        self.blockers.append(blocker)
        return blocker

    def close(self) -> None:
        for blocker in self.blockers:
            blocker.release.set()
        errors: list[str] = []
        steps: list[Callable[[], Any]] = [lambda e=e: e.shutdown(time.monotonic() + 3.0) for e in self.direct]
        steps += [self.registry.shutdown, self.wm.shutdown]
        for step in steps:
            try:
                bounded(step, 10.0)
            except BaseException as exc:  # noqa: BLE001 — один сбой уборки не отменяет остальные шаги
                errors.append(f"{type(exc).__name__}: {exc}")
        assert not errors, f"уборка стенда: {errors}"


@pytest.fixture
def stand() -> Iterator[Stand]:
    s = Stand()
    try:
        yield s
    finally:
        s.close()


def submit(ex: Any, action: Callable[[], Any], key: frozenset[str] | None, reply: Reply, **kwargs: Any) -> bool:
    return bounded(lambda: ex.submit(action, key, reply, **kwargs))


def start(ex: Any, blocker: Blocker, key: frozenset[str]) -> Reply:
    """Подать блокер и дождаться, что он исполняется."""
    reply = Reply()
    assert submit(ex, blocker, key, reply) is True
    assert blocker.started.wait(WAIT_S), f"стенд: операция не начата: {reply.payloads}"
    return reply


def test_h1_hold_refuses_ordinary_submit_and_release_accepts_again(stand: Stand) -> None:
    ex = stand.executor("h1")
    assert bounded(ex.hold) == (0, False)

    refused_op, refused_reply = Op("refused"), Reply()
    assert submit(ex, refused_op, A, refused_reply) is False
    assert refused_reply.payloads == [PREEMPTED]

    bounded(ex.release)
    accepted_op, accepted_reply = Op("accepted"), Reply()
    submit(ex, accepted_op, A, accepted_reply)
    assert accepted_reply.wait() == "accepted"
    time.sleep(QUIET_S)
    assert accepted_op.calls == 1
    assert accepted_reply.payloads == ["accepted"]
    assert refused_op.calls == 0
    assert refused_reply.payloads == [PREEMPTED]


def test_h2_hold_drops_waiting_in_submit_order_and_reports_busy(stand: Stand) -> None:
    ex = stand.executor("h2", max_workers=1)
    journal: list[str] = []
    current = stand.blocker("current")
    current_reply = start(ex, current, A)
    second, third = Op("second"), Op("third")
    second_reply, third_reply = Reply(journal, "second"), Reply(journal, "third")
    assert submit(ex, second, A, second_reply) is True
    assert submit(ex, third, B, third_reply) is True
    assert second_reply.payloads == [] and third_reply.payloads == []

    assert bounded(ex.hold) == (2, True)
    assert second_reply.payloads == [PREEMPTED]
    assert third_reply.payloads == [PREEMPTED]
    assert journal == ["second", "third"]
    assert current_reply.payloads == []

    current.release.set()
    assert current_reply.wait() == "current"
    time.sleep(QUIET_S)
    assert current_reply.payloads == ["current"]
    assert second_reply.payloads == [PREEMPTED]
    assert third_reply.payloads == [PREEMPTED]
    assert second.calls == 0
    assert third.calls == 0


def test_h3_sticky_is_accepted_while_held_and_runs_after_current(stand: Stand) -> None:
    ex = stand.executor("h3")
    journal: list[str] = []
    current = stand.blocker("current", journal)
    start(ex, current, A)
    bounded(ex.hold)

    sticky, sticky_reply = Op("sticky", journal), Reply()
    assert submit(ex, sticky, A, sticky_reply, sticky="stop:x") is True
    time.sleep(QUIET_S)
    assert sticky.calls == 0, "служебная исполнена до конца текущей"
    assert sticky_reply.payloads == []

    current.release.set()
    assert sticky_reply.wait() == "sticky"
    assert journal == ["current", "sticky"]
    assert sticky_reply.payloads == ["sticky"]


def test_h4_nested_submit_runs_in_place_while_held(stand: Stand) -> None:
    ex = stand.executor("h4")
    go = stand.blocker("gate")
    nested, nested_reply = Op("nested"), Reply()
    seen: dict[str, Any] = {}

    def parent() -> str:
        go()
        seen["returned"] = ex.submit(nested, A, nested_reply)
        seen["calls_at_return"] = nested.calls
        seen["replies_at_return"] = list(nested_reply.payloads)
        return "parent"

    parent_reply = Reply()
    assert submit(ex, parent, AB, parent_reply) is True
    assert go.started.wait(WAIT_S), "стенд: родитель не начат"
    bounded(ex.hold)
    go.release.set()

    assert parent_reply.wait() == "parent"
    assert seen == {"returned": False, "calls_at_return": 1, "replies_at_return": ["nested"]}
    assert nested_reply.payloads == ["nested"]


def test_h5_hold_and_release_are_idempotent_and_visible_in_describe(stand: Stand) -> None:
    ex = stand.registry.create("h5", {"max_workers": 1})

    def held() -> Any:
        return stand.registry.describe()["executors"]["h5"]["held"]

    bounded(ex.hold)
    assert held() is True
    assert ex.held is True
    bounded(ex.hold)
    assert held() is True
    bounded(ex.release)
    assert held() is False
    assert ex.held is False
    bounded(ex.release)
    assert held() is False


def test_h6_system_stopping_is_checked_before_the_hold_flag(stand: Stand) -> None:
    # (а) закрытый исполнитель
    closed = stand.executor("h6a")
    bounded(closed.hold)
    bounded(closed.request_stop)
    closed_op, closed_reply = Op("closed"), Reply()
    assert submit(closed, closed_op, A, closed_reply) is False
    assert closed_reply.payloads == [SYSTEM_STOPPING]

    # (б) should_reject() истинно
    rejecting = stand.executor("h6b", should_reject=lambda: True)
    bounded(rejecting.hold)
    rejected_op, rejected_reply = Op("rejected"), Reply()
    assert submit(rejecting, rejected_op, A, rejected_reply) is False
    assert rejected_reply.payloads == [SYSTEM_STOPPING]

    time.sleep(QUIET_S)
    assert closed_reply.payloads == [SYSTEM_STOPPING]
    assert rejected_reply.payloads == [SYSTEM_STOPPING]
    assert closed_op.calls == 0
    assert rejected_op.calls == 0
