"""Приёмка F1a: команды по ключу, стоп-класс, потолки и проход паузы на настоящем хабе.

Rig/CommandManager/ExecutorManager/KeyedExecutor/DeviceManager/PluginOrchestrator настоящие;
ControlledDriver — единственный двойник, без сети. Все ожидания имеют срок, вызовы — daemon join.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.process_module.plugins.base import PluginState
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import FakeDriver, Rig, bounded
from Services.device_hub.spi import ROBOT_V1_OPS, ROBOT_V2_OPS, VFD_OPS, OpSpec
from Services.device_hub.tests.test_vfd_stop_unconfirmed_acceptance import _Sdk, _timed
from Services.modbus.core.config import ModbusConfig
from Services.modbus.core.device import ModbusDevice

_WAIT_S = 5.0
_PREEMPTED = {"success": False, "error": "preempted"}
_BUSY = {"success": False, "error": "executor_busy"}


class _Reply:
    def __init__(self) -> None:
        self.items: list[Any] = []
        self.done = threading.Event()

    def __call__(self, result: Any) -> None:
        self.items.append(result)
        self.done.set()

    def wait(self) -> list[Any]:
        assert self.done.wait(_WAIT_S), self.items
        return list(self.items)


class _ControlledDriver(FakeDriver):
    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.delays: dict[str, float] = {}
        self.entered: dict[str, threading.Event] = {}
        self.started: list[tuple[str, float]] = []
        self.wire: list[str] = []

    def arm(self, op: str, delay_s: float) -> None:
        self.delays[op] = delay_s
        self.entered[op] = threading.Event()

    def call(self, op: str, args: dict) -> dict:
        self.started.append((op, time.monotonic()))
        event = self.entered.get(op)
        if event is not None:
            event.set()
        delay = self.delays.get(op, 0.0)
        if delay:
            time.sleep(delay)
        self.wire.append(op)
        return dict(self.reply)


class _Rig(Rig):
    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        marked: bool = True,
        stop_marked: bool = False,
        real: bool = False,
    ) -> None:
        super().__init__(
            tmp_path,
            monkeypatch,
            boot=False,
            executors={
                "device_io": {
                    "max_workers": 4,
                    "max_pending": 64,
                    "max_pending_per_key": 8,
                    "preempt_on_pause": marked,
                },
                "device_stop": {"max_workers": 1, "max_pending": 4, "preempt_on_pause": stop_marked},
            },
        )
        self.drivers: dict[str, _ControlledDriver] = {}
        self.services = MockProcessServices(name="devices")
        self.services.executor_manager = self.em
        self.ctx.services = self.services
        for level in ("debug", "info", "warning", "error"):
            setattr(
                self.ctx,
                f"log_{level}",
                lambda message, level=level: self.lines.add(level.upper(), message),
            )
        self.run_event = threading.Event()
        self.run_event.set()
        self.services._current_process_status = "running"
        self.services._run_event = self.run_event
        self.boot()
        if not real:  # real=True (F1b): настоящие драйверы робота и ПЧ из таблицы видов
            self.factory("robot", self._build)
            self.factory("vfd", self._build)
        self.orch = PluginOrchestrator(self.services)
        self.orch._plugins = [self.plugin]
        self.orch._contexts = [self.ctx]

    def _build(self, entry: Any, protocol: Any) -> _ControlledDriver:
        action = ("stop", {}) if entry.kind == "vfd" else ("stop", {"level": "SOFT"})
        cls = type("ControlledPauseDriver", (_ControlledDriver,), {"pause_action": action})
        driver = cls(entry, protocol)
        self.drivers[entry.id] = driver
        return driver

    def add(self, dev_id: str, kind: str = "vfd") -> _ControlledDriver:
        protocol = "delta_v2" if kind == "robot" else "gd20_bridge"
        self.upsert(dev_id, kind, protocol)
        assert self.connect(dev_id) is True
        return self.drivers[dev_id]

    def send(self, command: str, data: dict | None = None) -> tuple[Any, _Reply]:
        reply = _Reply()
        result = bounded(lambda: self.cm.handle_command({"command": command, "data": data or {}}, reply=reply), 8.0)
        return result, reply

    def device(self, dev_id: str, command: str, **extra: Any) -> tuple[Any, _Reply]:
        return self.send(command, {"device_id": dev_id, **extra})

    def drain_io(self) -> None:
        done = _Reply()
        executor = self.em.get("device_io")
        assert executor is not None
        executor.submit(lambda: {"status": "ok"}, None, done, sticky="test-drain")
        done.wait()


@pytest.fixture
def make_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., _Rig]]:
    rigs: list[_Rig] = []

    def make(
        *, marked: bool = True, registry: list[str] | None = None, stop_marked: bool = False, real: bool = False
    ) -> _Rig:
        path = tmp_path / f"r{len(rigs)}"
        path.mkdir()
        if registry:  # реестр на диске до configure()/start(): приборы есть до первого счёта
            transport = {"type": "tcp", "host": "127.0.0.1", "port": 50999, "unit_id": 2}
            devices = [
                {"id": dev_id, "name": dev_id, "kind": "vfd", "protocol": "gd20_bridge", "transport": transport}
                for dev_id in registry
            ]
            (path / "devices.yaml").write_text(
                yaml.safe_dump({"version": 1, "devices": devices}, allow_unicode=True), encoding="utf-8"
            )
        rig = _Rig(path, monkeypatch, marked=marked, stop_marked=stop_marked, real=real)
        rigs.append(rig)
        return rig

    yield make
    for rig in reversed(rigs):
        rig.close()


def test_other_device_starts_fast(make_rig: Callable[..., _Rig]) -> None:
    """A get_status=3с не задерживает B/read/stop/robot/park_all: каждый итог начинается <0,3с."""
    rig = make_rig()
    a = rig.add("a")
    rig.add("b")
    robot = rig.add("r", "robot")
    a.arm("get_status", 3.0)
    t0 = time.monotonic()
    rig.device("a", "vfd_get_status")
    assert a.entered["get_status"].wait(_WAIT_S)

    calls = [
        lambda: rig.device("b", "vfd_get_status"),
        lambda: rig.device("b", "device_read", name="x"),
        lambda: rig.device("a", "vfd_stop"),
        lambda: rig.device("r", "robot_stop", level="SOFT"),
        lambda: rig.send("robot_park_all"),
    ]
    elapsed: list[float] = []
    for call in calls:
        call()
        elapsed.append(time.monotonic() - t0)

    assert elapsed == pytest.approx([0.0] * 5, abs=0.3), elapsed
    # robot_park_all идёт асинхронно на device_stop и может дописать park позже проверки (I4b, гонка): стоп первый
    assert robot.wire[0] == "stop" and set(robot.wire) <= {"stop", "park"}, robot.wire


def test_stop_preempts_waiting_same_device(make_rig: Callable[..., _Rig]) -> None:
    """A: stop,get_status,stop; run и второй status A preempted; обе операции B успешны."""
    rig = make_rig()
    a, b = rig.add("a"), rig.add("b")
    a.arm("get_status", 1.0)
    b.arm("get_status", 0.0)
    rig.device("a", "vfd_get_status")
    rig.device("b", "vfd_get_status")
    assert a.entered["get_status"].wait(_WAIT_S)
    assert b.entered["get_status"].wait(_WAIT_S)
    run = rig.device("a", "vfd_run")[1]
    second_a = rig.device("a", "vfd_get_status")[1]
    second_b = rig.device("b", "vfd_get_status")[1]

    assert rig.device("a", "vfd_stop")[0] == {"status": "ok"}
    rig.drain_io()

    assert run.wait() == [_PREEMPTED]
    assert second_a.wait() == [_PREEMPTED]
    assert second_b.wait() == [{"status": "ok"}]
    assert a.wire == ["stop", "get_status", "stop"]


def test_running_then_stop_repeat(make_rig: Callable[..., _Rig]) -> None:
    """Исполняемый run получает повтор stop; принятый после стопа run исполняется обычно."""
    rig = make_rig()
    a = rig.add("a")
    a.arm("run", 0.5)
    first = rig.device("a", "vfd_run")[1]
    assert a.entered["run"].wait(_WAIT_S)

    assert rig.device("a", "vfd_stop")[0] == {"status": "ok"}
    second = rig.device("a", "vfd_run")[1]
    rig.drain_io()

    assert first.wait() == [{"status": "ok"}]
    assert second.wait() == [{"status": "ok"}]
    assert a.wire == ["stop", "run", "stop", "run"]


def test_park_all_off_device_io(make_rig: Callable[..., _Rig]) -> None:
    """robot_park_all живёт на device_stop и сохраняет preempts=device_io."""
    rig = make_rig()
    metadata = rig.cm.get_command_info("robot_park_all")["metadata"]
    assert metadata["executor"] == "device_stop"
    assert metadata["targets"] == "all"
    assert metadata["preempts"] == "device_io"


def test_no_device_io_targets_all(make_rig: Callable[..., _Rig]) -> None:
    """Ни одна команда хаба с targets=all не занимает общий device_io."""
    rig = make_rig()
    offenders = [
        name
        for name in rig.plugin.commands
        if (info := rig.cm.get_command_info(name))
        and info.get("metadata", {}).get("targets") == "all"
        and info["metadata"].get("executor") == "device_io"
    ]
    assert offenders == []


def test_immediate_ops_classified() -> None:
    """Каждый immediate либо в стоп-классе, либо в литеральных исключениях; robot_servo — обычная команда."""
    stop = {
        "vfd_stop",
        "robot_stop",
        "robot_abort",
        "robot_program_abort",
        "robot_park",
        "robot_draw_abort",
        "robot_jog_abort",
        "robot_clear_queue",
    }
    exceptions = {"robot_jog_hold", "robot_jog_release", "robot_set_servo"}
    for source, prefix in ((ROBOT_V2_OPS, "robot"), (ROBOT_V1_OPS, "robot"), (VFD_OPS, "vfd")):
        for spec in source:
            if spec.immediate:
                assert f"{prefix}_{spec.name}" in stop | exceptions, f"{prefix}_{spec.name}"
                assert spec.preempts is (f"{prefix}_{spec.name}" in stop)
                assert spec.passes_hold is (f"{prefix}_{spec.name}" == "robot_jog_release")
            else:
                assert spec.preempts is False
                assert spec.passes_hold is False
    with pytest.raises(ValueError):
        OpSpec(name="bad", preempts=True)


def test_passes_hold_requires_plain_immediate() -> None:
    """``passes_hold`` без ``immediate`` и вместе с ``preempts`` — ``ValueError``; у простого ``immediate`` разрешён."""
    with pytest.raises(ValueError):
        OpSpec(name="bad", passes_hold=True)
    with pytest.raises(ValueError):
        OpSpec(name="bad", immediate=True, preempts=True, passes_hold=True)
    assert OpSpec(name="ok", immediate=True, passes_hold=True).passes_hold is True


def test_flood_on_a_refuses_only_a(make_rig: Callable[..., _Rig]) -> None:
    """70 команд на A: 8 ждут, 62 executor_busy; B исполняется и не получает отказ потолка."""
    rig = make_rig()
    a = rig.add("a")
    rig.add("b")
    a.arm("get_status", 1.0)
    rig.device("a", "vfd_get_status")
    assert a.entered["get_status"].wait(_WAIT_S)
    replies = [rig.device("a", "vfd_run")[1] for _ in range(70)]
    other = rig.device("b", "vfd_run")[1]
    rig.drain_io()

    answers = [answer for reply in replies for answer in reply.wait()]
    assert answers.count(_BUSY) == 62
    assert other.wait() == [{"status": "ok"}]


def test_workers_warning(make_rig: Callable[..., _Rig]) -> None:
    """Пятый прибор при 4 рабочих даёт WARNING с числом 5; после шестого остаётся ровно одна."""
    rig = make_rig()
    for index in range(5):
        rig.add(f"d{index}")
    rig.add("d5")

    warnings = rig.lines.matching("WARNING", "device_io.max_workers=4")
    assert len(warnings) == 1, warnings
    assert "меньше числа приборов (5)" in warnings[0]


def test_workers_warning_registry_before_start(make_rig: Callable[..., _Rig]) -> None:
    """Приёмка 5 буквально: 5 приборов в реестре до start() -> ровно одна WARNING с числами 4 и 5."""
    rig = make_rig(registry=[f"d{index}" for index in range(5)])

    assert rig.plugin._manager.device_count() == 5
    warnings = rig.lines.matching("WARNING", "device_io.max_workers=4")
    assert len(warnings) == 1, warnings
    assert "меньше числа приборов (5)" in warnings[0]


def test_pause_scenarios_r1_r3(make_rig: Callable[..., _Rig]) -> None:
    """R1/R2/R3: настоящий pause_all и оркестратор дают литералы провода и ответа run."""
    for scenario in ("r1", "r2", "r3"):
        rig = make_rig()
        a = rig.add("a")
        operation = "run" if scenario == "r1" else "get_status"
        delay = 0.5 if scenario == "r1" else 1.0
        a.arm(operation, delay)
        running = rig.device("a", f"vfd_{operation}")[1]
        assert a.entered[operation].wait(_WAIT_S)
        if scenario == "r2":
            rig.send("robot_park_all")
        waiting = None if scenario == "r1" else rig.device("a", "vfd_run")[1]

        # Такт сверки неблокирующий (F1p-R): PAUSED приходит на одном из следующих тактов; срок — литерал сценария
        limit = {"r1": 0.8, "r2": 1.3, "r3": 1.3}[scenario]
        passes: list[tuple[PluginState, list[str]]] = []
        rig.run_event.clear()
        t0 = time.monotonic()
        while rig.plugin.state is not PluginState.PAUSED and time.monotonic() - t0 <= limit + 3.0:
            bounded(rig.orch.reconcile_run_event, 3.0)
            passes.append((rig.plugin.state, list(a.wire)))
            time.sleep(0.05)
        paused_at = time.monotonic() - t0
        assert rig.plugin.state is PluginState.PAUSED, (scenario, passes)
        assert paused_at <= limit, (scenario, paused_at, passes)

        assert running.wait() == [{"status": "ok"}]
        if waiting is not None:
            assert waiting.wait() == [_PREEMPTED]
        assert a.wire == ["stop", operation, "stop"], (scenario, passes, rig.lines.records)
        assert rig.plugin.state is PluginState.PAUSED


def test_unprotected_stop_reason(make_rig: Callable[..., _Rig]) -> None:
    """Без preempt_on_pause — одна failure (device_io) и одна ERROR; оркестратор не объявляет ready."""
    rig = make_rig(marked=False)
    text = "СТОП не защищён: очередь команд приборов не снимается (device_io)"

    assert rig.plugin.readiness(rig.ctx) == [
        {"severity": "failure", "reason": text, "code": "config.invalid", "subject": rig.ctx.process_name}
    ]
    assert rig.orch.readiness_snapshot(announced=True)["ready"] is False
    errors = rig.lines.matching("ERROR", text)
    assert len(errors) == 1, errors


def test_stop_a_then_b_measurement(make_rig: Callable[..., _Rig]) -> None:
    """Известный остаток immediate: на одном потоке приёма зависший stop A задерживает stop B."""
    rig = make_rig()
    a, b = rig.add("a", "robot"), rig.add("b", "robot")
    a.arm("stop", 3.0)
    rig.device("a", "robot_stop", level="SOFT")
    rig.device("b", "robot_stop", level="SOFT")

    delta = b.started[0][1] - a.started[0][1]
    print(f"F1a acceptance 6: robot_stop B started {delta:.3f} s after robot_stop A")  # замер в отчёт (-s)
    assert delta >= 2.8, delta


# --------------------------------------------------------------------------------------------------
# F1b: стоп ПЧ через мост на настоящем хабе, настоящем драйвере и настоящем замке ``ModbusDevice``
# --------------------------------------------------------------------------------------------------

_T_BUSY = "ПЧ vfd_belt: стоп не подтверждён — мост занят"
_T_NOLINK = "ПЧ vfd_belt: стоп не подтверждён — нет связи с мостом"
_STOP_FRAMES = [(0x1200, 0), (0x1204, 1)]
_RUN_20HZ_FRAMES = [(0x1202, 2000), (0x1201, 0), (0x1200, 1), (0x1204, 1)]


class _Bridge:
    """Настоящий ``ModbusDevice`` под роботом v1 и ПЧ ``vfd_belt`` через мост; чужое чтение держит замок 3,0 с."""

    def __init__(self, rig: _Rig) -> None:
        self.rig = rig
        self.sdk = _Sdk(None)
        self.device = ModbusDevice(ModbusConfig(host="127.0.0.1", port=1, unit_id=2), client=self.sdk)
        self.holder: threading.Thread | None = None
        manager = rig.plugin._manager
        manager.set_driver_options("robot", transport=self.device)
        rig.upsert("robot_main", "robot", "", params={"word_order": "little"})
        rig.upsert(
            "vfd_belt",
            "vfd",
            "gd20_bridge",
            transport={"type": "bridge", "bridge": "robot_main"},
            params={"freq_max_hz": 50.0, "default_freq_hz": 10.0},
        )
        assert _timed(lambda: manager.connect("robot_main"), 30.0)[0] is True
        assert manager.connect("vfd_belt") is True
        self.vfd = rig.driver("vfd_belt")
        self.vfd.desired_connected = True  # в жизни ставит супервизор плагина

    def hold_lock(self) -> None:
        self.sdk.hold_entered.clear()
        self.sdk.hold_release.clear()
        self.holder = threading.Thread(target=self.device.read_holding, args=(0x0F00, 1), daemon=True)
        self.holder.start()
        assert self.sdk.hold_entered.wait(2.0), "чужое чтение не заняло замок"

    def release_lock(self) -> None:
        self.sdk.hold_release.set()
        if self.holder is not None:
            self.holder.join(5.0)
            self.holder = None


@pytest.fixture
def bridge(make_rig: Callable[..., _Rig]) -> Iterator[_Bridge]:
    stand = _Bridge(make_rig(real=True))
    yield stand
    stand.sdk.hold_release.set()


def _unconfirmed(text: str) -> dict:
    return {"status": "error", "code": "stop_unconfirmed", "message": text, "error": text}


def test_vfd_stop_via_busy_bridge(bridge: _Bridge) -> None:
    """Замок носителя занят 3,0 с: ``vfd_stop`` через хаб отвечает быстро и честно — ``stop_unconfirmed``."""
    bridge.hold_lock()
    started = time.monotonic()

    result, _reply = bridge.rig.device("vfd_belt", "vfd_stop")
    elapsed = time.monotonic() - started
    bridge.release_lock()

    assert elapsed < 0.5, elapsed
    assert result == _unconfirmed(_T_BUSY)
    assert bridge.sdk.vfd_log == []


def test_vfd_stop_reaches_driver_when_bridge_link_down(bridge: _Bridge) -> None:
    """Носитель отключён (ПЧ без клиента): стоп доходит до драйвера (needs_link=False), а не «не подключено»."""
    bridge.rig.plugin._manager.disconnect("robot_main")  # менеджер деградирует зависимый ПЧ: клиента у него нет
    assert bridge.vfd.is_connected is False

    result, _reply = bridge.rig.device("vfd_belt", "vfd_stop")

    assert result == _unconfirmed(_T_NOLINK)
    assert "не подключено" not in str(result)


def test_run_in_flight_then_stop_last_write_is_stop(bridge: _Bridge) -> None:
    """Д13: ``run``, ждущий замок, пишет RUN позже брошенного стопа, но повтор стопа движком команд идёт последним."""
    bridge.hold_lock()
    run = bridge.rig.device("vfd_belt", "vfd_run", freq_hz=20.0)[1]  # прошёл проверку флага, ждёт замок
    time.sleep(0.2)

    result, _reply = bridge.rig.device("vfd_belt", "vfd_stop")  # срок 0,2 с вышел: не записан
    assert result == _unconfirmed(_T_BUSY)
    bridge.release_lock()

    run.wait()
    deadline = time.monotonic() + _WAIT_S
    while time.monotonic() < deadline and bridge.sdk.vfd_log[-2:] != _STOP_FRAMES:
        time.sleep(0.05)
    assert bridge.sdk.vfd_log == _RUN_20HZ_FRAMES + _STOP_FRAMES, bridge.sdk.vfd_log
    assert bridge.vfd.stop_unconfirmed is False
