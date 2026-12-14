"""Purpose: Проверить от такта хаба до StateStore, подписки и инструмента MCP без сокета и оборудования."""

from __future__ import annotations

__all__ = []

import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend_ctl.driver import BackendDriver
from backend_ctl.mcp_tools import TOOLS, call_tool
from backend_ctl.tests.conftest import wire_line
from multiprocess_framework.modules.state_store_module.manager.state_store_manager import StateStoreManager
from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.conftest import make_ctx

ROOT = "devices.state.robot_main"
VALUE = ROOT + ".status.speed"
ROBOT = {
    "id": "robot_main",
    "name": "Проверка свежести",
    "kind": "robot",
    "protocol": "delta_v2",
    "transport": {"type": "tcp", "host": "127.0.0.1", "port": 15021, "unit_id": 2},
}


class _Wire:
    """Реальные подписка, дельты и разбор событий. Только передача команд в памяти."""

    def __init__(self):
        self.now = 100.0
        self.driver = BackendDriver(clock=lambda: self.now)
        self.store = StateStoreManager(router=self)
        self.driver.send_command = self.send
        self.driver.state_subscribe("devices.**")
        self.sent = []

    def send_async(self, message, **kwargs):
        self.driver.dispatch_raw(wire_line(message))

    def send(self, target, command, args, **kwargs):
        assert target == "ProcessManager"
        if command == "state.subscribe":
            result = self.store.handle_state_subscribe({"sender": args["subscriber"], "data": args})
        else:
            assert command == "state.get"
            self.sent.append(args)
            with patch("time.time", return_value=self.now):
                result = self.store.handle_state_get({"data": args})
        return {"success": True, "result": result}

    def set(self, path, value):
        self.store.handle_state_set({"path": path, "value": value})
        self.store.dispatcher._flush_once()

    def delete(self, path):
        self.store.handle_state_delete({"path": path})
        self.store.dispatcher._flush_once()

    def merge(self, path, data, **options):
        self.store.handle_state_merge({"data": {"path": path, "data": data, **options}})
        self.store.dispatcher._flush_once()

    def get(self, path):
        return call_tool(self.driver, "state_get", {"path": path, "with_age": True})["result"]


def _tick(hub, wire, snapshot, connected=True):
    stop = threading.Event()

    def tick(event):
        if not results:
            event.set()
            return None
        return results.pop()

    results = [snapshot]
    device = SimpleNamespace(
        CONDITION_ACTIONS={},
        entry=SimpleNamespace(params={"poll_interval_s": 0.5}),
        is_connected=connected,
        reconnect_exhausted=False,
        stats={"tx_ok": 1},
        last_io=None,
        tick=tick,
        disconnect=lambda: None,
    )
    hub._manager._drivers["robot_main"] = device
    hub._desired_connected["robot_main"] = True
    hub._ensure_device_workers()
    loop = hub._ctx.worker_manager.workers["dev_robot_main"]["fn"]
    with patch.object(stop, "wait", return_value=False), patch("time.time", return_value=wire.now):
        loop(stop, threading.Event())
    hub._stop_device_worker("robot_main")


@pytest.fixture
def rig(tmp_path):
    wire = _Wire()
    ctx = make_ctx(state_proxy=wire, tmp_registry=tmp_path / "devices.yaml")
    hub = DeviceHubPlugin()
    hub.configure(ctx)
    try:
        assert hub.cmd_device_upsert(ROBOT)["status"] == "ok"
        _tick(hub, wire, {"quality": "good", "speed": 0})
        yield hub, wire
    finally:
        hub._manager._drivers.clear()
        hub.shutdown(ctx)


def test_state_get_stale_when_hub_stops(rig):
    _, wire = rig
    for now, expected in ((101, "fresh"), (101.1, "stale")):
        wire.now = now
        with patch("time.time", return_value=now):
            r = wire.store.handle_state_get({"data": {"path": ROOT, "with_age": True}})
        assert r["value"]["status"]["speed"] == 0
        assert (r["class"], r["age_s"]) == (expected, now - 100)


