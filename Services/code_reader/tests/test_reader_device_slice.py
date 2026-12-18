"""Вертикальный срез ID3013 на ядре: take_device -> item -> дерево -> readiness."""

from __future__ import annotations

import subprocess
import sys
import threading
import time

import pytest
from pydantic import ValidationError

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.registers_module import RegistersManager
from multiprocess_framework.modules.worker_module import WorkerManager
from Services.code_reader.plugin.device_plugin import CodeReaderDevicePlugin
from Services.code_reader.plugin.device_registers import CodeReaderDeviceRegisters
from Services.code_reader.tests.test_mvcr_port_contract import FrameApi
from Services.code_reader.tests.test_sdk_plugin import RecordingProxy

PROCESS_NAME = "reader_test"
BASE_CFG = {"auto_start": False, "device_select": "ip", "device_ip": "10.0.0.1", "reader_id": "reader-test"}


def _bounded(fn, seconds=5.0):
    box = {}

    def run():
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"вызов не вернулся за {seconds} с"
    if "error" in box:
        raise box["error"]
    return box.get("result")


class Rig:
    def __init__(self, monkeypatch, cfg=None):
        self.api = FrameApi()
        monkeypatch.setattr(CodeReaderDevicePlugin, "api_factory", lambda: self.api)
        config = {**BASE_CFG, **(cfg or {})}
        self.services = MockProcessServices(name=PROCESS_NAME, config=config, state_proxy=RecordingProxy())
        self.wm = WorkerManager("test_reader_device")
        self.services.worker_manager = self.wm
        self.rm = RegistersManager(registers={CodeReaderDevicePlugin.name: CodeReaderDeviceRegisters()})
        self.ctx = PluginContext(
            services=self.services,
            config=config,
            registers=self.rm,
            plugin_name=CodeReaderDevicePlugin.name,
        )
        self.plugin = CodeReaderDevicePlugin()
        self.plugin.configure(self.ctx)

    def take(self):
        return _bounded(lambda: self.plugin.cmd_take_device({}))

    def next_item(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            items = self.plugin.produce()
            if items:
                return items[0]
            time.sleep(0.005)
        pytest.fail("плагин не отдал item за 2 с")

    def close(self):
        self.plugin.shutdown(self.ctx)
        self.wm.stop_all_workers(2.0)


@pytest.fixture
def make_rig(monkeypatch):
    rigs = []

    def factory(cfg=None):
        rig = Rig(monkeypatch, cfg)
        rigs.append(rig)
        return rig

    yield factory
    for rig in rigs:
        rig.close()


def test_take_device_gives_item_with_code_and_tree(make_rig):
    rig = make_rig()
    assert rig.take() == {"status": "ok", "device_state": "grabbing"}
    item = rig.next_item()
    assert {
        "frame",
        "camera_id",
        "device_id",
        "seq_id",
        "ts",
        "capture_ns",
        "reader_id",
        "code",
        "status",
        "codes",
        "overlay",
        "trigger_index",
        "no_read_num",
    } <= set(item)
    assert item["frame"].ndim == 2
    assert item["frame"].shape == (2, 2)
    assert item["pixel_format"] == "mono8"
    assert item["code"] == "ABC"
    assert item["status"] == "ok"
    assert item["reader_id"] == "reader-test"
    assert rig.plugin._published["state"] == "grabbing"
    assert rig.plugin._published["link"]["state"] == "up"
    assert rig.plugin._published["identity"]["ip"] == "10.0.0.1"
    assert rig.plugin.readiness(rig.ctx) == []


def test_preview_preserves_every_result_even_on_decode_failure(make_rig, monkeypatch):
    from Services.camera_device.interface import RawFrame
    from Services.code_reader.tests.test_sdk_reader import PIXEL_MONO8, bad_code, code, frame

    plugin = make_rig({"code_preview_fps": 10}).plugin
    decoded = []
    decode = plugin._frame_array

    def record(raw):
        decoded.append(raw.frame_num)
        return decode(raw)

    monkeypatch.setattr(plugin, "_frame_array", record)
    for i, codes in enumerate(([code("A"), code("B")], [], [bad_code()], [code("C")], [code("D")])):
        # 0, 50, 100, 150, 200 ms. The preview at 100 ms has a corrupt image.
        sdk = frame(codes, pixel=PIXEL_MONO8, width=2, height=2, frame_num=i, image=b"" if i == 2 else b"abcd")
        raw = RawFrame(sdk.image, 2, 2, "mono8", i, extras={"sdk_frame": sdk})
        item = plugin._build_item(i + 1, 0.0, 0.0, raw, i * 50_000_000)
        assert item["seq_id"] == i + 1
        assert item["codes"] == [entry.to_dict() for entry in sdk.codes]
        assert item["status"] == sdk.status.value
        assert item["code"] == ["A", "", "", "C", "D"][i]
        for key in ("frame", "overlay", "pixel_format"):
            assert (key in item) == (i in (0, 4))
    assert decoded == [0, 2, 4]
    assert plugin._reader_counters == {"ok": 3, "no_code": 1, "bad_code": 1}
    assert plugin._preview_counts == {"preview_decoded": 2, "preview_skipped": 2, "preview_errors": 1}
    plugin.cmd_reset_stats({})
    assert not any(plugin._preview_counts.values())


def test_mandatory_pixels_reject_broken_image(make_rig):
    from Services.camera_device.interface import RawFrame
    from Services.code_reader.tests.test_sdk_reader import code, frame

    plugin = make_rig().plugin
    sdk = frame([code("A")])
    raw = RawFrame(sdk.image, sdk.width, sdk.height, "jpeg", 7, extras={"sdk_frame": sdk})
    with pytest.raises(ValueError):
        plugin._build_item(1, 0.0, 0.0, raw, 0)
    assert not any(plugin._reader_counters.values())


def test_no_trigger_writes_without_trigger_managed(make_rig):
    rig = make_rig()
    assert rig.take()["status"] == "ok"
    assert rig.api.node_calls() == []


def test_run_plan_writes_and_reads_back(make_rig):
    rig = make_rig(
        {
            "trigger_managed": True,
            "trigger_mode": "On",
            "trigger_source": "SelfTrigger",
            "trigger_period_ms": 40,
        }
    )
    assert rig.take()["status"] == "ok"
    assert rig.api.values[101] == {"TriggerMode": 1, "TriggerSource": 7, "TriggerSelfTriggerPeriod": 40}
    assert rig.plugin._session.params == {
        "trigger_mode": "On",
        "trigger_source": "SelfTrigger",
        "trigger_period_ms": 40,
    }
    assert all(entry["verified"] for entry in rig.plugin._session.params_status.values())
    calls = rig.api.calls
    assert calls.index(("set_enum_str", "TriggerMode", "On")) < calls.index(("get_enum", "TriggerMode"))
    assert calls.index(("set_enum_str", "TriggerSource", "SelfTrigger")) < calls.index(("get_enum", "TriggerSource"))
    assert calls.index(("set_int", "TriggerSelfTriggerPeriod", 40)) < calls.index(
        ("get_int", "TriggerSelfTriggerPeriod")
    )


def test_rest_writes_line0_after_stop(make_rig):
    rig = make_rig(
        {
            "trigger_managed": True,
            "trigger_mode": "On",
            "trigger_source": "SelfTrigger",
            "trigger_period_ms": 40,
            "rest_managed": True,
            "rest_trigger_mode": "On",
            "rest_trigger_source": "Line0",
        }
    )
    assert rig.take()["status"] == "ok"
    assert _bounded(lambda: rig.plugin.cmd_release_device({}))["status"] == "ok"
    assert rig.api.values[101]["TriggerMode"] == 1
    assert rig.api.values[101]["TriggerSource"] == 0
    calls = rig.api.calls
    assert calls.index(("stop_grabbing",)) < calls.index(("set_enum_str", "TriggerSource", "Line0"))


def test_typo_in_trigger_source_refused_before_open():
    with pytest.raises(ValidationError):
        CodeReaderDeviceRegisters(trigger_source="SelfTriger")


def test_reader_readiness_literals(make_rig):
    rig = make_rig({"auto_start": True})
    assert rig.plugin.readiness(rig.ctx) == [{"severity": "check_function", "reason": "считыватель не запущен"}]


def test_import_does_not_load_hikvision():
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import Services.code_reader.plugin.device_plugin; "
            "print('Services.hikvision_camera' in sys.modules)",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout.strip() == "False"
