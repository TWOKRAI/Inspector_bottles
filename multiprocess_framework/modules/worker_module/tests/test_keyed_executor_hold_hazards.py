# -*- coding: utf-8 -*-
"""Хазард-тесты автора F1p-R: ``KeyedExecutor.hold`` против одновременной подачи (находка N2 проверки задания).

Контракт (``tasks/F1p-R.md``, «Контракт»): флаг «приём закрыт» читается под замком исполнителя в том же захвате,
в котором запись встаёт в очередь или берёт ключ на месте (``inline_if_idle``). После возврата ``hold()`` обычная
не вложенная запись, не попавшая в очередь до него, в очередь не встаёт и на месте не исполняется.

Литералы H1-H6 эту гонку не ловят. Здесь окно гонки открыто детерминированно: подкласс исполнителя держит флаг в
свойстве ``_held``; первое чтение флага на потоке подачи запускает ``hold()`` в другом потоке и ждёт его
``QUIET_S``. Флаг читается под замком — ``hold()`` ждёт замка и снимает запись уже после постановки (или видит
её исполняемой). Флаг читается вне замка или в отдельном захвате — ``hold()`` успевает вернуться, и запись
исполняется после него: тест красный.

Каждый вызов, который может зависнуть, — в daemon-потоке со сроком ``join``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor

PREEMPTED = {"success": False, "error": "preempted"}
A = frozenset({"a"})
WAIT_S = 3.0
CALL_S = 5.0
HOLD_S = 20.0
QUIET_S = 0.3


def bounded(fn: Callable[[], Any], timeout: float = CALL_S) -> Any:
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в поток теста
            box["exc"] = exc

    thread = threading.Thread(target=target, name="f1pr-hz-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с (зависание)"
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


class Reply:
    def __init__(self) -> None:
        self.payloads: list[Any] = []
        self.called = threading.Event()

    def __call__(self, payload: Any) -> None:
        self.payloads.append(payload)
        self.called.set()


class Blocker:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        self.started.set()
        self.release.wait(HOLD_S)
        return "blocker"


class Op:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return "op"


class RacingExecutor(KeyedExecutor):
    """Флаг «приём закрыт» — в свойстве: первое чтение на взведённом потоке запускает ``hold()`` параллельно."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._flag = False
        self.armed_thread: int | None = None
        self.hold_result: Any = None
        self.hold_returned_during_read: bool | None = None
        self.hold_thread: threading.Thread | None = None
        super().__init__(*args, **kwargs)

    @property
    def _held(self) -> bool:  # type: ignore[override]
        if self.armed_thread is not None and threading.get_ident() == self.armed_thread:
            self.armed_thread = None
            value = self._flag

            def run_hold() -> None:
                self.hold_result = self.hold()

            self.hold_thread = threading.Thread(target=run_hold, name="f1pr-hz-hold", daemon=True)
            self.hold_thread.start()
            self.hold_thread.join(QUIET_S)
            self.hold_returned_during_read = not self.hold_thread.is_alive()
            return value
        return self._flag

    @_held.setter
    def _held(self, value: bool) -> None:
        self._flag = value


class Stand:
    def __init__(self) -> None:
        self.wm = WorkerManager("f1pr-hz-wm")
        self.wm.initialize()
        self.executors: list[KeyedExecutor] = []
        self.blockers: list[Blocker] = []

    def racing(self, name: str, **kwargs: Any) -> RacingExecutor:
        ex = RacingExecutor(name, worker_manager=self.wm, **kwargs)
        self.executors.append(ex)
        return ex

    def plain(self, name: str, **kwargs: Any) -> KeyedExecutor:
        ex = KeyedExecutor(name, worker_manager=self.wm, **kwargs)
        self.executors.append(ex)
        return ex

    def blocker(self) -> Blocker:
        b = Blocker()
        self.blockers.append(b)
        return b

    def close(self) -> None:
        for b in self.blockers:
            b.release.set()
        for ex in self.executors:
            bounded(lambda ex=ex: ex.shutdown(time.monotonic() + 3.0), 10.0)
        bounded(self.wm.shutdown, 10.0)


