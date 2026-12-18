"""Контракт порта `mvcr` и выбор прибора в смешанном перечислении SDK."""

from __future__ import annotations

import time

import pytest

from Services.camera_device.interface import DeviceIdentity, DevicePort, PortError
from Services.camera_device.tests.port_contract import PortCase, PortContractSuite
from Services.code_reader.driver import BINDINGS, make_port
from Services.code_reader.sdk.errors import SdkError
from Services.code_reader.tests.test_sdk_reader import PIXEL_MONO8, code, make_raw
from Services.code_reader.tests.test_sdk_trigger import FakeNodeApi, _entry


class FrameApi(FakeNodeApi):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.frame_num = 0

    def get_frame(self, h, timeout_ms):
        time.sleep(0.005)
        self.frame_num += 1
        return make_raw(
            [code("ABC")],
            width=2,
            height=2,
            pixel=PIXEL_MONO8,
            frame_num=self.frame_num,
            image=b"\x01\x02\x03\x04",
        )


class TestMvcrPortContract(PortContractSuite):
    @pytest.fixture
    def port_case(self):
        return PortCase(
            id="mvcr",
            make=lambda: make_port(api=FrameApi()),
            ident=DeviceIdentity("ip", "10.0.0.1"),
            rw_binding=BINDINGS["trigger_mode"],
            frame_byte0=1,
        )


def test_port_selects_reader_by_ip_not_first_mvs_entry():
    api = FrameApi(entries=[_entry("192.168.1.5", 55), _entry("192.168.1.11", 101)])
    port = make_port(api=api)
    port.open(DeviceIdentity("ip", "192.168.1.11"))
    try:
        assert port.device_info is not None
        assert port.device_info.ip == "192.168.1.11"
        assert port.device_info.serial == "S101"
        assert api.calls == [("open",)]
        assert api.log[0][0] == 101
    finally:
        port.close()


def test_enum_values_are_read_back_by_name():
    api = FrameApi(pre_written=("TriggerMode",))
    port = make_port(api=api)
    port.open(DeviceIdentity("ip", "10.0.0.1"))
    try:
        port.set_param(BINDINGS["trigger_mode"], "On")
        port.set_param(BINDINGS["trigger_source"], "SelfTrigger")
        assert port.get_param(BINDINGS["trigger_mode"]) == "On"
        assert port.get_param(BINDINGS["trigger_source"]) == "SelfTrigger"
    finally:
        port.close()


def test_network_sdk_error_is_a_link_error():
    api = FrameApi(fail={("get_enum", "TriggerMode"): SdkError(0x80020206, "MV_CODEREADER_GetEnumValue")})
    port = make_port(api=api)
    port.open(DeviceIdentity("ip", "10.0.0.1"))
    try:
        with pytest.raises(PortError) as caught:
            port.get_param(BINDINGS["trigger_mode"])
        assert caught.value.kind == "network"
        assert caught.value.code == 0x80020206
    finally:
        port.close()


def test_make_port_implements_device_port():
    assert isinstance(make_port(api=FrameApi()), DevicePort)


@pytest.mark.parametrize("failure", [SdkError(0x80020206, "StopGrabbing"), OSError("native call failed")])
def test_checked_stop_preserves_grabbing_after_sdk_failure(failure):
    api = FrameApi(fail={("stop_grabbing", ""): failure})
    port = make_port(api=api)
    port.open(DeviceIdentity("ip", "10.0.0.1"))
    port.start_grabbing()
    with pytest.raises(PortError) as caught:
        port.stop_grabbing_checked()
    assert caught.value.where == "stop_grabbing"
    assert caught.value.code == (failure.code if isinstance(failure, SdkError) else None)
    port.start_grabbing()
    assert api.count("start_grabbing") == 1

    api.fail.clear()
    port.stop_grabbing_checked()
    port.stop_grabbing_checked()
    assert api.count("stop_grabbing") == 2
    with pytest.raises(PortError, match="closed"):
        port.get_frame(1)
    port.close()
    port.close()
    assert api.count("close") == 1


def test_close_attempts_cleanup_after_checked_stop_failure():
    api = FrameApi(
        fail={
            ("stop_grabbing", ""): OSError("native stop failed"),
            ("close", ""): OSError("native close failed"),
        }
    )
    port = make_port(api=api)
    port.open(DeviceIdentity("ip", "10.0.0.1"))
    port.start_grabbing()
    with pytest.raises(PortError):
        port.stop_grabbing_checked()
    port.close()
    port.close()
    assert api.calls[-2:] == [("stop_grabbing",), ("close",)]
    assert api.count("stop_grabbing") == 2
    assert api.count("close") == 1
    assert port.device_info is None
