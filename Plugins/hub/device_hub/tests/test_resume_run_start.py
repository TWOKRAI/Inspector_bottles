"""Слепая приёмка Task 2.15c, уровень хаба: ``DeviceHubPlugin.resume`` снимает защёлку park.

Purpose:
    C2 (готовность), C4, C5, C8, C9 задачи 2.15c через настоящие ``DeviceHubPlugin`` (``resume``, ``_do_resume``,
    ``readiness``) и настоящие драйверы: ``RobotDriverV2`` + ядро sim v2 (подменён транспорт), для C9 — ``RobotDriver``
    v1 и ``VfdDriver`` через мост. Воркеры устройств не запускаются: такт драйвера зовёт сам тест, поэтому всё, что
    записано роботу во время ``resume``, записал ``resume``. Тексты — литералы задачи.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.process_module.plugins import PluginState

from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.conftest import make_ctx
from Plugins.hub.device_hub.tests.test_readiness_pause_v2 import bounded
from Services.device_hub.drivers.robot_driver import RobotDriver
from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import _Link
from Services.robot_comm.core.protocol_v2 import REG
from Services.robot_comm.core.registers import ROBOT_UNIT_ID
from Services.robot_comm.server.sim_core import RobotSimCore
from Services.robot_comm.server.sim_core_v2 import RobotSimCoreV2
from Services.robot_comm.testing.fake_transport import FakeRobotTransport

_PARK_S = 30.0
_JOB = {"x_mm": 300.0, "y_mm": -250.0}
_REFUSED_TEXT = "робот остановлен: включите серво"
_OFF_FAILURE = [
    {
        "severity": "failure",
        "code": "servo.off",
        "subject": "robot_main",
        "reason": "robot_main: серво выключено — нажмите «Серво ВКЛ» на вкладке «Пульт»",
    }
]
_LOCKED_OUT_OF_SPEC = [
    {
        "severity": "out_of_spec",
        "code": "servo.locked",
        "subject": "robot_main",
        "reason": "robot_main: движение заблокировано — нажмите «Серво ВКЛ» на вкладке «Пульт»",
    }
]
_MOTION = ("PTP_MOVE", "HOME", "JOG_STEP", "JOG_CONT", "CVT_JOB", "SC_RUN")
_TCP = {"type": "tcp", "host": "127.0.0.1", "port": 50999, "unit_id": ROBOT_UNIT_ID}


def _v2(dev_id: str, *, keep: bool = True) -> dict:
    params: dict[str, Any] = {
        "robot_params": {"P_WDG_TIMEOUT_MS": 0},  # сторож робота в sim выключен
        "config_epoch": 7,
        "client_poll_interval_s": 0.001,
    }
    if keep:
        params["servo_off_on_stop"] = False
    return {
        "id": dev_id,
        "name": dev_id,
        "kind": "robot",
        "protocol": "delta_v2",
        "transport": dict(_TCP),
        "params": params,
    }


_V1 = {
    "id": "robot_v1",
    "name": "robot_v1",
    "kind": "robot",
    "protocol": "delta_universal3",
    "transport": dict(_TCP),
    "params": {"word_order": "little"},
}
_VFD = {
    "id": "belt",
    "name": "belt",
    "kind": "vfd",
    "protocol": "gd20_bridge",
    "transport": {"type": "bridge", "bridge": "robot_v1"},
    "params": {"freq_max_hz": 50.0, "default_freq_hz": 10.0},
}


class Hub:
    """Настоящий плагин + настоящие драйверы; транспорты — в памяти."""

    def __init__(self, plugin: DeviceHubPlugin, ctx: MagicMock) -> None:
        self.plugin = plugin
        self.ctx = ctx
        self.drivers: dict[str, Any] = {}
        self.links: dict[str, Any] = {}
        self._lock = threading.Lock()
        self.published: list[tuple[str, Any]] = []

    def publish(self, path: str, payload: Any) -> None:
        with self._lock:
            self.published.append((path, copy.deepcopy(payload)))

    def cmd(self, name: str, dev_id: str, **args: Any) -> dict:
        method = getattr(self.plugin, self.plugin.commands[name])
        return bounded(lambda: method({"device_id": dev_id, **args}))

    def tick(self, dev_id: str, n: int = 1) -> None:
        for _ in range(n):
            bounded(self.drivers[dev_id].tick)

    def reg(self, dev_id: str, name: str) -> int:
        return self.links[dev_id].core.regs[REG[name]]

    def park_terminals(self, dev_id: str) -> list[dict]:
        with self._lock:
            leaf = [p for path, p in self.published if path == f"devices.state.{dev_id}.park"]
        return [p for p in leaf if p["state"] in ("done", "failed")]

    def park_keeping_servo(self, dev_id: str) -> None:
        """Состояние «после C2»: оператор включил серво, park прошёл, серво осталось включено."""
        assert self.cmd("robot_servo", dev_id, on=True)["status"] == "ok"
        self.tick(dev_id)
        assert self.drivers[dev_id].servo_state() == "ready"
        assert self.cmd("robot_park", dev_id)["status"] == "ok"
        end = time.monotonic() + _PARK_S
        while not self.park_terminals(dev_id):
            assert time.monotonic() < end, f"park {dev_id} не дошёл до итога за {_PARK_S} с"
            self.tick(dev_id)
        result = self.park_terminals(dev_id)[-1]
        assert (result["state"], result["servo"]) == ("done", True), result
        self.tick(dev_id)
        assert self.reg(dev_id, "TLM_SERVO") == 1

    def refusal(self, dev_id: str) -> tuple[Any, Any]:
        reply = self.cmd("robot_enqueue_job", dev_id, **_JOB)
        return reply.get("status"), reply.get("message")

    def assert_job_reaches_robot(self, dev_id: str) -> None:
        since = len(self.links[dev_id].commands)
        reply = self.cmd("robot_enqueue_job", dev_id, **_JOB)
        assert reply["status"] == "ok", f"{dev_id}: задание отказано: {reply}"
        self.tick(dev_id)
        assert self.motion(dev_id, since) == ["CVT_JOB"]

    def motion(self, dev_id: str, since: int) -> list[str]:
        return [name for name, _args, _ack in self.links[dev_id].commands[since:] if name in _MOTION]

    def written(self) -> dict[str, int]:
        """Сколько записей ушло каждому транспорту (регистры v2; транзакции v1 / моста ПЧ)."""
        out: dict[str, int] = {}
        for dev_id, link in self.links.items():
            if isinstance(link, FakeRobotTransport):
                out[dev_id] = len(link.transactions)
            else:
                out[dev_id] = sum(1 for kind, _address in link.log if kind == "write")
        return out

    def resume_warnings(self) -> list[str]:
        return [
            str(c.args[0]) for c in self.ctx.log_warning.call_args_list if "DeviceHubPlugin.resume" in str(c.args[0])
        ]


@pytest.fixture
def make_hub(tmp_path: Path) -> Iterator[Callable[..., Hub]]:
    scope = open_scope("s215c-hub", budget_s=6.0)
    hubs: list[Hub] = []

    def make(*recipe: dict) -> Hub:
        devices = [copy.deepcopy(d) for d in recipe]
        registry = tmp_path / "devices.yaml"
        ctx = make_ctx({"registry_path": str(registry), "recipe_devices": devices}, tmp_registry=registry)
        ctx.health = MagicMock()
        ctx.log_warning = MagicMock()
        plugin = DeviceHubPlugin()
        plugin.configure(ctx)
        hub = Hub(plugin, ctx)
        hubs.append(hub)

        def build_robot(entry: Any, protocol: Any = None) -> Any:
            if entry.protocol == "delta_v2":
                hub.links[entry.id] = _Link(RobotSimCoreV2())
                drv: Any = RobotDriverV2(
                    entry, protocol, transport=hub.links[entry.id], publish=hub.publish, spawn=scope.spawn
                )
            else:
                hub.links[entry.id] = FakeRobotTransport(RobotSimCore())
                drv = RobotDriver(entry, protocol, transport=hub.links[entry.id])
            hub.drivers[entry.id] = drv
            return drv

        plugin._manager.register_driver_factory("robot", build_robot)  # ПЧ — штатная фабрика хаба
        plugin.start(ctx)
        for device in devices:
            assert plugin.cmd_device_connect({"device_id": device["id"]})["status"] == "ok"
        bounded(plugin._process_conn_queue)
        for device in devices:
            drv = plugin._manager.get_driver(device["id"])
            assert drv is not None and drv.is_connected, f"обвязка: {device['id']} не подключён"
            hub.drivers[device["id"]] = drv
        plugin.state = PluginState.PAUSED
        return hub

    yield make
    for hub in reversed(hubs):
        bounded(lambda h=hub: h.plugin.shutdown(h.ctx), 20.0)
    report = scope.close()
    assert list(report.survivors) == [], f"выжившие потоки области теста: {list(report.survivors)}"


def _spy_run_start(drv: Any) -> list[Any]:
    """Записать, что вернул настоящий ``on_run_start`` драйвера, когда его позвал хаб."""
    seen: list[Any] = []
    real = drv.on_run_start

    def spy() -> Any:
        result = real()
        seen.append(result)
        return result

    drv.on_run_start = spy
    return seen


# --- C2: готовность ------------------------------------------------------------------------------------


def test_keep_park_readiness_empty(make_hub: Callable[..., Hub]) -> None:
    """Поправка C2 (R215 Д6): ``[]`` — вне ``RUNNING``; в ``RUNNING`` — причина защёлки по C13."""
    entry = _v2("robot_main")
    entry["params"]["servo_off_running"] = "warning"
    hub = make_hub(entry)
    hub.park_keeping_servo("robot_main")
    assert hub.drivers["robot_main"].servo_state() == "ready"
    assert hub.plugin.readiness(hub.ctx) == []
    hub.plugin.state = PluginState.RUNNING
    assert hub.plugin.readiness(hub.ctx) == _LOCKED_OUT_OF_SPEC


# --- C4: resume снимает защёлку, роботу не пишет -------------------------------------------------------


def test_resume_releases_keep_latch(make_hub: Callable[..., Hub]) -> None:
    hub = make_hub(_v2("robot_main"))
    hub.park_keeping_servo("robot_main")
    assert hub.refusal("robot_main") == ("error", _REFUSED_TEXT)  # C3: до resume
    before = hub.written()
    commands = len(hub.links["robot_main"].commands)
    bounded(lambda: hub.plugin.resume(hub.ctx))
    assert hub.written() == before
    assert len(hub.links["robot_main"].commands) == commands
    assert hub.resume_warnings() == []
    hub.assert_job_reaches_robot("robot_main")


# --- C5: серво пропало --------------------------------------------------------------------------------


def test_resume_with_servo_dropped_keeps_latch(make_hub: Callable[..., Hub]) -> None:
    hub = make_hub(_v2("robot_main"))
    hub.park_keeping_servo("robot_main")
    drv = hub.drivers["robot_main"]
    hub.links["robot_main"].core.regs[REG["TLM_SERVO"]] = 0
    hub.tick("robot_main")
    assert drv.servo_state() == "off"
    assert hub.plugin.readiness(hub.ctx) == _OFF_FAILURE
    seen = _spy_run_start(drv)
    before = hub.written()
    bounded(lambda: hub.plugin.resume(hub.ctx))
    assert seen == [{"status": "ok", "released": False}]
    assert hub.written() == before
    since = len(hub.links["robot_main"].commands)
    assert bounded(lambda: drv.call("enqueue_job", dict(_JOB))) == {
        "status": "error",
        "message": "робот остановлен: включите серво",
        "queue_len": 0,
    }
    hub.tick("robot_main", 3)
    assert hub.motion("robot_main", since) == []


# --- C8: сбой одного драйвера не роняет resume и не мешает соседу -------------------------------------


def _raises() -> dict:
    raise RuntimeError("boom")


def _error_reply() -> dict:
    return {"status": "error", "message": "нет ответа"}


@pytest.mark.parametrize(
    ("failing", "warning"),
    [
        (_raises, "DeviceHubPlugin.resume: robot_a: RuntimeError"),
        (_error_reply, "DeviceHubPlugin.resume: robot_a: нет ответа"),
    ],
    ids=["raises", "error_status"],
)
def test_resume_failure_logged_not_raised(
    make_hub: Callable[..., Hub], failing: Callable[[], dict], warning: str
) -> None:
    hub = make_hub(_v2("robot_a"), _v2("robot_b"))
    hub.park_keeping_servo("robot_a")
    hub.park_keeping_servo("robot_b")
    hub.drivers["robot_a"].on_run_start = failing
    hub.ctx.log_warning.reset_mock()  # считаются только предупреждения самого resume
    bounded(lambda: hub.plugin._do_resume(hub.ctx))
    assert hub.plugin.state == PluginState.RUNNING
    assert [c.args[0] for c in hub.ctx.log_warning.call_args_list if "robot_a" in str(c.args[0])] == [warning]
    hub.assert_job_reaches_robot("robot_b")
    assert hub.refusal("robot_a") == ("error", _REFUSED_TEXT)


# --- C9: ПЧ и v1 --------------------------------------------------------------------------------------


def test_resume_does_nothing_for_v1_and_vfd(make_hub: Callable[..., Hub]) -> None:
    """Сторож: у v1 и ПЧ действия на START нет."""
    hub = make_hub(_V1, _VFD)
    assert hub.drivers["robot_v1"].on_run_start() is None
    assert hub.drivers["belt"].on_run_start() is None
    before = hub.written()
    bounded(lambda: hub.plugin._do_resume(hub.ctx))
    assert hub.plugin.state == PluginState.RUNNING
    assert hub.written() == before
    assert hub.resume_warnings() == []


def test_resume_passes_over_v1_and_vfd_to_v2(make_hub: Callable[..., Hub]) -> None:
    """v1 и ПЧ в рецепте раньше v2: их ``None`` обход не прерывает и предупреждений не даёт."""
    hub = make_hub(_V1, _VFD, _v2("robot_main"))
    hub.park_keeping_servo("robot_main")
    before = hub.written()
    bounded(lambda: hub.plugin._do_resume(hub.ctx))
    assert hub.plugin.state == PluginState.RUNNING
    assert hub.written() == before
    assert hub.resume_warnings() == []
    hub.assert_job_reaches_robot("robot_main")
