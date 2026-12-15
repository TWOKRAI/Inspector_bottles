"""Purpose: Проверить аварийную остановку и запрет START при неизвестном исходе задания."""

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_prototype.recipes.devices_sync import inject_recipe_devices
from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.tests.test_v2_job_outcomes import _job, _OWNER
from Services.modbus.sdk.errors import ModbusIOError
from Services.robot_comm.core.protocol_v2 import OP, REG, STOP_LEVEL
from Services.vfd_comm.core.registers import REG_CMD_RUN, REG_ST_BASE

from . import test_line_pm as line
from .test_start_action_pm import _offline

__all__ = []


class LostOutcomeLayout(line.WordLayoutPlugin):
    """После реальной выдачи симулятору доставить неопределённый исход через окно исполнителя."""

    def _receive_windows(self, windows):
        if windows.get("execution"):
            value = deepcopy(windows["execution"])
            windows = {**windows, "execution": value}
            for event in value[0]["events"]:
                if event["stage"] == "sent":
                    event.update(stage="unknown", reason_code="operation.lost_done")
                    value[0]["active"] = []
                    break
        super()._receive_windows(windows)


def test_unknown_blocks_start_after_ack(tmp_path, monkeypatch):
    monkeypatch.setattr(line, "WordLayoutPlugin", LostOutcomeLayout)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        line._start(pm, store)
        line._feed_disc(pm, "М", 1)
        assert line._wait_until(lambda: (tmp_path / "sent.1").exists(), 3)
        assert line._wait_until(lambda: pm._run_snapshot()[0].value == "fault", 8), pm._run_detail_snapshot()
        _, fault = pm._run_detail_snapshot()
        assert any(r["code"] == "job.unknown" and r["subject"] == "rv2" for r in fault["reasons"]), fault
        wait = pm._run_stop_timeout() + 3
        assert line._wait_until(lambda: pm._cmd_system_run_ack()["success"], wait), pm._run_detail_snapshot()
        assert pm._run_snapshot()[0].value == "not_ready"
        assert not pm._cmd_system_run_start()["success"]
        state = store.get(line._LAYOUT)
        assert state["recovery_required"] and state["hold_reason"] == "operation.unknown"
        assert state["cells"] == "!.." and state["slots_filled"] == 0 and not state["done"]
        assert not (tmp_path / "sent.2").exists()


class FaultStopTransport(line._ClockedTransport):
    """Записывает попытки обмена и подтверждения от ядра симулятора."""

    def __init__(self):
        super().__init__()
        self.mode = os.environ["PAIR_STOP_CASE"]
        self._stop_value = None

    def read_registers(self, address, count=1):
        values = super().read_registers(address, count)
        echo_offset = REG["TLM_STOP_ACK"] - address
        if self._stop_value is not None and 0 <= echo_offset < count and values[echo_offset] == self._stop_value:
            if self.mode == "robot-no-echo":
                # Робот остановился, но ответ STOP_REQ не дошёл до вызывающего.
                values[echo_offset] = 0
                (self._dir / "robot.echo-withheld").touch()
            else:
                (self._dir / "robot.ack").touch()
        return values

    def transaction(self, ops, *, revoked=(), **kwargs):
        robot_stop = next((value for kind, address, value in ops if kind == "w" and address == REG["STOP_REQ"]), None)
        belt_run = next((value for kind, address, value in ops if kind == "w" and address == REG_CMD_RUN), None)
        if self._number and robot_stop is not None:
            (self._dir / f"robot.stop.{robot_stop & 3}").touch()
            self._stop_value = robot_stop
        if self._number and belt_run == 0:
            (self._dir / "belt.stop").touch()
            if self.mode == "belt-timeout":
                line._wait_until(lambda: (self._dir / "release-belt.stop").exists(), 8)
                raise ModbusIOError("нет ответа ПЧ")
            if self.mode == "belt-error":
                raise ModbusIOError("запись стопа ПЧ отклонена")
        if any(kind == "wm" and address == REG["CMD_SEQ"] and value[1] == OP["HOME"] for kind, address, value in ops):
            (self._dir / "robot.home").touch()

        outcome = super().transaction(ops, revoked=revoked, **kwargs)
        if robot_stop is not None or belt_run is not None:
            with self._lock:
                # Разрешаем контроллеру принять команды без продвижения захвата по времени.
                self.core.tick(0)
                if self._number and robot_stop is not None and self.core.read(REG["TLM_MOVING"]) == [0]:
                    (self._dir / "robot.stopped").touch()
                if belt_run is not None and (belt_run or self._number) and self.core.read(REG_ST_BASE) == [belt_run]:
                    (self._dir / ("belt.running" if belt_run else "belt.stopped")).touch()
        return outcome


