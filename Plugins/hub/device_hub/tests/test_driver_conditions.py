"""Purpose: Independent N7 acceptance against the public DeviceKind and hub contracts. Sim only."""

# ruff: noqa: F401, F811
__all__ = []

import ast
import time
from pathlib import Path
from unittest.mock import call

import pytest

from multiprocess_framework.modules.process_module import health
from multiprocess_framework.modules.process_module.plugins import PluginState
from Plugins.hub.device_hub import plugin
from Plugins.hub.device_hub.tests.conftest import make_ctx
from Plugins.hub.device_hub.tests.test_readiness_pause_v2 import bounded
from Plugins.hub.device_hub.tests.test_resume_run_start import make_hub, _v2
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import FakeDriver
from Services.device_hub import kinds, spi
from Services.device_hub.drivers.base import BaseDeviceDriver

GATE = {"gate.closed": "закрыто"}
ACTION = {"op": "open", "args": {}, "label": "Открыть"}
OFF = "серво выключено — нажмите «Серво ВКЛ» на вкладке «Пульт»"
PARK = "не дошёл домой при остановке"


def reason(dev, code, message, severity="failure"):
    return {"severity": severity, "reason": f"{dev}: {message}", "code": code, "subject": dev}


def published(ctx, dev):
    path = f"devices.conditions.{dev}"
    sets = [c.args[1] for c in ctx.state_proxy.set.call_args_list if c.args and c.args[0] == path]
    assert len(sets) == 1, (path, sets)
    assert type(sets[0]) is list
    assert not [c for c in ctx.state_proxy.merge.call_args_list if c.args and c.args[0] == path]
    return sets[0]


def gate_type(codes, actions):
    class Gate(FakeDriver):
        kind = "gate"
        OP_SPECS = (spi.OpSpec(name="open", description="Открыть"),)
        CONDITION_CODES = codes
        CONDITION_ACTIONS = actions

        def conditions(self):
            return [{"code": "gate.closed", "text": f"{self.entry.id}: закрыто", "on_run": "warning"}]

    return Gate


@pytest.fixture
def gate_hub(tmp_path):
    made = []

    def build(*, remove_cmd=False):
        gate = gate_type(GATE, {"gate.closed": ACTION})

        class Hub(plugin.DeviceHubPlugin):
            device_kinds = (*kinds.DEFAULT_KINDS, kinds.DeviceKind(kind="gate", prefix="shutter", drivers={"*": gate}))

        assert "shutter_open" in Hub.commands
        if remove_cmd:
            Hub.commands = {k: v for k, v in Hub.commands.items() if k != "shutter_open"}
            Hub._op_commands = {k: v for k, v in Hub._op_commands.items() if k != "shutter_open"}
        entry = dict(kind="gate", id="g1", name="gate", protocol="sim", transport={})
        ctx = make_ctx(dict(recipe_devices=[entry]), tmp_registry=tmp_path / "fake.yaml")
        hub = Hub()
        made.append((hub, ctx))
        hub.configure(ctx)
        hub.start(ctx)
        ctx.log_error.reset_mock()
        assert hub.cmd_device_connect({"device_id": "g1"})["status"] == "ok"
        bounded(hub._process_conn_queue)
        drv = hub._manager.get_driver("g1")
        assert isinstance(drv, gate) and drv.is_connected, "invalid sim setup"
        hub.state = PluginState.PAUSED
        return hub, ctx, drv

    yield build
    for hub, ctx in made:
        bounded(lambda: hub.shutdown(ctx), 12)


def test_contract_and_default_kinds():
    assert callable(getattr(spi.DeviceDriver, "conditions", None))
    assert BaseDeviceDriver.CONDITION_CODES == BaseDeviceDriver.CONDITION_ACTIONS == {}
    assert callable(BaseDeviceDriver.conditions)
    assert health.LinkState.UP.value == "up"
    for kind in kinds.DEFAULT_KINDS:
        for cls in kind.driver_classes():
            health.merge_codes(health.FRAMEWORK_CODES, cls.CONDITION_CODES)
            for code, action in cls.CONDITION_ACTIONS.items():
                assert code in cls.CONDITION_CODES
                name = f"{kind.prefix}_{action['op']}"
                assert name in plugin.DeviceHubPlugin.commands
                source, spec = plugin.DeviceHubPlugin._op_commands[name]
                assert (source.kind, spec.name) == (kind.kind, action["op"])


