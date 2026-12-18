"""Purpose: Проверить физический идентификатор на имитаторе MVS без доступа к камере."""

import pytest

from Services.device_hub.drivers.hikvision_driver import HikvisionDriver
from Services.device_hub.registry.entry import DeviceEntry
from Services.hikvision_camera.core import camera, discovery
from Services.hikvision_camera.tests.conftest import make_fake_cam_cls

__all__ = []


@pytest.mark.parametrize(
    "serials, open_rc, expected",
    [
        (("other", "SN1"), 0, True),
        (("SN1", "other"), 0, True),
        (("SN1", "SN1"), 0, False),
        (("other",), 0, False),
        (("SN1",), 1, False),
    ],
)
def test_open_uses_one_enumeration_and_never_switches_target(monkeypatch, serials, open_rc, expected):
    fake = make_fake_cam_cls(devices=tuple((s, i + 1) for i, s in enumerate(serials)), open_rc=open_rc)
    for module in (camera, discovery):
        monkeypatch.setattr(module, "MvCamera", fake)
        monkeypatch.setattr(module, "sdk_available", lambda: True)
    driver = HikvisionDriver(DeviceEntry(id="cam", name="cam", kind="hikvision", params=dict(serial="SN1")))
    assert driver.call("open", {"serial": "other"})["status"] == "error"
    assert not fake.journal
    try:
        assert driver.connect() is expected
        assert driver.is_connected is expected
        assert driver.matches_identity({"serial": "SN1"})
        assert [name for name, *_ in fake.journal].count("MV_CC_EnumDevices") == 1
        handles = [args for name, args, _ in fake.journal if name == "MV_CC_CreateHandle"]
        assert handles == ([("SN1",)] if serials.count("SN1") == 1 else [])
        assert driver.call("open", {"serial": "other"})["status"] == "error"
        assert [d["serial"] for d in driver.call("enum", {})["devices"]] == list(serials)
        assert driver.is_connected is expected
    finally:
        driver.disconnect()