class FaultStopHub(line.DeviceHubPlugin):
    def configure(self, ctx):
        sys.addaudithook(_offline)
        super().configure(ctx)
        self._manager.set_driver_options("robot", "delta_v2", transport=FaultStopTransport())

    def pause(self, ctx):
        case = os.environ["PAIR_STOP_CASE"]
        directory = Path(os.environ["PAIR_PM_DIR"])
        if not (directory / "sent.1").exists() or case not in {
            "robot-deferred",
            "robot-exception",
            "robot-disconnected",
            "belt-draw",
        }:
            return super().pause(ctx)

        # Ответ меняем только на границе драйвера. Обход устройств, проверка участника
        # запуска и решение PM о подтверждении выполняются штатно.
        driver = self._manager.get_driver("rv2")
        if case == "belt-draw":
            # Имитация состояния носителя. VfdDriver сам принимает решение о deferred.
            with patch.object(type(driver), "drawing", property(lambda _: True), create=True):
                return super().pause(ctx)
        if case == "robot-disconnected":
            with patch.object(type(driver), "is_connected", property(lambda _: False)):
                return super().pause(ctx)

        call = driver.call

        def stop_result(op, args):
            reply = call(op, args)
            if op != "stop":
                return reply
            assert reply["status"] == "ok" and reply["echo"] is True
            (directory / case).touch()
            if case == "robot-exception":
                raise RuntimeError("потерян результат команды stop")
            return dict(reply, deferred=True)

        with patch.object(driver, "call", stop_result):
            return super().pause(ctx)

    def cmd_robot_park_all(self, data):
        (Path(os.environ["PAIR_PM_DIR"]) / "park.request").touch()
        return super().cmd_robot_park_all(data)


def _inject_belt(topology, entries, origin):
    (robot,) = entries
    # HARD даёт эхо без дожидания захвата CVT_JOB и позволяет задержать именно ответ.
    robot["params"]["pause_action"] = {"op": "stop", "args": {"level": "HARD"}}
    belt = {
        "id": "belt",
        "kind": "vfd",
        "protocol": "gd20_bridge",
        "name": "belt",
        "transport": {"type": "bridge", "bridge": robot["id"]},
        "params": {},
    }
    return inject_recipe_devices(topology, [robot, belt], origin)