@pytest.mark.parametrize(
    ("codes", "actions"),
    [
        ({"Bad-code": "wrong"}, {}),
        ({"gate.closed": " "}, {}),
        (GATE, {"gate.blocked": ACTION}),
        (GATE, {"gate.closed": {**ACTION, "op": "missing"}}),
        (GATE, {"gate.closed": {**ACTION, "args": {"x": [1]}}}),
        (GATE, {"gate.closed": {**ACTION, "args": {"device_id": "g2"}}}),
        (GATE, {"gate.closed": {**ACTION, "label": "x" * 41}}),
        (GATE, {"gate.closed": {"op": "open", "args": {}}}),
    ],
    ids=["grammar", "empty_text", "foreign_code", "unknown_op", "nested", "spoofed_device", "long_label", "no_label"],
)
def test_bad_action_class_raises(codes, actions):
    with pytest.raises(TypeError):
        gate_type(codes, actions)


def test_new_kind_condition_and_button_without_plugin_edit(gate_hub):
    hub, ctx, drv = gate_hub()
    assert hub.readiness(ctx) == [reason("g1", "gate.closed", "закрыто")]
    assert published(ctx, "g1") == [
        {"code": "gate.closed", "command": "shutter_open", "args": {"device_id": "g1"}, "label": "Открыть"}
    ]
    assert not ctx.log_error.called
    hub.state = PluginState.RUNNING
    assert hub.readiness(ctx) == [reason("g1", "gate.closed", "закрыто", "out_of_spec")]
    drv.conditions = lambda: [{"code": "gate.closed", "text": "g1: закрыто", "on_run": "stop", "blocks_start": False}]
    assert hub.readiness(ctx) == [reason("g1", "gate.closed", "закрыто")]
    hub.state = PluginState.PAUSED
    assert hub.readiness(ctx) == []


def test_unknown_hub_command_has_no_action_and_logs_once(gate_hub):
    hub, ctx, _ = gate_hub(remove_cmd=True)
    assert published(ctx, "g1") == []
    for _ in range(3):
        assert hub.readiness(ctx) == [reason("g1", "gate.closed", "закрыто")]
    assert ctx.log_error.call_count == 1, ctx.log_error.call_args_list


def test_servo_off_reason_has_code_subject_and_pause_priority(make_hub, monkeypatch):
    cfg = _v2("robot_main")
    cfg["params"]["servo_off_running"] = "warning"
    h = make_hub(cfg)
    assert h.drivers["robot_main"].servo_state() == "off"
    failure = [reason("robot_main", "servo.off", OFF)]
    warning = [reason("robot_main", "servo.off", OFF, "out_of_spec")]
    assert h.plugin.readiness(h.ctx) == failure
    h.plugin.state = PluginState.RUNNING
    assert h.plugin.readiness(h.ctx) == warning
    during = []

    def pause_all(*a, **kw):
        during.append(h.plugin.readiness(h.ctx))
        return {}

    monkeypatch.setattr(h.plugin._manager, "pause_all", pause_all)
    h.plugin.pause(h.ctx)
    assert during == [failure]


def test_actions_published_per_device_and_deleted(make_hub):
    h = make_hub(_v2("r1"), _v2("r2"))
    for dev in ("r1", "r2"):
        actions = published(h.ctx, dev)
        for code in ("servo.off", "servo.locked"):
            assert {
                "code": code,
                "command": "robot_servo",
                "args": {"device_id": dev, "on": True},
                "label": "Серво ВКЛ",
            } in actions
        assert {"code": "park.failed", "command": "robot_park", "args": {"device_id": dev}, "label": "Домой"} in actions
    assert h.cmd("device_remove", "r1")["status"] == "ok"
    deleted = h.ctx.state_proxy.delete.call_args_list
    assert call("devices.conditions.r1") in deleted
    assert call("devices.conditions.r2") not in deleted
    assert h.plugin.readiness(h.ctx) == [reason("r2", "servo.off", OFF)]


def test_park_failed_reason_kept_through_retry_until_verified_done(make_hub):
    dev = "robot_a"
    h = make_hub(_v2(dev, keep=True))
    assert h.cmd("robot_servo", dev, on=True)["status"] == "ok"
    h.tick(dev)
    assert h.plugin.readiness(h.ctx) == []
    assert h.cmd("robot_park", dev)["status"] == "ok"
    assert h.cmd("robot_stop", dev, level="SOFT")["status"] == "ok"
    h.tick(dev)
    first = h.park_terminals(dev)
    assert len(first) == 1 and first[0]["state"] == "failed"
    failure = reason(dev, "park.failed", PARK)
    assert failure in h.plugin.readiness(h.ctx)
    h.plugin.state = PluginState.RUNNING
    assert reason(dev, "park.failed", PARK, "out_of_spec") in h.plugin.readiness(h.ctx)
    h.plugin.state = PluginState.PAUSED
    assert h.cmd("robot_park", dev)["status"] == "ok"
    assert failure in h.plugin.readiness(h.ctx)
    deadline = time.monotonic() + 30
    while len(h.park_terminals(dev)) < 2:
        assert time.monotonic() < deadline
        h.tick(dev)
    assert h.park_terminals(dev)[1]["state"] == "done"
    h.tick(dev)
    assert h.plugin.readiness(h.ctx) == []
    h.plugin.state = PluginState.RUNNING
    locked = reason(dev, "servo.locked", "движение заблокировано — нажмите «Серво ВКЛ» на вкладке «Пульт»")
    assert h.plugin.readiness(h.ctx) == [locked]


