"""Purpose: Проверить порядок включения моста и неделимость состава без реального оборудования."""

from copy import deepcopy

import pytest

from ..plugin import DeviceHubPlugin
from .conftest import make_ctx
from .test_change_bridge import _Wire

__all__ = []


def _pair():
    return [
        dict(
            id="belt", name="belt", kind="vfd", protocol="gd20_bridge", transport=dict(type="bridge", bridge="carrier")
        ),
        dict(
            id="carrier",
            name="carrier",
            kind="robot",
            protocol="delta_universal3",
            transport=dict(type="tcp", host="127.0.0.1"),
            params=dict(word_order="little", poll_interval_s=0.1),
        ),
    ]


@pytest.fixture
def hub(tmp_path):
    ctx = make_ctx(dict(recipe_devices=[], recipe_origin="recipe:initial"), tmp_registry=tmp_path / "hub.yaml")
    ctx.run_requested = False
    plugin = DeviceHubPlugin()
    plugin.configure(ctx)
    plugin._manager.set_driver_options("robot", "delta_universal3", transport=_Wire())
    try:
        yield plugin, ctx
    finally:
        plugin.shutdown(ctx)


@pytest.mark.parametrize("entry", ["startup", "batch", "sync"])
def test_bridge_first_input_connects_after_carrier(hub, entry):
    plugin, ctx = hub
    rows = _pair()
    if entry == "startup":
        ctx.config["recipe_devices"] = rows
    plugin.start(ctx)
    if entry != "startup":
        apply = plugin.cmd_device_upsert_many if entry == "batch" else plugin._apply_recipe_set
        assert apply(dict(devices=rows, origin="recipe:line", connect=True))["status"] == "ok"
    plugin._process_conn_queue()
    assert plugin._manager.get_driver("carrier").is_connected
    assert plugin.cmd_vfd_get_status({"device_id": "belt"})["status"] == "ok"
    if entry != "batch":
        assert plugin._recipe_ids == ("belt", "carrier")


@pytest.mark.parametrize("entry", ["startup", "sync"])
def test_last_invalid_row_does_not_leave_partial_registry(hub, entry):
    plugin, ctx = hub
    rows = deepcopy(_pair())
    rows[-1]["kind"] = "missing"
    if entry == "startup":
        ctx.config["recipe_devices"] = rows
        with pytest.raises(ValueError, match="missing"):
            plugin.start(ctx)
    else:
        plugin.start(ctx)
        reply = plugin._apply_recipe_set(dict(devices=rows, origin="recipe:line", connect=True))
        assert reply["status"] == "error"
    assert plugin._manager.list_devices() == []
    assert plugin._recipe_ids == () and plugin._conn_queue.empty()