@pytest.mark.parametrize(
    ("case", "robot_echo", "belt_stopped"),
    [
        ("confirmed", True, True),
        ("robot-no-echo", False, True),
        ("robot-deferred", True, True),
        ("robot-exception", True, True),
        ("robot-disconnected", True, True),
        ("belt-draw", True, True),
        ("belt-error", True, False),
        ("belt-timeout", True, False),
    ],
)
def test_fault_stop_requires_robot_and_belt_confirmation(tmp_path, monkeypatch, case, robot_echo, belt_stopped):
    monkeypatch.setenv("PAIR_STOP_CASE", case)
    monkeypatch.setattr(line, "WordLayoutPlugin", LostOutcomeLayout)
    monkeypatch.setattr(line, "SimHub", FaultStopHub)
    monkeypatch.setattr(line, "inject_recipe_devices", _inject_belt)
    pre_stop = {"process": "station", "command": "robot_park_all", "args": {}, "timeout_s": 3.0}
    pm_config = {"pre_stop": [pre_stop], "run_stop_timeout_s": 3.0, "backend_ctl": {"enabled": False}}
    with line._line(tmp_path, monkeypatch, journal=case == "confirmed", pm_config=pm_config) as (pm, store):
        try:
            assert [step.command for step in pm._pre_stop_steps] == ["robot_park_all"]
            line._start(pm, store)
            reply = pm.router_manager.request(
                dict(
                    type="command",
                    command="vfd_run",
                    sender=pm.name,
                    targets=["station"],
                    data={"device_id": "belt", "freq_hz": 20.0},
                ),
                timeout=3,
            )
            assert reply["result"]["status"] == "ok", reply
            assert (tmp_path / "belt.running").exists()
            line._feed_disc(pm, "М", 1)
            assert line._wait_until(lambda: (tmp_path / "sent.1").exists(), 3)
            assert line._wait_until(lambda: pm._run_snapshot()[0].value == "fault", 8), pm._run_detail_snapshot()
            assert not pm._run_event.is_set()

            assert line._wait_until(lambda: pm._run_ack_allowed(), 7), pm._run_detail_snapshot()
            assert (tmp_path / f"robot.stop.{STOP_LEVEL['HARD']}").exists()
            assert (tmp_path / "belt.stop").exists()
            assert (tmp_path / "robot.stopped").exists()
            assert (tmp_path / "robot.ack").exists() is robot_echo
            assert (tmp_path / "robot.echo-withheld").exists() is not robot_echo
            assert (tmp_path / "belt.stopped").exists() is belt_stopped
            assert not (tmp_path / "park.request").exists()
            assert not (tmp_path / "robot.home").exists()
            _, last_fault = pm._run_detail_snapshot()
            original = [r for r in last_fault["reasons"] if r["code"] == "job.unknown" and r["subject"] == "rv2"]
            assert original, last_fault
            unconfirmed = [r["node"] for r in last_fault["reasons"] if r["code"] == "process.stop_unconfirmed"]
            if case in {"robot-deferred", "robot-exception"}:
                assert (tmp_path / case).exists()
            assert unconfirmed == ([] if case == "confirmed" else ["station"]), last_fault

            assert pm._cmd_system_run_ack()["success"]
            assert pm._run_snapshot()[0].value == "not_ready"
            assert pm._cmd_system_run_start().get("error") == "not_ready"
            assert store.get(line._LAYOUT + ".cells") == "!.."
            assert store.get(line._LAYOUT + ".hold_reason") == "operation.unknown"
            registers = line._request(pm, "sorting", "introspect.registers")["result"]["registers"]["word_layout"]
            for field in ("cells", "slots_filled", "done", "recovery_required", "hold_reason", "last_job_outcome"):
                assert registers[field] == store.get(f"{line._LAYOUT}.{field}")
            assert registers["recovery_required"] and not registers["done"]
            if case == "confirmed":
                admit, outcome = line._commands(pm, 2)
                assert admit["event"] == "admit" and outcome["event"] == "outcome"
                assert admit["boot"] == outcome["boot"] and admit["seq"] == outcome["ref_seq"]
                assert admit["job_id"] == outcome["job_id"] == registers["last_job_outcome"].split()[0]
                assert outcome["outcome"] == "unknown", outcome
            assert not (tmp_path / "sent.2").exists()
        finally:
            (tmp_path / "release-belt.stop").touch()


