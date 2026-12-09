"""R2-S1, ревью F5: умолчание ``on_connect.servo`` (выключено) через плагин хаба.

Purpose:
    Запись устройства БЕЗ ``params.on_connect``; плагин, роутер, исполнитель ``device_io`` и драйвер v2 настоящие,
    робот — sim по TCP. После подключения задание получает отказ защёлки, а ``robot_park_all`` вне дома кончается
    ``failed`` и робота не двигает.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import RouterPath, Rig, bounded
from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.robot_comm.core.registers import ROBOT_UNIT_ID
from Services.robot_comm.tests.e2e_rig_v2 import E2eRig, pulse
from Services.robot_comm.tests.e2e_rig_v2 import bounded as e2e_bounded

_TEXT_PARKED = "робот остановлен: включите серво"
_CALL_S = 20.0
_CONNECT_S = 60.0


def test_default_config_refuses_job_and_park_all_under_latch_does_not_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = open_scope("r2s1plg", budget_s=6.0)
    rig = Rig(tmp_path, monkeypatch, executors={"device_io": {}, "device_stop": {}})
    built: list[RobotDriverV2] = []

    def build(entry: Any, protocol: Any) -> RobotDriverV2:
        built.append(RobotDriverV2(entry, protocol, spawn=scope.spawn))
        return built[-1]

    try:
        with E2eRig() as sim:
            rig.factory("robot", build)
            transport = {"type": "tcp", "host": "127.0.0.1", "port": sim.port, "unit_id": ROBOT_UNIT_ID}
            rig.upsert("r1", "robot", "delta_v2", transport=transport)
            assert sim.read("TLM_SERVO") == [1]
            assert bounded(lambda: rig.plugin._manager.connect("r1"), _CONNECT_S) is True
            drv = built[-1]
            try:
                assert not drv.entry.params.get("on_connect")  # проверяется именно умолчание
                assert sim.read("TLM_SERVO") == [0]
                job = {"device_id": "r1", "x_mm": 300.0, "y_mm": -250.0}
                reply = rig.cmd("robot_enqueue_job", job)
                assert (reply["status"], reply["message"]) == ("error", _TEXT_PARKED), reply

                # увести робота из дома: «ВКЛ», ход; затем новое подключение снова ставит защёлку
                assert rig.cmd("robot_servo", {"device_id": "r1", "on": True})["status"] == "ok"
                moved = e2e_bounded(lambda: drv.call("jog_step", {"dx": 80, "dy": 0, "spd": 50}), _CALL_S)
                assert moved["status"] == "ok", moved
                end = time.monotonic() + 10
                while not (abs(sim.pose_wire()[0] - 380.0) <= 0.05 and sim.read("TLM_MOVING") == [0]):
                    assert time.monotonic() < end, "робот не встал в x == 380"
                    time.sleep(0.02)
                e2e_bounded(drv.disconnect, _CALL_S)
                assert e2e_bounded(drv.connect, _CONNECT_S) is True
                assert sim.read("TLM_SERVO") == [0]
                pose = sim.pose_wire()

                path = RouterPath(rig)
                with pulse(drv.tick, 0.05):
                    path.request("robot_park_all", {}, deadline_s=_CALL_S)
                assert len(path.replies) == 1, path.replies
                robot = path.replies[0][0]["robots"]["r1"]
                assert (robot["result"], robot["reason"]) == ("failed", _TEXT_PARKED), robot
                assert sim.pose_wire() == pose
                assert sim.read("TLM_MOVING") == [0]
                assert sim.read("TLM_SERVO") == [0]
            finally:
                e2e_bounded(drv.disconnect, _CALL_S)
    finally:
        rig.close()
        assert list(scope.close().survivors) == []