def test_snapshot_stale_when_hub_stops(rig):
    _, wire = rig
    for now, expected in ((101, "fresh"), (101.1, "stale")):
        wire.now = now
        result = wire.driver.telemetry_snapshot()
        assert "devices.**" in result["ingest_patterns"] and result["ingested_total"] > 0
        assert not any("._fresh." in key for key in result["metrics"])
        metric = result["metrics"][VALUE]
        assert (metric["value"], metric["class"], metric["age_s"]) == (0, expected, now - 100)


def test_mcp_state_get_passes_with_age(rig):
    _, wire = rig
    assert wire.get(VALUE)["class"] == "fresh"
    wire.now += 2
    assert wire.get(ROOT)["class"] == "stale"
    call_tool(wire.driver, "state_get", {"path": VALUE})
    assert wire.sent == [{"path": VALUE, "with_age": True}, {"path": ROOT, "with_age": True}, {"path": VALUE}]


def test_mcp_schema_accepts_with_age():
    tool = next(t for t in TOOLS if t.name == "state_get")
    assert tool.input_schema["properties"]["with_age"]["type"] == "boolean"
    assert tool.input_schema["required"] == ["path"]


def test_device_root_leaf_zero_and_replaced_writer(rig):
    hub, wire = rig
    old = wire.get(ROOT)["value"]["_fresh"]
    assert wire.get(VALUE)["value"] == 0
    assert hub.cmd_device_remove({"device_id": "robot_main"})["status"] == "ok"
    assert wire.get(VALUE)["class"] == "no_data"
    wire.now += 5
    assert hub.cmd_device_upsert(ROBOT)["status"] == "ok"
    _tick(hub, wire, {"quality": "good", "other": 1})
    assert wire.get(ROOT)["value"]["_fresh"]["incarnation"] != old["incarnation"]
    assert wire.get(VALUE)["class"] == "no_data"
    assert VALUE not in wire.driver.telemetry_snapshot()["metrics"]


@pytest.mark.parametrize(
    "snapshot,connected",
    [
        (None, True),
        ({"quality": "bad"}, True),
        ({"quality": "stale", "reason": "carrier busy"}, True),
        ({"quality": "good"}, False),
    ],
)
def test_bad_tick_and_progress_cannot_refresh_measurement(rig, snapshot, connected):
    hub, wire = rig
    wire.now += 4
    hub._publish_state(ROOT + ".operation", {"seq": 5})
    _tick(hub, wire, snapshot, connected)
    assert wire.get(VALUE)["class"] == "stale"
    assert wire.driver.telemetry_snapshot()["metrics"][VALUE]["class"] == "stale"


def test_registry_replacement_and_removal_reach_readers(rig):
    hub, wire = rig
    path = "devices.registry.robot_main"
    hub._publish_state(path, {"id": "robot_main", "params": {"old": 1, "kept": 2}})
    assert wire.driver.telemetry_snapshot()["metrics"][path + ".params.old"]["value"] == 1
    hub._publish_state(path, {"id": "robot_main", "params": {"kept": 3}})
    assert wire.store.handle_state_get({"path": path + ".params"})["value"] == {"kept": 3}
    metrics = wire.driver.telemetry_snapshot()["metrics"]
    assert path + ".params.old" not in metrics
    assert metrics[path + ".params.kept"]["value"] == 3
    hub._publish_state(path, {})
    assert wire.store.handle_state_get({"path": path})["status"] == "error"
    assert not any(key.startswith(path + ".") for key in wire.driver.telemetry_snapshot()["metrics"])


def test_partial_subscription_cannot_certify_measurements(rig, monkeypatch):
    _, wire = rig
    monkeypatch.setattr(
        wire.driver,
        "export_subscriptions",
        lambda: [{"command": "state.subscribe", "args": {"pattern": "devices.state.*.status.**"}}],
    )
    metric = wire.driver.telemetry_snapshot()["metrics"][VALUE]
    assert (metric["class"], metric["age_s"], metric["value"]) == ("no_data", None, 0)


def test_new_good_image_cannot_refresh_an_omitted_field(rig):
    hub, wire = rig
    wire.now += 4
    _tick(hub, wire, {"quality": "good", "other": 1})
    assert wire.get(ROOT + ".status.other")["class"] == "fresh"
    assert wire.get(VALUE)["class"] == "no_data"
    assert VALUE not in wire.driver.telemetry_snapshot()["metrics"]
