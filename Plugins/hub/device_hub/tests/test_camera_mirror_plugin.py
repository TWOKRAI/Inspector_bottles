"""Camera ownership through the real device registry and the read-only mirror."""

import threading
import time

import pytest

from multiprocess_framework.modules.state_store_module.core.delta import MISSING, Delta
from Services.device_hub.drivers.camera_mirror_driver import CameraMirrorDriver
from Services.device_hub.registry.entry import DeviceEntry

from .test_device_hub_plugin import _make_plugin

QUERY = {"device_id": "cam"}
KEY = {"kind": "serial", "value": "sn1"}
ENTRY = {"id": "cam", "name": "Camera", "kind": "camera", "params": {"driver": "mvs", "identity": KEY}}


def _event(process="cam0", **fields):
    value = {
        "device": KEY,
        "driver": "mvs",
        "device_held": True,
        "state": "grabbing",
        "params": {"gain": 4},
        "ts": time.time(),
        **fields,
    }
    return Delta(f"processes.{process}.state.camera_owners.hikvision", MISSING, value, process)


@pytest.mark.parametrize("legacy", [False, True])
def test_read_only_driver_and_compatibility(tmp_path, legacy):
    entry = dict(ENTRY, kind="hikvision", params={"serial": "sn1"}) if legacy else ENTRY
    hub, ctx = _make_plugin(tmp_path, devices=[entry])
    assert not hub._manager.connect("cam")
    driver = hub._manager.get_driver("cam")
    assert isinstance(driver, CameraMirrorDriver)
    assert "хаб камерой не владеет" in driver.last_error
    assert not driver.is_connected
    callback = ctx.state_proxy.subscribe.call_args.args[1]
    thread = threading.Thread(target=callback, args=([_event()],))
    thread.start()
    thread.join(2)
    assert not thread.is_alive()
    assert hub._manager.connect("cam") and driver.is_connected
    assert driver.tick()["owner"] == "cam0" and driver.tick()["quality"] == "good"
    assert hub.cmd_camera_owner(QUERY)["process"] == "cam0"
    params = hub.cmd_camera_read_params(QUERY)["params"]
    assert params == {"gain": 4}
    params["gain"] = 9
    assert hub.cmd_camera_read_params(QUERY)["params"] == {"gain": 4}
    assert hub.cmd_camera_list_devices({"driver": "mvs"}) == {"status": "ok", "scope": "published", "devices": [KEY]}
    for op in ("open", "close", "set_params", "get_params"):
        assert driver.call(op, {})["status"] == "error"
        assert getattr(hub, f"cmd_hik_{op}")(QUERY)["status"] == "error"
    assert hub.cmd_hik_release({"device_id": 1}) == {"status": "ok", "released": []}
    assert driver.is_connected
    assert not driver.matches_identity({"serial": "other"})
    hub._manager.disconnect("cam")
    assert not driver.is_connected and hub.cmd_camera_owner(QUERY)["process"] == "cam0"
    hub.shutdown(ctx)
    ctx.state_proxy.unsubscribe.assert_called_once()
    callback([_event()])
    assert hub.cmd_camera_owner(QUERY)["status"] == "error"


def test_duplicate_reported_once_and_release_does_not_hide_remaining_owner(tmp_path):
    hub, ctx = _make_plugin(tmp_path, devices=[ENTRY])
    callback = ctx.state_proxy.subscribe.call_args.args[1]
    callback([_event(), _event("cam1")])
    callback([_event("cam1")])
    assert not hub._manager.connect("cam")
    assert hub.cmd_camera_read_params(QUERY)["status"] == "error"
    ctx.health.report_error.assert_called_once()
    message = str(ctx.health.report_error.call_args.args[0])
    assert "cam0" in message and "cam1" in message
    callback([_event("cam1", device_held=False)])
    assert hub.cmd_camera_owner(QUERY)["process"] == "cam0"
    callback([_event("cam0", device={"kind": "serial", "value": "sn2"})])
    assert hub.cmd_camera_owner(QUERY)["status"] == "error"
    callback([_event("cam1")])
    assert hub.cmd_camera_owner(QUERY)["process"] == "cam1"
    callback([Delta(_event("cam1").path, {}, MISSING, "cam1")])
    assert hub.cmd_camera_owner(QUERY)["status"] == "error"


def test_busy_stale_and_wrong_driver_are_not_connected(tmp_path):
    hub, ctx = _make_plugin(tmp_path, devices=[ENTRY])
    callback = ctx.state_proxy.subscribe.call_args.args[1]
    callback([_event(device_held=False, state="busy")])
    assert not hub._manager.connect("cam")
    driver = hub._manager.get_driver("cam")
    assert "cam0" in driver.last_error and "busy" in driver.last_error
    callback([_event(driver="mvcr")])
    assert not driver.connect()
    callback([_event(ts=time.time() - 11)])
    assert not driver.connect() and driver.tick()["quality"] == "stale"
    assert hub.cmd_camera_owner(QUERY)["status"] == "error"
    callback([_event(ts=time.time() + 30)])
    assert not driver.connect()
    callback([_event(device_held=1)])
    assert not driver.connect()
    callback([_event(device_held=True, state="lost")])
    assert not driver.connect() and "lost" in driver.last_error
    callback([_event(state="armed")])
    assert driver.connect() and driver.is_connected


@pytest.mark.parametrize(
    "params", [{}, {"identity": KEY}, {"driver": "mvs", "identity": {"kind": "serial", "value": ""}}]
)
def test_invalid_camera_entry(params):
    with pytest.raises(ValueError, match="params.identity"):
        DeviceEntry(id="cam", name="Camera", kind="camera", params=params)
