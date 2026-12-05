"""Приёмка F1p: проход паузы снимает ждущие команды и подтверждается только без занятых ключей.

Настоящие PluginOrchestrator, CommandManager, ExecutorManager, KeyedExecutor, WorkerManager,
DeviceManager.pause_all и Scope; двойник — только драйвер прибора. Ожидаемый провод и ответы —
литералы design.md §8а и tasks/F1p.md. Блокирующие вызовы идут в daemon-потоке со сроком join.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.process_module.plugins.base import PluginContext, PluginState, ProcessModulePlugin
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager
from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.manager import DeviceManager

_JOIN_S = 5.0
_WAIT_S = 8.0


def _bounded(fn: Callable[[], Any], join_s: float = _JOIN_S) -> Any:
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True, name="f1p-bounded")
    thread.start()
    thread.join(join_s)
    assert not thread.is_alive(), f"вызов не вернулся за {join_s} с"
    if "error" in box:
        raise box["error"]
    return box.get("result")


def _until(predicate: Callable[[], bool], timeout_s: float = _WAIT_S) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("условие не наступило к сроку")
        time.sleep(0.01)


@dataclass
class _Call:
    replies: list[Any] = field(default_factory=list)
    done: threading.Event = field(default_factory=threading.Event)

    def reply(self, result: Any) -> None:
        self.replies.append(result)
        self.done.set()


class _FakeDevice(BaseDeviceDriver):
    """Драйвер пишет операцию в провод после управляемой задержки, как зонд П-ПАУЗА."""

    pause_action = ("stop", {})

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.wire: list[str] = []
        self.delays: dict[str, float] = {}
        self.entered: dict[str, threading.Event] = {}
        self.finished: dict[str, threading.Event] = {}
        self._wire_lock = threading.Lock()
        self._up = False

    @property
    def is_connected(self) -> bool:
        return self._up

    def connect(self) -> bool:
        self._up = True
        return True

    def disconnect(self) -> None:
        self._up = False

    def tick(self, stop_event: Any = None) -> None:
        return None

    def arm(self, op: str, delay_s: float) -> None:
        self.delays[op] = delay_s
        self.entered[op] = threading.Event()
        self.finished[op] = threading.Event()

    def call(self, op: str, args: dict) -> dict:
        entered = self.entered.get(op)
        if entered is not None:
            entered.set()
        delay = self.delays.get(op, 0.0)
        if delay:
            time.sleep(delay)
        with self._wire_lock:
            self.wire.append(op)
        finished = self.finished.get(op)
        if finished is not None:
            finished.set()
        return {"status": "ok"}


class _FakeGate(_FakeDevice):
    pause_action = None


class _PausePlugin(ProcessModulePlugin):
    """Плагин процесса devices: хук идёт через настоящий DeviceManager.pause_all."""

    name = "device_hub"
    category = "hub"

    def __init__(self) -> None:
        super().__init__()
        self.manager: DeviceManager | None = None
        self.pause_calls = 0

    def configure(self, ctx: PluginContext) -> None:
        self.manager = ctx.services.device_manager
        cm = ctx.command_manager
        for command in ("vfd_run", "vfd_get_status", "gate_open"):
            cm.register_command(command, self._device_call, executor="device_io", key_from="device_id")
        for command in ("vfd_stop", "gate_close"):
            cm.register_command(command, self._device_call, preempts="device_io", key_from="device_id")
        cm.register_command("robot_park_all", lambda _data: {"status": "ok"}, executor="device_io", targets="all")

    def _device_call(self, data: dict) -> dict:
        assert self.manager is not None
        operation = {
            "vfd_run": "run",
            "vfd_get_status": "get_status",
            "vfd_stop": "stop",
            "gate_open": "open",
            "gate_close": "close",
        }
        command = operation[data["op"]]
        return self.manager.call(data["device_id"], command, {})

    def pause(self, ctx: PluginContext) -> None:
        assert self.manager is not None
        self.pause_calls += 1
        self.manager.pause_all(time.monotonic() + 1.5)


class _Rig:
    def __init__(self, *, marked: bool = True, kind: str = "vfd") -> None:
        suffix = uuid.uuid4().hex[:12]
        self.device_id = "g1" if kind == "gate" else "p1"
        self.wm = WorkerManager(f"f1p_{suffix}")
        assert self.wm.initialize() is True
        self.em = ExecutorManager(f"f1p_{suffix}_executors", worker_manager=self.wm)
        assert self.em.initialize() is True
        self.em.create("device_io", {"max_workers": 1, "preempt_on_pause": marked})
        self.em.create("plain", {"max_workers": 1, "preempt_on_pause": False})
        self.cm = CommandManager(f"f1p_{suffix}_commands", executors=self.em)
        assert self.cm.initialize() is True
        self.scope = open_scope(f"f1p_{suffix}_scope", budget_s=3.0)
        self.manager = DeviceManager(None, spawn=self.scope.spawn)
        driver_cls = _FakeGate if kind == "gate" else _FakeDevice
        self.manager.register_driver_factory(kind, driver_cls)
        assert self.manager.initialize() is True
        self.manager.upsert(
            {
                "id": self.device_id,
                "name": self.device_id,
                "kind": kind,
                "protocol": "",
                "transport": {"type": "tcp", "host": "127.0.0.1", "port": 50999},
            }
        )
        assert self.manager.connect(self.device_id) is True
        self.driver = self.manager.get_driver(self.device_id)
        assert isinstance(self.driver, _FakeDevice)

        self.event = threading.Event()
        self.event.set()
        services = MockProcessServices(name="devices")
        services._current_process_status = "running"  # type: ignore[attr-defined]
        services._run_event = self.event  # type: ignore[attr-defined]
        services._run_watch_enabled = lambda: True  # type: ignore[attr-defined]
        services.device_manager = self.manager  # type: ignore[attr-defined]
        services.executor_manager = self.em  # type: ignore[attr-defined]
        services.worker_manager = self.wm
        services.command_manager = self.cm
        self.services = services
        self.orch = PluginOrchestrator(services)
        self.orch.load_and_configure_managers(
            [{"plugin_class": f"{__name__}._PausePlugin", "plugin_name": "device_hub"}]
        )
        self.orch.boot()
        self.plugin = self.orch.plugins[0]
        assert isinstance(self.plugin, _PausePlugin)
        assert self.plugin.state is PluginState.RUNNING

    def command(self, name: str, *, device: bool = True) -> _Call:
        call = _Call()
        data: dict[str, Any] = {"device_id": self.device_id} if device else {}
        if name in {"vfd_run", "vfd_get_status", "vfd_stop", "gate_open", "gate_close"}:
            data["op"] = name
        self.cm.handle_command({"command": name, "data": data}, reply=call.reply)
        return call

    def reconcile(self) -> float:
        started = time.monotonic()
        _bounded(self.orch.reconcile_run_event, 2.5)
        return time.monotonic() - started

    def close(self) -> None:
        self.event.set()
        for step in (
            self.orch.shutdown,
            self.manager.shutdown,
            self.em.shutdown,
            self.wm.shutdown,
            self.cm.shutdown,
            self.scope.close,
        ):
            _bounded(step, 8.0)


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    rigs: list[_Rig] = []

    def make(**kwargs: Any) -> _Rig:
        rig = _Rig(**kwargs)
        rigs.append(rig)
        return rig

    yield make
    for rig in reversed(rigs):
        rig.close()


def _command_name(rig: _Rig, stem: str) -> str:
    if rig.device_id == "g1":
        return {"run": "gate_open", "stop": "gate_close"}[stem]
    return {"run": "vfd_run", "stop": "vfd_stop", "get_status": "vfd_get_status"}[stem]


def test_r1_running_run_repeat_stop(make_rig: Callable[..., _Rig]) -> None:
    """R1: stop дошёл сразу, исполняемый run завершился, второй проход повторил stop."""
    rig = make_rig()
    rig.driver.arm("run", 0.5)
    run = rig.command("vfd_run")
    assert rig.driver.entered["run"].wait(1.0)

    rig.event.clear()
    first = rig.reconcile()
    assert first < 2.0
    assert rig.plugin.state is PluginState.RUNNING
    rig.reconcile()

    assert run.done.wait(1.0)
    assert run.replies == [{"status": "ok"}]
    assert rig.driver.wire == ["stop", "run", "stop"]
    assert rig.plugin.pause_calls == 2
    assert rig.plugin.state is PluginState.PAUSED
    assert rig.orch.readiness_snapshot()["paused"] is True


def test_r2_run_after_park_preempted(make_rig: Callable[..., _Rig]) -> None:
    """R2: общая команда и run ждут за get_status; пауза снимает обе, провод без park/run."""
    rig = make_rig()
    rig.driver.arm("get_status", 1.0)
    rig.command("vfd_get_status")
    assert rig.driver.entered["get_status"].wait(1.0)
    park = rig.command("robot_park_all", device=False)
    run = rig.command("vfd_run")

    rig.event.clear()
    rig.reconcile()
    rig.reconcile()

    assert run.done.wait(1.0)
    assert park.done.wait(1.0)
    assert run.replies == [{"success": False, "error": "preempted"}]
    assert park.replies == [{"success": False, "error": "preempted"}]
    assert rig.driver.wire == ["stop", "get_status", "stop"]
    assert rig.plugin.state is PluginState.PAUSED


def test_r3_fault_waiting_run_preempted(make_rig: Callable[..., _Rig]) -> None:
    """R3: при аварии нет pre_stop; ждущий run получает preempted и не доходит до прибора."""
    rig = make_rig()
    rig.driver.arm("get_status", 1.0)
    rig.command("vfd_get_status")
    assert rig.driver.entered["get_status"].wait(1.0)
    run = rig.command("vfd_run")

    rig.event.clear()
    rig.reconcile()
    rig.reconcile()

    assert run.done.wait(1.0)
    assert run.replies == [{"success": False, "error": "preempted"}]
    assert rig.driver.wire == ["stop", "get_status", "stop"]
    assert rig.plugin.state is PluginState.PAUSED


def test_r4_hung_not_confirmed_then_retry(make_rig: Callable[..., _Rig]) -> None:
    """R4: операция 2,6 с > срока 1,8 с; первая пауза не подтверждена, повтор после 1 с — PAUSED."""
    rig = make_rig()
    rig.driver.arm("get_status", 2.6)
    rig.command("vfd_get_status")
    assert rig.driver.entered["get_status"].wait(1.0)

    rig.event.clear()
    elapsed = rig.reconcile()

    assert 1.6 <= elapsed < 2.0, elapsed
    assert rig.plugin.state is PluginState.RUNNING
    assert rig.driver.wire == ["stop"]
    snapshot = rig.orch.readiness_snapshot()
    assert snapshot["paused"] is False
    assert any(
        reason["severity"] == "failure" and "пауза не подтверждена" in reason["reason"]
        for reason in snapshot["reasons"]
    ), snapshot

    assert rig.driver.finished["get_status"].wait(2.0)

    def confirmed() -> bool:
        rig.reconcile()
        return rig.plugin.state is PluginState.PAUSED

    _until(confirmed, 4.0)
    assert rig.driver.wire == ["stop", "get_status", "stop"]
    assert rig.plugin.pause_calls == 2
    assert rig.orch.readiness_snapshot()["paused"] is True


def test_r5_idle_one_pass(make_rig: Callable[..., _Rig]) -> None:
    """R5: без команд — ровно один stop и PAUSED в том же проходе."""
    rig = make_rig()

    rig.event.clear()
    rig.reconcile()

    assert rig.driver.wire == ["stop"]
    assert rig.plugin.pause_calls == 1
    assert rig.plugin.state is PluginState.PAUSED
    assert rig.orch.readiness_snapshot()["paused"] is True


def test_unmarked_executor_untouched(make_rig: Callable[..., _Rig]) -> None:
    """Соседний исполнитель без preempt_on_pause не теряет ни исполняемую, ни ждущую операцию."""
    rig = make_rig()
    executor = rig.em.get("plain")
    assert executor is not None
    entered = threading.Event()
    release = threading.Event()
    first = _Call()
    second = _Call()
    wire: list[str] = []

    def blocking() -> dict:
        entered.set()
        assert release.wait(3.0)
        wire.append("first")
        return {"status": "ok"}

    executor.submit(blocking, frozenset({"other"}), first.reply)
    assert entered.wait(1.0)
    executor.submit(lambda: wire.append("second") or {"status": "ok"}, frozenset({"other"}), second.reply)

    rig.event.clear()
    rig.reconcile()
    assert second.done.is_set() is False
    release.set()

    assert first.done.wait(1.0)
    assert second.done.wait(1.0)
    assert first.replies == [{"status": "ok"}]
    assert second.replies == [{"status": "ok"}]
    assert wire == ["first", "second"]


def test_each_lock_hold_under_2s(make_rig: Callable[..., _Rig]) -> None:
    """Короткий и зависший прибор: каждый захват сверки короче 2,0 с, включая ожидание 1,8 с."""
    for delay in (0.5, 2.6):
        rig = make_rig()
        rig.driver.arm("get_status", delay)
        rig.command("vfd_get_status")
        assert rig.driver.entered["get_status"].wait(1.0)
        rig.event.clear()

        durations = [rig.reconcile()]
        assert rig.driver.finished["get_status"].wait(3.0)
        if rig.plugin.state is not PluginState.PAUSED:

            def confirm() -> bool:
                nonlocal durations
                duration = rig.reconcile()
                if rig.plugin.state is PluginState.RUNNING:
                    durations = [duration]
                return rig.plugin.state is PluginState.PAUSED

            _until(confirm, 4.0)
        else:
            durations.append(rig.reconcile())
        assert durations[-1] < 2.0, (delay, durations)
        assert durations[0] < 2.0, (delay, durations)
        assert rig.driver.wire == ["stop", "get_status", "stop"], (delay, rig.driver.wire)
        assert rig.plugin.pause_calls == 2, (delay, rig.plugin.pause_calls)


def test_between_passes_cancelled_by_second(make_rig: Callable[..., _Rig]) -> None:
    """Команда, принятая за неподтверждённым барьером, снимается следующим проходом до исполнения."""
    rig = make_rig()
    rig.driver.arm("get_status", 2.6)
    rig.command("vfd_get_status")
    assert rig.driver.entered["get_status"].wait(1.0)
    rig.event.clear()
    rig.reconcile()

    run = rig.command("vfd_run")
    assert run.done.is_set() is False
    rig.reconcile()

    assert run.done.wait(1.0)
    assert run.replies == [{"success": False, "error": "preempted"}]
    assert rig.driver.finished["get_status"].wait(2.0)
    assert "run" not in rig.driver.wire


def test_no_marked_executor_unchanged(make_rig: Callable[..., _Rig]) -> None:
    """Без меченых исполнителей поведение прежнее: один хук pause, ждущая работа не снимается."""
    rig = make_rig(marked=False)
    rig.driver.arm("run", 0.3)
    run = rig.command("vfd_run")
    assert rig.driver.entered["run"].wait(1.0)

    rig.event.clear()
    rig.reconcile()
    assert run.done.wait(1.0)

    assert run.replies == [{"status": "ok"}]
    assert rig.driver.wire == ["stop", "run"]
    assert rig.plugin.pause_calls == 1
    assert rig.plugin.state is PluginState.PAUSED


def test_r6_gate_without_pause_action_confirmed(make_rig: Callable[..., _Rig]) -> None:
    """R6: gate без pause_action не мешает двум проходам; повтор close после open подтверждён."""
    rig = make_rig(kind="gate")
    rig.driver.arm("open", 0.5)
    opened = rig.command("gate_open")
    assert rig.driver.entered["open"].wait(1.0)
    rig.command("gate_close")

    rig.event.clear()
    rig.reconcile()
    rig.reconcile()

    assert opened.done.wait(1.0)
    assert rig.driver.wire == ["close", "open", "close"]
    assert rig.plugin.pause_calls == 2
    assert rig.plugin.state is PluginState.PAUSED


def test_r7_existing_stop_repeat_order(make_rig: Callable[..., _Rig]) -> None:
    """R7: явный vfd_stop и два прохода паузы дают точный провод из пяти операций."""
    rig = make_rig()
    rig.driver.arm("run", 0.5)
    run = rig.command("vfd_run")
    assert rig.driver.entered["run"].wait(1.0)
    rig.command("vfd_stop")

    rig.event.clear()
    rig.reconcile()
    rig.reconcile()

    assert run.done.wait(1.0)
    assert rig.driver.wire == ["stop", "stop", "run", "stop", "stop"]
    assert rig.plugin.state is PluginState.PAUSED


def test_barrier_refusal_is_not_confirmation(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """Отказ sticky-барьера не доказывает конец операции: проход оставляет RUNNING и failure."""
    rig = make_rig()
    executor = rig.em.get("device_io")
    assert executor is not None
    original_submit = executor.submit

    def refuse_barrier(action: Any, key: Any, reply: Any, **kwargs: Any) -> bool:
        if kwargs.get("sticky") == "pause":
            reply({"success": False, "error": "system_stopping"})
            return False
        return original_submit(action, key, reply, **kwargs)

    monkeypatch.setattr(executor, "submit", refuse_barrier)
    rig.driver.arm("get_status", 0.5)
    rig.command("vfd_get_status")
    assert rig.driver.entered["get_status"].wait(1.0)

    rig.event.clear()
    rig.reconcile()

    assert rig.plugin.state is PluginState.RUNNING
    assert rig.orch.readiness_snapshot()["paused"] is False
    assert any(
        reason["reason"] == "pause: пауза не подтверждена — команда прибора ещё исполняется"
        for reason in rig.orch.readiness_snapshot()["reasons"]
    )
    assert rig.driver.finished["get_status"].wait(1.0)

    def confirmed() -> bool:
        rig.reconcile()
        return rig.plugin.state is PluginState.PAUSED

    _until(confirmed, 2.0)
    assert rig.driver.wire == ["stop", "get_status", "stop"]
