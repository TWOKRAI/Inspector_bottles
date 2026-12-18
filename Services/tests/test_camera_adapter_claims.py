"""Cross-driver exclusion before either adapter asks the SDK for a handle."""

import threading

import pytest

from Services.camera_device.interface import DeviceIdentity, DeviceInfo, PortError
from Services.camera_device.ownership import DeviceClaim
from Services.code_reader.core.sdk_reader import SdkCodeReader
from Services.code_reader.driver import MvcrPort
from Services.code_reader.tests.test_sdk_trigger import FakeNodeApi, _entry
from Services.hikvision_camera.driver import MvsPort
from Services.hikvision_camera.tests.conftest import make_fake_cam_cls


def test_cross_driver_alias_and_failed_open_release(tmp_path):
    api = FakeNodeApi(entries=[_entry("192.168.1.1", 1)])
    reader = MvcrPort(api, claim=DeviceClaim(tmp_path))
    serial = DeviceIdentity("serial", "S1")
    ip = DeviceIdentity("ip", "192.168.1.1")
    devices = (("S1", 0xC0A80101), ("S2", 0xC0A80102))
    camera = make_fake_cam_cls(devices)
    port = MvsPort(camera, claim=DeviceClaim(tmp_path))
    other = MvsPort(camera, claim=DeviceClaim(tmp_path))
    failed = MvsPort(make_fake_cam_cls(devices, open_rc=0x80000203), claim=DeviceClaim(tmp_path))
    with pytest.raises(PortError) as err:
        failed.open(ip)
    assert err.value.code == 0x80000203
    try:
        port.open(serial)
        with pytest.raises(PortError, match="owner_claim: busy"):
            reader.open(ip)
        assert not api.calls
        with pytest.raises(PortError, match="owner_claim: busy"):
            other.open(DeviceIdentity("index", "0"))
        assert [x[0] for x in camera.journal].count("MV_CC_CreateHandle") == 1
        other.open(DeviceIdentity("index", "1"))
        port.close()
        reader.open(ip)
        with pytest.raises(PortError, match="owner_claim: busy"):
            port.open(serial)
        reader.close()
        port.open(ip)
    finally:
        reader.close()
        port.close()
        other.close()


def test_reader_unexpected_open_failure_releases_claim(tmp_path, monkeypatch):
    api = FakeNodeApi(entries=[_entry("192.168.1.1", 1)])
    reader = MvcrPort(api, claim=DeviceClaim(tmp_path))

    def fail(_entry):
        raise OSError("native open failed")

    monkeypatch.setattr(api, "open", fail)
    with pytest.raises(OSError):
        reader.open(DeviceIdentity("index", "0"))
    claim = DeviceClaim(tmp_path)
    claim.acquire(DeviceInfo("S1"))
    claim.release()


def test_legacy_reader_keeps_claim_until_last_sdk_call_returns(tmp_path, monkeypatch):
    entered, finish = threading.Event(), threading.Event()

    def blocked(handle, timeout_ms):
        entered.set()
        finish.wait(5)
        return None

    api = FakeNodeApi(entries=[_entry("192.168.1.1", 1)])
    monkeypatch.setattr(api, "get_frame", blocked)
    legacy = SdkCodeReader(lambda _: None, api=api, timeout_ms=1, claim=DeviceClaim(tmp_path))
    other_api = FakeNodeApi(entries=api.entries)
    other = MvcrPort(other_api, claim=DeviceClaim(tmp_path))
    ident = DeviceIdentity("serial", "S1")
    try:
        other.open(ident)
        assert not legacy.start()
        assert legacy.state == "busy" and not api.calls
        other.close()
        assert legacy.start() and entered.wait(2)
        legacy.stop(timeout=0)
        with pytest.raises(PortError, match="owner_claim: busy"):
            other.open(ident)
        assert other_api.count("open") == 1
        finish.set()
        legacy.stop()
        other.open(ident)
        assert other_api.count("open") == 2
    finally:
        finish.set()
        legacy.stop()
        other.close()


def test_legacy_thread_start_failure_does_not_strand_owner(tmp_path, monkeypatch):
    api = FakeNodeApi(entries=[_entry("192.168.1.1", 1)])
    reader = SdkCodeReader(lambda _: None, api=api, claim=DeviceClaim(tmp_path))

    def no_threads(thread):
        raise RuntimeError("no worker available")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", no_threads)
        assert not reader.start()
    assert reader.state == "error"
    assert api.calls[-2:] == [("stop_grabbing",), ("close",)]
    reader.stop()
    claim = DeviceClaim(tmp_path)
    claim.acquire(DeviceInfo("S1"))
    claim.release()