@pytest.fixture
def stopped_line_driver(tmp_path, monkeypatch):
    monkeypatch.setenv("PAIR_PM_DIR", str(tmp_path))
    monkeypatch.setenv("PAIR_STOP_CASE", "confirmed")
    entry = DeviceEntry(
        id="rv2",
        name="rv2",
        kind="robot",
        protocol="delta_v2",
        transport={"type": "tcp", "host": "127.0.0.1", "port": 1, "unit_id": 1},
        params={"on_connect": {"servo": True}},
    )
    transport = FaultStopTransport()
    scope = open_scope("p5b-stop", budget_s=6.0)
    driver = RobotDriverV2(entry, transport=transport, spawn=scope.spawn)
    try:
        assert driver.connect()
        driver.desired_connected = True
        yield driver, transport
    finally:
        (tmp_path / "go.1").touch()
        driver.disconnect()
        assert not scope.close().survivors


@pytest.mark.parametrize("barrier", ["queued", "taken", "written"])
def test_stop_before_and_during_wire(tmp_path, stopped_line_driver, barrier):
    """Заморозить такт до захвата, после захвата либо после записи без ответа."""
    driver, transport = stopped_line_driver
    entered, resume = threading.Event(), threading.Event()
    assert driver.open_operations(_OWNER, "a1", "t1", time.monotonic() + 10)
    assert driver.call("enqueue_job", _job(1))["stage"] == "queued"
    target, method = {
        "queued": (driver._state, "take_next_action"),
        "taken": (driver, "_run_next_job"),
        "written": (driver._client, "cvt_job"),
    }[barrier]
    original = getattr(target, method)

    def blocked(*args, **kwargs):
        if barrier == "written":
            result = original(*args, **kwargs)
        entered.set()
        assert resume.wait(5)
        return result if barrier == "written" else original(*args, **kwargs)

    with patch.object(target, method, blocked), ThreadPoolExecutor(max_workers=1) as pool:
        tick = pool.submit(driver.tick, None)
        try:
            assert entered.wait(3)
            assert (tmp_path / "sent.1").exists() is (barrier == "written")
            assert driver.call("stop", {"level": "HARD"})["echo"] is True
        finally:
            resume.set()
        tick.result(timeout=5)

    assert not driver.open_operations(_OWNER, "a1", "t1", time.monotonic() + 10)
    assert driver.call("enqueue_job", _job(2))["stage"] == "refused"
    driver.tick(None)
    window = driver.operation_snapshot(time.time())[0]
    assert not window["active"]
    stages = [e["stage"] for e in window["events"] if e["job_id"] == _job(1)["job_id"]]
    expected = ["queued", "sent", "unknown"] if barrier == "written" else ["queued", "cancelled"]
    assert stages == expected
    assert transport._number == int(barrier == "written")
    if barrier == "written":
        # Пустая очередь после HARD подтверждает покой исполнителя. Новый владелец
        # без сверки не вправе замаскировать неизвестный исход сменой токена.
        assert driver.operations_quiescent()
        assert driver.operations.unresolved_reason
        assert not driver.open_operations("new-owner", "a2", "t2", time.monotonic() + 10)


@pytest.mark.parametrize("age", [0.399, 0.400, 0.401])
def test_owner_loss_closes_intake_even_without_pm_tick(tmp_path, stopped_line_driver, age):
    """Без повторной выдачи допуска старый ключ не уходит на провод на границе срока."""
    driver, transport = stopped_line_driver
    now = 0.0
    driver.operations.ledger.clock = lambda: now
    assert driver.open_operations(_OWNER, "a1", "t1", 0.4)
    assert driver.call("enqueue_job", _job(1))["stage"] == "queued"
    assert driver.call("enqueue_job", _job(2))["stage"] == "queued"
    (tmp_path / "go.1").touch()
    now = age
    driver.tick(None)
    assert transport._number == int(age < 0.4)
    now = 0.41
    driver.tick(None)
    assert not driver.open_operations(_OWNER, "a1", "t1", 0.8)
    assert driver.call("enqueue_job", _job(3))["stage"] == "refused"
    window = driver.operation_snapshot(time.time())[0]
    assert not window["accepting"] and not window["active"]
    assert transport._number == int(age < 0.4)
    assert window["events"][-1]["job_id"] == _job(2)["job_id"]
    assert window["events"][-1]["stage"] == "cancelled"
