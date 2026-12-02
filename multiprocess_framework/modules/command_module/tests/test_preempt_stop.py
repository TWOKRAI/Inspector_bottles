# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты задачи F1c: правило П-СТОП (``preempts`` в ``CommandManager``).

Написаны ДО реализации по ``plans/2026-11-30_device-signal-foundation/tasks/F1c.md`` (Д1-Д7, приёмка 1-6, 8-23)
и ``design.md`` §8 той же папки. Приёмка 7 — в ``process_module/tests/test_plugin_preempt_options.py``.

``CommandManager``, ``KeyedExecutor``, ``ExecutorManager`` (реестр имён) и ``WorkerManager`` настоящие.
Двойники: обработчики прибора (пишут в «провод» — список) и приёмники слотов ``logger`` / ``stats``.
Две точечные подмены названы в своих тестах: адаптер без ``cancel_pending`` (приёмка 21) и подкласс
``KeyedExecutor``, чей ``cancel_pending`` бросает после настоящего снятия (Д2(д)).

Всё, что может зависнуть, идёт в daemon-потоке с дедлайном; синхронизация — событиями; уборка отпускает
все удержания обработчиков и при провале теста. Ожидаемые значения — литералы.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor

#: Вопрос 10 владельцу (имя повтора). False — «повторить каждую разную» (``"stop:" + имя``),
#: True — «только последнюю» (``"stop"``). От константы зависят только литералы приёмки 10 и 13.
REPEAT_ONLY_LAST = False

PREEMPTED = {"success": False, "error": "preempted"}
EXECUTOR_BUSY = {"success": False, "error": "executor_busy"}
STOP_OK = {"success": True, "did": "stop"}
STATUS_OK = {"success": True, "did": "status"}
RUN_OK = {"success": True, "did": "run"}

_ERRORS = "command_manager.command.execution.errors"
_SUCCESS = "command_manager.command.execution.success"

WAIT_S = 3.0  # срок ожидания события
CALL_S = 5.0  # срок вызова
HOLD_S = 20.0  # предохранитель удержания обработчика


class _Abort(BaseException):
    """``BaseException`` не из stdlib."""


# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------


def bounded(fn: Callable[[], Any], timeout: float = CALL_S) -> Any:
    """``fn`` в daemon-потоке; не уложилась в срок — провал, а не зависание. Исключение пробрасывается."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в поток теста
            box["exc"] = exc

    thread = threading.Thread(target=target, name="f1c-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с (зависание)"
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


class Reply:
    """Приёмник ``reply``: копит все вызовы; по заказу бросает ПОСЛЕ записи."""

    def __init__(self, raises: BaseException | None = None) -> None:
        self._payloads: list[Any] = []
        self._called = threading.Event()
        self._raises = raises

    def __call__(self, payload: Any) -> None:
        self._payloads.append(payload)
        self._called.set()
        if self._raises is not None:
            raise self._raises

    def wait(self) -> list[Any]:
        assert self._called.wait(WAIT_S), "reply не пришёл за отведённое время"
        return list(self._payloads)

    def got(self) -> list[Any]:
        return list(self._payloads)


class Gate:
    """Удержание обработчика: ``started`` — вошёл, ``release`` — отпустить."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()


class LogRec:
    """Слот ``logger`` командного менеджера (и его диспетчера)."""

    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def _add(self, level: str, message: Any, kw: dict) -> None:
        text = str(message() if callable(message) else message)
        self.records.append((level, f"{text} | {kw!r}"))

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

    def of(self, level: str) -> list[str]:
        return [text for lvl, text in list(self.records) if lvl == level]


class StatsRec:
    """Слот ``stats``."""

    def __init__(self) -> None:
        self.metrics: list[tuple[str, dict]] = []

    def record_metric(self, name: str, value: Any = 1, tags: dict | None = None) -> None:
        self.metrics.append((name, dict(tags or {})))

    def record_timing(self, name: str, duration: float, tags: dict | None = None) -> None:
        pass

    def of(self, name: str) -> list[dict]:
        return [tags for n, tags in list(self.metrics) if n == name]


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append((record.levelname, record.getMessage()))


