"""Purpose: F7a D1. Драйвер в памяти. Сравнение полного рецепта без фактической смены."""

__all__ = []

from copy import deepcopy

import pytest

from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.errors import RegistryIntegrityError
from Services.device_hub.kinds import DeviceKind
from Services.device_hub.manager import DeviceManager
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.spi import OpSpec


class _Gate(BaseDeviceDriver):
    kind = "gate"
    OP_SPECS = (OpSpec("open"),)

    def __init__(self, entry, protocol=None):
        super().__init__(entry, protocol)
        self.calls = []
        self.up = False
        self.applied = deepcopy((entry.params, entry.transport))

    @property
    def is_connected(self):
        return self.up

    def connect(self):
        self.calls.append("connect")
        self.up = True
        return True

    def disconnect(self):
        self.calls.append("disconnect")
        self.up = False

    def tick(self, stop_event=None):
        self.calls.append("tick")

    def call(self, op, args):
        self.calls.append(op)
        return {"status": "ok"}


def _recipe():
    return {
        "id": "g1",
        "name": "Gate",
        "kind": "gate",
        "params": {
            "on_run_start": {"op": "open", "args": {"unlock": True}},
            "channels": [{"levels": [True, 1, 0.1]}, {"levels": [1, False]}],
            "policy": "warning",
        },
        "transport": {"type": "tcp", "host": "sim-only", "unit_id": 1},
    }


@pytest.fixture
def manager():
    events = []
    kinds = (DeviceKind(kind="gate", drivers={"*": _Gate}, prefix="shutter"),)
    mgr = DeviceManager(store=None, kinds=kinds, publish_cb=lambda p, v: events.append((p, deepcopy(v))))
    assert mgr.initialize()
    try:
        yield mgr, events
    finally:
        mgr.shutdown()


@pytest.fixture
def existing(manager):
    mgr, events = manager
    entry = mgr.upsert(_recipe(), origin="recipe:a")
    assert isinstance(entry, DeviceEntry)
    assert mgr.connect("g1")
    driver = mgr.get_driver("g1")
    assert isinstance(driver, _Gate) and driver.is_connected
    return mgr, events, driver


def _check(existing, candidate, expected):
    mgr, events, driver = existing
    old = mgr.get("g1")
    # repr различает True и 1, сохраняет также порядок ключей переданного объекта.
    before = repr((candidate, mgr.list_devices(), driver.entry, driver.applied, driver.calls, events))
    for _ in range(2):
        assert mgr.would_change(candidate) is expected
        assert mgr.get("g1") is old
        assert mgr.get_driver("g1") is driver
        assert repr((candidate, mgr.list_devices(), driver.entry, driver.applied, driver.calls, events)) == before


@pytest.mark.parametrize(
    ("field", "value"), [("enabled", "false"), ("enabled", 1), ("auto_connect", "false"), ("protocol", True)]
)
def test_recipe_settings_require_declared_scalar_types(field, value):
    with pytest.raises(ValueError, match=field):
        DeviceEntry.recipe_settings({**_recipe(), field: value})


def test_new_and_never_instantiated_do_not_require_rebuild(manager):
    mgr, events = manager
    candidate = _recipe()
    assert mgr.would_change(candidate) is False
    assert mgr.list_devices() == [] and events == []
    mgr.upsert(_recipe())
    candidate["params"]["policy"] = "stop"
    before = repr((mgr.list_devices(), events))
    assert mgr.would_change(candidate) is False
    assert mgr.get_driver("g1") is None
    assert repr((mgr.list_devices(), events)) == before


def test_same_effective_settings_and_metadata_do_not_change_driver(existing):
    candidate = _recipe()
    candidate.update(name="New name", origin="recipe:b", auto_connect=True, enabled=False)
    candidate["params"] = dict(reversed(candidate["params"].items()))
    candidate["transport"] = dict(reversed(candidate["transport"].items()))
    _check(existing, candidate, False)


