# -*- coding: utf-8 -*-
"""Hazard-тесты автора задачи 1.7: наблюдатель команд в ``CommandManager`` (ADR-CMD-008).

Гонки подписки и снятия, подписка и снятие из callback, брошенный ``dispatch``, замена по имени,
режим вызова, отказ своего исполнителя и ``BaseException`` наблюдателя (поправки 15 и 17).

Правила стенда: всё, что может зависнуть, — в daemon-потоке с дедлайном join; ожидания — литералы;
``CommandManager`` настоящий, двойники — только приёмники слотов ``logger``/``stats`` и исполнитель
с одним методом ``submit``.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager

_OK = {"success": True}


def run_bounded(fn: Callable[[], Any], timeout: float = 5.0) -> Any:
    """Выполнить ``fn`` в daemon-потоке; не уложилась — провал (зависание), исключение — дальше."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 — пробросим в потоке теста
            box["exc"] = exc

    t = threading.Thread(target=target, name="observer-hazard-probe", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        pytest.fail(f"вызов не вернулся за {timeout} с (зависание)")
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


class LogRec:
    """Слот ``logger``: записи по уровням."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.records: list[tuple[str, str]] = []

    def _add(self, level: str, message: Any) -> None:
        with self._lock:
            self.records.append((level, str(message() if callable(message) else message)))

    def debug(self, message: Any, **kw: Any) -> None:
        self._add("debug", message)

    def info(self, message: Any, **kw: Any) -> None:
        self._add("info", message)

    def warning(self, message: Any, **kw: Any) -> None:
        self._add("warning", message)

    def error(self, message: Any, **kw: Any) -> None:
        self._add("error", message)

    def critical(self, message: Any, **kw: Any) -> None:
        self._add("critical", message)

    def warnings(self, prefix: str) -> list[str]:
        with self._lock:
            return [text for level, text in self.records if level == "warning" and text.startswith(prefix)]


class StatsRec:
    """Слот ``stats``: счётчики."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.metrics: list[tuple[str, Any, dict]] = []

    def record_metric(self, name: str, value: Any = 1, tags: dict | None = None) -> None:
        with self._lock:
            self.metrics.append((name, value, dict(tags or {})))

    def record_timing(self, name: str, duration: float, tags: dict | None = None) -> None:
        pass

    def names(self) -> list[str]:
        with self._lock:
            return [name for name, _value, _tags in self.metrics]


class Recorder:
    """Наблюдатель-самописец, потокобезопасный."""

    def __init__(self, label: str, journal: list[tuple[str, str, str]] | None = None) -> None:
        self.label = label
        self._lock = threading.Lock()
        self.calls: list[tuple[str, dict]] = []
        self.journal = journal  # общий порядок вызовов разных наблюдателей

    def __call__(self, phase: str, ctx: dict) -> None:
        with self._lock:
            self.calls.append((phase, ctx))
        if self.journal is not None:
            self.journal.append((self.label, phase, ctx["command"]))

    def phases(self) -> list[str]:
        with self._lock:
            return [phase for phase, _ctx in self.calls]


class InlineExecutor:
    """Свой исполнитель: ``submit`` отвечает отказом сразу, на потоке подачи, ``action`` не зовёт."""

    name = "inline"

    def __init__(self) -> None:
        self.refusal: Any = {"success": False, "error": "system_stopping"}

    def submit(self, action: Callable[[], Any], key: Any, reply: Callable[[Any], None]) -> None:
        reply(self.refusal)


def make_cm(name: str = "hazard") -> tuple[CommandManager, LogRec, StatsRec]:
    log, stats = LogRec(), StatsRec()
    cm = CommandManager(name, managers={"logger": log, "stats": stats})
    assert cm.initialize() is True
    return cm, log, stats


# ---------------------------------------------------------------------------
# гонки и реентерабельность набора наблюдателей
# ---------------------------------------------------------------------------


def test_add_remove_while_commands_run():
    """4 потока команд и поток подписки/снятия: исключений нет, постоянные подписчики не теряют ни одной фазы."""
    cm = CommandManager("race")
    assert cm.initialize() is True
    assert cm.register_command("full.run", lambda d: {"success": True}, metadata={"observe": "full"})

    counts = {"steady.1": 0, "steady.2": 0, "steady.3": 0}
    counts_lock = threading.Lock()

    def steady(label: str) -> Callable[[str, dict], None]:
        def callback(phase: str, ctx: dict) -> None:
            with counts_lock:
                counts[label] += 1
            time.sleep(0)  # отдать GIL посреди обхода: окно для add/remove соседнего потока

        return callback

    transient_calls = [0]

    def transient(phase: str, ctx: dict) -> None:
        transient_calls[0] += 1
        time.sleep(0)

    cm.add_observer("steady.1", steady("steady.1"))
    cm.add_observer("steady.2", steady("steady.2"))
    cm.add_observer("steady.3", steady("steady.3"))

    per_thread = 300
    errors: list[BaseException] = []
    errors_lock = threading.Lock()
    stop = threading.Event()

    def commands() -> None:
        try:
            for _ in range(per_thread):
                ret = cm.handle_command({"command": "full.run", "data": {}})
                assert ret == {"success": True}
        except BaseException as exc:  # noqa: BLE001 — собрать и показать в потоке теста
            with errors_lock:
                errors.append(exc)

    mutations = [0]

    def mutator() -> None:
        try:
            index = 0
            while not stop.is_set():
                name = f"transient.{index % 4}"
                cm.add_observer(name, transient)
                time.sleep(0)
                cm.remove_observer(name)
                index += 1
            mutations[0] = index
        except BaseException as exc:  # noqa: BLE001
            with errors_lock:
                errors.append(exc)

    workers = [threading.Thread(target=commands, name=f"cmd-{i}", daemon=True) for i in range(4)]
    churn = threading.Thread(target=mutator, name="observer-churn", daemon=True)
    churn.start()
    for t in workers:
        t.start()
    for t in workers:
        t.join(10.0)
    stop.set()
    churn.join(10.0)

    assert [t.name for t in workers + [churn] if t.is_alive()] == [], "поток не завершился за 10 с"
    assert errors == []
    # 4 потока x 300 команд x 2 фазы (received, finished) — каждому постоянному подписчику.
    assert counts == {"steady.1": 2400, "steady.2": 2400, "steady.3": 2400}
    assert mutations[0] > 0
    assert transient_calls[0] > 0, "временные подписчики хоть раз попали в снимок"


def test_observer_removes_itself_inside_callback():
    """Снятие себя и подписка соседа из callback: без зависания; текущая фаза идёт по снимку."""
    cm, _log, _stats = make_cm()
    assert cm.register_command("full.run", lambda d: {"success": True}, metadata={"observe": "full"})
    journal: list[tuple[str, str, str]] = []
    first, late, last = Recorder("first", journal), Recorder("late", journal), Recorder("last", journal)
    removed: list[bool] = []

    def first_cb(phase: str, ctx: dict) -> None:
        first(phase, ctx)
        if phase == "received":
            cm.add_observer("late", late)  # подписка из callback

    def leaving(phase: str, ctx: dict) -> None:
        journal.append(("leaving", phase, ctx["command"]))
        removed.append(cm.remove_observer("leaving"))  # снятие себя из callback

    cm.add_observer("first", first_cb)
    cm.add_observer("leaving", leaving)
    cm.add_observer("last", last)

    ret = run_bounded(lambda: cm.handle_command({"command": "full.run", "data": {}}))

    assert ret == {"success": True}
    assert removed == [True]
    assert journal == [
        ("first", "received", "full.run"),
        ("leaving", "received", "full.run"),
        ("last", "received", "full.run"),  # снят сосед перед ним — фаза идёт по снимку
        ("first", "finished", "full.run"),
        ("last", "finished", "full.run"),
        ("late", "finished", "full.run"),  # подписан в received — получает следующую фазу
    ]

    journal.clear()
    run_bounded(lambda: cm.handle_command({"command": "full.run", "data": {}}))
    assert [who for who, _p, _c in journal] == ["first", "last", "late", "first", "last", "late"]


def test_replaced_observer_keeps_position():
    """Поправка 17: замена по имени сохраняет место в порядке подписки."""
    cm, _log, _stats = make_cm()
    assert cm.register_command("full.run", lambda d: {"success": True}, metadata={"observe": "full"})
    journal: list[tuple[str, str, str]] = []
    cm.add_observer("a", Recorder("a", journal))
    cm.add_observer("b", Recorder("b-old", journal))
    cm.add_observer("c", Recorder("c", journal))
    cm.add_observer("b", Recorder("b-new", journal))

    run_bounded(lambda: cm.handle_command({"command": "full.run", "data": {}}))

    assert [(who, phase) for who, phase, _c in journal] == [
        ("a", "received"),
        ("b-new", "received"),
        ("c", "received"),
        ("a", "finished"),
        ("b-new", "finished"),
        ("c", "finished"),
    ]


# ---------------------------------------------------------------------------
# исходы и режим вызова
# ---------------------------------------------------------------------------


def test_dispatch_raised_gives_finished():
    """``dispatch`` бросил (путь без исполнителя): ``finished`` с ``result=None``, ``ok=False``; исключение — дальше."""
    cm, _log, stats = make_cm()
    assert cm.register_command("full.run", lambda d: {"success": True}, metadata={"observe": "full"})
    assert cm.register_command("plain.run", lambda d: {"success": True})
    obs = Recorder("obs")
    cm.add_observer("obs", obs)

    boom = RuntimeError("dispatch broke")

    def broken_dispatch(message: dict, key_field: str = "command", data_field: str = "data") -> Any:
        raise boom

    cm.dispatcher.dispatch = broken_dispatch  # type: ignore[method-assign]

    with pytest.raises(RuntimeError) as caught:
        run_bounded(lambda: cm.handle_command({"command": "full.run", "sender": "gui", "data": {"k": 1}}))
    assert caught.value is boom

    assert obs.phases() == ["received", "finished"]
    finished = obs.calls[1][1]
    dur_ms = finished["dur_ms"]
    assert isinstance(dur_ms, float) and 0.0 <= dur_ms < 1000.0
    assert finished == {
        "command": "full.run",
        "phase": "finished",
        "refused_by": "",
        "tag": "",
        "sender": "gui",
        "data": {"k": 1},
        "result": None,
        "ok": False,
        "dur_ms": dur_ms,
    }
    # Как до 1.7: брошенный dispatch исход не учитывает.
    assert "command_manager.command.execution.errors" not in stats.names()
    assert "command_manager.command.execution.success" not in stats.names()

    # Команда без observe: исключение то же, фаз нет.
    obs.calls.clear()
    with pytest.raises(RuntimeError):
        run_bounded(lambda: cm.handle_command({"command": "plain.run", "data": {}}))
    assert obs.calls == []


def test_observe_mode_read_once_per_call():
    """Поправка 17: режим читается один раз на вызов; смена ``metadata`` в ``received`` не снимает ``finished``."""
    cm, _log, _stats = make_cm()
    assert cm.register_command(
        "full.run", lambda d: {"success": True}, metadata={"observe": "full", "observe_tag": "t"}
    )
    seen: list[tuple[str, Any]] = []

    def switching(phase: str, ctx: dict) -> None:
        seen.append((phase, ctx["tag"]))
        if phase == "received":
            assert cm.update_command_metadata("full.run", {"observe": "off", "observe_tag": "changed"})

    cm.add_observer("obs", switching)

    run_bounded(lambda: cm.handle_command({"command": "full.run", "data": {}}))
    assert seen == [("received", "t"), ("finished", "t")]

    # Следующий вызов читает режим заново: теперь "off" — ни одной фазы.
    run_bounded(lambda: cm.handle_command({"command": "full.run", "data": {}}))
    assert seen == [("received", "t"), ("finished", "t")]


def test_custom_executor_refusal_code():
    """Поправка 17: ``refused_by`` — ``result["error"]`` непустой ``str``, иначе ``"unknown"``."""
    cm, log, _stats = make_cm()
    ex = InlineExecutor()
    assert cm.register_command("job.run", lambda d: {"success": True}, executor=ex, key_from="process_name")
    obs = Recorder("obs")
    cm.add_observer("obs", obs)

    weird = object()
    cases: list[tuple[Any, str]] = [
        ({"success": False, "error": "custom_stop"}, "custom_stop"),
        ({"success": False}, "unknown"),
        ({"success": False, "error": ""}, "unknown"),
        ({"success": False, "error": 5}, "unknown"),
        ("refused-as-text", "unknown"),
        (weird, "unknown"),
    ]
    for refusal, code in cases:
        ex.refusal = refusal
        obs.calls.clear()
        got: list[Any] = []
        ret = run_bounded(
            lambda: cm.handle_command({"command": "job.run", "data": {"process_name": "p"}}, reply=got.append)
        )
        assert ret is DEFERRED
        assert got == [refusal], "ответ исполнителя доходит без изменений"
        assert [(p, c["refused_by"]) for p, c in obs.calls] == [("refused", code)], refusal
        assert obs.calls[0][1]["result"] is None

    # Поправка 17: без reason и error текст WARNING — "no reason", не "None".
    assert "Command 'job.run' failed: no reason" in log.warnings("Command 'job.run'")


def test_status_error_without_reason_says_no_reason():
    """Поправка 17: ``status == "error"`` без ``reason``/``error`` — тот же текст, что у ``success is False``."""
    cases = [
        ({"status": "error"}, "no reason"),
        ({"status": "error", "message": "M"}, "M"),
        ({"status": "error", "reason": "", "error": "E"}, "E"),
    ]
    for result, text in cases:
        cm, log, _stats = make_cm()
        assert cm.register_command("c.run", lambda d, result=result: dict(result))
        run_bounded(lambda: cm.handle_command({"command": "c.run", "data": {}}))
        assert log.warnings("Command '") == [f"Command 'c.run' failed: {text}"]


class _Abort(BaseException):
    """Не ``Exception``: наблюдатель его не глушит (поправка 17)."""


def test_observer_base_exception_propagates_reply_once():
    """``BaseException`` наблюдателя не ловится; ``reply`` всё равно уходит ровно один раз."""
    cm, _log, stats = make_cm()
    ex = InlineExecutor()
    assert cm.register_command("job.run", lambda d: {"success": True}, executor=ex, key_from="process_name")

    def aborting(phase: str, ctx: dict) -> None:
        raise _Abort()

    cm.add_observer("abort", aborting)
    got: list[Any] = []

    with pytest.raises(_Abort):
        run_bounded(lambda: cm.handle_command({"command": "job.run", "data": {"process_name": "p"}}, reply=got.append))
    assert got == [{"success": False, "error": "system_stopping"}]
    assert "command_manager.observer.errors" not in stats.names(), "BaseException — не сбой наблюдателя"
