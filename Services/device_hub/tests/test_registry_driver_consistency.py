"""Purpose: C-180. Частичная запись не меняет адрес выполнения принятых команд."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from Services.device_hub.errors import RegistryIntegrityError
from Services.device_hub.manager import DeviceManager, RouteBusy
from Services.device_hub.drivers.hikvision_driver import HikvisionDriver
from Services.device_hub.tests.test_recipe_settings import _recipe, manager  # noqa: F401

__all__ = []


@pytest.mark.parametrize(
    "configured,current,desired", [("a", "a", "b"), ("a", "b", "a"), ("a", "b", "b"), ("", "", "")]
)
def test_serial_change_requires_physical_verification(configured, current, desired):
    # Не создавать SDK или соединение.
    driver = HikvisionDriver.__new__(HikvisionDriver)
    driver.entry = SimpleNamespace(id="cam", transport={}, params=dict(serial=configured))
    driver._serial = current
    with pytest.raises(RuntimeError, match="физического адреса"):
        DeviceManager.check_endpoint(driver, dict(params=dict(serial=desired)))
    driver._serial = "stable"
    driver.entry.params = dict(serial="stable")
    DeviceManager.check_endpoint(driver, dict(params=dict(serial="stable")))


@pytest.mark.parametrize("origin", ["manual", "recipe:a"])
@pytest.mark.parametrize("disconnected", [False, True])
@pytest.mark.parametrize(
    "patch",
    [
        {"transport": {"type": "tcp", "host": "sim-b", "unit_id": 1}},
        {"transport": {"type": "bridge", "bridge": "other"}},
        {"protocol": "other"},
        {"params": {"policy": "stop"}},
        {"origin": "recipe:other"},
    ],
)
def test_cached_driver_cannot_be_reconfigured_by_upsert(manager, origin, disconnected, patch):  # noqa: F811
    mgr, events = manager
    original = mgr.upsert(_recipe(), origin=origin)
    assert mgr.connect(original.id)
    driver = mgr.get_driver(original.id)
    if disconnected:
        mgr.disconnect(original.id)
    before = deepcopy((events, driver.calls, mgr.route_generation(original.id)))
    with pytest.raises(RegistryIntegrityError):
        mgr.upsert({"id": original.id, **patch})
    assert (events, driver.calls, mgr.route_generation(original.id)) == before
    assert mgr.get(original.id) is original
    assert mgr.connect(original.id)
    assert mgr.get_driver(original.id) is driver
    assert mgr.describe(original.id)["entry"]["transport"] == driver.entry.transport == _recipe()["transport"]


@pytest.mark.parametrize("invalid", [{"params": None}, {"params": []}, {"transport": None}])
def test_invalid_last_row_rejects_batch_before_mutation(manager, monkeypatch, invalid):  # noqa: F811
    mgr, events = manager
    original = mgr.upsert(_recipe())
    generation = mgr.route_generation(original.id)
    before = deepcopy(events)
    save = Mock()
    monkeypatch.setattr(mgr, "_save", save)
    with pytest.raises(ValueError):
        mgr.upsert_many([dict(id=original.id, params={"mode": 3}), dict(_recipe(), id="g2", **invalid)])
    assert mgr.get(original.id) is original
    assert mgr.route_generation(original.id) == generation and events == before
    assert [entry.id for entry in mgr.snapshot_registry()] == [original.id]
    save.assert_not_called()


def test_input_payload_does_not_alias_registry_after_connect(manager):  # noqa: F811
    mgr, _ = manager
    raw = _recipe()
    mgr.upsert(raw)
    assert mgr.connect("g1")
    raw["transport"]["host"] = "sim-b"
    raw["params"]["channels"][0]["levels"].clear()
    assert not mgr.would_change(mgr.describe("g1")["entry"])
    assert mgr.get("g1").params == _recipe()["params"]
    assert mgr.get("g1").transport == _recipe()["transport"]


def test_patch_before_first_connect_invalidates_queued_request(manager):  # noqa: F811
    mgr, _ = manager
    mgr.upsert(_recipe())
    old = mgr.route_generation("g1")
    update = {"id": "g1", "transport": {"type": "tcp", "host": "sim-b"}}
    with mgr.connection_request("g1", old, disconnect=False) as valid:
        assert valid
        with pytest.raises(RouteBusy):
            mgr.upsert(update)
    assert mgr.route_generation("g1") == old
    mgr.upsert(update)
    with mgr.connection_request("g1", old, disconnect=False) as valid:
        assert not valid
    assert mgr.get_driver("g1") is None
    assert mgr.connect("g1")
    assert mgr.get_driver("g1").entry.transport == update["transport"]


def test_legacy_factory_refusal_precedes_save_and_publication(manager, monkeypatch):  # noqa: F811
    mgr, events = manager
    mgr.register_driver_factory("legacy", lambda entry, proto: Mock(entry=entry, is_connected=True))
    mgr.upsert(dict(_recipe(), kind="legacy"))
    assert mgr.connect("g1")
    before = deepcopy(events)
    save = Mock()
    monkeypatch.setattr(mgr, "_save", save)
    with pytest.raises(RegistryIntegrityError):
        mgr.upsert({"id": "g1", "kind": "gate"})
    assert mgr.get("g1").kind == "legacy" and events == before
    save.assert_not_called()
