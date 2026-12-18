"""C4.5: actual DeviceSession, recording fake, readiness gates and legacy commands."""

from __future__ import annotations

import threading
import time
import sys
from unittest.mock import MagicMock

import numpy as np
import pytest

from Plugins.sources.camera_service.backends import hikvision
from Plugins.sources.camera_service.plugin import CameraServicePlugin
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from Services.camera_device.interface import DeviceInfo
from Services.camera_device.testing.fake_port import from_recording, make_port

pytestmark = pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="MVS platform")


def test_linux_backend_uses_same_readiness_gate(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(hikvision, "sys", SimpleNamespace(platform="linux"))
    ready = threading.Event()
    port = make_port(frame_period_s=0.025)
    backend = _backend(monkeypatch, port, consumers_ready=ready)
    try:
        backend.start()
        assert port.sdk.refs == port.open_handles == 0
        ready.set()
        _wait_for(lambda: port.open_handles == 1)
        assert backend.capture_frame() is not None
    finally:
        backend.close()
    assert port.sdk.refs == port.open_handles == 0


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def _backend(monkeypatch, port, **kwargs):
    monkeypatch.setattr(hikvision, "make_port", lambda: port)
    return hikvision.HikvisionBackend(target_width=4, target_height=2, **kwargs)


def test_sdk_and_device_commands_have_one_owner(monkeypatch):
    port = from_recording("Services/camera_device/testing/recordings/mvs_MV-CS020-10GC.json", frame_period_s=0.025)
    backend = _backend(monkeypatch, port)
    try:
        backend.start()
        frame = backend.capture_frame()
        assert isinstance(frame, np.ndarray) and frame.shape == (2, 4, 3)
        assert backend.handle_command("enum_devices", {})["status"] == "ok"
        assert backend.handle_command("get_parameters", {})["status"] == "ok"
        values = {"frame_rate": 20.0, "exposure_time": 1000.0, "gain": 4.0}
        assert backend.handle_command("set_parameters", values)["status"] == "ok"
        assert backend.handle_command("get_parameters", {}) == {"status": "ok", **values}
        backend.stop()
        assert backend.state == "armed" and port.open_handles == 1
        assert backend.capture_frame() is None
        backend.start()
        _wait_for(lambda: backend.state == "grabbing")
    finally:
        backend.close()
    assert port.open_handles == port.sdk.refs == 0
    assert {thread for _, _, thread in port.calls} - {threading.get_ident()}
    assert len({thread for _, _, thread in port.calls}) == 1
    assert threading.get_ident() not in {thread for _, _, thread in port.calls}


def test_frame_before_first_delivery_has_bounded_wait(monkeypatch):
    port = make_port(frame_period_s=2.0)
    backend = _backend(monkeypatch, port, timeout_ms=100)
    try:
        backend.start()
        start = time.monotonic()
        assert backend.capture_frame() is None
        assert time.monotonic() - start <= 0.15
    finally:
        backend.close()


def test_no_sdk_before_inspector_and_no_grabbing_before_run(monkeypatch):
    port = make_port(frame_period_s=0.025)
    ready = threading.Event()
    run = threading.Event()
    backend = _backend(monkeypatch, port, consumers_ready=ready, run_event=run)
    try:
        backend.start()
        assert backend.handle_command("enum_devices", {})["status"] == "error"
        assert backend.capture_frame() is None
        time.sleep(0.05)
        assert port.calls == []
        ready.set()
        _wait_for(lambda: backend.state == "armed")
        assert "start_grabbing" not in [name for name, *_ in port.calls]
        run.set()
        assert backend.capture_frame() is not None
        ready.clear()
        _wait_for(lambda: backend.state == "armed" and backend._session.capture_parked)
        assert backend.capture_frame() is None
    finally:
        backend.close()
    assert port.open_handles == port.sdk.refs == 0


def test_open_by_index_keeps_legacy_selector_and_armed_state(monkeypatch):
    port = make_port(enum_entries=(DeviceInfo("first"), DeviceInfo("second")), frame_period_s=0.025)
    backend = _backend(monkeypatch, port)
    try:
        assert backend.handle_command("open", {"camera_index": 1})["status"] == "ok"
        assert backend.state == "armed"
        assert port.device_info.serial == "second"
        assert backend.handle_command("start_grabbing", {})["status"] == "ok"
        assert backend.capture_frame() is not None
    finally:
        backend.close()


def test_cancel_before_inspector_never_touches_sdk(monkeypatch):
    port = make_port()
    ready = threading.Event()
    backend = _backend(monkeypatch, port, consumers_ready=ready)
    backend.start()
    backend.close()
    ready.set()
    time.sleep(0.05)
    assert port.calls == []


def test_camera_service_plugin_passes_inspector_gates_to_backend(monkeypatch):
    port = make_port(frame_period_s=0.02)
    monkeypatch.setattr(hikvision, "make_port", lambda: port)
    services = MockProcessServices(name="legacy_camera")
    services.worker_manager = WorkerManager("legacy_camera")
    ready = services._consumers_ready_event = threading.Event()
    run = services._run_event = threading.Event()
    ctx = PluginContext(
        services=services, config={"camera_type": "hikvision", "auto_start": True}, plugin_name="camera_service"
    )
    plugin = CameraServicePlugin()
    monkeypatch.setattr(plugin, "_hik_release_best_effort", lambda _ctx: None)
    plugin.configure(ctx)
    try:
        plugin.start(ctx)
        assert plugin.readiness(ctx)
        time.sleep(0.05)
        assert port.calls == []
        ready.set()
        _wait_for(lambda: not plugin.readiness(ctx))
        assert "start_grabbing" not in [name for name, *_ in port.calls]
        run.set()
        assert len(plugin.produce()) == 1
        run.clear()
        _wait_for(lambda: plugin._backend.state == "armed")
        assert plugin.produce() == []
    finally:
        plugin.shutdown(ctx)
        services.worker_manager.stop_all_workers(2.0)
    assert port.open_handles == port.sdk.refs == 0


def test_owner_mirror_updates_after_disconnect_and_close(monkeypatch):
    port = from_recording("Services/camera_device/testing/recordings/mvs_MV-CS020-10GC.json", frame_period_s=0.02)
    monkeypatch.setattr(hikvision, "make_port", lambda: port)
    monkeypatch.setattr(hikvision.HikvisionBackend, "_LINK_SILENCE_S", 0.1)
    proxy = MagicMock()
    services = MockProcessServices(name="legacy_camera", state_proxy=proxy)
    services.worker_manager = WorkerManager("legacy_camera")
    ctx = PluginContext(
        services=services, config={"camera_type": "hikvision", "auto_start": True}, plugin_name="camera_service"
    )
    plugin = CameraServicePlugin()
    monkeypatch.setattr(plugin, "_hik_release_best_effort", lambda _ctx: None)
    plugin.configure(ctx)
    path = "processes.legacy_camera.state.camera_owners.camera_service"

    def rows():
        return [call.args[1] for call in proxy.set.call_args_list if call.args[0] == path]

    try:
        plugin.start(ctx)
        _wait_for(lambda: rows() and rows()[-1]["state"] == "grabbing")
        first = rows()[-1]
        assert first["driver"] == "mvs"
        assert first["device"]["value"] == "FAKE-0001"
        assert first["device_held"] is True
        assert "frame_rate" in first["params"]
        port.disconnect()
        _wait_for(lambda: rows() and rows()[-1]["state"] == "lost", timeout=5.0)
    finally:
        plugin.shutdown(ctx)
        services.worker_manager.stop_all_workers(2.0)
    assert rows()[-1]["state"] == "closed"
    assert rows()[-1]["device_held"] is False
    assert port.open_handles == port.sdk.refs == 0
