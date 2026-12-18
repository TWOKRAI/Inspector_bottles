"""H11. Порядок запуска на настоящем потоке владельца и записывающем порту."""

import threading
import time

import pytest

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from Services.camera_device import plugin_base
from Services.camera_device.testing.fake_port import make_link_event_port


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.fixture
def rig(monkeypatch):
    cfg = {"auto_start": True, "device_select": "serial", "device_serial": "FAKE-0001", "camera_id": 3}
    services = MockProcessServices(name="cam", config=cfg)
    services.worker_manager = WorkerManager("test_cam_start")
    ready = services._consumers_ready_event = threading.Event()
    run = services._run_event = threading.Event()
    port = make_link_event_port(frame_period_s=0.03)
    monkeypatch.setattr(plugin_base, "create_port", lambda driver: port)
    plugin = plugin_base.CameraDevicePlugin()
    ctx = PluginContext(services=services, config=cfg, plugin_name=plugin.name)
    plugin.configure(ctx)
    try:
        plugin.start(ctx)
        yield plugin, ctx, ready, run, lambda: [name for name, *_ in port.calls]
    finally:
        plugin.shutdown(ctx)
        services.worker_manager.stop_all_workers(2.0)


def test_no_early_sdk_or_command_bypass(rig):
    plugin, ctx, ready, run, calls = rig
    run.set()
    plugin.produce()
    assert plugin.readiness(ctx)
    assert plugin.cmd_take_device({})["status"] == "error"
    assert not plugin.cmd_list_devices({})["success"]
    assert calls() == []
    assert plugin.cmd_release_device({})["status"] == "ok"
    ready.set()
    assert calls() == []
    assert not plugin._session.device_held


def test_open_after_inspector_capture_only_on_demand_and_pause(rig):
    plugin, ctx, ready, run, calls = rig
    assert not calls()
    ready.set()
    wait_for(lambda: plugin._session.state == "armed")
    assert plugin.readiness(ctx) == []
    assert plugin.capture_status()["active"] is False
    assert not plugin.cmd_trigger_software({})["success"]
    assert "execute" not in calls()
    assert calls()[0] == "acquire"
    assert "open" in calls()
    run.set()
    assert "start_grabbing" not in calls()
    assert plugin.capture_status()["active"] is False
    for cycle in (1, 2):
        plugin.produce()
        wait_for(plugin.has_pending_output)
        assert plugin.capture_status()["active"] is True
        assert plugin.capture_status()["accepted"] > 0
        assert plugin.produce()
        run.clear()
        assert plugin.capture_status()["active"] is False
        wait_for(lambda: plugin._session.state == "armed")
        assert calls().count("stop_grabbing") == cycle
        assert calls().count("start_grabbing") == cycle
        plugin.produce()
        assert plugin._prepared_total == plugin._seq
        assert plugin._overwritten == 0
        run.set()


def test_consumers_can_be_revoked_before_run(rig):
    plugin, _, ready, run, calls = rig
    ready.set()
    wait_for(lambda: plugin._session.state == "armed")
    ready.clear()
    run.set()
    plugin.produce()
    time.sleep(0.08)
    assert "start_grabbing" not in calls()
    ready.set()
    wait_for(lambda: "get_frame" in calls())


def test_disconnect_while_armed_blocks_run(rig):
    plugin, ctx, ready, _, calls = rig
    ready.set()
    wait_for(lambda: plugin._session.state == "armed")
    assert plugin._session.link()["state"] == "idle"
    plugin._port.emit_link_event("disconnected")
    wait_for(lambda: plugin._session.state == "error")
    assert plugin.readiness(ctx)[0]["severity"] == "failure"
    assert "start_grabbing" not in calls()


def test_revocation_during_enumeration_prevents_open(rig, monkeypatch):
    plugin, _, ready, _, calls = rig
    sdk = plugin._port.sdk
    enum = sdk.enum_devices
    enumerated = threading.Event()

    def revoke():
        result = enum()
        ready.clear()
        enumerated.set()
        return result

    monkeypatch.setattr(sdk, "enum_devices", revoke)
    ready.set()
    assert enumerated.wait(2)
    assert plugin.cmd_release_device({})["status"] == "ok"
    assert "open" not in calls()
    assert calls().count("release") == 1


def test_process_pause_halts_capture_without_waiting_for_heartbeat(rig):
    plugin, ctx, ready, run, calls = rig
    ready.set()
    wait_for(lambda: plugin._session.state == "armed")
    run.set()
    plugin.produce()
    wait_for(plugin.has_pending_output)
    ctx.services._current_process_status = "paused"
    wait_for(lambda: plugin._session.state == "armed")
    assert calls().count("stop_grabbing") == 1
    ctx.services._current_process_status = "running"
    plugin.produce()
    wait_for(lambda: calls().count("start_grabbing") == 2)
