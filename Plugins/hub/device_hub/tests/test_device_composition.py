"""Purpose: Проверить установку и снятие пары в паузе по решению PM."""

from copy import deepcopy

import pytest

from .test_bridge_order import _pair, hub

__all__ = ["hub"]


def _stage(hub, devices):
    from time import monotonic
    from uuid import uuid4

    plugin, ctx = hub
    change = plugin._change
    before = change.status()
    plan = dict(
        target=ctx.process_name,
        devices=devices,
        origin="recipe:second",
        previous=before["revision"],
        revision=uuid4().hex,
        change_id=uuid4().hex,
        phase="install",
        boot=before["boot"],
        deadline=monotonic() + 10,
        subjects=sorted(before["subjects"]),
        running=False,
    )
    plan.update(change.preview(plan))
    ctx.router_manager.request.return_value = {"success": True, "result": deepcopy(plan)}
    assert plugin.cmd_device_sync_set({"change_id": plan["change_id"]})["status"] == "ok"
    change.advance()
    return plan


def _commit(hub, plan):
    plugin, ctx = hub
    ctx.router_manager.request.return_value = {"success": True, "result": dict(plan, phase="commit", decision="commit")}
    plugin._change.advance()
    assert plugin._change.status()["phase"] == "applied", plugin._change.status()


def test_add_and_retire_bridge_pair_at_commit_only(hub):
    plugin, ctx = hub
    plugin.start(ctx)
    manager = plugin._manager
    plan = _stage(hub, _pair())
    assert plan["affected"] == ["carrier", "belt"]
    assert plugin._change.status()["phase"] == "ready", plugin._change.status()
    assert not manager.list_devices() and not plugin._recipe_ids
    assert manager.get_driver("carrier").is_connected
    assert manager.get_driver("belt").is_connected
    assert not plugin.cmd_device_connect({"device_id": "carrier"})["status"] == "ok"
    _commit(hub, plan)
    assert plugin.cmd_vfd_get_status({"device_id": "belt"})["status"] == "ok"
    assert plugin._recipe_ids == ("belt", "carrier")
    old = manager.get_driver("carrier")
    generation = manager.route_generation("carrier")
    plan = _stage(hub, [])
    assert plugin._change.status()["phase"] == "ready", plugin._change.status()
    assert not old.is_connected and len(manager.list_devices()) == 2
    _commit(hub, plan)
    assert manager.get_driver("carrier") is None and manager.get_driver("belt") is None
    assert not manager.list_devices() and not plugin._recipe_ids
    assert manager.route_generation("carrier") > generation
    assert not plugin._change.status()["awaiting_tick"]


def test_add_reuses_identical_inactive_recipe_entry(hub):
    plugin, ctx = hub
    plugin.start(ctx)
    manager = plugin._manager
    entries = _pair()
    manager.upsert_many(entries, origin="recipe:second")
    assert manager.get_driver("carrier") is None
    assert plugin._recipe_ids == ()
    plan = _stage(hub, entries)
    assert plan["affected"] == ["carrier", "belt"]
    assert plugin._recipe_ids == ()
    _commit(hub, plan)
    assert set(plugin._recipe_ids) == {"carrier", "belt"}


@pytest.mark.parametrize("failure", ["lost", "stop", "manual", "dangling", "running", "duplicate"])
def test_failed_add_never_publishes_partial_set(hub, failure):
    plugin, ctx = hub
    plugin.start(ctx)
    manager = plugin._manager
    before = plugin._change.status()
    rows = _pair()
    if failure == "manual":
        manager.upsert(rows[-1], origin="manual")
    snapshot = manager.list_devices()
    if failure in ("manual", "dangling", "running", "duplicate"):
        if failure == "dangling":
            rows.pop()
        if failure == "duplicate":
            rows.append(rows[0])
        with pytest.raises((ValueError, RuntimeError)):
            plugin._change.preview(
                dict(
                    devices=rows,
                    origin="recipe:second",
                    previous=before["revision"],
                    boot=before["boot"],
                    running=failure == "running",
                    subjects=[],
                )
            )
    else:
        plan = _stage(hub, rows)
        assert plugin._change.status()["phase"] == "ready"
        if failure == "stop":
            manager.interrupt_handoff("belt")
        else:
            manager.get_driver("carrier").disconnect()
        ctx.router_manager.request.return_value = {
            "success": True,
            "result": dict(plan, phase="commit", decision="commit"),
        }
        plugin._change.advance()
        assert plugin._change.status()["phase"] == "hold"
    assert manager.list_devices() == snapshot and plugin._recipe_ids == ()
    assert plugin._change.status()["revision"] == before["revision"]


@pytest.mark.parametrize("retire", [False, True])
def test_registry_write_failure_preserves_last_confirmed_composition(hub, monkeypatch, retire):
    plugin, ctx = hub
    plugin.start(ctx)
    manager = plugin._manager
    if retire:
        _commit(hub, _stage(hub, _pair()))
    previous = manager.list_devices()
    change = plugin._change
    before = change.status()
    plan = _stage(hub, [] if retire else _pair())
    assert change.status()["phase"] == "ready"
    from unittest.mock import Mock

    store = Mock()
    store.save.side_effect = OSError("disk full")
    monkeypatch.setattr(manager, "_store", store)
    ctx.router_manager.request.return_value = {"success": True, "result": dict(plan, phase="commit", decision="commit")}
    change.advance()
    store.save.side_effect = None
    store.save.assert_called_once()
    assert change.status()["phase"] == "hold"
    assert change.status()["revision"] == before["revision"]
    assert manager.list_devices() == previous
    assert all(manager.changing(key) for key in ("belt", "carrier"))


def test_shutdown_disconnects_unpublished_carrier(hub):
    plugin, ctx = hub
    plugin.start(ctx)
    _stage(hub, _pair())
    manager = plugin._manager
    driver = manager.get_driver("carrier")
    assert driver.is_connected
    manager.shutdown()
    assert not driver.is_connected


def test_candidate_connection_is_hidden_before_commit(hub):
    plugin, ctx = hub
    plugin.start(ctx)
    _stage(hub, _pair())
    for key in ("carrier", "belt"):
        assert key not in plugin._conn_snapshot and key not in plugin._cond_drivers


def test_removed_devices_disappear_from_status_and_registry(hub):
    from unittest.mock import call

    plugin, ctx = hub
    plugin.start(ctx)
    _commit(hub, _stage(hub, _pair()))
    ctx.state_proxy.delete.reset_mock()
    _commit(hub, _stage(hub, []))
    for key in ("carrier", "belt"):
        assert key not in plugin._conn_snapshot and key not in plugin._cond_drivers
        assert call("devices.registry." + key) in ctx.state_proxy.delete.call_args_list
    assert plugin._reg.devices_total == 0
