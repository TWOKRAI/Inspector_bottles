# -*- coding: utf-8 -*-
"""Task F1p-R — слепые приёмочные литералы R1-R19: проход паузы с закрытым приёмом (правило П-ПАУЗА, редакция 2).

Написаны ДО реализации по ``plans/2026-11-30_device-signal-foundation/tasks/F1p-R.md`` (разделы «DESIGN», «Стенд
приёмки», «LITERALS»). Исполнитель эти тесты не правит.

Стенд — настоящие ``WorkerManager``, ``ExecutorManager``, ``CommandManager``, ``DeviceManager``,
``PluginOrchestrator``. Подделки две: драйвер прибора (его список ``wire`` — «провод») и плагин-двойник
``HubDouble``. Исполнитель ``device_io`` — 4 рабочих с меткой ``preempt_on_pause``.

Сверка идёт тактом 0,05 с; ``t = 0`` — первый такт после ``event.clear()``. Каждый такт и каждая подача идут в
daemon-потоке со сроком ``join``. Задержка фейка прерывается уборкой (``release``), поэтому красный тест не вешает
прогон и не задевает соседний. Ожидаемые значения — литералы из таблицы.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.process_module.plugins.base import (
    PluginContext,
    PluginState,
    ProcessModulePlugin,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager
from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.manager import DeviceManager

PREEMPTED = {"success": False, "error": "preempted"}
OK = {"status": "ok"}
NOT_CONFIRMED = "пауза не подтверждена"
NOT_CONFIRMED_FULL = "pause: пауза не подтверждена — команда ещё исполняется"
RESUME_FAILED = "resume() упал: RuntimeError"

TICK_S = 0.05
CALL_S = 5.0  # срок вызова, который может зависнуть
REPLY_S = 6.0  # срок ожидания ответа команды
ENTER_S = 3.0  # срок входа фейка в call
SETTLE_S = 1.3  # больше интервала повтора 1,0 с: время на лишний вызов хука / лишнюю запись на провод

#: Живой стенд текущего теста: плагин-двойник грузит оркестратор по dotted path и берёт стенд отсюда.
_CURRENT: dict[str, Any] = {}


def bounded(fn: Callable[[], Any], timeout: float = CALL_S) -> Any:
    """``fn`` в daemon-потоке; не уложилась в срок — провал, а не зависание. Исключение пробрасывается."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в поток теста
            box["exc"] = exc

    thread = threading.Thread(target=target, name="f1pr-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с (зависание)"
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


# ---------------------------------------------------------------------------
# Фейк прибора и плагин-двойник
# ---------------------------------------------------------------------------


class FakeVfd(BaseDeviceDriver):
    """Прибор вида ПЧ: ``call`` спит заданную задержку, затем дописывает ``op`` в ``wire``."""

    kind = "vfd"
    pause_action = ("stop", {})

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.wire: list[str] = []
        self.delays: dict[str, float] = {}
        self.entered: dict[str, threading.Event] = {
            op: threading.Event() for op in ("run", "get_status", "stop", "open", "close")
        }
        self.release = threading.Event()  # только уборка: прервать все задержки
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect(self) -> bool:
        self._connected = True
        return True

    def disconnect(self) -> None:
        self._connected = False

    def tick(self, stop_event: Any = None) -> dict | None:
        return None

    def call(self, op: str, args: dict) -> dict:
        self.entered[op].set()
        delay = self.delays.get(op, 0.0)
        if delay:
            self.release.wait(delay)
        self.wire.append(op)
        return {"status": "ok"}


class FakeGate(FakeVfd):
    """Прибор вида ``gate``: паузой не останавливается."""

    kind = "gate"
    pause_action = None


class HubDouble(ProcessModulePlugin):
    """Плагин-двойник хаба: регистрирует команды, ``pause()`` зовёт ``pause_all``; считает вызовы хуков."""

    name = "device_hub"
    category = "hub"

    def __init__(self) -> None:
        super().__init__()
        self.pause_calls: list[float] = []  # time.monotonic() входа в pause()
        self.resume_calls: list[float] = []
        self.pause_raises = 0  # сколько следующих pause() бросают ДО обращения к приборам
        self.resume_raises = 0
        self._manager: DeviceManager | None = None

    def configure(self, ctx: PluginContext) -> None:
        stand = _CURRENT["stand"]
        self._manager = stand.dm
        cm = stand.cm

        def handler(op: str) -> Callable[[dict], dict]:
            def run(data: dict) -> dict:
                return stand.dm.call(data["device_id"], op, {})

            return run

        def park_all(data: dict) -> dict:
            return {"status": "ok"}

        for command, op in (("vfd_run", "run"), ("vfd_get_status", "get_status"), ("gate_open", "open")):
            assert cm.register_command(command, handler(op), executor="device_io", key_from="device_id")
        for command, op in (("vfd_stop", "stop"), ("gate_close", "close")):
            assert cm.register_command(command, handler(op), preempts="device_io", key_from="device_id")
        assert cm.register_command("robot_park_all", park_all, executor="device_io", targets="all")

    def pause(self, ctx: PluginContext) -> None:
        self.pause_calls.append(time.monotonic())
        if self.pause_raises > 0:
            self.pause_raises -= 1
            raise RuntimeError("pause не удался")
        assert self._manager is not None
        self._manager.pause_all(time.monotonic() + 1.5)

    def resume(self, ctx: PluginContext) -> None:
        self.resume_calls.append(time.monotonic())
        if self.resume_raises > 0:
            self.resume_raises -= 1
            raise RuntimeError("resume не удался")


# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------


class Reply:
    """Приёмник ``reply`` одной подачи: все ответы и время первого ответа."""

    def __init__(self) -> None:
        self.payloads: list[Any] = []
        self.sent_at = 0.0
        self.first_at: float | None = None
        self._called = threading.Event()

    def __call__(self, payload: Any) -> None:
        if self.first_at is None:
            self.first_at = time.monotonic()
        self.payloads.append(payload)
        self._called.set()

    def wait(self, timeout: float = REPLY_S) -> Any:
        assert self._called.wait(timeout), f"ответ команды не пришёл за {timeout} с"
        return self.payloads[0]

    @property
    def elapsed(self) -> float:
        assert self.first_at is not None, "ответа нет"
        return self.first_at - self.sent_at


class Stand:
    def __init__(self) -> None:
        self.drivers: dict[str, FakeVfd] = {}
        self.wm = WorkerManager("f1pr-wm")
        self.wm.initialize()
        self.em = ExecutorManager("f1pr-executors", worker_manager=self.wm)
        self.em.initialize()
        self.em.create("device_io", {"max_workers": 4, "preempt_on_pause": True})
        self.cm = CommandManager("f1pr-proc", executors=self.em)
        assert self.cm.initialize() is True
        self.scope = open_scope("f1pr-devices", budget_s=3.0)
        self.dm = DeviceManager(None, spawn=self.scope.spawn)
        self.dm.register_driver_factory("vfd", FakeVfd)
        self.dm.register_driver_factory("gate", FakeGate)
        self.dm.initialize()
        for dev_id in ("p1", "p2"):
            self.add_device(dev_id, "vfd")

        self.event = threading.Event()
        self.event.set()
        self.services = MockProcessServices(name="devices")
        self.services._current_process_status = "running"
        self.services._run_event = self.event
        self.services._run_watch_enabled = lambda: True
        self.services.device_manager = self.dm
        self.services.executor_manager = self.em
        self.services.worker_manager = self.wm
        self.services.command_manager = self.cm
        self.orch: PluginOrchestrator | None = None
        self.t0 = 0.0

    def boot(self) -> None:
        _CURRENT["stand"] = self
        self.orch = PluginOrchestrator(self.services)
        self.orch.load_and_configure_managers([{"plugin_class": f"{__name__}.HubDouble", "plugin_name": "device_hub"}])
        bounded(self.orch.boot)
        errors = [entry["msg"] for entry in self.services.logs if entry["level"] == "ERROR"]
        assert not errors, f"стенд: ошибки загрузки плагина-двойника: {errors}"
        assert self.plugin.state is PluginState.RUNNING

    def add_device(self, dev_id: str, kind: str) -> None:
        self.dm.upsert(
            {
                "id": dev_id,
                "name": dev_id,
                "kind": kind,
                "protocol": "",
                "transport": {"type": "tcp", "host": "127.0.0.1", "port": 50999},
            }
        )
        assert self.dm.connect(dev_id) is True
        driver = self.dm.get_driver(dev_id)
        assert isinstance(driver, FakeVfd)
        self.drivers[dev_id] = driver

    # --- наблюдаемое --------------------------------------------------------

    @property
    def plugin(self) -> HubDouble:
        assert self.orch is not None
        return self.orch.plugins[0]

    def wire(self, dev_id: str) -> list[str]:
        return list(self.drivers[dev_id].wire)

    def reasons(self) -> list[dict]:
        assert self.orch is not None
        return bounded(self.orch.readiness_snapshot)["reasons"]

    def not_confirmed(self) -> list[dict]:
        return [r for r in self.reasons() if r["severity"] == "failure" and NOT_CONFIRMED in r["reason"]]

    def held(self, name: str = "device_io") -> Any:
        return self.em.describe()["executors"][name]["held"]

    # --- действия -----------------------------------------------------------

    def send(self, command: str, dev_id: str | None = None) -> Reply:
        reply = Reply()
        data = {} if dev_id is None else {"device_id": dev_id}

        def call() -> None:
            reply.sent_at = time.monotonic()
            self.cm.handle_command({"command": command, "data": data}, reply=reply)

        bounded(call)
        return reply

    def start_long(self, command: str, dev_id: str, op: str, seconds: float) -> Reply:
        """«X исполняется N с»: задержка фейка N с, и фейк уже вошёл в ``call``."""
        self.drivers[dev_id].delays[op] = seconds
        reply = self.send(command, dev_id)
        assert self.drivers[dev_id].entered[op].wait(ENTER_S), f"стенд: фейк {dev_id} не вошёл в {op}: {reply.payloads}"
        return reply

    def waiting(self, command: str, dev_id: str | None = None) -> Reply:
        """«Ждёт»: подана за занятым ключом и ещё без ответа."""
        reply = self.send(command, dev_id)
        assert reply.payloads == [], f"стенд: {command} должна ждать, а получила {reply.payloads}"
        return reply

    def tick(self) -> None:
        assert self.orch is not None
        bounded(self.orch.reconcile_run_event)

    def pause_first_tick(self) -> None:
        """«Пауза»: ``event.clear()`` и первый такт; ``t0`` — начало этого такта."""
        self.event.clear()
        self.t0 = time.monotonic()
        self.tick()

    def since(self) -> float:
        return time.monotonic() - self.t0

    def tick_until(self, condition: Callable[[], bool], timeout: float) -> bool:
        """Такты каждые 0,05 с, пока ``condition()`` ложно, не дольше ``timeout``; первый такт уже мог быть."""
        end = time.monotonic() + timeout
        while True:
            if condition():
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(TICK_S)
            self.tick()

    def tick_for(self, seconds: float) -> None:
        self.tick_until(lambda: False, seconds)

    def pause_to_paused(self, limit: float) -> float:
        """Такты до ``PAUSED`` (первый такт уже сделан); возвращает время от ``t0``."""
        reached = self.tick_until(lambda: self.plugin.state is PluginState.PAUSED, limit + 3.0)
        elapsed = self.since()
        assert reached, f"плагин не стал PAUSED за {limit + 3.0} с, состояние {self.plugin.state.value}"
        return elapsed

    def close(self) -> None:
        for driver in self.drivers.values():
            driver.release.set()
        self.event.set()
        steps: list[Callable[[], Any]] = []
        if self.orch is not None:
            steps.append(self.orch.shutdown)
        steps += [self.dm.shutdown, self.em.shutdown, self.wm.shutdown, self.cm.shutdown, self.scope.close]
        errors: list[str] = []
        for step in steps:
            try:
                bounded(step, 10.0)
            except BaseException as exc:  # noqa: BLE001 — один сбой уборки не отменяет остальные шаги
                errors.append(f"{getattr(step, '__qualname__', step)}: {type(exc).__name__}: {exc}")
        _CURRENT.clear()
        assert not errors, f"уборка стенда: {errors}"


@pytest.fixture
def stand() -> Iterator[Stand]:
    s = Stand()
    try:
        s.boot()
        yield s
    finally:
        s.close()


def _raiser(calls: list[float]) -> Callable[..., Any]:
    def raise_always(*args: Any, **kwargs: Any) -> Any:
        calls.append(time.monotonic())
        raise RuntimeError("подменён тестом")

    return raise_always


# ---------------------------------------------------------------------------
# R1-R8: провод, число pause(), срок PAUSED
# ---------------------------------------------------------------------------


def test_r1_running_run_is_stopped_again_after_it_ends(stand: Stand) -> None:
    run = stand.start_long("vfd_run", "p1", "run", 0.5)
    stand.pause_first_tick()
    paused_at = stand.pause_to_paused(0.8)
    wire_at_paused = stand.wire("p1")
    assert paused_at <= 0.8
    assert wire_at_paused == ["stop", "run", "stop"]
    stand.tick_for(SETTLE_S)
    assert run.wait() == OK
    assert run.payloads == [OK]
    assert stand.wire("p1") == ["stop", "run", "stop"]
    assert len(stand.plugin.pause_calls) == 2


def test_r2_waiting_park_all_and_run_are_preempted(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 1.0)
    park = stand.waiting("robot_park_all")
    run = stand.waiting("vfd_run", "p1")
    stand.pause_first_tick()
    paused_at = stand.pause_to_paused(1.3)
    wire_at_paused = stand.wire("p1")
    assert paused_at <= 1.3
    assert wire_at_paused == ["stop", "get_status", "stop"]
    stand.tick_for(SETTLE_S)
    assert park.payloads == [PREEMPTED]
    assert run.payloads == [PREEMPTED]
    assert stand.wire("p1") == ["stop", "get_status", "stop"]
    assert len(stand.plugin.pause_calls) == 2


def test_r3_waiting_run_is_preempted_without_park_all(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 1.0)
    run = stand.waiting("vfd_run", "p1")
    stand.pause_first_tick()
    paused_at = stand.pause_to_paused(1.3)
    wire_at_paused = stand.wire("p1")
    assert paused_at <= 1.3
    assert wire_at_paused == ["stop", "get_status", "stop"]
    stand.tick_for(SETTLE_S)
    assert run.payloads == [PREEMPTED]
    assert stand.wire("p1") == ["stop", "get_status", "stop"]
    assert len(stand.plugin.pause_calls) == 2


def test_r4_not_confirmed_reason_appears_at_1_8_and_pause_ends_after_retry(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 2.6)
    stand.pause_first_tick()
    samples: list[tuple[float, int]] = []

    def sample_until(moment: float) -> Callable[[], bool]:
        def condition() -> bool:
            present = len(stand.not_confirmed())
            at = stand.since()
            samples.append((at, present))
            return at >= moment

        return condition

    stand.tick_until(sample_until(1.9), 4.0)
    taken_at = stand.since()
    present = stand.not_confirmed()
    wire_then = stand.wire("p1")
    state_then = stand.plugin.state

    early = [(at, n) for at, n in samples if at <= 1.6]
    assert any(at >= 1.4 for at, _ in early), f"стенд: нет наблюдений у отметки 1,6 с: {early[-3:]}"
    assert all(n == 0 for _, n in early), f"причина появилась до 1,6 с: {[s for s in early if s[1]][:3]}"
    assert 1.8 <= taken_at <= 2.0, f"стенд: замер вне окна 1,8-2,0 с: {taken_at}"
    assert [r["reason"] for r in present] == [NOT_CONFIRMED_FULL]
    assert wire_then == ["stop"]
    assert state_then is PluginState.RUNNING

    paused_at = stand.pause_to_paused(3.1)
    wire_at_paused = stand.wire("p1")
    assert 2.8 <= paused_at <= 3.1
    assert wire_at_paused == ["stop", "get_status", "stop"]
    stand.tick_for(SETTLE_S)
    assert stand.wire("p1") == ["stop", "get_status", "stop"]
    assert len(stand.plugin.pause_calls) == 2


def test_r5_idle_queue_pauses_in_one_tick_and_intake_is_open(stand: Stand) -> None:
    stand.pause_first_tick()
    assert stand.wire("p1") == ["stop"]
    assert stand.plugin.state is PluginState.PAUSED
    assert stand.held() is False


def test_r6_gate_without_pause_action_is_closed_again(stand: Stand) -> None:
    stand.add_device("g1", "gate")
    stand.start_long("gate_open", "g1", "open", 0.5)
    stand.send("gate_close", "g1")
    stand.pause_first_tick()
    paused_at = stand.pause_to_paused(0.8)
    wire_at_paused = stand.wire("g1")
    assert paused_at <= 0.8
    assert wire_at_paused == ["close", "open", "close"]
    stand.tick_for(SETTLE_S)
    assert stand.wire("g1") == ["close", "open", "close"]
    assert len(stand.plugin.pause_calls) == 2


def test_r7_stop_command_and_its_repeat_keep_working_during_pause(stand: Stand) -> None:
    stand.start_long("vfd_run", "p1", "run", 0.5)
    stand.send("vfd_stop", "p1")
    stand.pause_first_tick()
    paused_at = stand.pause_to_paused(0.8)
    wire_at_paused = stand.wire("p1")
    assert paused_at <= 0.8
    assert wire_at_paused == ["stop", "stop", "run", "stop", "stop"]
    stand.tick_for(SETTLE_S)
    assert stand.wire("p1") == ["stop", "stop", "run", "stop", "stop"]
    assert len(stand.plugin.pause_calls) == 2


def test_r8_new_command_to_neighbour_device_is_refused_at_once(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 0.6)
    stand.pause_first_tick()
    stand.tick_until(lambda: stand.since() >= 0.2, 1.0)
    run = stand.send("vfd_run", "p2")
    paused_at = stand.pause_to_paused(0.9)
    wire_at_paused = stand.wire("p2")
    stand.tick_for(SETTLE_S)
    assert run.wait() == PREEMPTED
    assert run.elapsed < 0.05
    assert run.payloads == [PREEMPTED]
    assert paused_at <= 0.9
    assert wire_at_paused == ["stop", "stop"]
    assert stand.wire("p2") == ["stop", "stop"]
    assert len(stand.plugin.pause_calls) == 2


# ---------------------------------------------------------------------------
# R9-R19: цель «работа», сбои, остановка процесса
# ---------------------------------------------------------------------------


def test_r9_work_target_after_not_confirmed_opens_intake_and_resumes_once(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 3.0)
    stand.pause_first_tick()
    assert stand.tick_until(lambda: bool(stand.not_confirmed()), 3.0), (
        f"причина «пауза не подтверждена» не появилась; состояние {stand.plugin.state.value}, {stand.reasons()}"
    )
    stand.event.set()
    stand.tick()
    run = stand.send("vfd_run", "p2")
    assert run.wait() == OK
    assert run.elapsed < 0.3
    stand.tick_for(SETTLE_S)
    assert len(stand.plugin.resume_calls) == 1


def test_r10_intake_is_closed_right_after_first_tick(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 4.0)
    stand.pause_first_tick()
    run = stand.send("vfd_run", "p2")
    assert run.wait() == PREEMPTED
    assert run.elapsed < 0.05
    time.sleep(0.3)  # время на запись, если бы команда всё же встала в очередь
    assert "stop" in stand.wire("p2"), "стенд: провод p2 не пишется"
    assert "run" not in stand.wire("p2")
    assert run.payloads == [PREEMPTED]


def test_r11_work_target_during_wait_resumes_the_paused_plugin(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 1.0)
    stand.pause_first_tick()
    stand.event.set()
    for _ in range(5):
        time.sleep(TICK_S)
        stand.tick()
    run = stand.send("vfd_run", "p2")
    stand.tick_for(SETTLE_S)
    assert len(stand.plugin.pause_calls) == 1
    assert len(stand.plugin.resume_calls) == 1
    assert stand.plugin.state is PluginState.RUNNING
    assert run.wait() == OK
    assert run.payloads == [OK]


def test_r12_broken_executor_listing_does_not_cancel_the_stop(stand: Stand) -> None:
    listing_calls: list[float] = []
    stand.em.preempt_on_pause = _raiser(listing_calls)
    stand.pause_first_tick()
    assert stand.wire("p1") == ["stop"]
    assert stand.not_confirmed(), f"после 1-го такта причины нет: {stand.reasons()}"
    time.sleep(1.1)
    stand.tick()
    assert stand.wire("p1") == ["stop", "stop"]
    assert len(stand.plugin.pause_calls) == 2
    assert stand.plugin.state is PluginState.RUNNING


def test_r13_intake_is_open_after_confirmed_pause(stand: Stand) -> None:
    stand.pause_first_tick()
    stand.pause_to_paused(1.0)
    assert not stand.event.is_set()
    run = stand.send("vfd_run", "p2")
    assert run.wait() == OK
    assert run.elapsed < 0.3


def test_r14_listing_failure_keeps_the_closed_list_and_work_target_opens_it(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 1.0)
    stand.pause_first_tick()
    assert stand.held() is True, "после 1-го такта приём должен быть закрыт"
    listing_calls: list[float] = []
    stand.em.preempt_on_pause = _raiser(listing_calls)
    time.sleep(TICK_S)
    stand.tick()
    assert listing_calls, "стенд: подменённый перечень ни разу не вызван"
    stand.event.set()
    stand.tick()
    run = stand.send("vfd_run", "p2")
    assert run.wait() == OK
    assert run.elapsed < 0.3
    assert stand.held() is False
    stand.tick_for(SETTLE_S)
    assert len(stand.plugin.resume_calls) == 1
    assert stand.plugin.state is PluginState.RUNNING


def test_r15_broken_hold_of_second_executor_does_not_leave_first_closed(stand: Stand) -> None:
    aux = stand.em.create("aux", {"max_workers": 1, "preempt_on_pause": True})
    hold_calls: list[float] = []
    aux.hold = _raiser(hold_calls)
    stand.pause_first_tick()
    assert hold_calls, "aux.hold ни разу не вызван"
    assert stand.held() is True, "парная проверка: при сбое hold соседа приём device_io закрыт"
    stand.event.set()
    stand.tick()
    run = stand.send("vfd_run", "p2")
    assert run.wait() == OK
    assert run.elapsed < 0.3
    assert stand.held() is False


def test_r16_no_executor_manager_is_not_a_failure(stand: Stand) -> None:
    stand.services.executor_manager = None
    stand.pause_first_tick()
    assert stand.plugin.state is PluginState.PAUSED
    assert [r for r in stand.reasons() if r["reason"].startswith("pause")] == []
    stand.tick_for(SETTLE_S)
    assert len(stand.plugin.pause_calls) == 1
    assert [r for r in stand.reasons() if r["reason"].startswith("pause")] == []


def test_r17_failed_resume_of_uncommitted_pause_is_visible_and_retried(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 1.0)
    stand.pause_first_tick()
    stand.plugin.resume_raises = 1
    stand.event.set()
    stand.tick()
    texts = [r["reason"] for r in stand.reasons()]
    assert any(RESUME_FAILED in text for text in texts), f"нет причины упавшего resume(): {texts}"
    assert stand.plugin.pause_uncommitted is True
    time.sleep(1.1)
    stand.tick()
    assert len(stand.plugin.resume_calls) == 2
    assert stand.plugin.pause_uncommitted is False
    texts = [r["reason"] for r in stand.reasons()]
    assert not any(RESUME_FAILED in text for text in texts), f"причина упавшего resume() осталась: {texts}"
    stand.tick_for(SETTLE_S)
    assert len(stand.plugin.resume_calls) == 2


def test_r18_failed_first_pause_is_retried_inside_the_wait_window(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 3.0)
    stand.plugin.pause_raises = 1
    stand.pause_first_tick()
    stand.tick_until(lambda: stand.since() >= 1.5, 3.0)
    calls = [at - stand.t0 for at in stand.plugin.pause_calls]
    assert len(calls) == 2, f"вызовы pause() (с от t0): {calls}"
    assert 1.0 <= calls[1] <= 1.2, f"вызовы pause() (с от t0): {calls}"
    assert stand.wire("p1") == ["stop"]
    assert stand.plugin.state is PluginState.RUNNING


def test_r19_stopping_process_does_not_open_intake_and_does_not_resume(stand: Stand) -> None:
    stand.start_long("vfd_get_status", "p1", "get_status", 4.0)
    stand.pause_first_tick()
    assert stand.orch is not None
    bounded(stand.orch.request_stop)
    stand.tick()
    stand.event.set()
    stand.tick()
    run = stand.send("vfd_run", "p2")
    assert run.wait() == PREEMPTED
    assert run.elapsed < 0.05
    assert run.payloads == [PREEMPTED]
    assert stand.held() is True
    stand.tick_for(SETTLE_S)
    assert len(stand.plugin.pause_calls) >= 1, "стенд: счётчики хуков не пишутся"
    assert len(stand.plugin.resume_calls) == 0
    assert stand.held() is True