def test_readiness_does_not_lock_or_perform_io(make_hub):
    h = make_hub(_v2("r1"))
    driver = h.drivers["r1"]
    before = len(h.links["r1"].log)
    with driver.operations.lock, h.plugin._workers_lock:
        got = bounded(lambda: h.plugin.readiness(h.ctx), 1.0)
    assert len(h.links["r1"].log) == before
    assert got == [reason("r1", "servo.off", OFF)]


@pytest.mark.parametrize(
    ("conn", "code", "word"),
    [
        ("disconnected", "link.down", ""),
        ("error", "link.error", ""),
        ("failed", "link.failed", ""),
        ("connecting", "link.down", "подключается"),
        ("disconnecting", "link.down", "отключается"),
        ("not-a-state", "link.error", ""),
        ("connected", "link.stale", ""),
    ],
)
def test_link_reasons_have_codes(gate_hub, conn, code, word):
    hub, ctx, _ = gate_hub()
    hub._set_conn("g1", conn)
    if conn == "connected":
        hub._conn_stale_s["g1"] = 1.0
        hub._tick_ok_at["g1"] = time.monotonic() - 3.0
    [r] = hub.readiness(ctx)
    assert (r.get("code"), r.get("subject"), r["severity"]) == (code, "g1", "failure")
    assert word in r["reason"]
    assert code in health.FRAMEWORK_CODES
    assert hub.cmd_device_disconnect({"device_id": "g1"})["status"] == "ok"
    assert hub.readiness(ctx) == []


def test_config_invalid_subject_is_own_process(gate_hub):
    hub, ctx, drv = gate_hub()
    drv.conditions = lambda: []
    hub._stop_protection_reasons = ("СТОП не защищён",)
    assert hub.readiness(ctx) == [
        {"reason": "СТОП не защищён", "severity": "failure", "code": "config.invalid", "subject": ctx.process_name}
    ]


def test_plugin_has_no_servo_words():
    tree = ast.parse(Path(plugin.__file__).read_text(encoding="utf-8-sig"))
    found = set()
    for node in ast.walk(tree):
        identifiers = [getattr(node, key, "") for key in ("id", "attr", "name", "arg")]
        if isinstance(node, ast.Compare):
            identifiers += [s.value for s in ast.walk(node) if isinstance(s, ast.Constant)]
        if any(isinstance(v, str) and ("servo" in v.lower() or "серво" in v.lower()) for v in identifiers):
            found.add(node.lineno)
    assert not found, sorted(found)


def test_pm_start_refused_until_park_done(make_hub):
    from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
    from multiprocess_framework.modules.process_manager_module.tests.test_run_commands import make_readiness_pm, tick

    dev = "robot_a"
    h = make_hub(_v2(dev, keep=True))
    assert h.cmd("robot_servo", dev, on=True)["status"] == "ok"
    h.tick(dev)
    pm, monitor = make_readiness_pm({"devices": {"class": "pkg.Devices"}})
    h.ctx.services.name = "devices"
    orchestrator = PluginOrchestrator(h.ctx.services)
    orchestrator._plugins.append(h.plugin)
    orchestrator._contexts.append(h.ctx)

    def report():
        snapshot = orchestrator.readiness_snapshot(announced=True)
        monitor._on_heartbeat_received({"sender": "devices", "timestamp": time.time(), "readiness": snapshot})
        return snapshot

    assert report()["ready"]
    assert h.cmd("robot_park", dev)["status"] == "ok"
    assert h.cmd("robot_stop", dev, level="SOFT")["status"] == "ok"
    h.tick(dev)
    assert h.park_terminals(dev)[0]["state"] == "failed"
    report()
    refusal = pm._cmd_system_run_start()
    assert not refusal["success"] and refusal["error"] == "not_ready", refusal
    assert not pm._run_event.is_set()
    [r] = refusal["reasons"]
    assert (r["code"], r["subject"], r["node"]) == ("park.failed", dev, f"devices.{h.plugin.name}")
    assert h.cmd("robot_park", dev)["status"] == "ok"
    assert not report()["ready"]
    deadline = time.monotonic() + 30
    while len(h.park_terminals(dev)) < 2:
        assert time.monotonic() < deadline
        h.tick(dev)
    assert h.park_terminals(dev)[1]["state"] == "done"
    h.tick(dev)
    assert report()["ready"]
    tick(pm, monitor)
    assert pm._cmd_system_run_start() == {"success": True, "state": "running"}