class Observer:
    """Наблюдатель команд: ``(phase, ctx)`` по порядку."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, phase: str, ctx: dict) -> None:
        self.calls.append((phase, ctx))

    def marks(self, command: str) -> list[tuple[str, str, Any]]:
        """``(фаза, refused_by, preempt_repeat)`` одной команды."""
        return [
            (phase, ctx["refused_by"], ctx.get("preempt_repeat", "<нет ключа>"))
            for phase, ctx in list(self.calls)
            if ctx["command"] == command
        ]


class Stand:
    def __init__(self) -> None:
        self.log = LogRec()
        self.stats = StatsRec()
        self.wm = WorkerManager("f1c-wm")
        self.wm.initialize()
        self.registry = ExecutorManager("f1c-executors", worker_manager=self.wm)
        self.registry.initialize()
        self.cm = CommandManager(
            "f1c-proc", managers={"logger": self.log, "stats": self.stats}, executors=self.registry
        )
        assert self.cm.initialize() is True
        self.executors: dict[str, KeyedExecutor] = {}
        self.ex_logs: dict[str, _ListHandler] = {}
        self.gates: dict[tuple[str, str], Gate] = {}
        self.extra_releases: list[threading.Event] = []
        self.wires: dict[str, list[str]] = {}
        self.tape: dict[str, str] = {}

    # --- исполнители -------------------------------------------------------

    def executor(self, name: str = "io", cls: type[KeyedExecutor] = KeyedExecutor, **kwargs: Any) -> KeyedExecutor:
        handler = _ListHandler()
        log = logging.Logger(f"keyed_executor.{name}")
        log.addHandler(handler)
        ex = cls(name, worker_manager=self.wm, log=log, **kwargs)
        self.registry.register(name, ex)
        self.executors[name] = ex
        self.ex_logs[name] = handler
        return ex

    def drain(self, name: str = "io") -> None:
        """Дождаться всего, что подано раньше: служебная ``key=None`` встаёт за всеми и мимо потолков."""
        done = Reply()
        bounded(lambda: self.executors[name].submit(lambda: "barrier", None, done, sticky="f1c-test-barrier"))
        done.wait()

    def occupy(self, name: str) -> threading.Event:
        """Занять рабочего исполнителя посторонней операцией; вернуть событие отпускания."""
        gate = Gate()
        self.extra_releases.append(gate.release)

        def blocker() -> str:
            gate.started.set()
            gate.release.wait(HOLD_S)
            return "blocker"

        bounded(lambda: self.executors[name].submit(blocker, frozenset({"blocker"}), Reply()))
        assert gate.started.wait(WAIT_S)
        return gate.release

    # --- прибор ------------------------------------------------------------

    def wire(self, device: str) -> list[str]:
        return self.wires.setdefault(device, [])

    def hold(self, command: str, device: str) -> Gate:
        return self.gates.setdefault((command, device), Gate())

    def release(self, command: str, device: str) -> None:
        self.gates[(command, device)].release.set()

    def release_all(self) -> None:
        for gate in list(self.gates.values()):
            gate.release.set()
        for event in self.extra_releases:
            event.set()

    def device(self, name: str) -> Callable[[dict], dict]:
        """Фейк обработчика прибора: ждёт удержание (если заказано), пишет своё имя на провод прибора."""

        def handler(data: dict) -> dict:
            value = data.get("device_id")
            dev = value if isinstance(value, str) and value else "?"
            gate = self.gates.get((name, dev))
            if gate is not None:
                gate.started.set()
                gate.release.wait(HOLD_S)
            self.wire(dev).append(name)
            if name == "run":
                self.tape[dev] = "RUNNING"
            elif name == "stop":
                self.tape[dev] = "STOPPED"
            return {"success": True, "did": name}

        return handler

    # --- регистрация -------------------------------------------------------

    def ordinary(self, *names: str) -> None:
        for name in names:
            assert self.cm.register_command(name, self.device(name), executor="io", key_from="device_id") is True

    def stop_class(self, *names: str, handler: Callable | None = None, **kwargs: Any) -> None:
        for name in names:
            ok = self.cm.register_command(
                name, handler or self.device(name), preempts="io", key_from="device_id", **kwargs
            )
            assert ok is True, f"регистрация стоп-класса '{name}' (preempts + key_from) отклонена"

    def park_all(self, **kwargs: Any) -> None:
        def handler(data: dict) -> dict:
            self.wire("R").append("park")
            return {"success": True, "did": "park_all"}

        ok = self.cm.register_command("park_all", handler, targets="all", preempts="io", **kwargs)
        assert ok is True, "регистрация park_all (preempts + targets='all') отклонена"

    # --- вызовы ------------------------------------------------------------

    def call(self, command: str, device: str | None = None, *, data: Any = None, reply: Reply | None = None) -> Any:
        message = {"command": command, "data": {"device_id": device} if data is None else data}
        if reply is None:
            return bounded(lambda: self.cm.handle_command(message))
        return bounded(lambda: self.cm.handle_command(message, reply=reply))

    def queue(self, command: str, device: str, reply: Reply | None = None) -> Reply:
        reply = reply or Reply()
        assert self.call(command, device, reply=reply) is DEFERRED
        return reply

    def running(self, command: str, device: str) -> Reply:
        """Подать команду и дождаться, что рабочий взял её и держит на удержании."""
        gate = self.hold(command, device)
        reply = self.queue(command, device)
        assert gate.started.wait(WAIT_S), f"'{command}' {device} не взята рабочим"
        return reply

    def close(self) -> None:
        self.release_all()
        steps: list[Callable[[], Any]] = [
            lambda ex=ex: ex.shutdown(time.monotonic() + 2.0) for ex in self.executors.values()
        ]
        steps += [self.registry.shutdown, self.wm.shutdown, self.cm.shutdown]
        for step in steps:
            thread = threading.Thread(target=step, daemon=True)
            thread.start()
            thread.join(CALL_S)


@pytest.fixture
def stand() -> Iterator[Stand]:
    instance = Stand()
    try:
        yield instance
    finally:
        instance.close()


def plain_answer(handler: Callable[[dict], Any], data: dict) -> Any:
    """Ответ той же команды ``stop``, зарегистрированной без ``preempts`` (отдельный менеджер)."""
    cm = CommandManager("f1c-plain")
    assert cm.initialize() is True
    try:
        assert cm.register_command("stop", handler) is True
        return bounded(lambda: cm.handle_command({"command": "stop", "data": dict(data)}))
    finally:
        cm.shutdown()


# ---------------------------------------------------------------------------
# Приёмка 1-3: порядок на проводе
# ---------------------------------------------------------------------------


def test_rule1_waiting_preempted(stand: Stand) -> None:
    """Приёмка 1: ждущие ``run`` A и ``status`` A сняты по разу, обработчик не вызван; прибор B не тронут."""
    stand.executor(max_workers=2)
    stand.ordinary("status", "run")
    stand.stop_class("stop")
    status_a = stand.running("status", "A")
    status_b1 = stand.running("status", "B")
    run_a = stand.queue("run", "A")
    status_a2 = stand.queue("status", "A")
    status_b2 = stand.queue("status", "B")

    assert stand.call("stop", "A") == STOP_OK
    assert run_a.got() == [PREEMPTED]
    assert status_a2.got() == [PREEMPTED]

    stand.release_all()
    stand.drain()

    assert stand.wire("A") == ["stop", "status", "stop"]
    assert stand.tape["A"] == "STOPPED"
    assert run_a.got() == [PREEMPTED]
    assert status_a2.got() == [PREEMPTED]
    assert status_a.got() == [STATUS_OK]
    assert status_b1.got() == [STATUS_OK]
    assert status_b2.got() == [STATUS_OK]
    assert stand.wire("B") == ["status", "status"]


def test_rule2_running_then_repeat(stand: Stand) -> None:
    """Приёмка 2 (часть 1): ``run`` A взят рабочим, на провод не вышел -> ``['stop','run','stop']``."""
    stand.executor()
    stand.ordinary("run")
    stand.stop_class("stop")
    run_a = stand.running("run", "A")

    assert stand.call("stop", "A") == STOP_OK
    stand.release_all()
    stand.drain()

    assert stand.wire("A") == ["stop", "run", "stop"]
    assert stand.tape["A"] == "STOPPED"
    assert run_a.got() == [RUN_OK]


def test_rule3_after_stop_runs(stand: Stand) -> None:
    """Приёмка 2 (часть 2): ``run``, поданный после ``stop``, исполняется после повтора."""
    stand.executor()
    stand.ordinary("run")
    stand.stop_class("stop")
    stand.running("run", "A")

    assert stand.call("stop", "A") == STOP_OK
    later = stand.queue("run", "A")
    stand.release_all()
    stand.drain()

    assert stand.wire("A") == ["stop", "run", "stop", "run"]
    assert later.got() == [RUN_OK]


def test_rule7_idle_one_stop(stand: Stand) -> None:
    """Приёмка 2 (часть 3): пустая очередь -> на проводе один ``stop``."""
    stand.executor()
    stand.stop_class("stop")

    assert stand.call("stop", "A") == STOP_OK
    stand.drain()

    assert stand.wire("A") == ["stop"]


def test_rule6_cancel_before_handler(stand: Stand) -> None:
    """Приёмка 3: снятие ДО обработчика — обработчик сам отпускает ``status`` и держится ещё 0,3 с."""
    stand.executor()
    stand.ordinary("status", "run")
    status_a = Reply()
    gate = stand.hold("status", "A")
    calls: list[int] = []

    def stop(data: dict) -> dict:
        stand.wire("A").append("stop")
        stand.tape["A"] = "STOPPED"
        calls.append(1)
        if len(calls) == 1:
            gate.release.set()
            status_a.wait()
            threading.Event().wait(0.3)  # литерал приёмки: окно для неверного порядка, не синхронизация
        return {"success": True, "did": "stop"}

    stand.stop_class("stop", handler=stop)
    stand.queue("status", "A", reply=status_a)
    assert gate.started.wait(WAIT_S)
    run_a = stand.queue("run", "A")

    assert stand.call("stop", "A") == STOP_OK
    stand.drain()

    assert stand.wire("A") == ["stop", "status", "stop"]
    assert stand.tape["A"] == "STOPPED"
    assert run_a.got() == [PREEMPTED]


# ---------------------------------------------------------------------------
# Приёмка 4, 5, 8: ответ СТОП, targets="all", потолок очереди
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scene", ["full_queue_other_key", "same_key_running"])
def test_rule5_stop_reply_unchanged(stand: Stand, scene: str) -> None:
    """Приёмка 4: ответ ``stop`` байт в байт ответ той же команды без ``preempts``; ``reply`` не вызван."""
    stand.executor(max_workers=1, max_pending=2)
    stand.ordinary("status")
    stand.stop_class("stop")
    if scene == "full_queue_other_key":
        stand.running("status", "B")
        stand.queue("status", "B")
        stand.queue("status", "B")
        assert stand.queue("status", "B").got() == [EXECUTOR_BUSY]  # очередь действительно полна
    else:
        stand.running("status", "A")
    expected = plain_answer(lambda data: {"success": True, "did": "stop"}, {"device_id": "A"})
    sender = Reply()

    answer = stand.call("stop", "A", reply=sender)

    assert answer == STOP_OK
    assert repr(answer) == repr(expected)
    stand.release_all()
    stand.drain()
    assert sender.got() == []  # ни отказа исполнителя, ни ответа повтора


def test_targets_all_no_repeat(stand: Stand) -> None:
    """Приёмка 5: ``targets="all"`` снимает ждущие всех приборов; своего повтора нет."""
    stand.executor(max_workers=1)
    stand.ordinary("status", "run")
    stand.park_all()
    status_a = stand.running("status", "A")
    run_a = stand.queue("run", "A")
    run_b = stand.queue("run", "B")

    assert stand.call("park_all", data={}) == {"success": True, "did": "park_all"}
    assert run_a.got() == [PREEMPTED]
    assert run_b.got() == [PREEMPTED]
    assert stand.wire("R") == ["park"]

    stand.release_all()
    stand.drain()

    assert stand.wire("R") == ["park"]
    assert stand.wire("A") == ["status"]
    assert stand.wire("B") == []
    assert status_a.got() == [STATUS_OK]


def test_repeat_over_global_ceiling(stand: Stand) -> None:
    """Приёмка 8: очередь на ``max_pending`` занята ключом B — повтор всё равно принят, WARNING нет."""
    stand.executor(max_workers=2, max_pending=2)
    stand.ordinary("status", "run")
    stand.stop_class("stop")
    stand.running("status", "B")
    stand.running("run", "A")
    stand.queue("status", "B")
    stand.queue("status", "B")

    answer = stand.call("stop", "A")

    assert answer == STOP_OK
    assert repr(answer) == repr(plain_answer(lambda data: {"success": True, "did": "stop"}, {"device_id": "A"}))
    stand.release("run", "A")
    stand.release("status", "B")
    stand.drain()
    assert stand.wire("A") == ["stop", "run", "stop"]
    assert stand.log.of("warning") == []
    assert [text for level, text in stand.ex_logs["io"].records if level == "WARNING"] == []


# ---------------------------------------------------------------------------
# Приёмка 6 (Д3): наблюдатель
# ---------------------------------------------------------------------------


def test_ctx_preempt_repeat(stand: Stand) -> None:
    """Приёмка 6: первый прогон — ``preempt_repeat`` False, повтор — True; снятая — ``refused``/``preempted``."""
    stand.executor()
    stand.ordinary("status", "run")
    stand.stop_class("stop", metadata={"observe": "full"})
    observer = Observer()
    stand.cm.add_observer("f1c", observer)
    stand.running("status", "D")
    stand.queue("run", "D")
    message = {"command": "stop", "data": {"device_id": "D"}, "sender": "gui", "origin": "button"}

    bounded(lambda: stand.cm.handle_command(message))
    stand.release_all()
    stand.drain()

    assert observer.marks("run") == [("refused", "preempted", False)]
    assert observer.marks("stop") == [
        ("received", "", False),
        ("finished", "", False),
        ("received", "", True),
        ("finished", "", True),
    ]
    stop_ctx = [ctx for _phase, ctx in observer.calls if ctx["command"] == "stop"]
    assert [(ctx["sender"], ctx["origin"]) for ctx in stop_ctx] == [("gui", "button")] * 4


def test_acc06_ctx_always_eleven_keys(stand: Stand) -> None:
    """Приёмка 6 / Д3: ``preempt_repeat`` в ``ctx`` есть всегда (11 ключей) и берётся не из полей сообщения."""
    observer = Observer()
    stand.cm.add_observer("f1c", observer)
    assert stand.cm.register_command("ping", lambda data: {"success": True}, metadata={"observe": "full"}) is True

    bounded(lambda: stand.cm.handle_command({"command": "ping", "data": {}, "preempt_repeat": True}))

    assert len(observer.calls) == 2
    for _phase, ctx in observer.calls:
        assert sorted(ctx) == [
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
        assert ctx["preempt_repeat"] is False


def test_acc06_failed_repeat_one_warning_and_no_reply(stand: Stand) -> None:
    """Приёмка 6 / Д3: неуспешный повтор — один WARNING и одна метрика ошибки; отправителю ответ не идёт."""
    stand.executor()
    stand.ordinary("status")
    calls: list[int] = []

    def stop(data: dict) -> dict:
        calls.append(1)
        if len(calls) == 1:
            return {"success": True, "did": "stop"}
        return {"success": False, "error": "repeat_failed"}

    stand.stop_class("stop", handler=stop)
    stand.running("status", "D")
    sender = Reply()

    assert stand.call("stop", "D", reply=sender) == STOP_OK
    stand.release_all()
    stand.drain()

    assert len(calls) == 2
    assert sender.got() == []
    warnings = stand.log.of("warning")
    assert len(warnings) == 1 and "repeat_failed" in warnings[0], warnings
    assert stand.stats.of(_ERRORS) == [{"command": "stop"}]
    assert [tags for tags in stand.stats.of(_SUCCESS) if tags == {"command": "stop"}] == [{"command": "stop"}]


# ---------------------------------------------------------------------------
# Приёмка 9 (Д6): metadata["preempts"]
# ---------------------------------------------------------------------------


def test_acc09_metadata_names_preempted_executor(stand: Stand) -> None:
    """Приёмка 9: у стоп-команды ``metadata["preempts"] == "io"``, ключа ``executor`` нет."""
    stand.executor()
    stand.stop_class("stop", metadata={"description": "d", "preempts": "smuggled"})

    metadata = stand.cm.get_command_info("stop")["metadata"]

    assert metadata["preempts"] == "io"
    assert metadata["description"] == "d"
    assert "executor" not in metadata


def test_acc09_smuggled_preempts_hidden_on_register(stand: Stand) -> None:
    """Приёмка 9 / Д6: ``preempts`` из ``metadata`` вызывающего при регистрации убирается."""
    assert stand.cm.register_command("ping", lambda d: d, metadata={"preempts": "io", "description": "d"}) is True

    assert stand.cm.get_command_info("ping")["metadata"] == {"description": "d"}


def test_acc09_smuggled_preempts_hidden_on_overwrite(stand: Stand) -> None:
    """Приёмка 9 / Д6: то же через ``overwrite_command``."""
    assert stand.cm.register_command("ping", lambda d: d) is True

    assert stand.cm.overwrite_command("ping", lambda d: d, metadata={"preempts": "io", "description": "d"}) is True

    assert stand.cm.get_command_info("ping")["metadata"] == {"description": "d"}


def test_acc09_smuggled_preempts_hidden_on_update(stand: Stand) -> None:
    """Приёмка 9 / Д6: ``update_command_metadata`` чужое значение не принимает."""
    assert stand.cm.register_command("ping", lambda d: d) is True

    assert stand.cm.update_command_metadata("ping", {"preempts": "io", "description": "d"}) is True

    assert stand.cm.get_command_info("ping")["metadata"] == {"description": "d"}


@pytest.mark.parametrize("new_metadata", [{"description": "d"}, {"description": "d", "preempts": "evil"}])
def test_acc09_update_keeps_real_preempts(stand: Stand, new_metadata: dict) -> None:
    """Приёмка 9 / Д6: ``update_command_metadata`` настоящее значение у ``stop`` не стирает и не подменяет."""
    stand.executor()
    stand.stop_class("stop")

    assert stand.cm.update_command_metadata("stop", dict(new_metadata)) is True

    metadata = stand.cm.get_command_info("stop")["metadata"]
    assert metadata["preempts"] == "io"
    assert metadata["description"] == "d"


# ---------------------------------------------------------------------------
# Приёмка 10-13: несколько стоп-команд
# ---------------------------------------------------------------------------


def test_acc10_two_stop_class_commands_repeat(stand: Stand) -> None:
    """Приёмка 10: ``stop`` D, ``clear_queue`` D при исполняемой ``move`` D."""
    stand.executor()
    stand.ordinary("move")
    stand.stop_class("stop", "clear_queue")
    stand.running("move", "D")

    stand.call("stop", "D")
    stand.call("clear_queue", "D")
    stand.release_all()
    stand.drain()

    if REPEAT_ONLY_LAST:
        expected = ["stop", "clear_queue", "move", "clear_queue"]
    else:
        expected = ["stop", "clear_queue", "move", "stop", "clear_queue"]
    assert stand.wire("D") == expected
    assert stand.log.of("warning") == []


def test_acc12_five_stops_one_repeat_silent(stand: Stand) -> None:
    """Приёмка 12: пять ``stop`` — один повтор; заменённые повторы молчат (ни WARNING, ни метрики, ни фазы)."""
    stand.executor()
    stand.ordinary("move")
    stand.stop_class("stop", metadata={"observe": "full"})
    observer = Observer()
    stand.cm.add_observer("f1c", observer)
    stand.running("move", "D")

    for _ in range(5):
        assert stand.call("stop", "D") == STOP_OK
    stand.release_all()
    stand.drain()

    assert stand.wire("D") == ["stop", "stop", "stop", "stop", "stop", "move", "stop"]
    assert stand.log.of("warning") == []
    assert stand.stats.of(_ERRORS) == []
    assert [phase for phase, _by, _mark in observer.marks("stop")] == ["received", "finished"] * 6


def test_acc11_targets_all_keeps_foreign_repeat(stand: Stand) -> None:
    """Приёмка 11: ``targets="all"`` чужой повтор не снимает; WARNING нет."""
    stand.executor()
    stand.ordinary("run")
    stand.stop_class("stop")
    stand.park_all()
    stand.running("run", "A")

    stand.call("stop", "A")
    stand.call("park_all", data={})
    stand.release_all()
    stand.drain()

    assert stand.wire("A") == ["stop", "run", "stop"]
    assert stand.wire("R") == ["park"]
    assert stand.log.of("warning") == []


def test_acc13_waiting_repeat_counts_as_busy(stand: Stand) -> None:
    """Приёмка 13: рабочий занят прибором B, повтор ``park`` D ждёт, ``stop`` D."""
    stand.executor(max_workers=1)
    stand.ordinary("move", "status")
    stand.stop_class("park", "stop")
    move_d = stand.running("move", "D")
    gate_b = stand.hold("status", "B")
    stand.queue("status", "B")

    stand.call("park", "D")
    stand.release("move", "D")
    move_d.wait()
    assert gate_b.started.wait(WAIT_S), "рабочий не взял status B (повтор обогнал ждущую команду?)"
    stand.call("stop", "D")
    stand.release("status", "B")
    stand.drain()

    if REPEAT_ONLY_LAST:
        expected = ["park", "move", "stop", "stop"]
    else:
        expected = ["park", "move", "stop", "park", "stop"]
    assert stand.wire("D") == expected


# ---------------------------------------------------------------------------
# Приёмка 14: стоп со своим исполнителем (targets="all")
# ---------------------------------------------------------------------------


def _park_scene(stand: Stand) -> tuple[Reply, threading.Event]:
    stand.executor("io")
    stand.executor("stop_ex", max_workers=1, max_pending=1)
    stand.ordinary("status", "run")
    stand.park_all(executor="stop_ex")
    stand.running("status", "A")
    run_a = stand.queue("run", "A")
    return run_a, stand.occupy("stop_ex")


def test_acc14_cancel_before_own_executor_submit(stand: Stand) -> None:
    """Приёмка 14 (часть 1): ждущая ``run`` A снята ДО возврата ``handle_command``, даже когда ``stop_ex`` занят."""
    run_a, release_stop_ex = _park_scene(stand)
    park = Reply()

    def call_and_snapshot() -> tuple[Any, list[Any]]:
        ret = stand.cm.handle_command({"command": "park_all", "data": {}}, reply=park)
        return ret, run_a.got()

    ret, at_return = bounded(call_and_snapshot)

    assert ret is DEFERRED
    assert at_return == [PREEMPTED]
    assert stand.wire("R") == []
    release_stop_ex.set()
    assert park.wait() == [{"success": True, "did": "park_all"}]
    assert stand.wire("R") == ["park"]


def test_acc14_cancelled_stays_cancelled_on_executor_busy(stand: Stand) -> None:
    """Приёмка 14 (часть 2): очередь ``stop_ex`` полна -> ``executor_busy``, а ждущая ``run`` A всё равно снята."""
    run_a, release_stop_ex = _park_scene(stand)
    bounded(lambda: stand.executors["stop_ex"].submit(lambda: "q", frozenset({"q"}), Reply()))
    park = Reply()

    assert stand.call("park_all", data={}, reply=park) is DEFERRED

    assert park.got() == [EXECUTOR_BUSY]
    assert run_a.got() == [PREEMPTED]
    release_stop_ex.set()
    stand.release_all()
    stand.drain("io")
    assert stand.wire("R") == []
    assert stand.wire("A") == ["status"]


def test_acc14_cancel_without_reply(stand: Stand) -> None:
    """Приёмка 14 / Д2(а): без ``reply`` снятие делается тоже."""
    run_a, _release_stop_ex = _park_scene(stand)

    assert stand.call("park_all", data={}) == {"success": True, "did": "park_all"}

    assert run_a.got() == [PREEMPTED]


# ---------------------------------------------------------------------------
# Приёмка 15-17: нет ключа, бросающие reply / cancel_pending / обработчик
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [{}, {"device_id": ""}, {"device_id": ["SECRET-VALUE-7"]}],
    ids=["missing", "empty", "not_str"],
)
def test_acc15_no_key_no_preempt_one_warning(stand: Stand, data: dict) -> None:
    """Приёмка 15: нет годного ключа — обработчик отвечает как без ``preempts``, очередь не тронута, один WARNING."""
    stand.executor()
    stand.ordinary("status", "run")
    stand.stop_class("stop")
    stand.running("status", "A")
    run_a = stand.queue("run", "A")
    expected = plain_answer(lambda d: {"success": True, "did": "stop"}, data)

    answer = stand.call("stop", data=dict(data))

    assert answer == STOP_OK
    assert repr(answer) == repr(expected)
    assert run_a.got() == []
    warnings = stand.log.of("warning")
    assert len(warnings) == 1, warnings
    assert "SECRET-VALUE-7" not in warnings[0]
    stand.release_all()
    stand.drain()
    assert run_a.got() == [RUN_OK]
    assert stand.wire("?") == ["stop"]
    assert stand.wire("A") == ["status", "run"]


def test_acc16_reply_base_exception_still_stops(stand: Stand) -> None:
    """Приёмка 16: ``reply`` снятой бросил ``BaseException`` — остальные отвечены, стоп и повтор есть."""
    stand.executor()
    stand.ordinary("status", "run")
    stand.stop_class("stop")
    stand.running("status", "A")
    bad = stand.queue("run", "A", reply=Reply(raises=_Abort("reply")))
    other = stand.queue("status", "A")

    with pytest.raises(_Abort):
        stand.call("stop", "A")

    assert bad.got() == [PREEMPTED]
    assert other.got() == [PREEMPTED]
    assert stand.wire("A") == ["stop"]
    stand.release_all()
    stand.drain()
    assert stand.wire("A") == ["stop", "status", "stop"]


class _BrokenCancel(KeyedExecutor):
    """Внесение отказа: настоящее снятие, затем ``RuntimeError`` из ``cancel_pending``."""

    def cancel_pending(self, key: frozenset[str] | None) -> tuple[int, bool]:
        super().cancel_pending(key)
        raise RuntimeError("cancel_pending broke")


def test_acc16_cancel_exception_counts_as_busy_one_error(stand: Stand) -> None:
    """Приёмка 16 / Д2(д): ``cancel_pending`` бросил ``Exception`` — ``busy = True``, одна ERROR, обычный ответ."""
    stand.executor(cls=_BrokenCancel)
    stand.stop_class("stop")

    answer = stand.call("stop", "D")  # прибор свободен: повтор есть только из-за busy = True
    stand.drain()

    assert answer == STOP_OK
    assert stand.wire("D") == ["stop", "stop"]
    assert len(stand.log.of("error")) == 1, stand.log.of("error")


def _raising_first(stand: Stand, exc: BaseException) -> Callable[[dict], dict]:
    calls: list[int] = []

    def stop(data: dict) -> dict:
        calls.append(1)
        stand.wire("D").append("stop")
        if len(calls) == 1:
            raise exc
        return {"success": True, "did": "stop"}

    return stop


def test_acc17_exception_answer_unchanged_repeat_queued(stand: Stand) -> None:
    """Приёмка 17: ``Exception`` на первом вызове — ответ-ошибка как без ``preempts``, повтор поставлен."""

    def always_raises(data: dict) -> dict:
        raise RuntimeError("stop broke")

    expected = plain_answer(always_raises, {"device_id": "D"})
    stand.executor()
    stand.ordinary("status")
    stand.stop_class("stop", handler=_raising_first(stand, RuntimeError("stop broke")))
    stand.running("status", "D")

    answer = stand.call("stop", "D")

    assert answer["status"] == "error"
    assert repr(answer) == repr(expected)
    stand.release_all()
    stand.drain()
    assert stand.wire("D") == ["stop", "status", "stop"]


def test_acc17_base_exception_propagates_repeat_queued(stand: Stand) -> None:
    """Приёмка 17: ``BaseException`` обработчика вышла наружу, повтор всё равно поставлен."""
    stand.executor()
    stand.ordinary("status")
    stand.stop_class("stop", handler=_raising_first(stand, _Abort("first")))
    stand.running("status", "D")

    with pytest.raises(_Abort):
        stand.call("stop", "D")

    stand.release_all()
    stand.drain()
    assert stand.wire("D") == ["stop", "status", "stop"]


@pytest.mark.parametrize("exc_type", [_Abort, SystemExit])
def test_acc17_repeat_base_exception_one_error_executor_alive(stand: Stand, exc_type: type) -> None:
    """Приёмка 17: ``BaseException`` и на повторе — одна ERROR, исполнитель жив для другого прибора."""
    stand.executor(max_workers=1)
    stand.ordinary("status")

    def stop(data: dict) -> dict:
        stand.wire("D").append("stop")
        raise exc_type("stop")

    stand.stop_class("stop", handler=stop)
    stand.running("status", "D")
    with pytest.raises(exc_type):
        stand.call("stop", "D")
    errors_before = len(stand.log.of("error"))

    stand.release_all()
    stand.drain()
    other = stand.queue("status", "E")

    assert other.wait() == [STATUS_OK]
    assert stand.wire("D") == ["stop", "status", "stop"]
    assert len(stand.log.of("error")) - errors_before == 1, stand.log.of("error")
    assert stand.stats.of(_ERRORS) == [{"command": "stop"}]
    assert [text for level, text in stand.ex_logs["io"].records if level == "ERROR"] == []


# ---------------------------------------------------------------------------
# Приёмка 18-20, 22
# ---------------------------------------------------------------------------


def test_acc18_stop_from_running_operation_of_same_device(stand: Stand) -> None:
    """Приёмка 18: ``stop`` D из исполняемой на ``io`` операции D — повтор встаёт ПОСЛЕ неё."""
    stand.executor()
    stand.stop_class("stop")

    def move(data: dict) -> dict:
        stand.cm.handle_command({"command": "stop", "data": {"device_id": "D"}})
        stand.wire("D").append("move")
        return {"success": True, "did": "move"}

    assert stand.cm.register_command("move", move, executor="io", key_from="device_id") is True

    assert stand.queue("move", "D").wait() == [{"success": True, "did": "move"}]
    stand.drain()

    assert stand.wire("D") == ["stop", "move", "stop"]


@pytest.mark.parametrize("full_message", [False, True], ids=["data_handler", "full_message_handler"])
def test_acc19_repeat_gets_snapshot(stand: Stand, full_message: bool) -> None:
    """Приёмка 19: обработчик на первом прогоне чистит ``data`` — повтор получает прежний ``device_id``."""
    stand.executor()
    stand.ordinary("status")
    seen: list[Any] = []

    def stop(payload: dict) -> dict:
        data = payload["data"] if full_message else payload
        seen.append(data.get("device_id"))
        if len(seen) == 1:
            data.clear()
            if full_message:
                payload.pop("data")
        return {"success": True, "did": "stop"}

    stand.stop_class("stop", handler=stop, expects_full_message=full_message)
    stand.running("status", "D")

    assert stand.call("stop", "D") == STOP_OK
    stand.release_all()
    stand.drain()

    assert seen == ["D", "D"]


def test_acc20_repeat_refused_system_stopping(stand: Stand) -> None:
    """Приёмка 20: обработчик закрыл ``io`` — один WARNING о повторе, фаза ``refused`` повтора, ответ прежний."""
    io = stand.executor()
    stand.ordinary("status")

    def stop(data: dict) -> dict:
        io.request_stop()
        return {"success": True, "did": "stop"}

    stand.stop_class("stop", handler=stop, metadata={"observe": "full"})
    observer = Observer()
    stand.cm.add_observer("f1c", observer)
    status = stand.running("status", "D")
    sender = Reply()

    answer = stand.call("stop", "D", reply=sender)

    assert answer == STOP_OK
    assert sender.got() == []
    warnings = stand.log.of("warning")
    assert len(warnings) == 1 and "system_stopping" in warnings[0], warnings
    assert stand.stats.of(_ERRORS) == [{"command": "stop"}]
    assert observer.marks("stop") == [
        ("received", "", False),
        ("finished", "", False),
        ("refused", "system_stopping", True),
    ]
    stand.release_all()
    assert status.wait() == [STATUS_OK]


def test_acc22_overwrite_removes_preempt(stand: Stand) -> None:
    """Приёмка 22: после ``overwrite_command`` без ``preempts`` очередь этой командой не снимается."""
    stand.executor()
    stand.ordinary("status", "run")
    stand.stop_class("stop")
    # контроль: до перезаписи эта же команда очередь снимает
    stand.running("status", "C")
    control = stand.queue("run", "C")
    stand.call("stop", "C")
    assert control.got() == [PREEMPTED]

    assert stand.cm.overwrite_command("stop", stand.device("stop")) is True
    stand.running("status", "A")
    run_a = stand.queue("run", "A")

    assert stand.call("stop", "A") == STOP_OK

    assert run_a.got() == []
    assert "preempts" not in stand.cm.get_command_info("stop")["metadata"]
    stand.release_all()
    stand.drain()
    assert run_a.got() == [RUN_OK]
    assert stand.wire("A") == ["stop", "status", "run"]


# ---------------------------------------------------------------------------
# Приёмка 21 (Д1): отказы регистрации
# ---------------------------------------------------------------------------


class _NoCancelAdapter:
    """Как адаптер PM: ``submit`` есть, ``cancel_pending`` нет."""

    def submit(self, action: Any, key: Any, reply: Any, *, inline_if_idle: bool = False) -> bool:
        return True


class _CancelNotCallable(_NoCancelAdapter):
    cancel_pending = 5


def _assert_refused(stand: Stand, cm: CommandManager, kwargs: dict, forbidden: str | None) -> None:
    before = len(stand.log.of("warning"))

    result = bounded(lambda: cm.register_command("bad", lambda d: d, **kwargs))

    assert result is False
    warnings = stand.log.of("warning")[before:]
    assert len(warnings) == 1, warnings
    assert cm.get_command_info("bad") is None
    if forbidden is not None:
        assert forbidden not in warnings[0], warnings[0]


@pytest.mark.parametrize(
    ("kwargs", "forbidden"),
    [
        pytest.param({"preempts": "", "executor": "stop_ex", "targets": "all"}, None, id="empty_str"),
        pytest.param({"preempts": 914273, "executor": "stop_ex", "targets": "all"}, "914273", id="not_str"),
        pytest.param(
            {"preempts": "SECRET-NAME-91", "executor": "stop_ex", "targets": "all"},
            "SECRET-NAME-91",
            id="unknown_name",
        ),
        pytest.param({"preempts": "adapter", "executor": "stop_ex", "targets": "all"}, None, id="no_cancel_pending"),
        pytest.param(
            {"preempts": "not_callable", "executor": "stop_ex", "targets": "all"}, None, id="cancel_not_callable"
        ),
        pytest.param({"preempts": "io"}, None, id="neither_key_from_nor_targets"),
        pytest.param({"preempts": "io", "key_from": "device_id", "executor": "stop_ex"}, None, id="key_from_executor"),
        pytest.param({"preempts": "io", "targets": "all", "executor": "io"}, None, id="same_object_by_name"),
    ],
)
def test_acc21_registration_refused(stand: Stand, kwargs: dict, forbidden: str | None) -> None:
    """Приёмка 21: отказ Д1 — ``False``, ровно один WARNING без значения негодного аргумента, команды нет."""
    stand.executor("io")
    stand.executor("stop_ex")
    stand.registry.register("adapter", _NoCancelAdapter())
    stand.registry.register("not_callable", _CancelNotCallable())

    _assert_refused(stand, stand.cm, kwargs, forbidden)


def test_acc21_same_object_passed_as_object(stand: Stand) -> None:
    """Приёмка 21: ``executor`` — тот же объект, что и ``preempts``, переданный объектом."""
    io = stand.executor("io")

    _assert_refused(stand, stand.cm, {"preempts": "io", "targets": "all", "executor": io}, None)


def test_acc21_no_registry(stand: Stand) -> None:
    """Приёмка 21: у менеджера нет реестра исполнителей."""
    stop_ex = stand.executor("stop_ex")
    cm = CommandManager("f1c-noreg", managers={"logger": stand.log})
    assert cm.initialize() is True
    try:
        _assert_refused(stand, cm, {"preempts": "io", "targets": "all", "executor": stop_ex}, None)
    finally:
        cm.shutdown()


def test_acc21_both_key_from_and_targets(stand: Stand) -> None:
    """Приёмка 21: заданы и ``key_from``, и ``targets``. Контроль: с одним ``key_from`` регистрация проходит."""
    stand.executor("io")
    stand.stop_class("good")

    _assert_refused(stand, stand.cm, {"preempts": "io", "key_from": "device_id", "targets": "all"}, None)


# ---------------------------------------------------------------------------
# Приёмка 23 (Д7): служебная запись никогда не исполняется на месте
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "parent_key"),
    [
        pytest.param({"max_workers": 1}, frozenset({"D"}), id="key_inside_parent"),
        pytest.param({"serial": True}, frozenset({"Z"}), id="serial"),
        pytest.param({"max_workers": 1}, None, id="parent_all_keys"),
    ],
)
def test_acc23_sticky_from_action_is_queued(stand: Stand, kwargs: dict, parent_key: frozenset[str] | None) -> None:
    """Приёмка 23: служебная из ``action`` встаёт в очередь, ``True``, ждущая с тем же именем снята до возврата."""
    ex = stand.executor(**kwargs)
    key = frozenset({"D"})
    wire: list[str] = []
    out: dict[str, Any] = {}
    gate = Gate()
    stand.extra_releases.append(gate.release)
    waiting = Reply()
    nested = Reply()

    def writes(mark: str) -> Callable[[], str]:
        def action() -> str:
            wire.append(mark)
            return mark

        return action

    def parent() -> str:
        gate.started.set()
        gate.release.wait(HOLD_S)
        out["ret"] = ex.submit(writes("nested"), key, nested, sticky="s")
        out["nested_at_return"] = nested.got()
        out["waiting_at_return"] = waiting.got()
        wire.append("P")
        return "P"

    parent_reply = Reply()
    assert bounded(lambda: ex.submit(parent, parent_key, parent_reply)) is True
    assert gate.started.wait(WAIT_S)
    assert bounded(lambda: ex.submit(writes("s-wait"), key, waiting, sticky="s")) is True

    gate.release.set()
    assert parent_reply.wait() == ["P"]
    stand.drain()

    assert out == {"ret": True, "nested_at_return": [], "waiting_at_return": [PREEMPTED]}
    assert wire == ["P", "nested"]
    assert nested.got() == ["nested"]
    assert waiting.got() == [PREEMPTED]
