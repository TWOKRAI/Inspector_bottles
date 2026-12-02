# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты F1k: потолок на ключ, снятие очереди и служебные записи ``KeyedExecutor``.

Написаны независимым тестером ДО реализации по файлу приёмки F1k (разделы REDS и ACCEPTANCE,
пункты A1-A9, B1-B7, C1-C4); устройство реализации тестеру не показывалось. Только публичный API.
«Обычная» запись - подана без ``sticky``, «служебная» - с ``sticky=<имя>``.

Ожидание до реализации: все десять тестов красные (``TypeError`` на ``max_pending_per_key`` /
``sticky`` или ``AttributeError`` на ``cancel_pending``).

Правила стенда: «принят» = ``submit`` вернул ``True`` и ``reply`` не звался; «исполняется» = тест
дождался события из ``action`` и держит ``action`` на втором событии; «провод» - список, в который
пишут ``action``. Каждый вызов публичного метода - в daemon-потоке с дедлайном ``join``; каждое
ожидание со сроком; блокеры отпускаются и всё закрывается в уборке фикстуры, поэтому красный тест
не вешает прогон.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pydantic
import pytest

from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager, ExecutorSpec
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor

A = frozenset({"A"})
B = frozenset({"B"})
C = frozenset({"C"})
D = frozenset({"D"})
E = frozenset({"E"})
Z = frozenset({"Z"})
AB = frozenset({"A", "B"})

PREEMPTED = {"success": False, "error": "preempted"}
EXECUTOR_BUSY = {"success": False, "error": "executor_busy"}
SYSTEM_STOPPING = {"success": False, "error": "system_stopping"}

WAIT_S = 3.0  # срок ожидания события
CALL_S = 5.0  # срок вызова публичного метода
HOLD_S = 20.0  # предохранитель блокера, если тест его не отпустил

_IDS = itertools.count()


# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------