def test_unknown_job_blocks_home_before_reconciliation(make_hub):
    from Services.device_hub.tests.test_v2_job_outcomes import _job, _OWNER
    from Services.robot_comm.core.protocol_v2 import REG

    dev = "robot_a"
    h = make_hub(_v2(dev, keep=True))
    d = h.drivers[dev]
    assert h.cmd("robot_servo", dev, on=True)["status"] == "ok"
    link = h.links[dev]
    link.core.regs[REG["TLM_X"]] += 800  # sim: на 80 мм от дома
    h.tick(dev)
    assert h.plugin.readiness(h.ctx) == []
    link.supports_revocation = True  # допуск отзывается до первого обращения к транспорту
    assert d.open_operations(_OWNER, "a1", "t1", time.monotonic() + 10)
    job = _job(1)
    assert d.call("enqueue_job", job)["stage"] == "queued"
    conflict = d.call("enqueue_job", dict(job, x_mm=349.0))
    assert (conflict["stage"], conflict["reason_code"]) == ("unknown", "operation.key_conflict")

    mark = len(link.commands)
    h.cmd("robot_park", dev)
    deadline = time.monotonic() + 5.0
    while not h.park_terminals(dev):
        assert time.monotonic() < deadline
        h.tick(dev)
        assert not h.motion(dev, mark)
    [terminal] = h.park_terminals(dev)
    assert terminal["state"] == "failed"
    assert h.cmd("robot_stop", dev, level="SOFT")["status"] == "ok"
    h.tick(dev)
    assert h.cmd("robot_park", dev)["status"] == "error"
    h.tick(dev, 2)
    assert h.motion(dev, mark) == []
    assert h.park_terminals(dev) == [terminal]
    [reason] = h.plugin.readiness(h.ctx)
    assert (reason["severity"], reason["code"], reason["subject"]) == ("failure", "operation.unresolved", dev)
    assert all(action["code"] != reason["code"] for action in published(h.ctx, dev))
    assert not d.open_operations(_OWNER, "a2", "t2", time.monotonic() + 10)
    assert d.operation_snapshot(time.time())[0]["closed_reason"] == "operation.key_conflict"


def test_device_remove_wins_inflight_condition_set(tmp_path):
    import threading

    gate = gate_type(GATE, {"gate.closed": ACTION})

    class Hub(plugin.DeviceHubPlugin):
        device_kinds = (*kinds.DEFAULT_KINDS, kinds.DeviceKind(kind="gate", prefix="shutter", drivers={"*": gate}))

    entry = dict(kind="gate", id="g1", name="gate", protocol="sim", transport={})
    ctx = make_ctx(dict(recipe_devices=[entry]), tmp_registry=tmp_path / "fake.yaml")
    hub = Hub()
    path = "devices.conditions.g1"
    entered, release = threading.Event(), threading.Event()
    changes = []
    errors = []

    def store(key, value, *args, **kwargs):
        if key == path:
            entered.set()
            assert release.wait(10.0)
            changes.append("set")

    def delete(key, *args, **kwargs):
        if key == path:
            changes.append("delete")

    def connect():
        try:
            hub._process_conn_queue()
        except BaseException as exc:
            errors.append(exc)

    hub.configure(ctx)
    try:
        hub.start(ctx)
        ctx.state_proxy.set.side_effect = store
        ctx.state_proxy.delete.side_effect = delete
        assert hub.cmd_device_connect({"device_id": "g1"})["status"] == "ok"
        thread = threading.Thread(target=connect, daemon=True, name="n7-condition-connect")
        thread.start()
        try:
            assert entered.wait(3.0)
            result = bounded(lambda: hub.cmd_device_remove({"device_id": "g1"}), 3.0)
            assert result["status"] == "ok", result
        finally:
            release.set()
            thread.join(5.0)
        assert not thread.is_alive() and not errors
        assert "set" in changes and changes[-1] == "delete", changes
        assert hub._manager.get_driver("g1") is None
        assert "g1" not in hub._cond_drivers
    finally:
        bounded(lambda: hub.shutdown(ctx), 12)