@pytest.mark.parametrize("change", ["parameter", "host", "nested_bool", "array_bool", "unit_id", "drop_field"])
def test_would_change_checks_values_and_exact_nested_types(existing, change):
    b = _recipe()
    if change == "parameter":
        b["params"]["policy"] = "stop"
    elif change == "host":
        b["transport"]["host"] = "sim-b"
    elif change == "nested_bool":
        b["params"]["on_run_start"]["args"]["unlock"] = 1
    elif change == "array_bool":
        b["params"]["channels"][1]["levels"][1] = 0
    elif change == "unit_id":
        b["transport"]["unit_id"] = True
    else:
        del b["params"]["on_run_start"]
    _check(existing, b, True)


@pytest.mark.parametrize("field", ["params", "transport"])
def test_full_recipe_omission_clears_old_section(existing, field):
    b = _recipe()
    del b[field]
    _check(existing, b, True)
    b[field] = {}
    _check(existing, b, True)


def test_absent_and_empty_sections_are_equal_for_newly_created_driver(manager):
    mgr, events = manager
    device = {"kind": "gate", "id": "g1", "name": "G"}
    mgr.upsert(device)
    assert mgr.connect("g1")
    existing = mgr, events, mgr.get_driver("g1")
    _check(existing, device, False)
    _check(existing, dict(device, params={}, transport={}), False)


@pytest.mark.parametrize("field", ["params", "transport"])
def test_early_upsert_cannot_replace_or_hide_driver_revision(existing, field):
    mgr, _, driver = existing
    b = _recipe()
    if field == "params":
        b["params"]["policy"] = "stop"
    else:
        b["transport"]["host"] = "sim-b"
    original = mgr.get("g1")
    with pytest.raises(RegistryIntegrityError):
        mgr.upsert(b, origin="recipe:b")
    assert mgr.get("g1") is original and getattr(original, field) == _recipe()[field]
    assert driver.applied == (_recipe()["params"], _recipe()["transport"])
    # Даже с рассогласованным снимком из прежней версии сравнение идёт с драйвером.
    setattr(original, field, deepcopy(b[field]))
    _check(existing, b, True)
    _check(existing, _recipe(), False)
    mgr.disconnect("g1")
    assert mgr.get_driver("g1") is driver
    _check(existing, b, True)


def test_removing_cached_driver_resets_the_applied_revision(existing):
    mgr, _, old = existing
    mgr.remove("g1")
    b = _recipe()
    b["params"]["policy"] = "stop"
    assert mgr.would_change(b) is False
    mgr.upsert(b, origin="recipe:b")
    assert mgr.connect("g1")
    new = mgr.get_driver("g1")
    assert new is not old
    assert mgr.would_change(b) is False
    assert mgr.would_change(_recipe()) is True


def test_outside_mutation_does_not_change_applied_settings(manager):
    mgr, _ = manager
    raw = _recipe()
    mgr.upsert(raw)
    assert mgr.connect("g1")
    raw["params"]["channels"][0]["levels"][0] = 1
    assert mgr.would_change(raw)
    assert not mgr.would_change(_recipe())


@pytest.mark.parametrize(("field", "changed"), [("kind", "second_gate"), ("protocol", "new_protocol")])
def test_another_factory_requires_a_new_instance(existing, field, changed):
    _check(existing, dict(_recipe(), **{field: changed}), True)


def test_partial_patch_keeps_settings_and_full_recipe_requires_handoff(existing):
    mgr, _, driver = existing
    raw = {"id": "g1", "kind": "gate", "name": "new label"}
    patched = mgr.upsert(raw)
    assert patched.params == _recipe()["params"] and patched.transport == _recipe()["transport"]
    with pytest.raises(RegistryIntegrityError):
        mgr.upsert(DeviceEntry.recipe_settings(raw), origin="recipe:b")
    assert mgr.get("g1") is patched and patched.name == "new label"
    assert driver.run_start_action[0] == "open" and mgr.would_change(raw)
    mgr.remove("g1")
    full = mgr.upsert(DeviceEntry.recipe_settings(raw), origin="recipe:b")
    assert full.params == {} and full.transport == {}
