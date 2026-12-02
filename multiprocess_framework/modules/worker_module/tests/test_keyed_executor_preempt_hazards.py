# -*- coding: utf-8 -*-
"""Хазард-тесты автора F1k: ``KeyedExecutor.cancel_pending``, потолок на ключ, служебные записи ``sticky``.

Приёмка A1–C4 — в ``test_keyed_executor_preempt.py`` (слепой тестер). Здесь — то, чего она не держит:

* H1 — ``BaseException`` из ``reply`` внутри ``cancel_pending``: остальные снятые всё равно получают
  ``preempted`` (в порядке подачи, на вызывающем потоке), счётчик ключа поправлен до ответов;
* H2 — «занято» при одной только ждущей служебной (ничего не исполняется): исполнитель без потоков
  (заглушка ``worker_manager``, рабочие не запускаются), иначе ждущая сразу взята рабочим;
* H3 — подача со ``sticky`` изнутри ``action`` того же исполнителя: на месте (ключ ⊆ родителя) — без
  замены по имени; в очередь (ключ вне родителя) — замена ждущей, ответ заменённой до возврата;
* H4 — служебная входит в общий ``max_pending`` (пробел слепого набора, доказан мутацией);
* H5 — ЖДУЩАЯ служебная получает ``system_stopping`` на ``request_stop`` и на ``shutdown`` (пробел
  слепого набора, доказан мутацией);
* H6 — гонка подач / снятий / замен на нескольких потоках: каждый ``reply`` ровно раз, счётчик ключа
  после затишья вернулся к нулю;
* H7 — WARNING потолка на ключ: один на эпизод, без значения ключа;
* H8 — «занято» видит вложенную операцию на месте, чей ключ вне ключа родителя (``serial=True``,
  родитель ``None``); после её выхода — только родитель (ревью р.1 п.1);
* H9 — подача из ``reply`` снятой (``cancel_pending`` и замена служебной из ``action``) — обычная постановка,
  а не повторный вход (ревью р.1 п.5);
* H10 — ``BaseException`` из ``reply`` заменённой служебной выходит из ``submit``, новая запись принята и
  получает свой ответ (ревью р.1 п.3);
* H11 — ``BaseException`` из вложенной операции на месте, пойманная родителем: «занято» вложенной снято
  (ревью р.2);
* H12 — ``BaseException`` из ``reply`` снятой, пойманная в ``action``: поток снова «внутри операции» —
  следующая подача того же ключа исполняется на месте (ревью р.2).

Правила стенда: каждый вызов публичного метода — в daemon-потоке с дедлайном ``join``; любое ожидание
со сроком; ожидаемые значения — литералы; блокеры отпускаются в уборке фикстуры.
"""

from __future__ import annotations

import itertools
import logging
import random
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor

A = frozenset({"A"})
B = frozenset({"B"})
C = frozenset({"C"})
D = frozenset({"D"})
E = frozenset({"E"})
AB = frozenset({"A", "B"})
Q1 = frozenset({"Q1"})
Q2 = frozenset({"Q2"})

PREEMPTED = {"success": False, "error": "preempted"}
EXECUTOR_BUSY = {"success": False, "error": "executor_busy"}
SYSTEM_STOPPING = {"success": False, "error": "system_stopping"}

WAIT_S = 3.0  # срок ожидания события
CALL_S = 5.0  # срок вызова публичного метода
HOLD_S = 20.0  # предохранитель блокера

_IDS = itertools.count()


class _Abort(BaseException):
    """``BaseException`` не из stdlib: pytest её не перехватывает как прерывание прогона."""


# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------