def bounded(fn: Callable[[], Any], timeout: float = CALL_S) -> Any:
    """Выполнить ``fn`` в daemon-потоке; не уложилась в срок - провал теста, а не зависание."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 - пробрасываем в поток теста
            box["exc"] = exc

    thread = threading.Thread(target=target, name="f1k-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с (зависание)"
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


class Reply:
    """Приёмник ``reply``: помнит все вызовы; по заказу бросает исключение после записи."""

    def __init__(self, raises: Exception | None = None) -> None:
        self._lock = threading.Lock()
        self._payloads: list[Any] = []
        self._called = threading.Event()
        self._raises = raises

    def __call__(self, payload: Any) -> None:
        with self._lock:
            self._payloads.append(payload)
        self._called.set()
        if self._raises is not None:
            raise self._raises

    def wait(self, timeout: float = WAIT_S) -> bool:
        return self._called.wait(timeout)

    def got(self) -> list[Any]:
        with self._lock:
            return list(self._payloads)


class Blocker:
    """Действие, которое сообщает о старте и держится до ``release``; метку пишет в провод ПОСЛЕ него."""

    def __init__(self, wire: list[str] | None = None, mark: str = "") -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self._wire = wire
        self._mark = mark

    def __call__(self) -> str:
        self.started.set()
        released = self.release.wait(HOLD_S)
        if self._wire is not None:
            self._wire.append(self._mark)
        return "released" if released else "hold-timeout"


def noop() -> str:
    return "noop"


def writes(wire: list[str], mark: str) -> Callable[[], str]:
    """Действие, пишущее ``mark`` в провод; возвращает ту же метку (это «итог» для ``reply``)."""

    def action() -> str:
        wire.append(mark)
        return mark

    return action


def submit(ex: Any, action: Callable[[], Any], key: frozenset[str] | None, reply: Reply, **kwargs: Any) -> bool:
    return bounded(lambda: ex.submit(action, key, reply, **kwargs))


def accepted(ex: Any, action: Callable[[], Any], key: frozenset[str] | None, **kwargs: Any) -> Reply:
    """Подача «принята»: ``True`` и ``reply`` не звался. Звать, пока запись заведомо не может исполниться."""
    reply = Reply()
    assert submit(ex, action, key, reply, **kwargs) is True, f"подача на {key} {kwargs} не принята: {reply.got()}"
    assert reply.got() == []
    return reply


def refused(
    ex: Any, action: Callable[[], Any], key: frozenset[str] | None, expected: dict[str, Any], **kwargs: Any
) -> None:
    """Подача отклонена: ``False`` и ровно один ``reply`` с ожидаемым отказом."""
    reply = Reply()
    assert submit(ex, action, key, reply, **kwargs) is False, f"подача на {key} {kwargs} не отклонена"
    assert reply.got() == [expected]


def cancel(ex: Any, key: frozenset[str] | None) -> tuple[int, bool]:
    """``cancel_pending`` со сроком; тип результата - ``tuple[int, bool]`` (``1 == True`` не проходит)."""
    result = bounded(lambda: ex.cancel_pending(key))
    assert isinstance(result, tuple) and len(result) == 2, f"ожидался кортеж из двух, получено {result!r}"
    assert type(result[0]) is int and type(result[1]) is bool, f"ожидались (int, bool), получено {result!r}"
    return result


def close_and_join(ex: Any) -> None:
    """Барьер: после ``True`` рабочие вышли, новых вызовов ``action`` / ``reply`` не будет."""
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True


class Stand:
    """Исполнители на настоящем ``WorkerManager`` (свой на каждый) и общая уборка."""

    def __init__(self) -> None:
        self._gates: list[threading.Event] = []
        self._executors: list[Any] = []
        self._managers: list[ExecutorManager] = []
        self._worker_managers: list[WorkerManager] = []

    def worker_manager(self) -> WorkerManager:
        wm = WorkerManager(manager_name=f"f1k{next(_IDS)}", process=None)
        assert bounded(wm.initialize) is True
        self._worker_managers.append(wm)
        return wm

    def executor(self, **kwargs: Any) -> Any:
        wm = self.worker_manager()
        ex = bounded(lambda: KeyedExecutor("f1k", worker_manager=wm, **kwargs))
        self._executors.append(ex)
        return ex

    def manager(self) -> ExecutorManager:
        manager = ExecutorManager("f1k_executors", worker_manager=self.worker_manager())
        self._managers.append(manager)
        assert bounded(manager.initialize) is True
        return manager

    def blocker(self, wire: list[str] | None = None, mark: str = "") -> Blocker:
        blocker = Blocker(wire, mark)
        self._gates.append(blocker.release)
        return blocker

    def running(self, ex: Any, key: frozenset[str] | None, wire: list[str] | None = None, mark: str = "") -> Blocker:
        """Подать блокер и дождаться, что рабочий его исполняет."""
        blocker = self.blocker(wire, mark)
        assert submit(ex, blocker, key, Reply()) is True
        assert blocker.started.wait(WAIT_S), f"блокер на {key} не взят рабочим"
        return blocker

    def close(self) -> None:
        for gate in self._gates:
            gate.set()
        steps: list[Callable[[], Any]] = [manager.shutdown for manager in self._managers]
        steps += [lambda ex=ex: ex.shutdown(time.monotonic() + WAIT_S) for ex in self._executors]
        steps += [wm.shutdown for wm in self._worker_managers]
        failures: list[str] = []
        for step in steps:  # сбой одного шага не оставляет остальных незакрытыми
            try:
                bounded(step, 10.0)
            except BaseException as exc:  # noqa: BLE001 - все сбои уборки докладываются ниже
                failures.append(f"{type(exc).__name__}: {exc}")
        assert not failures, f"уборка стенда: {failures}"


@pytest.fixture
def stand() -> Iterator[Stand]:
    env = Stand()
    try:
        yield env
    finally:
        env.close()


# ---------------------------------------------------------------------------
# A. Потолок и снятие
# ---------------------------------------------------------------------------


def test_per_key_cap_refuses_only_that_key(stand: Stand) -> None:
    """A1: потолок 3 на ключ отказывает только этому ключу и освобождается после исполнения."""
    ex = stand.executor(max_workers=1, max_pending=64, max_pending_per_key=3)
    wire: list[str] = []

    blocker = stand.running(ex, A)
    waiting = [accepted(ex, writes(wire, mark), A) for mark in ("a1", "a2", "a3")]
    refused(ex, writes(wire, "a4"), A, EXECUTOR_BUSY)
    waiting.append(accepted(ex, writes(wire, "b"), B))

    blocker.release.set()
    assert all(reply.wait() for reply in waiting)
    assert sorted(wire) == ["a1", "a2", "a3", "b"]

    # всё исполнено - счётчик ключа вернулся к нулю: снова блокер и три принятых, четвёртая - отказ
    stand.running(ex, A)
    for _ in range(3):
        accepted(ex, noop, A)
    refused(ex, noop, A, EXECUTOR_BUSY)


def test_cancel_removes_key_only(stand: Stand) -> None:
    """A2 (возврат и «следующая принята»), A3, A4: снимаются только записи, пересекающиеся с ключом."""
    # A2
    ex = stand.executor(max_workers=1, max_pending=64, max_pending_per_key=3)
    wire: list[str] = []
    blocker = stand.running(ex, A)
    for mark in ("a1", "a2", "a3"):
        accepted(ex, writes(wire, mark), A)
    other = accepted(ex, writes(wire, "b"), B)

    assert cancel(ex, A) == (3, True)
    assert other.got() == []
    following = accepted(ex, writes(wire, "next"), A)

    blocker.release.set()
    assert other.wait()
    assert following.wait()
    assert sorted(wire) == ["b", "next"]

    # A3: исполняется только B
    only_b = stand.executor(max_workers=2)
    stand.running(only_b, B)
    assert cancel(only_b, A) == (0, False)

    # A4: запись {A,B} занимает потолок обоих ключей и снимается по любому из них
    multi = stand.executor(max_workers=1, max_pending_per_key=1)
    stand.running(multi, Z)
    accepted(multi, noop, AB)
    refused(multi, noop, B, EXECUTOR_BUSY)
    accepted(multi, noop, C)
    assert cancel(multi, A) == (1, False)
    accepted(multi, noop, B)


def test_cancel_replies_once_preempted(stand: Stand) -> None:
    """A2 (ответы по разу, действия снятых не вызваны), A8 (бросающий ``reply`` не мешает соседу)."""
    # A2
    ex = stand.executor(max_workers=1, max_pending=64, max_pending_per_key=3)
    wire: list[str] = []
    blocker = stand.running(ex, A)
    cancelled = [accepted(ex, writes(wire, mark), A) for mark in ("a1", "a2", "a3")]
    other = accepted(ex, writes(wire, "b"), B)

    cancel(ex, A)
    # к возврату cancel_pending все три ответа уже доставлены
    assert [reply.got() for reply in cancelled] == [[PREEMPTED], [PREEMPTED], [PREEMPTED]]

    blocker.release.set()
    assert other.wait()
    close_and_join(ex)
    assert wire == ["b"]
    assert [reply.got() for reply in cancelled] == [[PREEMPTED], [PREEMPTED], [PREEMPTED]]

    # A8
    noisy = stand.executor(max_workers=1)
    stand.running(noisy, A)
    first = Reply(raises=RuntimeError("reply упал"))
    assert submit(noisy, noop, A, first) is True
    assert first.got() == []
    second = accepted(noisy, noop, A)

    assert cancel(noisy, A) == (2, True)  # исключение из reply наружу не вышло (bounded пробросил бы)
    assert second.got() == [PREEMPTED]
    assert first.got() == [PREEMPTED]


def test_none_key_and_cancel_all(stand: Stand) -> None:
    """A5, A6, A7, A9: запись ``key=None`` и ``cancel_pending(None)``."""
    # A6: пусто
    empty = stand.executor(max_workers=1)
    assert cancel(empty, A) == (0, False)
    assert cancel(empty, None) == (0, False)

    # A5: ждущая key=None снимается только cancel_pending(None)
    ex = stand.executor(max_workers=2)
    stand.running(ex, B)
    x_reply = accepted(ex, noop, None)
    assert cancel(ex, A) == (0, False)
    assert x_reply.got() == []
    assert cancel(ex, None) == (1, True)
    assert x_reply.got() == [PREEMPTED]

    # A5: потолок на ключ не действует на key=None
    capped = stand.executor(max_workers=1, max_pending_per_key=1)
    stand.running(capped, B)
    accepted(capped, noop, None)
    accepted(capped, noop, None)

    # A7: снять всё - только обычные, служебная остаётся
    mixed = stand.executor(max_workers=1)
    stand.running(mixed, A)
    ordinary = [accepted(mixed, noop, A), accepted(mixed, noop, B)]
    service = accepted(mixed, noop, A, sticky="s")
    assert cancel(mixed, None) == (2, True)
    assert [reply.got() for reply in ordinary] == [[PREEMPTED], [PREEMPTED]]
    assert service.got() == []
    assert cancel(mixed, None) == (0, True)

    # A9: исполняющаяся key=None занимает любой ключ
    global_op = stand.executor(max_workers=2)
    stand.running(global_op, None)
    assert cancel(global_op, A) == (0, True)


# ---------------------------------------------------------------------------
# B. Служебная запись
# ---------------------------------------------------------------------------


def test_sticky_over_ceilings(stand: Stand) -> None:
    """B1, B2: служебная принимается сверх ``max_pending`` и сверх потолка ключа; в потолке ключа учитывается.

    Учёт служебной в общем ``max_pending`` здесь НЕ проверяется: в B1 очередь полна и без неё.
    """
    # B1
    ex = stand.executor(max_workers=2, max_pending=2)
    wire: list[str] = []
    run = stand.running(ex, A, wire, "run:A")
    slow = stand.running(ex, B)
    accepted(ex, noop, B)
    accepted(ex, noop, B)

    assert cancel(ex, A) == (0, True)
    wire.append("stop:A")  # прямой стоп мимо очереди пишет сам тест
    refused(ex, writes(wire, "stop:A"), A, EXECUTOR_BUSY)
    stop = accepted(ex, writes(wire, "stop:A"), A, sticky="stop")
    refused(ex, writes(wire, "late:A"), A, EXECUTOR_BUSY)

    run.release.set()
    slow.release.set()
    assert stop.wait()
    close_and_join(ex)
    assert wire == ["stop:A", "run:A", "stop:A"]

    # B2
    capped = stand.executor(max_workers=1, max_pending_per_key=1)
    stand.running(capped, A)
    first = accepted(capped, noop, A, sticky="s1")
    refused(capped, noop, A, EXECUTOR_BUSY)
    accepted(capped, noop, A, sticky="s2")
    assert first.got() == []


def test_sticky_survives_cancel(stand: Stand) -> None:
    """B3, B4, B5: служебную не снимает ``cancel_pending`` - ни по ключу, ни «всё»."""
    # B3
    ex = stand.executor(max_workers=4)
    wire: list[str] = []
    run = stand.running(ex, A, wire, "run")
    assert cancel(ex, A) == (0, True)
    stop = accepted(ex, writes(wire, "stop"), A, sticky="stop:stop")
    assert cancel(ex, None) == (0, True)
    assert stop.got() == []
    run.release.set()
    assert stop.wait()
    close_and_join(ex)
    assert wire == ["run", "stop"]
    assert stop.got() == ["stop"]

    # B4: две служебные с разными именами - обе, в порядке подачи
    two = stand.executor()
    two_wire: list[str] = []
    move = stand.running(two, D, two_wire, "move")
    s1 = accepted(two, writes(two_wire, "stop"), D, sticky="s1")
    s2 = accepted(two, writes(two_wire, "clear_queue"), D, sticky="s2")
    assert cancel(two, D) == (0, True)
    move.release.set()
    assert s1.wait()
    assert s2.wait()
    close_and_join(two)
    assert two_wire == ["move", "stop", "clear_queue"]

    # B5: служебная key=None
    glob = stand.executor()
    glob_wire: list[str] = []
    busy = stand.running(glob, D)
    service = accepted(glob, writes(glob_wire, "service"), None, sticky="s")
    assert cancel(glob, A) == (0, False)
    assert cancel(glob, None) == (0, True)
    assert service.got() == []
    busy.release.set()

    deadline = time.monotonic() + 2.0
    state = cancel(glob, None)
    while state != (0, False) and time.monotonic() < deadline:
        threading.Event().wait(0.01)  # опрос со сроком
        state = cancel(glob, None)
    assert state == (0, False)
    # «не снята» = исполнена, а не молча выброшена
    assert service.wait()
    assert service.got() == ["service"]
    assert glob_wire == ["service"]


def test_sticky_replaces_same_name(stand: Stand) -> None:
    """B6: новая служебная заменяет ждущую с тем же именем на том же ключе, на другом ключе - нет."""
    ex = stand.executor()
    wire: list[str] = []
    other_wire: list[str] = []
    move = stand.running(ex, D, wire, "move")
    old_a = accepted(ex, writes(wire, "a1"), D, sticky="a")
    b = accepted(ex, writes(wire, "b1"), D, sticky="b")
    new_a = accepted(ex, writes(wire, "a2"), D, sticky="a")
    assert old_a.wait(), "заменённая служебная не получила ответа"
    assert old_a.got() == [PREEMPTED]

    # то же имя на ключе E (свободный рабочий может взять сразу, поэтому проверяем только True)
    on_e = Reply()
    assert submit(ex, writes(other_wire, "e"), E, on_e, sticky="a") is True
    assert b.got() == []
    assert new_a.got() == []

    move.release.set()
    assert b.wait()
    assert new_a.wait()
    assert on_e.wait()
    close_and_join(ex)
    assert wire == ["move", "b1", "a2"]
    assert old_a.got() == [PREEMPTED]
    assert b.got() == ["b1"]
    assert new_a.got() == ["a2"]
    assert on_e.got() == ["e"]


def test_busy_counts_waiting_sticky(stand: Stand) -> None:
    """B7: ждущая служебная делает свой ключ занятым, даже когда на нём ничего не исполняется."""
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    move = stand.running(ex, D, wire, "move")
    slow_b = stand.blocker()
    accepted(ex, slow_b, B)
    park = accepted(ex, writes(wire, "park"), D, sticky="p")

    move.release.set()
    assert slow_b.started.wait(WAIT_S), "slowB не взята после освобождения move"

    assert cancel(ex, D) == (0, True)
    assert cancel(ex, C) == (0, False)
    assert cancel(ex, None) == (0, True)

    slow_b.release.set()
    assert park.wait()
    close_and_join(ex)
    assert wire == ["move", "park"]


# ---------------------------------------------------------------------------
# C. Закрытие и конфиг
# ---------------------------------------------------------------------------


def test_close_paths_drop_sticky_and_counters(stand: Stand) -> None:
    """C1, C2: ``should_reject`` снимает и служебную и очищает счётчик; после закрытия служебная не принимается."""
    # C1
    reject = threading.Event()
    ex = stand.executor(max_workers=2, max_pending_per_key=1, should_reject=reject.is_set)
    wire: list[str] = []
    stand.running(ex, A)
    ordinary = accepted(ex, writes(wire, "ordinary"), A)
    service = accepted(ex, writes(wire, "service"), A, sticky="s")

    reject.set()
    deadline = time.monotonic() + 3.0
    assert ordinary.wait(max(0.0, deadline - time.monotonic()))
    assert service.wait(max(0.0, deadline - time.monotonic()))
    assert ordinary.got() == [SYSTEM_STOPPING]
    assert service.got() == [SYSTEM_STOPPING]
    reject.clear()
    accepted(ex, noop, A)
    assert wire == []

    # C2: после request_stop
    stopped = stand.executor(max_workers=1)
    bounded(stopped.request_stop)
    refused(stopped, writes(wire, "after_request_stop"), A, SYSTEM_STOPPING, sticky="s")

    # C2: после shutdown
    shut = stand.executor(max_workers=1)
    close_and_join(shut)
    refused(shut, writes(wire, "after_shutdown"), A, SYSTEM_STOPPING, sticky="s")
    assert wire == []


def test_config_and_describe(stand: Stand) -> None:
    """C3, C4: проверка ``max_pending_per_key``, ключи спецификации в ``describe()`` и действие потолка."""
    # C3
    wm = stand.worker_manager()
    with pytest.raises(ValueError) as info:
        bounded(lambda: KeyedExecutor("f1k_zero", worker_manager=wm, max_pending_per_key=0))
    assert "получено" not in str(info.value)
    with pytest.raises(pydantic.ValidationError):
        ExecutorSpec(max_pending_per_key=0)
    manager = stand.manager()
    with pytest.raises(ValueError):
        bounded(lambda: manager.create("x", {"max_pending_per_key": 0}))

    # C4
    spec = {"max_workers": 1, "max_pending_per_key": 1, "preempt_on_pause": True}
    io = bounded(lambda: manager.create("io", spec))
    bounded(lambda: manager.create("d", {}))
    described = bounded(manager.describe)["executors"]
    assert described["io"]["preempt_on_pause"] is True
    assert described["io"]["max_pending_per_key"] == 1
    assert described["d"]["preempt_on_pause"] is False
    assert described["d"]["max_pending_per_key"] is None

    stand.running(io, A)
    accepted(io, noop, A)
    refused(io, noop, A, EXECUTOR_BUSY)
