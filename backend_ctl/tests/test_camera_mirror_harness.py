"""Camera owner and hub in distinct processes, isolated registry and no physical devices."""

import time

import pytest
import yaml

from backend_ctl.harness import BackendHarness
from backend_ctl.protocol import _leaf_result


@pytest.mark.harness_smoke
def test_camera_owner_in_process(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    folder.mkdir()
    monkeypatch.setenv("INSPECTOR_DATA_DIR", str(folder))
    registry = folder / "devices.yaml"
    camera = {
        "id": "test_cam",
        "name": "Fake",
        "kind": "camera",
        "params": {"driver": "fake", "identity": {"kind": "serial", "value": "FAKE-0001"}},
    }
    registry.write_text(yaml.safe_dump({"version": 1, "devices": [camera]}), encoding="utf-8")
    recipe = tmp_path / "mirror.yaml"
    processes = [
        {
            "process_name": "cam_fake",
            "source_target_fps": 25,
            "plugins": [
                {
                    "plugin_class": "Services.camera_device.plugin_base.CameraDevicePlugin",
                    "plugin_name": "camera_device",
                    "category": "source",
                    "driver": "fake",
                    "device_select": "first",
                    "auto_start": True,
                }
            ],
        },
        {
            "process_name": "devices",
            "executors": {
                "device_io": {"max_workers": 4, "max_pending": 64, "max_pending_per_key": 8, "preempt_on_pause": True},
                "device_stop": {"max_workers": 1, "max_pending": 4},
            },
            "plugins": [
                {
                    "plugin_class": "Plugins.hub.device_hub.plugin.DeviceHubPlugin",
                    "plugin_name": "device_hub",
                    "category": "hub",
                    "registry_path": str(registry),
                }
            ],
        },
    ]
    recipe.write_text(yaml.safe_dump({"name": "mirror", "processes": processes, "wires": []}), encoding="utf-8")
    harness = BackendHarness(recipe=recipe, log_dir=tmp_path / "logs", run_gate=True, ready_timeout=45)
    with harness as driver:
        harness.start_run()
        deadline = time.monotonic() + 15
        query = {"device_id": "test_cam"}
        while True:
            result = driver.send_command("devices", "camera_owner", query)
            owner = _leaf_result(result)
            if owner.get("process") == "cam_fake" and owner.get("state") == "grabbing":
                break
            assert time.monotonic() < deadline, result
            time.sleep(0.25)
        print("camera_owner", owner)
        assert owner["plugin"] == "camera_device"
        params = _leaf_result(driver.send_command("devices", "camera_read_params", query))
        assert params["process"] == "cam_fake" and "params" in params
        response = driver.send_command("devices", "hik_open", query)
        assert "хаб камерой не владеет" in str(response)
        assert _leaf_result(driver.send_command("devices", "hik_release", query))["released"] == []
        assert _leaf_result(driver.send_command("devices", "camera_owner", query))["state"] == "grabbing"
        assert driver.run_stop()["result"]["accepted"]
        deadline = time.monotonic() + 15
        while (status := driver.run_status()["result"])["state"] == "stopping":
            assert time.monotonic() < deadline, status
            time.sleep(0.1)
        assert status["state"] == "ready", status
        # A long operator pause exceeds the mirror's ten-second validity window.
        time.sleep(11)
        paused = _leaf_result(driver.send_command("devices", "camera_owner", query))
        assert paused["state"] == "armed" and paused["ts"] > owner["ts"], paused