@pytest.fixture
def stand() -> Iterator[Stand]:
    s = Stand()
    try:
        yield s
    finally:
        s.close()


def _submit_armed(ex: RacingExecutor, action: Callable[[], Any], reply: Reply, **kwargs: Any) -> bool:
    def call() -> bool:
        ex.armed_thread = threading.get_ident()
        return ex.submit(action, A, reply, **kwargs)

    returned = bounded(call)
    assert ex.hold_thread is not None, "стенд: чтение флага в submit не перехвачено"
    ex.hold_thread.join(CALL_S)
    assert not ex.hold_thread.is_alive(), "hold() не вернулся"
    return returned


def test_hold_racing_a_queued_submit_never_lets_it_run(stand: Stand) -> None:
    """Подача в очередь (ключ занят) и ``hold()`` в окне чтения флага: запись снята, не исполнена."""
    ex = stand.racing("hz-queue", max_workers=1)
    current = stand.blocker()
    assert bounded(lambda: ex.submit(current, A, Reply())) is True
    assert current.started.wait(WAIT_S)

    op, reply = Op(), Reply()
    _submit_armed(ex, op, reply)
    assert ex.hold_returned_during_read is False, "hold() вернулся, пока submit читал флаг: флаг читается вне замка"
    assert ex.hold_result == (1, True), f"hold() не снял запись, поставленную в том же захвате: {ex.hold_result}"

    current.release.set()
    time.sleep(QUIET_S)
    assert op.calls == 0, "запись встала в очередь после возврата hold() и исполнилась"
    assert reply.payloads == [PREEMPTED]


def test_hold_racing_an_inline_submit_sees_it_running(stand: Stand) -> None:
    """Подача на месте (``inline_if_idle``) и ``hold()`` в окне чтения флага: ``hold()`` видит её исполняемой."""
    ex = stand.racing("hz-inline", max_workers=1)
    op = stand.blocker()
    reply = Reply()
    worker = threading.Thread(
        target=lambda: _submit_armed(ex, op, reply, inline_if_idle=True), name="f1pr-hz-inline", daemon=True
    )
    worker.start()
    assert op.started.wait(WAIT_S), "стенд: операция на месте не начата"
    deadline = time.monotonic() + WAIT_S
    while ex.hold_result is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ex.hold_returned_during_read is False, "hold() вернулся, пока submit читал флаг: флаг читается вне замка"
    assert ex.hold_result == (0, True), f"hold() не увидел исполняемую на месте запись: {ex.hold_result}"
    op.release.set()
    worker.join(CALL_S)
    assert not worker.is_alive()
    assert reply.payloads == ["blocker"]


def test_reply_of_dropped_op_resubmitting_is_refused_without_deadlock(stand: Stand) -> None:
    """Повторная подача из ``reply`` снятой записи: приём уже закрыт — ``preempted`` сразу, без зависания."""
    ex = stand.plain("hz-resubmit", max_workers=1)
    current = stand.blocker()
    assert bounded(lambda: ex.submit(current, A, Reply())) is True
    assert current.started.wait(WAIT_S)

    retry_op, retry_reply = Op(), Reply()
    seen: dict[str, Any] = {}

    def first_reply(payload: Any) -> None:
        seen["first"] = payload
        seen["retry_returned"] = ex.submit(retry_op, A, retry_reply)

    first_op = Op()
    assert bounded(lambda: ex.submit(first_op, A, first_reply)) is True
    assert bounded(ex.hold) == (1, True)
    assert seen == {"first": PREEMPTED, "retry_returned": False}
    assert retry_reply.payloads == [PREEMPTED]

    current.release.set()
    time.sleep(QUIET_S)
    assert first_op.calls == 0
    assert retry_op.calls == 0


def test_hold_and_release_after_shutdown_do_not_raise(stand: Stand) -> None:
    ex = stand.plain("hz-closed")
    bounded(lambda: ex.shutdown(time.monotonic() + 3.0))
    assert bounded(ex.hold) == (0, False)
    bounded(ex.release)
    assert ex.held is False
