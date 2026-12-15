"""Purpose: Проверить F7a при потере владельца, повторе маршрута и сбоях внешних ресурсов."""

from unittest.mock import MagicMock, patch

import pytest

from Services.device_hub.kinds import DeviceKind
from Services.device_hub.manager import DeviceManager
from Services.device_hub.tests.test_operation_handoff_blind import (
    _install_robot_client,
    _open,
    _Sorter,
    _sorter,
    _ticket,
    routes,  # noqa: F401
)
from Services.device_hub.tests.test_robot_driver_v2 import _FakeTransport, driver_scope  # noqa: F401

__all__ = []


def _install_candidate(manager, name="left"):
    change = manager.begin_handoff(name)
    manager.disconnect(name)
    driver = manager.replace_driver(change, _sorter(name))
    assert driver.connect()
    return change, driver


def test_remove_cannot_orphan_an_accepted_receipt(routes):  # noqa: F811
    old = routes.get_driver("left")
    generation = routes.route_generation("left")
    with old.observe_operation("bin", _ticket()) as receipt:
        assert routes.call("left", "bin", _ticket())["stage"] == "queued"
    assert receipt.accepted and receipt.terminal is None
    with pytest.raises(RuntimeError):
        routes.remove("left")
    assert routes.get_driver("left") is old
    assert routes.route_generation("left") == generation
    assert old.record("sent") and old.record("done")
    assert receipt.terminal["stage"] == "done"
    routes.remove("left")
    assert routes.route_generation("left") > generation
    assert not _open(old, "a2", "t2")


def test_duplicate_in_batch_cannot_open_a_subset(routes):  # noqa: F811
    left, first = _install_candidate(routes)
    right, second = _install_candidate(routes, "right")
    with pytest.raises(ValueError):
        routes.finish_handoffs([left, left, right])
    for name, driver in (("left", first), ("right", second)):
        assert routes.changing(name)
        assert routes.get(name).params["mode"] == 1
        assert not _open(driver, "a2", "t2")
    routes.finish_handoffs([left, right])
    assert _open(first, "a2", "t2") and _open(second, "a2", "t2")


def test_failed_registry_save_keeps_candidate_closed():
    store = MagicMock()
    store.load.return_value = []
    kind = DeviceKind(kind="sorter", drivers={"*": _Sorter}, prefix="sort")
    manager = DeviceManager(store=store, kinds=(kind,))
    assert manager.initialize()
    try:
        manager.upsert(_sorter(mode=1))
        assert manager.connect("left")
        change, new = _install_candidate(manager)
        generation = manager.route_generation("left")
        store.save.side_effect = OSError("registry failure")
        with pytest.raises(OSError, match="registry failure"):
            manager.finish_handoff(change)
        assert manager.changing("left")
        assert manager.route_generation("left") == generation
        assert not _open(new, "a2", "t2")
        assert manager.call("left", "bin", _ticket(token="t2"))["stage"] == "refused"
    finally:
        store.save.side_effect = None
        manager.shutdown()


def test_unreleased_transport_blocks_replacement_even_if_driver_not_ready(routes):  # noqa: F811
    raw = dict(
        id="rv2",
        kind="robot",
        name="rv2",
        protocol="delta_v2",
        params={"on_connect": {"servo": True}},
        origin="recipe:picker",
    )
    client = _install_robot_client(routes)
    transport = _FakeTransport()
    routes.set_driver_options("robot", "delta_v2", transport=transport, client_factory=lambda _t, _c: client)
    routes.upsert(raw)
    assert routes.connect("rv2")
    old = routes.get_driver("rv2")
    change = routes.begin_handoff("rv2")
    with patch.object(transport, "disconnect", side_effect=OSError("link close")) as failed:
        routes.disconnect("rv2")
        failed.assert_called_once()
        assert not old.is_connected and transport.is_connected
        _install_robot_client(routes)
        with pytest.raises(RuntimeError):
            routes.replace_driver(change, raw)
        assert routes.changing("rv2")
        assert routes.get_driver("rv2") is old
    transport.disconnect()


def test_retired_writer_cannot_issue_again(routes):  # noqa: F811
    old = routes.get_driver("left")
    handle = routes.begin_handoff("left")
    handle.retiring = True
    routes.disconnect("left")
    routes.finish_handoff(handle)
    assert not old.operations.current
    assert not _open(old, "again", "another")
