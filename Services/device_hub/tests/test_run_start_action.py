"""Purpose: Проверить действие при пуске в SPI драйвера. Слепая приёмка 2.15d."""

from __future__ import annotations

__all__ = []

import copy
from types import SimpleNamespace
import pytest
from Plugins.hub.device_hub.tests.test_readiness_pause_v2 import bounded
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import FakeDriver
from Services.device_hub.spi import OpSpec
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import make_rig  # noqa: F401


def _enable():
    return {"op": "servo", "args": {"on": True}}


def _warnings(caplog):
    return [(r.levelname, r.getMessage()) for r in caplog.records if "on_run_start" in r.getMessage()]


def test_run_start_writes_servo_on_once(make_rig):  # noqa: F811
    rig = make_rig(on_run_start=_enable())
    rig.connect()
    rig.tick()
    assert rig.drv.servo_state() == "off"
    assert 1 not in rig.servo_values(0)
    start = rig.mark()
    assert bounded(rig.drv.on_run_start) == {"status": "ok"}
    assert rig.servo_writes(start) == [(1, True)]
    assert rig.drv.servo_state() == "ready"
    assert rig.reg("TLM_SERVO") == 1


def test_connect_never_writes_servo_on(make_rig):  # noqa: F811
    rig = make_rig(on_run_start=_enable())
    rig.connect()
    rig.tick(3)
    rig.drop_seen_by_tick()
    rig.reconnect_by_tick()
    rig.tick(3)
    assert 1 not in rig.servo_values(0)
    assert rig.drv.servo_state() == "off"
    assert rig.drv.run_start_action == ("servo", {"on": True})


@pytest.mark.parametrize(
    "bad",
    [
        {"op": "self_destruct"},
        {"op": "servo", "args": {"on": "yes"}},
        {"op": "servo", "args": {"on": 1}},
        {"op": "servo", "args": {"on": True, "extra": False}},
        {"op": "servo", "args": {"on": True}, "label": "extra"},
        {"op": "servo", "args": {}},
        {"op": "servo", "args": {True: True}},
        {"op": ["servo"], "args": {"on": True}},
        "servo",
    ],
)
def test_bad_action_warning_no_action(make_rig, caplog, bad):  # noqa: F811
    rig = make_rig(on_run_start=bad)
    rig.connect()
    rig.tick()
    assert bounded(rig.drv.on_run_start) == {"status": "ok", "released": False}
    assert 1 not in rig.servo_values(0)
    assert _warnings(caplog) == [("WARNING", "прибор 'r2s1': params.on_run_start негоден — действия при пуске нет")]
    assert rig.drv.run_start_action is None


class _Gate(FakeDriver):
    kind = "gate"
    OP_SPECS = (OpSpec("open"),)

    def call(self, op, args):
        self.seen.append((op, dict(args)))
        return {"status": "ok", "gate_open": True}


@pytest.mark.parametrize(
    "raw, expected",
    [
        ({"op": "open", "args": {"mode": "slow", "wait": 0.1}}, {"mode": "slow", "wait": 0.1}),
        ({"op": "open"}, {}),
        ({"op": "open", "args": None}, {}),
    ],
)
def test_any_kind_can_have_action(raw, expected):
    gate = _Gate(SimpleNamespace(id="gate_1", params={"on_run_start": copy.deepcopy(raw)}))
    gate.seen = []
    assert gate.on_run_start() == {"status": "ok", "gate_open": True}
    assert gate.seen == [("open", expected)]
    assert gate.run_start_action == ("open", expected)
    assert not hasattr(gate, "servo_on_start")


@pytest.mark.parametrize("args", [{"v": [1]}, {"v": {}}, {"v": float("inf")}, {3: True}, False])
def test_start_action_uses_f5_scalar_rules(args, caplog):
    gate = _Gate(SimpleNamespace(id="gate_1", params={"on_run_start": {"op": "open", "args": args}}))
    gate.seen = []
    assert gate.on_run_start() is None
    assert gate.seen == []
    assert _warnings(caplog) == [("WARNING", "прибор 'gate_1': params.on_run_start негоден — действия при пуске нет")]


def test_no_action_preserves_previous_contract(make_rig, caplog):  # noqa: F811
    rig = make_rig()
    rig.connect()
    assert bounded(rig.drv.on_run_start) == {"status": "ok", "released": False}
    assert 1 not in rig.servo_values(0)
    assert _warnings(caplog) == []