def bounded(fn: Callable[[], Any], timeout: float = CALL_S) -> Any:
    """``fn`` в daemon-потоке; не уложилась в срок — провал, а не зависание. Ident потока — в ``bounded.ident``."""
    box: dict[str, Any] = {}

    def target() -> None:
        box["ident"] = threading.get_ident()
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в поток теста
            box["exc"] = exc

    thread = threading.Thread(target=target, name="f1k-hazard-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с (зависание)"
    bounded.ident = box["ident"]  # type: ignore[attr-defined]
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


class Reply:
    """Приёмник ``reply``: все вызовы, поток вызова; по заказу бросает ПОСЛЕ записи; общий журнал порядка."""

    def __init__(self, label: str = "", raises: BaseException | None = None, journal: list[str] | None = None) -> None:
        self._lock = threading.Lock()
        self._payloads: list[Any] = []
        self.idents: list[int] = []
        self._called = threading.Event()
        self._label = label
        self._raises = raises
        self._journal = journal

    def __call__(self, payload: Any) -> None:
        with self._lock:
            self._payloads.append(payload)
            self.idents.append(threading.get_ident())
            if self._journal is not None:
                self._journal.append(self._label)
        self._called.set()
        if self._raises is not None:
            raise self._raises

    def wait(self, timeout: float = WAIT_S) -> bool:
        return self._called.wait(timeout)

    def got(self) -> list[Any]:
        with self._lock:
            return list(self._payloads)


class Blocker:
    """Сообщает о старте и держится до ``release``."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self) -> str:
        self.started.set()
        self.release.wait(HOLD_S)
        return "released"


def noop() -> str:
    return "noop"


def writes(wire: list[str], mark: str) -> Callable[[], str]:
    def action() -> str:
        wire.append(mark)
        return mark

    return action


class _NoThreadsWorkerManager:
    """Заглушка ``worker_manager``: ``create_worker`` «успешен», поток не стартует — очередь никто не берёт."""

    def create_worker(self, worker_name: str, target: Any, config: Any, auto_start: bool = False) -> bool:
        return True


class Stand:
    def __init__(self) -> None:
        self._gates: list[threading.Event] = []
        self._executors: list[KeyedExecutor] = []
        self._stubbed: list[KeyedExecutor] = []
        self._worker_managers: list[WorkerManager] = []

    def executor(self, **kwargs: Any) -> KeyedExecutor:
        wm = WorkerManager(manager_name=f"f1kh{next(_IDS)}", process=None)
        assert bounded(wm.initialize) is True
        self._worker_managers.append(wm)
        ex = bounded(lambda: KeyedExecutor(f"f1kh{next(_IDS)}", worker_manager=wm, **kwargs))
        self._executors.append(ex)
        return ex

    def threadless(self, **kwargs: Any) -> KeyedExecutor:
        ex = KeyedExecutor(f"f1kn{next(_IDS)}", worker_manager=_NoThreadsWorkerManager(), **kwargs)
        self._stubbed.append(ex)
        return ex

    def blocker(self) -> Blocker:
        blocker = Blocker()
        self._gates.append(blocker.release)
        return blocker

    def running(self, ex: KeyedExecutor, key: frozenset[str] | None) -> Blocker:
        blocker = self.blocker()
        assert bounded(lambda: ex.submit(blocker, key, Reply())) is True
        assert blocker.started.wait(WAIT_S), f"блокер на {key} не взят рабочим"
        return blocker

    def close(self) -> None:
        for gate in self._gates:
            gate.set()
        steps: list[Callable[[], Any]] = [ex.request_stop for ex in self._stubbed]
        steps += [lambda ex=ex: ex.shutdown(time.monotonic() + WAIT_S) for ex in self._executors]
        steps += [wm.shutdown for wm in self._worker_managers]
        failures: list[str] = []
        for step in steps:
            try:
                bounded(step, 10.0)
            except BaseException as exc:  # noqa: BLE001 — все сбои уборки докладываются ниже
                failures.append(f"{type(exc).__name__}: {exc}")
        assert not failures, f"уборка стенда: {failures}"


@pytest.fixture
def stand() -> Iterator[Stand]:
    env = Stand()
    try:
        yield env
    finally:
        env.close()


def accepted(ex: KeyedExecutor, action: Callable[[], Any], key: frozenset[str] | None, **kwargs: Any) -> Reply:
    reply = Reply()
    assert bounded(lambda: ex.submit(action, key, reply, **kwargs)) is True, f"подача на {key} {kwargs} не принята"
    assert reply.got() == []
    return reply


def refused(
    ex: KeyedExecutor, action: Callable[[], Any], key: frozenset[str] | None, expected: dict[str, Any], **kwargs: Any
) -> None:
    reply = Reply()
    assert bounded(lambda: ex.submit(action, key, reply, **kwargs)) is False, f"подача на {key} {kwargs} принята"
    assert reply.got() == [expected]


# ---------------------------------------------------------------------------
# H1. BaseException из reply внутри cancel_pending
# ---------------------------------------------------------------------------


def test_h1_base_exception_in_reply_does_not_starve_other_cancelled(stand: Stand) -> None:
    """Первая снятая бросает ``BaseException`` из ``reply``: вторая и третья всё равно получают ``preempted``
    (в порядке подачи, на вызывающем потоке), исключение выходит ПОСЛЕ них; счётчик ключа поправлен."""
    ex = stand.executor(max_workers=1, max_pending_per_key=3)
    wire: list[str] = []
    journal: list[str] = []
    blocker = stand.running(ex, A)

    first = Reply("c1", raises=_Abort("reply прерван"), journal=journal)
    second = Reply("c2", journal=journal)
    third = Reply("c3", journal=journal)
    for mark, reply in (("c1", first), ("c2", second), ("c3", third)):
        assert bounded(lambda mark=mark, reply=reply: ex.submit(writes(wire, mark), A, reply)) is True

    with pytest.raises(_Abort):
        bounded(lambda: ex.cancel_pending(A))
    caller = bounded.ident  # type: ignore[attr-defined]

    assert first.got() == [PREEMPTED]
    assert second.got() == [PREEMPTED]
    assert third.got() == [PREEMPTED]
    assert journal == ["c1", "c2", "c3"]
    assert first.idents == second.idents == third.idents == [caller]

    # счётчик ключа исправлен под локом ДО ответов: снова три принятых, четвёртая — отказ
    fresh = [accepted(ex, writes(wire, mark), A) for mark in ("n1", "n2", "n3")]
    refused(ex, noop, A, EXECUTOR_BUSY)

    blocker.release.set()
    assert all(reply.wait() for reply in fresh)
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert wire == ["n1", "n2", "n3"]  # действия снятых не вызваны
    assert first.got() == [PREEMPTED]  # и ответ ровно один


# ---------------------------------------------------------------------------
# H2. «Занято» при одной только ждущей служебной
# ---------------------------------------------------------------------------


def test_h2_busy_with_only_waiting_sticky_nothing_running(stand: Stand) -> None:
    """Ничего не исполняется (рабочих нет); ждут служебные ``key=None`` и на D: «занято» — только от них."""
    ex = stand.threadless(max_workers=1)

    assert bounded(lambda: ex.cancel_pending(None)) == (0, False)

    accepted(ex, noop, None, sticky="g")
    assert bounded(lambda: ex.cancel_pending(A)) == (0, False)  # служебная key=None ключ не занимает
    assert bounded(lambda: ex.cancel_pending(None)) == (0, True)

    on_d = accepted(ex, noop, D, sticky="s")
    assert bounded(lambda: ex.cancel_pending(D)) == (0, True)
    assert bounded(lambda: ex.cancel_pending(C)) == (0, False)
    assert bounded(lambda: ex.cancel_pending(frozenset({"C", "D"}))) == (0, True)

    ordinary = accepted(ex, noop, C)
    assert bounded(lambda: ex.cancel_pending(None)) == (1, True)
    assert ordinary.got() == [PREEMPTED]
    assert on_d.got() == []

    # закрытие снимает служебные; после него cancel_pending не бросает и ничего не снимает
    bounded(ex.request_stop)
    assert on_d.got() == [SYSTEM_STOPPING]
    assert bounded(lambda: ex.cancel_pending(None)) == (0, False)
    assert bounded(lambda: ex.cancel_pending(D)) == (0, False)


# ---------------------------------------------------------------------------
# H3. Подача со sticky изнутри action того же исполнителя
# ---------------------------------------------------------------------------


def test_h3a_sticky_reentry_never_in_place(stand: Stand) -> None:
    """F1c Д7 (меняет F1k Д6): ключ ⊆ ключа родителя, но служебная НЕ исполняется на месте — встаёт в очередь
    за родителем (``True``), ждущая с тем же именем и равным ключом получает ``preempted`` до возврата."""
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    out: dict[str, Any] = {}
    started = threading.Event()
    release = stand.blocker().release
    waiting = Reply()
    nested = Reply()

    def parent() -> str:
        started.set()
        release.wait(HOLD_S)
        out["ret"] = ex.submit(writes(wire, "nested"), D, nested, sticky="s")
        out["nested"] = nested.got()
        out["waiting_at_return"] = waiting.got()
        wire.append("P")
        return "P"

    parent_reply = Reply()
    assert bounded(lambda: ex.submit(parent, D, parent_reply)) is True
    assert started.wait(WAIT_S)
    assert bounded(lambda: ex.submit(writes(wire, "s-wait"), D, waiting, sticky="s")) is True

    release.set()
    assert nested.wait()
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert out == {"ret": True, "nested": [], "waiting_at_return": [PREEMPTED]}
    assert wire == ["P", "nested"]
    assert nested.got() == ["nested"]
    assert waiting.got() == [PREEMPTED]
    assert parent_reply.got() == ["P"]


def test_h3b_sticky_reentry_queued_replaces_before_return(stand: Stand) -> None:
    """Ключ вне родителя: служебная встаёт в очередь из ``action``; ждущая с тем же именем и равным ключом
    получает ``preempted`` на потоке рабочего до возврата ``submit``; новая — в хвост (после ``u``)."""
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    out: dict[str, Any] = {}
    started = threading.Event()
    release = stand.blocker().release
    old = Reply()
    new = Reply()

    def parent() -> str:
        started.set()
        release.wait(HOLD_S)
        out["ret"] = ex.submit(writes(wire, "s-new"), E, new, sticky="s")
        out["old_at_return"] = old.got()
        out["thread"] = threading.get_ident()
        wire.append("P")
        return "P"

    assert bounded(lambda: ex.submit(parent, D, Reply())) is True
    assert started.wait(WAIT_S)
    assert bounded(lambda: ex.submit(writes(wire, "s-old"), E, old, sticky="s")) is True
    u = accepted(ex, writes(wire, "u"), E, sticky="u")

    release.set()
    assert new.wait()
    assert u.wait()
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert out["ret"] is True
    assert out["old_at_return"] == [PREEMPTED]
    assert old.idents == [out["thread"]]
    assert wire == ["P", "u", "s-new"]
    assert old.got() == [PREEMPTED]
    assert u.got() == ["u"]
    assert new.got() == ["s-new"]


# ---------------------------------------------------------------------------
# H4. Служебная входит в общий max_pending
# ---------------------------------------------------------------------------


def test_h4_sticky_counts_in_general_max_pending(stand: Stand) -> None:
    """``max_pending=1``: ждёт только служебная — обычная подача (любой ключ, и ``None``) -> ``executor_busy``;
    вторая служебная принята сверх потолка."""
    ex = stand.executor(max_workers=1, max_pending=1)
    wire: list[str] = []
    blocker = stand.running(ex, A)

    first = accepted(ex, writes(wire, "s"), A, sticky="s")
    refused(ex, noop, B, EXECUTOR_BUSY)
    refused(ex, noop, None, EXECUTOR_BUSY)
    second = accepted(ex, writes(wire, "t"), B, sticky="t")
    refused(ex, noop, C, EXECUTOR_BUSY)

    blocker.release.set()
    assert first.wait()
    assert second.wait()
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert sorted(wire) == ["s", "t"]


# ---------------------------------------------------------------------------
# H5. Ждущая служебная снимается закрытием
# ---------------------------------------------------------------------------


def test_h5a_waiting_sticky_gets_system_stopping_on_request_stop(stand: Stand) -> None:
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    blocker = stand.running(ex, A)
    on_a = accepted(ex, writes(wire, "s"), A, sticky="s")
    on_all = accepted(ex, writes(wire, "g"), None, sticky="g")

    bounded(ex.request_stop)
    # к возврату request_stop — ответ уже есть, блокер ещё держится
    assert on_a.got() == [SYSTEM_STOPPING]
    assert on_all.got() == [SYSTEM_STOPPING]

    blocker.release.set()
    assert bounded(lambda: ex.join_until(time.monotonic() + WAIT_S)) is True
    assert wire == []
    assert on_a.got() == [SYSTEM_STOPPING]


def test_h5b_waiting_sticky_gets_system_stopping_on_shutdown(stand: Stand) -> None:
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    blocker = stand.running(ex, A)
    on_a = accepted(ex, writes(wire, "s"), A, sticky="s")

    box: dict[str, Any] = {}
    closer = threading.Thread(
        target=lambda: box.setdefault("ret", ex.shutdown(time.monotonic() + WAIT_S)), name="f1k-shutdown", daemon=True
    )
    closer.start()
    assert on_a.wait(), "ждущая служебная не получила ответа на shutdown"
    assert on_a.got() == [SYSTEM_STOPPING]

    blocker.release.set()
    closer.join(CALL_S)
    assert not closer.is_alive(), "shutdown не вернулся"
    assert box["ret"] is True
    assert wire == []


# ---------------------------------------------------------------------------
# H6. Гонка: подачи, замены и снятия с нескольких потоков
# ---------------------------------------------------------------------------


def test_h6_concurrent_submit_cancel_sticky_counters_settle(stand: Stand) -> None:
    """4 потока подач (обычные и служебные на A, B, {A,B}, C, None) + поток ``cancel_pending``: каждый
    ``reply`` ровно раз; после затишья потолок 2 на A, B, C снова принимает ровно две записи."""
    ex = stand.executor(max_workers=2, max_pending_per_key=2)
    keys: list[frozenset[str] | None] = [A, B, AB, C, None]
    stickies: list[str | None] = [None, None, None, "s1", "s2"]
    replies: list[Reply] = []
    replies_lock = threading.Lock()
    errors: list[str] = []
    go = threading.Event()

    def submitter(seed: int) -> None:
        rng = random.Random(seed)
        go.wait(WAIT_S)
        try:
            for _ in range(150):
                reply = Reply()
                with replies_lock:
                    replies.append(reply)
                ex.submit(noop, rng.choice(keys), reply, sticky=rng.choice(stickies))
        except BaseException as exc:  # noqa: BLE001
            errors.append(f"submit: {type(exc).__name__}: {exc}")

    def canceller() -> None:
        rng = random.Random(99)
        go.wait(WAIT_S)
        try:
            for _ in range(150):
                ex.cancel_pending(rng.choice(keys))
        except BaseException as exc:  # noqa: BLE001
            errors.append(f"cancel: {type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=submitter, args=(seed,), daemon=True) for seed in range(4)]
    threads.append(threading.Thread(target=canceller, daemon=True))
    for thread in threads:
        thread.start()
    go.set()
    for thread in threads:
        thread.join(15.0)
        assert not thread.is_alive(), "поток гонки не завершился за 15 с"
    assert errors == []

    deadline = time.monotonic() + 10.0
    assert all(reply.wait(max(0.0, deadline - time.monotonic())) for reply in replies), "не все reply получены"
    time.sleep(0.2)  # окно для повторного (ошибочного) ответа
    counts = [len(reply.got()) for reply in replies]
    assert len(counts) == 600
    assert set(counts) == {1}, f"reply не ровно раз: {sorted(set(counts))}"

    # затишье: оба рабочих заняты чужими ключами; на A, B, C — ровно две ждущие, третья — отказ
    stand.running(ex, Q1)
    stand.running(ex, Q2)
    for key in (A, B, C):
        accepted(ex, noop, key)
        accepted(ex, noop, key)
        refused(ex, noop, key, EXECUTOR_BUSY)


# ---------------------------------------------------------------------------
# H7. WARNING потолка на ключ
# ---------------------------------------------------------------------------


def test_h7_per_key_warning_once_per_episode_without_key_value(stand: Stand, caplog: Any) -> None:
    log = logging.getLogger("test.keyed.f1k.h7")
    ex = stand.executor(max_workers=1, max_pending_per_key=1, log=log)
    secret = frozenset({"device-secret-77"})
    blocker = stand.running(ex, secret)

    with caplog.at_level(logging.WARNING, logger="test.keyed.f1k.h7"):
        waiting = accepted(ex, noop, secret)
        refused(ex, noop, secret, EXECUTOR_BUSY)
        refused(ex, noop, secret, EXECUTOR_BUSY)
        first_episode = [r.getMessage() for r in caplog.records if r.name == "test.keyed.f1k.h7"]

        blocker.release.set()
        assert waiting.wait()
        # очередь опустела — новый эпизод даёт новый WARNING
        second_blocker = stand.running(ex, secret)
        accepted(ex, noop, secret)
        refused(ex, noop, secret, EXECUTOR_BUSY)
        second_blocker.release.set()
        all_messages = [r.getMessage() for r in caplog.records if r.name == "test.keyed.f1k.h7"]

    assert len(first_episode) == 1, first_episode
    assert "max_pending_per_key=1" in first_episode[0]
    assert "noop" in first_episode[0]
    assert len(all_messages) == 2, all_messages
    assert not any("device-secret-77" in message for message in all_messages)


# ---------------------------------------------------------------------------
# H8. «Занято» и вложенная операция на месте
# ---------------------------------------------------------------------------


def _nested_busy(
    stand: Stand, parent_key: frozenset[str] | None, nested_key: frozenset[str] | None, *, serial: bool
) -> tuple[tuple[int, bool], tuple[int, bool]]:
    """Родитель подаёт вложенную на месте и держится; ``cancel_pending(D)`` — пока вложенная держится
    и после её выхода."""
    ex = stand.executor(serial=serial)
    nested_started = threading.Event()
    nested_release = stand.blocker().release
    nested_done = threading.Event()
    parent_release = stand.blocker().release
    out: dict[str, Any] = {}

    def nested() -> str:
        nested_started.set()
        nested_release.wait(HOLD_S)
        return "nested"

    def parent() -> str:
        nested_reply = Reply()
        out["ret"] = ex.submit(nested, nested_key, nested_reply)
        out["nested"] = nested_reply.got()
        nested_done.set()
        parent_release.wait(HOLD_S)
        return "parent"

    parent_reply = Reply()
    assert bounded(lambda: ex.submit(parent, parent_key, parent_reply)) is True
    assert nested_started.wait(WAIT_S), "вложенная не исполняется"
    during = bounded(lambda: ex.cancel_pending(D))
    nested_release.set()
    assert nested_done.wait(WAIT_S), "вложенная не вернулась"
    after = bounded(lambda: ex.cancel_pending(D))
    parent_release.set()
    assert parent_reply.wait()
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert out == {"ret": False, "nested": ["nested"]}  # вложенная исполнена на месте
    assert parent_reply.got() == ["parent"]
    return during, after


def test_h8a_serial_nested_key_outside_parent_is_busy(stand: Stand) -> None:
    """``serial=True``: родитель {A}, вложенная {D} на месте — D занят, пока она держится; после — свободен."""
    assert _nested_busy(stand, A, D, serial=True) == ((0, True), (0, False))


def test_h8b_serial_nested_none_under_keyed_parent_is_busy(stand: Stand) -> None:
    """``serial=True``: родитель {A}, вложенная ``None`` на месте — любой ключ занят, пока она держится."""
    assert _nested_busy(stand, A, None, serial=True) == ((0, True), (0, False))


def test_h8c_nested_none_exit_keeps_parent_none_busy(stand: Stand) -> None:
    """Родитель ``None`` + вложенная ``None``: выход вложенной не снимает «занято» родителя."""
    assert _nested_busy(stand, None, None, serial=False) == ((0, True), (0, True))


# ---------------------------------------------------------------------------
# H9. Подача из reply снятой — обычная постановка
# ---------------------------------------------------------------------------


def test_h9_submit_from_preempted_reply_is_queued_not_reentrant(stand: Stand) -> None:
    """``cancel_pending`` и замена служебной из ``action``: ``reply`` снятой подаёт на ключ родителя —
    подача встаёт в очередь (``True``), а не исполняется на месте внутри вызова."""
    # cancel_pending из action
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    out: dict[str, Any] = {}
    started = threading.Event()
    release = stand.blocker().release
    resubmitted = Reply()

    def resubmit_on_preempt(payload: Any) -> None:
        out["payload"] = payload
        out["ret"] = ex.submit(writes(wire, "resubmit"), A, resubmitted)

    def parent() -> str:
        started.set()
        release.wait(HOLD_S)
        out["cancel"] = ex.cancel_pending(A)
        out["wire_at_return"] = list(wire)
        wire.append("P")
        return "P"

    assert bounded(lambda: ex.submit(parent, A, Reply())) is True
    assert started.wait(WAIT_S)
    assert bounded(lambda: ex.submit(writes(wire, "victim"), A, resubmit_on_preempt)) is True
    release.set()
    assert resubmitted.wait()
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert out == {"payload": PREEMPTED, "ret": True, "cancel": (1, True), "wire_at_return": []}
    assert wire == ["P", "resubmit"]
    assert resubmitted.got() == ["resubmit"]

    # замена служебной из action: reply заменённой подаёт на ключ родителя
    ex2 = stand.executor(max_workers=1)
    wire2: list[str] = []
    out2: dict[str, Any] = {}
    started2 = threading.Event()
    release2 = stand.blocker().release
    from_reply = Reply()
    new = Reply()

    def resubmit_on_replace(payload: Any) -> None:
        out2["payload"] = payload
        out2["ret"] = ex2.submit(writes(wire2, "from-reply"), D, from_reply)

    def parent2() -> str:
        started2.set()
        release2.wait(HOLD_S)
        out2["submit"] = ex2.submit(writes(wire2, "s-new"), E, new, sticky="s")
        out2["wire_at_return"] = list(wire2)
        wire2.append("P2")
        return "P2"

    assert bounded(lambda: ex2.submit(parent2, D, Reply())) is True
    assert started2.wait(WAIT_S)
    assert bounded(lambda: ex2.submit(writes(wire2, "s-old"), E, resubmit_on_replace, sticky="s")) is True
    release2.set()
    assert from_reply.wait()
    assert new.wait()
    assert bounded(lambda: ex2.shutdown(time.monotonic() + WAIT_S)) is True
    assert out2 == {"payload": PREEMPTED, "ret": True, "submit": True, "wire_at_return": []}
    assert wire2 == ["P2", "s-new", "from-reply"]


# ---------------------------------------------------------------------------
# H10. BaseException из reply заменённой служебной
# ---------------------------------------------------------------------------


def test_h10_base_exception_in_replaced_sticky_reply(stand: Stand) -> None:
    """``BaseException`` выходит из ``submit``; новая запись всё равно в очереди и получает свой ответ;
    заменённая получила ``preempted`` ровно раз, её действие не вызвано."""
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    blocker = stand.running(ex, A)
    old = Reply(raises=_Abort("reply заменённой прерван"))
    assert bounded(lambda: ex.submit(writes(wire, "old"), A, old, sticky="s")) is True

    new = Reply()
    with pytest.raises(_Abort):
        bounded(lambda: ex.submit(writes(wire, "new"), A, new, sticky="s"))
    assert old.got() == [PREEMPTED]
    assert new.got() == []

    blocker.release.set()
    assert new.wait(), "новая служебная не получила ответа"
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert new.got() == ["new"]
    assert old.got() == [PREEMPTED]
    assert wire == ["new"]


# ---------------------------------------------------------------------------
# H11, H12. BaseException, пойманная в action, не оставляет следа в учёте
# ---------------------------------------------------------------------------


def test_h11_base_exception_from_nested_releases_nested_busy(stand: Stand) -> None:
    """``serial=True``: родитель {A} ловит ``BaseException`` вложенной {D} и держится — D уже свободен."""
    ex = stand.executor(serial=True)
    nested_reply = Reply()
    nested_done = threading.Event()
    parent_release = stand.blocker().release
    out: dict[str, Any] = {}

    def nested() -> str:
        raise _Abort("вложенная прервана")

    def parent() -> str:
        try:
            ex.submit(nested, D, nested_reply)
        except _Abort:
            out["caught"] = True
        nested_done.set()
        parent_release.wait(HOLD_S)
        return "parent"

    parent_reply = Reply()
    assert bounded(lambda: ex.submit(parent, A, parent_reply)) is True
    assert nested_done.wait(WAIT_S), "вложенная не вернулась"
    assert bounded(lambda: ex.cancel_pending(D)) == (0, False)
    assert bounded(lambda: ex.cancel_pending(A)) == (0, True)  # родитель ещё исполняется

    parent_release.set()
    assert parent_reply.wait()
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert out == {"caught": True}
    assert nested_reply.got() == [{"success": False, "error": "_Abort: вложенная прервана"}]
    assert parent_reply.got() == ["parent"]


def test_h12_base_exception_from_preempted_reply_restores_reentry(stand: Stand) -> None:
    """``action`` на A зовёт ``cancel_pending(A)``, ``reply`` снятой бросает ``BaseException``, ``action`` её ловит:
    следующая подача на A из того же ``action`` — снова на месте (``False``, ``reply`` уже вызван)."""
    ex = stand.executor(max_workers=1)
    wire: list[str] = []
    out: dict[str, Any] = {}
    started = threading.Event()
    release = stand.blocker().release
    victim = Reply(raises=_Abort("reply снятой прерван"))

    def parent() -> str:
        started.set()
        release.wait(HOLD_S)
        try:
            ex.cancel_pending(A)
        except _Abort:
            out["caught"] = True
        inner = Reply()
        out["ret"] = ex.submit(writes(wire, "inplace"), A, inner)
        out["inner"] = inner.got()
        wire.append("P")
        return "P"

    parent_reply = Reply()
    assert bounded(lambda: ex.submit(parent, A, parent_reply)) is True
    assert started.wait(WAIT_S)
    assert bounded(lambda: ex.submit(writes(wire, "victim"), A, victim)) is True
    release.set()
    assert parent_reply.wait()
    assert bounded(lambda: ex.shutdown(time.monotonic() + WAIT_S)) is True
    assert out == {"caught": True, "ret": False, "inner": ["inplace"]}
    assert wire == ["inplace", "P"]
    assert victim.got() == [PREEMPTED]
    assert parent_reply.got() == ["P"]
