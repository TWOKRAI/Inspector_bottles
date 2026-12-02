# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты задачи 1.7: наблюдатель команд в ``CommandManager``.

Написаны ДО реализации, только по контракту: ``contract-v1.md`` «Наблюдатель команд»
(«Дополнения поправки 13») и «Дополнения поправки 15», плюс REDS задачи ``tasks/1.7.md``.

``CommandManager`` и ``KeyedExecutor`` настоящие. Двойники - только приёмники слотов
``logger`` и ``stats`` (публичный шов конструктора). Всё, что может зависнуть, идёт в
daemon-потоке с дедлайном; все ожидания событий - с таймаутом.

В тестах «вызова нет» тот же наблюдатель рядом получает вызов (контроль): без этого их
прошёл бы код, который не зовёт никого.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor

_ERRORS = "command_manager.command.execution.errors"
_SUCCESS = "command_manager.command.execution.success"
_DURATION = "command_manager.command.execution.duration"
_OBSERVER_ERRORS = "command_manager.observer.errors"

_WAIT = 5.0


# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------


def run_bounded(fn: Callable[[], Any], timeout: float = _WAIT) -> tuple[Any, int]:
    """Выполнить ``fn`` в daemon-потоке; вернуть ``(результат, ident потока)``; не уложилась - провал."""
    box: dict[str, Any] = {}

    def target() -> None:
        box["ident"] = threading.get_ident()
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 - пробросим в потоке теста
            box["exc"] = exc

    t = threading.Thread(target=target, name="caller-probe", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        pytest.fail(f"вызов не вернулся за {timeout} с (зависание)")
    if "exc" in box:
        raise box["exc"]
    return box.get("ret"), box["ident"]


class LogRec:
    """Слот ``logger``: запоминает записи по уровням вместе с именованными аргументами."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.records: list[tuple[str, str, str]] = []

    def _add(self, level: str, message: Any, kw: dict) -> None:
        text = str(message() if callable(message) else message)
        with self._lock:
            self.records.append((level, text, repr(kw)))

    def debug(self, message: Any, **kw: Any) -> None:
        self._add("debug", message, kw)

    def info(self, message: Any, **kw: Any) -> None:
        self._add("info", message, kw)

    def warning(self, message: Any, **kw: Any) -> None:
        self._add("warning", message, kw)

    def error(self, message: Any, **kw: Any) -> None:
        self._add("error", message, kw)

    def critical(self, message: Any, **kw: Any) -> None:
        self._add("critical", message, kw)

    def warnings(self, prefix: str) -> list[str]:
        with self._lock:
            return [text for level, text, _kw in self.records if level == "warning" and text.startswith(prefix)]

    def dump(self) -> str:
        with self._lock:
            return repr(self.records)


class StatsRec:
    """Слот ``stats``: копит счётчики и длительности."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.metrics: list[tuple[str, Any, dict]] = []
        self.timings: list[tuple[str, float, dict]] = []

    def record_metric(self, name: str, value: Any = 1, tags: dict | None = None) -> None:
        with self._lock:
            self.metrics.append((name, value, dict(tags or {})))

    def record_timing(self, name: str, duration: float, tags: dict | None = None) -> None:
        with self._lock:
            self.timings.append((name, duration, dict(tags or {})))

    def of(self, name: str) -> list[tuple[Any, dict]]:
        with self._lock:
            return [(value, tags) for n, value, tags in self.metrics if n == name]

    def durations(self, name: str) -> list[float]:
        with self._lock:
            return [d for n, d, _tags in self.timings if n == name]


class Observer:
    """Наблюдатель-самописец: ``(phase, ctx)`` по порядку и ident потока каждого вызова."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.threads: list[int] = []

    def __call__(self, phase: str, ctx: dict) -> None:
        self.threads.append(threading.get_ident())
        self.calls.append((phase, ctx))

    def phases(self) -> list[tuple[str, str]]:
        return [(phase, ctx["command"]) for phase, ctx in self.calls]


class Replies:
    """Приёмник ``reply``: копит ответы и даёт дождаться первого."""

    def __init__(self) -> None:
        self.got: list[Any] = []
        self._first = threading.Event()

    def __call__(self, result: Any) -> None:
        self.got.append(result)
        self._first.set()

    def wait(self) -> None:
        assert self._first.wait(_WAIT), "reply не пришёл за отведённое время"


def make_cm(name: str = "obs-proc") -> tuple[CommandManager, LogRec, StatsRec]:
    log, stats = LogRec(), StatsRec()
    cm = CommandManager(name, managers={"logger": log, "stats": stats})
    assert cm.initialize() is True
    return cm, log, stats


def subscribe(cm: CommandManager, name: str, callback: Callable[[str, dict], None]) -> None:
    """``add_observer`` с внятным красным, пока члена нет."""
    assert callable(getattr(cm, "add_observer", None)), "у CommandManager нет add_observer (задача 1.7)"
    cm.add_observer(name, callback)


@pytest.fixture
def make_executor():
    """Фабрика настоящих ``KeyedExecutor`` с собственным ``WorkerManager`` и уборкой."""
    created: list[tuple[KeyedExecutor, WorkerManager]] = []

    def factory(name: str = "obs", **kwargs: Any) -> KeyedExecutor:
        wm = WorkerManager(f"wm-{name}-{len(created)}")
        wm.initialize()
        ex = KeyedExecutor(name, worker_manager=wm, **kwargs)
        created.append((ex, wm))
        return ex

    yield factory

    for ex, wm in created:
        for step in (lambda ex=ex: ex.shutdown(time.monotonic() + 2.0), wm.shutdown):
            t = threading.Thread(target=step, daemon=True)
            t.start()
            t.join(5.0)


def stopped_executor(make_executor, name: str = "stopped") -> KeyedExecutor:
    ex = make_executor(name)
    ex.request_stop()
    return ex


def ctx_of(command: str, phase: str, **over: Any) -> dict:
    """Все 10 ключей ``ctx``; умолчания - значения вне ``finished`` без отправителя, входа и метки."""
    ctx = {
        "command": command,
        "phase": phase,
        "refused_by": "",
        "tag": "",
        "sender": "",
        "origin": "",
        "data": None,
        "result": None,
        "ok": False,
        "dur_ms": 0.0,
        "preempt_repeat": False,
    }
    ctx.update(over)
    return ctx


# ---------------------------------------------------------------------------
# refused
# ---------------------------------------------------------------------------


def test_key_missing_reaches_observer(make_executor):
    """``key_missing``: одна фаза ``refused`` с полным ``ctx``; обработчик и ``reply`` не вызваны."""
    cm, _log, _stats = make_cm()
    handled: list[Any] = []
    replies = Replies()
    ex = make_executor("km")
    assert cm.register_command(
        "pump.start",
        lambda d: handled.append(d),
        executor=ex,
        key_from="process_name",
        metadata={"observe_tag": "line.control"},
    )
    assert cm.register_command(
        "pump.full",
        lambda d: handled.append(d),
        executor=ex,
        key_from="process_name",
        metadata={"observe": "full"},
    )
    obs = Observer()
    subscribe(cm, "obs", obs)

    data = {"speed": 3}
    ret, caller = run_bounded(
        lambda: cm.handle_command({"command": "pump.start", "sender": "gui", "data": data}, reply=replies)
    )

    refusal = {"success": False, "error": "key_missing", "command": "pump.start"}
    assert ret == refusal
    assert obs.calls == [
        (
            "refused",
            ctx_of(
                "pump.start",
                "refused",
                refused_by="key_missing",
                tag="line.control",
                sender="gui",
                data={"speed": 3},
            ),
        )
    ]
    assert obs.calls[0][1]["data"] is data, "data передаётся по ссылке"
    assert obs.threads == [caller], "refused зовётся синхронно на потоке подачи"

    # Без reply, без data, отправитель не str, команда с observe=full: снова ровно одна фаза refused.
    obs.calls.clear()
    ret, _ = run_bounded(lambda: cm.handle_command({"command": "pump.full", "sender": 42}))
    assert ret == {"success": False, "error": "key_missing", "command": "pump.full"}
    assert obs.calls == [("refused", ctx_of("pump.full", "refused", refused_by="key_missing"))]

    assert handled == []
    assert replies.got == []


def test_executor_refusal_reaches_observer(make_executor):
    """Отказ настоящего исполнителя (``executor_busy`` / ``system_stopping``): только ``refused``,
    ``refused_by`` берётся из ответа, на потоке ``submit`` / ``request_stop`` и до ``reply``."""
    cm, _log, _stats = make_cm()
    ex = make_executor("ref", serial=True, max_pending=1)

    lock = threading.Lock()
    events: list[tuple[str, str, Any, int]] = []  # (кто, что, значение, поток)
    entered, gate = threading.Event(), threading.Event()
    ran: list[str] = []
    done_a = threading.Event()
    got: dict[str, list[Any]] = {k: [] for k in "ABCD"}

    def note(who: str, what: str, value: Any = None) -> None:
        with lock:
            events.append((who, what, value, threading.get_ident()))

    ctxs: dict[tuple[str, str], dict] = {}

    def observer(phase: str, ctx: dict) -> None:
        who = ctx["data"]["process_name"]
        ctxs[(who, phase)] = ctx
        note(who, phase, ctx["refused_by"])

    def handler(data: dict) -> dict:
        who = data["process_name"]
        ran.append(who)
        note(who, "handler")
        entered.set()
        assert gate.wait(_WAIT)
        return {"success": True, "who": who}

    def reply_for(who: str) -> Callable[[Any], None]:
        def reply(result: Any) -> None:
            got[who].append(result)
            note(who, "reply")
            if who == "A":
                done_a.set()

        return reply

    for name, meta in (("job.full", {"observe": "full", "observe_tag": "t1"}), ("job.plain", None)):
        assert cm.register_command(name, handler, executor=ex, key_from="process_name", metadata=meta)
    subscribe(cm, "obs", observer)

    datas = {k: {"process_name": k} for k in "ABCD"}

    def submit(who: str, command: str) -> tuple[Any, int]:
        msg = {"command": command, "sender": "gui", "data": datas[who]}
        return run_bounded(lambda: cm.handle_command(msg, reply=reply_for(who)))

    try:
        ret_a, _ = submit("A", "job.full")
        assert entered.wait(_WAIT), "обработчик A не стартовал (стенд сломан)"
        ret_b, _ = submit("B", "job.full")  # ждёт в очереди
        ret_c, thread_c = submit("C", "job.plain")  # очередь на потолке
        _, thread_stop = run_bounded(ex.request_stop)  # снимает B
        ret_d, thread_d = submit("D", "job.full")  # исполнитель остановлен
    finally:
        gate.set()
    assert done_a.wait(_WAIT), "ответ A не пришёл"

    assert [ret_a, ret_b, ret_c, ret_d] == [DEFERRED] * 4
    assert ran == ["A"]
    assert got["B"] == [{"success": False, "error": "system_stopping"}]
    assert got["C"] == [{"success": False, "error": "executor_busy"}]
    assert got["D"] == [{"success": False, "error": "system_stopping"}]

    def trail(who: str) -> list[tuple[str, Any]]:
        return [(what, value) for w, what, value, _t in events if w == who]

    assert trail("B") == [("refused", "system_stopping"), ("reply", None)]
    assert trail("C") == [("refused", "executor_busy"), ("reply", None)]
    assert trail("D") == [("refused", "system_stopping"), ("reply", None)]

    def refused_thread(who: str) -> int:
        return next(t for w, what, _v, t in events if w == who and what == "refused")

    assert refused_thread("B") == thread_stop
    assert refused_thread("C") == thread_c
    assert refused_thread("D") == thread_d

    assert ctxs[("C", "refused")] == ctx_of(
        "job.plain", "refused", refused_by="executor_busy", sender="gui", data={"process_name": "C"}
    )
    assert ctxs[("D", "refused")] == ctx_of(
        "job.full", "refused", refused_by="system_stopping", tag="t1", sender="gui", data={"process_name": "D"}
    )
    assert ctxs[("C", "refused")]["data"] is datas["C"]


# ---------------------------------------------------------------------------
# режимы observe
# ---------------------------------------------------------------------------


def test_handled_command_default_no_phase(make_executor):
    """Без ``observe`` отработавшая команда (с любым исходом) не даёт ни одной фазы."""
    cm, _log, _stats = make_cm()
    ex = make_executor("def")
    ran: list[str] = []

    def returning(name: str, result: Any) -> Callable[[Any], Any]:
        def handler(data: Any) -> Any:
            ran.append(name)
            return result

        return handler

    def boom(data: Any) -> Any:
        ran.append("plain.boom")
        raise RuntimeError("x")

    assert cm.register_command("plain.ok", returning("plain.ok", {"status": "ok"}))
    assert cm.register_command("plain.fail", returning("plain.fail", {"status": "error", "reason": "r"}))
    assert cm.register_command("plain.no", returning("plain.no", {"success": False, "reason": "r"}))
    assert cm.register_command("plain.boom", boom)
    # Ответ обработчика похож на отказ исполнителя, но обработчик запускался.
    assert cm.register_command(
        "plain.exec",
        returning("plain.exec", {"success": False, "error": "system_stopping"}),
        executor=ex,
        key_from="process_name",
    )
    # Значение observe вне "full"/"off" - это умолчание.
    assert cm.register_command(
        "odd.observe",
        returning("odd.observe", {"status": "ok"}),
        executor=ex,
        key_from="process_name",
        metadata={"observe": "FULL"},
    )
    obs = Observer()
    subscribe(cm, "obs", obs)

    for name in ("plain.ok", "plain.fail", "plain.no", "plain.boom"):
        run_bounded(lambda name=name: cm.handle_command({"command": name, "data": {}}))
    for name in ("plain.exec", "odd.observe"):
        replies = Replies()
        msg = {"command": name, "data": {"process_name": "p1"}}
        ret, _ = run_bounded(lambda msg=msg, replies=replies: cm.handle_command(msg, reply=replies))
        assert ret is DEFERRED
        replies.wait()

    assert ran == ["plain.ok", "plain.fail", "plain.no", "plain.boom", "plain.exec", "odd.observe"]
    assert obs.calls == []

    # Контроль: тот же наблюдатель получает отказ тех же команд.
    run_bounded(lambda: cm.handle_command({"command": "plain.exec", "data": {}}))
    run_bounded(lambda: cm.handle_command({"command": "odd.observe", "data": {}}))
    assert obs.phases() == [("refused", "plain.exec"), ("refused", "odd.observe")]


def test_full_mode_received_then_finished(make_executor):
    """``observe="full"``: ``received`` до обработчика, ``finished`` после учёта и до ``reply``; весь ``ctx``."""
    cm, _log, stats = make_cm()
    order: list[Any] = []
    first_seen: list[tuple[str, dict]] = []
    second_seen: list[tuple[str, dict]] = []
    success_at_finished: list[int] = []

    def first(phase: str, ctx: dict) -> None:
        order.append(("first", phase))
        first_seen.append((phase, dict(ctx)))
        if phase == "received":
            time.sleep(0.5)  # не должно попасть ни в dur_ms, ни в метрику длительности
        else:
            success_at_finished.append(len(stats.of(_SUCCESS)))
        ctx["command"] = "spoiled"  # копия у каждого своя: сосед этого не видит
        ctx["extra"] = 1

    def second(phase: str, ctx: dict) -> None:
        order.append(("second", phase))
        second_seen.append((phase, ctx))

    def handler(data: dict) -> dict:
        order.append("handler")
        time.sleep(0.05)
        return {"status": "ok", "value": 7}

    meta = {"observe": "full", "observe_tag": "line.control"}
    assert cm.register_command("pump.start", handler, metadata=meta)
    subscribe(cm, "first", first)
    subscribe(cm, "second", second)

    data = {"speed": 3}
    ret, caller = run_bounded(lambda: cm.handle_command({"command": "pump.start", "sender": "gui", "data": data}))

    assert ret == {"status": "ok", "value": 7}
    assert order == [
        ("first", "received"),
        ("second", "received"),
        "handler",
        ("first", "finished"),
        ("second", "finished"),
    ]
    received = ctx_of("pump.start", "received", tag="line.control", sender="gui", data={"speed": 3})
    assert second_seen[0] == ("received", received)
    assert first_seen[0] == ("received", received)

    phase, finished = second_seen[1]
    dur_ms = finished["dur_ms"]
    assert phase == "finished"
    assert finished == ctx_of(
        "pump.start",
        "finished",
        tag="line.control",
        sender="gui",
        data={"speed": 3},
        result={"status": "ok", "value": 7},
        ok=True,
        dur_ms=dur_ms,
    )
    assert isinstance(dur_ms, float)
    assert 40.0 <= dur_ms < 400.0, f"dur_ms - только dispatch, в миллисекундах: {dur_ms}"
    assert second_seen[0][1]["data"] is data
    assert finished["data"] is data
    assert success_at_finished == [1], "finished зовётся после учёта исхода"
    durations = stats.durations(_DURATION)
    assert len(durations) == 1
    assert durations[0] < 0.4, f"время фазы received попало в метрику исполнения: {durations[0]}"

    # --- исходы: ok / result, пустые data / sender / tag, tag как есть ---
    cm2, _log2, _stats2 = make_cm("outcomes")
    current: list[Any] = [None]

    def case_handler(_data: Any) -> Any:
        if current[0] == "RAISE":
            raise RuntimeError("x")
        return current[0]

    assert cm2.register_command("case.run", case_handler, metadata={"observe": "full"})
    assert cm2.register_command("case.tag", case_handler, metadata={"observe": "full", "observe_tag": 7})
    obs = Observer()
    subscribe(cm2, "obs", obs)

    cases: list[tuple[Any, Any, bool]] = [
        ({"status": "error", "reason": "r"}, {"status": "error", "reason": "r"}, False),
        ({"success": False}, {"success": False}, False),
        ({"success": True}, {"success": True}, True),
        ({"success": 0}, {"success": 0}, True),
        ({"success": None}, {"success": None}, True),
        ("done", None, True),
        (None, None, True),
    ]
    for returned, expected_result, expected_ok in cases:
        current[0] = returned
        obs.calls.clear()
        run_bounded(lambda: cm2.handle_command({"command": "case.run", "sender": 42, "data": {}}))
        assert [p for p, _c in obs.calls] == ["received", "finished"], returned
        assert obs.calls[0][1] == ctx_of("case.run", "received", data={}), returned
        got = obs.calls[1][1]
        assert (got["result"], got["ok"]) == (expected_result, expected_ok), returned
        assert got["sender"] == "", returned

    current[0] = "RAISE"
    obs.calls.clear()
    run_bounded(lambda: cm2.handle_command({"command": "case.run", "data": {}}))
    assert [p for p, _c in obs.calls] == ["received", "finished"]
    assert obs.calls[1][1]["ok"] is False

    current[0] = {"status": "ok"}
    obs.calls.clear()
    run_bounded(lambda: cm2.handle_command({"command": "case.tag"}))
    assert [(p, c["tag"], c["data"], c["sender"]) for p, c in obs.calls] == [
        ("received", 7, None, ""),
        ("finished", 7, None, ""),
    ]

    # --- путь с исполнителем: обе фазы на потоке исполнения, finished до reply ---
    cm3, _log3, _stats3 = make_cm("deferred")
    ex = make_executor("full")
    trail: list[tuple[str, int]] = []
    done = threading.Event()

    def traced_handler(_data: dict) -> dict:
        trail.append(("handler", threading.get_ident()))
        return {"success": True}

    def traced_observer(phase: str, _ctx: dict) -> None:
        trail.append((phase, threading.get_ident()))

    def traced_reply(_result: Any) -> None:
        trail.append(("reply", threading.get_ident()))
        done.set()

    assert cm3.register_command(
        "deferred.run", traced_handler, executor=ex, key_from="process_name", metadata={"observe": "full"}
    )
    subscribe(cm3, "obs", traced_observer)
    ret, caller = run_bounded(
        lambda: cm3.handle_command({"command": "deferred.run", "data": {"process_name": "p1"}}, reply=traced_reply)
    )
    assert ret is DEFERRED
    assert done.wait(_WAIT)
    assert [what for what, _t in trail] == ["received", "handler", "finished", "reply"]
    threads = {t for what, t in trail if what != "reply"}
    assert len(threads) == 1 and caller not in threads


def test_off_mode_no_refused_phase(make_executor):
    """``observe="off"``: ни ``refused``, ни ``received``/``finished``; ответы не меняются."""
    cm, _log, _stats = make_cm()
    ran: list[str] = []

    def handler(data: dict) -> dict:
        ran.append("handler")
        return {"success": True}

    off = {"observe": "off", "observe_tag": "line.control"}
    assert cm.register_command("off.plain", handler, metadata=off)
    assert cm.register_command(
        "off.keyed", handler, executor=make_executor("off-live"), key_from="process_name", metadata=off
    )
    stopped = stopped_executor(make_executor, "off-stopped")
    assert cm.register_command("off.stopped", handler, executor=stopped, key_from="process_name", metadata=off)
    assert cm.register_command("def.stopped", handler, executor=stopped, key_from="process_name")
    obs = Observer()
    subscribe(cm, "obs", obs)

    ret, _ = run_bounded(lambda: cm.handle_command({"command": "off.plain", "data": {}}))
    assert ret == {"success": True}
    ret, _ = run_bounded(lambda: cm.handle_command({"command": "off.keyed", "data": {}}))
    assert ret == {"success": False, "error": "key_missing", "command": "off.keyed"}
    replies = Replies()
    msg = {"command": "off.stopped", "data": {"process_name": "p1"}}
    run_bounded(lambda: cm.handle_command(msg, reply=replies))
    assert replies.got == [{"success": False, "error": "system_stopping"}]
    assert ran == ["handler"]
    assert obs.calls == []

    # Контроль: тот же наблюдатель получает отказ команды без "off" на том же исполнителе.
    msg = {"command": "def.stopped", "data": {"process_name": "p1"}}
    run_bounded(lambda: cm.handle_command(msg, reply=Replies()))
    assert obs.phases() == [("refused", "def.stopped")]


# ---------------------------------------------------------------------------
# сбой наблюдателя, выключатель, снятие
# ---------------------------------------------------------------------------


class ObserverBoom(RuntimeError):
    """Свой тип: его имя - литерал в тексте WARNING."""


_MARKER = "SECRET-MARKER-7f3a"


def _raising(phase: str, ctx: dict) -> None:
    raise ObserverBoom(_MARKER)


def test_observer_exception_keeps_reply(make_executor):
    """Сбой наблюдателя не меняет ответ и ``reply``; WARNING раз на имя без текста исключения; метрика на сбой."""
    cm, log, stats = make_cm()
    handled: list[Any] = []
    assert cm.register_command(
        "job.stopped",
        lambda d: handled.append(d),
        executor=stopped_executor(make_executor),
        key_from="process_name",
    )
    neighbour = Observer()
    subscribe(cm, "bad", _raising)
    subscribe(cm, "neighbour", neighbour)

    msg = {"command": "job.stopped", "data": {"process_name": "p1", "token": _MARKER + "-data"}}

    def refused_once() -> tuple[Any, list[Any]]:
        replies = Replies()
        ret, _ = run_bounded(lambda: cm.handle_command(msg, reply=replies))
        return ret, replies.got

    for _ in range(2):
        ret, got = refused_once()
        assert ret is DEFERRED
        assert got == [{"success": False, "error": "system_stopping"}]

    assert handled == []
    assert neighbour.phases() == [("refused", "job.stopped")] * 2, "сбой одного не отнимает вызов у соседа"
    assert log.warnings("Command observer") == ["Command observer 'bad' failed: ObserverBoom"]
    assert stats.of(_OBSERVER_ERRORS) == [(1, {"observer": "bad"})] * 2
    assert _MARKER not in log.dump()

    # "Раз на имя за жизнь менеджера": повторная подписка того же имени WARNING не возобновляет.
    cm.add_observer("bad", _raising)
    refused_once()
    assert log.warnings("Command observer") == ["Command observer 'bad' failed: ObserverBoom"]
    assert stats.of(_OBSERVER_ERRORS) == [(1, {"observer": "bad"})] * 3

    # Отработавшая команда с observe=full: оба вызова падают, результат и учёт команды прежние.
    cm2, log2, stats2 = make_cm("full-boom")

    def handler(data: dict) -> dict:
        handled.append("ran")
        return {"success": True, "v": 7}

    full = {"observe": "full"}
    assert cm2.register_command("full.sync", handler, metadata=full)
    assert cm2.register_command(
        "full.keyed", handler, executor=make_executor("boom-live"), key_from="process_name", metadata=full
    )
    subscribe(cm2, "bad", _raising)

    ret, _ = run_bounded(lambda: cm2.handle_command({"command": "full.sync", "data": {}}))
    assert ret == {"success": True, "v": 7}
    replies = Replies()
    msg2 = {"command": "full.keyed", "data": {"process_name": "p1"}}
    ret, _ = run_bounded(lambda: cm2.handle_command(msg2, reply=replies))
    assert ret is DEFERRED
    replies.wait()
    time.sleep(0.2)  # лишний второй reply должен успеть проявиться
    assert replies.got == [{"success": True, "v": 7}]
    assert handled == ["ran", "ran"]
    assert len(stats2.of(_SUCCESS)) == 2
    assert stats2.of(_ERRORS) == []
    assert stats2.of(_OBSERVER_ERRORS) == [(1, {"observer": "bad"})] * 4
    assert log2.warnings("Command observer") == ["Command observer 'bad' failed: ObserverBoom"]
    assert _MARKER not in log2.dump()


class SpyMessage(dict):
    """Сообщение, которое запоминает прочитанные ключи."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.read: set[str] = set()

    def get(self, key: str, default: Any = None) -> Any:
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> Any:
        self.read.add(key)
        return super().__getitem__(key)


def test_switch_off_no_callbacks(make_executor):
    """``set_observers_enabled(False)``: ни одного вызова и ``ctx`` не собирается; ``True`` возвращает вызовы."""
    cm, _log, _stats = make_cm()
    ran: list[str] = []

    def handler(data: dict) -> dict:
        ran.append("handler")
        return {"success": True}

    assert cm.register_command("full.run", handler, metadata={"observe": "full"})
    assert cm.register_command("job.keyed", handler, executor=make_executor("sw-live"), key_from="process_name")
    assert cm.register_command(
        "job.stopped", handler, executor=stopped_executor(make_executor, "sw-stopped"), key_from="process_name"
    )
    obs = Observer()
    subscribe(cm, "obs", obs)

    def all_three() -> list[SpyMessage]:
        messages = [
            SpyMessage(command="full.run", sender="gui", data={}),
            SpyMessage(command="job.keyed", sender="gui", data={}),
            SpyMessage(command="job.stopped", sender="gui", data={"process_name": "p1"}),
        ]
        ret, _ = run_bounded(lambda: cm.handle_command(messages[0]))
        assert ret == {"success": True}
        ret, _ = run_bounded(lambda: cm.handle_command(messages[1]))
        assert ret == {"success": False, "error": "key_missing", "command": "job.keyed"}
        replies = Replies()
        run_bounded(lambda: cm.handle_command(messages[2], reply=replies))
        assert replies.got == [{"success": False, "error": "system_stopping"}]
        return messages

    expected = [
        ("received", "full.run"),
        ("finished", "full.run"),
        ("refused", "job.keyed"),
        ("refused", "job.stopped"),
    ]

    # Контроль: по умолчанию включено.
    messages = all_three()
    assert obs.phases() == expected
    assert all("sender" in m.read for m in messages), "стенд: сборка ctx читает sender"

    obs.calls.clear()
    cm.set_observers_enabled(False)
    messages = all_three()
    assert obs.calls == []
    assert [m.read & {"sender"} for m in messages] == [set(), set(), set()], "при выключателе ctx не собирается"
    assert ran == ["handler", "handler"]

    cm.set_observers_enabled(True)
    all_three()
    assert obs.phases() == expected

    # Выключатель берётся на каждую фазу: выключили на received - finished не приходит.
    seen: list[str] = []

    def switching(phase: str, ctx: dict) -> None:
        seen.append(phase)
        cm.set_observers_enabled(False)

    cm.add_observer("obs", switching)
    ret, _ = run_bounded(lambda: cm.handle_command({"command": "full.run", "data": {}}))
    assert ret == {"success": True}
    assert seen == ["received"]


def test_remove_observer_stops_calls():
    """``remove_observer`` -> ``True``, потом ``False``; то же имя в ``add_observer`` заменяет прежний."""
    cm, _log, _stats = make_cm()
    assert cm.register_command("full.run", lambda d: {"success": True}, metadata={"observe": "full"})
    old, new, other = Observer(), Observer(), Observer()
    subscribe(cm, "obs", old)
    subscribe(cm, "other", other)
    both = [("received", "full.run"), ("finished", "full.run")]

    def run() -> None:
        ret, _ = run_bounded(lambda: cm.handle_command({"command": "full.run", "data": {}}))
        assert ret == {"success": True}

    run()
    assert old.phases() == both

    cm.add_observer("obs", new)  # замена по имени
    run()
    assert old.phases() == both, "прежний подписчик имени больше не зовётся"
    assert new.phases() == both

    assert cm.remove_observer("obs") is True
    run()
    assert new.phases() == both, "после remove вызовов нет"
    assert old.phases() == both
    assert cm.remove_observer("obs") is False
    assert cm.remove_observer("never.added") is False
    assert other.phases() == both * 3, "контроль: соседний подписчик получает вызовы все три раза"


# ---------------------------------------------------------------------------
# учёт {"success": False}
# ---------------------------------------------------------------------------


def test_success_false_counted_as_error(make_executor):
    """``{"success": False}`` - ошибка: метрика ``errors`` +1, ``success`` не растёт, тот же WARNING."""
    marker = "DATA-MARKER-91c2"
    cases: list[tuple[str, dict, str]] = [
        ("c.reason", {"success": False, "reason": "R1", "error": "E1", "message": "M1"}, "R1"),
        ("c.error", {"success": False, "reason": "", "error": "E2", "message": "M2"}, "E2"),
        ("c.message", {"success": False, "message": "M3"}, "M3"),
        ("c.bare", {"success": False}, "no reason"),
    ]
    for name, result, text in cases:
        cm, log, stats = make_cm()
        assert cm.register_command(name, lambda d, result=result: dict(result))
        ret, _ = run_bounded(lambda name=name: cm.handle_command({"command": name, "data": {"k": marker}}))

        assert ret == result, "ответ не меняется"
        assert stats.of(_ERRORS) == [(1, {"command": name})], name
        assert stats.of(_SUCCESS) == [], name
        assert log.warnings("Command '") == [f"Command '{name}' failed: {text}"]
        assert len(stats.durations(_DURATION)) == 1, "исполнение было - длительность пишется"

    # Путь с исполнителем: тот же учёт, ровно один раз.
    cm, log, stats = make_cm()
    assert cm.register_command(
        "c.keyed",
        lambda d: {"success": False, "reason": "R5"},
        executor=make_executor("sf"),
        key_from="process_name",
    )
    replies = Replies()
    msg = {"command": "c.keyed", "data": {"process_name": "p1"}}
    run_bounded(lambda: cm.handle_command(msg, reply=replies))
    replies.wait()
    assert replies.got == [{"success": False, "reason": "R5"}]
    assert stats.of(_ERRORS) == [(1, {"command": "c.keyed"})]
    assert stats.of(_SUCCESS) == []
    assert log.warnings("Command '") == ["Command 'c.keyed' failed: R5"]

    # Граница признака: только `success is False`.
    for index, result in enumerate(({"success": True}, {"success": 0}, {"success": None}, {})):
        cm, log, stats = make_cm()
        assert cm.register_command("c.ok", lambda d, result=result: dict(result))
        run_bounded(lambda: cm.handle_command({"command": "c.ok", "data": {}}))
        assert stats.of(_ERRORS) == [], index
        assert stats.of(_SUCCESS) == [(1, {"command": "c.ok"})], index
        assert log.warnings("Command '") == [], index
