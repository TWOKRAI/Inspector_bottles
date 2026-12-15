"""Purpose: Проверить подтверждение выхода тика и поколение команд соединения по F7a."""

import threading
from unittest.mock import MagicMock

import pytest

from multiprocess_framework.modules.worker_module import WorkerManager
from Plugins.hub.device_hub.plugin import DeviceHubPlugin

from .conftest import make_ctx

__all__ = []


@pytest.fixture
def hub(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_registry=tmp_path / "devices.yaml")
    plugin = DeviceHubPlugin()
    plugin.configure(ctx)
    plugin.start(ctx)
    for name in ("left", "right"):
        plugin.cmd_device_upsert(
            {"id": name, "name": name, "kind": "robot", "transport": {"type": "tcp", "host": "127.0.0.1"}}
        )
        drv = MagicMock(is_connected=True, disconnect_pending=False)
        drv.entry.params = {"poll_interval_s": 0.01}
        plugin._manager._drivers[name] = drv
        plugin._desired_connected[name] = True
    generation = plugin._manager._generations
    generation.update(left=1, right=2)
    changing = set()
    monkeypatch.setattr(plugin._manager, "changing", changing.__contains__)
    return plugin, ctx, generation, changing


@pytest.mark.parametrize("response", [False, None, OSError("join")])
def test_unconfirmed_remove_keeps_identity_and_blocks_replacement(hub, monkeypatch, response):
    plugin, ctx, _, _ = hub
    workers = ctx.worker_manager
    plugin._ensure_device_workers()
    worker = workers.workers["dev_left"]
    remove = workers.remove_worker

    def unconfirmed(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(workers, "remove_worker", unconfirmed)
    assert plugin._stop_device_worker("left") is False
    assert plugin._device_workers["left"] == "dev_left"
    assert "left" not in plugin._tick_writers
    assert plugin.cmd_device_remove({"device_id": "left"})["status"] == "error"
    assert plugin._manager.get_driver("left") is not None
    plugin._ensure_device_workers()
    assert workers.workers["dev_left"] is worker
    assert ctx.health.report_error.called
    monkeypatch.setattr(workers, "remove_worker", remove)
    assert plugin._stop_device_worker("left") is True
    assert plugin._stop_device_worker("left") is True
    assert "left" not in plugin._device_workers


@pytest.mark.parametrize("shutdown", [False, True])
def test_join_never_holds_locks_or_admits_another_join(hub, monkeypatch, shutdown):
    plugin, ctx, _, _ = hub
    plugin._ensure_device_workers()
    remove = ctx.worker_manager.remove_worker
    attempts = []

    def join(name, **kwargs):
        if name == "dev_left":
            attempts.append((plugin._workers_lock.locked(), plugin._conn_lock.locked()))
            if not any(attempts[-1]) and len(attempts) == 1:
                attempts.append(plugin._stop_device_worker("left"))
        return remove(name)

    monkeypatch.setattr(ctx.worker_manager, "remove_worker", join)
    if shutdown:
        plugin.shutdown(ctx)
    else:
        plugin._desired_connected["left"] = False
        plugin._ensure_device_workers()
        assert "right" in plugin._device_workers
    assert attempts == [(False, False), False]
    assert "left" not in plugin._device_workers


def test_real_worker_cannot_be_replaced_until_tick_exits(hub):
    plugin, ctx, _, changing = hub
    workers = WorkerManager("handoff")
    workers.initialize()
    ctx.worker_manager = workers
    left = plugin._manager.get_driver("left")
    right = plugin._manager.get_driver("right")
    entered, finish, neighbor = threading.Event(), threading.Event(), threading.Event()

    def delayed_tick(stop):
        entered.set()
        finish.wait(3.0)
        return {"quality": "good"}

    left.tick.side_effect = delayed_tick
    right.tick.side_effect = lambda stop: neighbor.set()
    try:
        plugin._ensure_device_workers()
        assert entered.wait(1.0)
        changing.add("left")
        assert plugin._stop_device_worker("left", timeout=0.01) is False
        assert "left" in plugin._device_workers
        neighbor.clear()
        plugin._ensure_device_workers()
        assert neighbor.wait(1.0)
        assert left.tick.call_count == 1
        finish.set()
        assert plugin._stop_device_worker("left", timeout=1.0) is True
        plugin._ensure_device_workers()
        assert "left" not in plugin._device_workers
        assert "left" not in plugin._tick_ok_at
        assert "left" not in plugin._conn_snapshot
    finally:
        finish.set()
        workers.shutdown()


@pytest.mark.parametrize("op", ["connect", "disconnect"])
def test_queued_request_never_targets_next_incarnation(hub, monkeypatch, op):
    plugin, _, generation, _ = hub
    manager = plugin._manager
    call = MagicMock(return_value=True)
    monkeypatch.setattr(manager, op, call)
    request = getattr(plugin, f"cmd_device_{op}")
    for name in ("left", "right"):
        assert request({"device_id": name})["status"] == "ok"
    generation["left"] += 1
    plugin._process_conn_queue()
    call.assert_called_once_with("right", **({"publish": False} if op == "connect" else {}))
    assert "left" not in plugin._conn_snapshot


def test_connection_started_before_change_cannot_grant_new_driver_access(hub, monkeypatch):
    plugin, _, generation, _ = hub
    manager = plugin._manager
    new_driver = MagicMock(disconnect_pending=False, desired_connected=False)

    def connect(name, *, publish):
        assert publish is False
        manager._drivers[name] = new_driver
        generation[name] += 1
        return True

    monkeypatch.setattr(manager, "connect", connect)
    plugin.cmd_device_connect({"device_id": "left"})
    plugin._process_conn_queue()
    assert new_driver.desired_connected is False
    new_driver.reset_reconnect.assert_not_called()
    assert plugin._conn_snapshot.get("left") != "connected"


def test_changing_route_does_not_restart_or_connect_but_keeps_disconnect(hub, monkeypatch):
    plugin, _, _, changing = hub
    manager = plugin._manager
    connect, disconnect = MagicMock(return_value=True), MagicMock()
    monkeypatch.setattr(manager, "connect", connect)
    monkeypatch.setattr(manager, "disconnect", disconnect)
    plugin.cmd_device_connect({"device_id": "left"})
    changing.add("left")
    plugin._process_conn_queue()
    plugin._ensure_device_workers()
    assert "left" not in plugin._device_workers
    assert "right" in plugin._device_workers
    connect.assert_not_called()
    assert plugin.cmd_device_disconnect({"device_id": "left"})["status"] == "ok"
    plugin._process_conn_queue()
    disconnect.assert_called_once_with("left")


def test_remove_during_change_does_not_kill_draining_worker(hub):
    plugin, ctx, _, changing = hub
    plugin._ensure_device_workers()
    worker = ctx.worker_manager.workers["dev_left"]
    changing.add("left")
    assert plugin.cmd_device_remove({"device_id": "left"})["status"] == "error"
    assert plugin._desired_connected["left"] is True
    assert ctx.worker_manager.workers["dev_left"] is worker


def test_connection_claim_covers_publication_before_driver_call(hub, monkeypatch):
    plugin, _, _, _ = hub
    manager = plugin._manager
    attempts = []
    setting = plugin._set_conn

    def publish(name, state, **kwargs):
        if state == "connecting":
            try:
                manager.remove(name)
            except RuntimeError:
                attempts.append("blocked")
            else:
                attempts.append("removed")
        setting(name, state, **kwargs)

    monkeypatch.setattr(plugin, "_set_conn", publish)
    monkeypatch.setattr(manager, "connect", MagicMock(return_value=True))
    plugin.cmd_device_connect({"device_id": "left"})
    plugin._process_conn_queue()
    assert attempts == ["blocked"]
    manager.connect.assert_called_once_with("left", publish=False)
    manager.remove("left")
    assert manager.get_driver("left") is None


def test_terminal_connection_notice_cannot_resurrect_removed_route(hub, monkeypatch):
    plugin, _, _, _ = hub
    notices = []
    setting = plugin._set_conn

    def publish(name, state, **kwargs):
        if state == "connected":
            notices.append(plugin.cmd_device_remove({"device_id": name}))
        setting(name, state, **kwargs)

    monkeypatch.setattr(plugin, "_set_conn", publish)
    monkeypatch.setattr(plugin._manager, "connect", MagicMock(return_value=True))
    assert plugin.cmd_device_connect({"device_id": "left"})["status"] == "ok"
    plugin._process_conn_queue()
    assert len(notices) == 1 and notices[0]["status"] == "ok"
    assert plugin._manager.get_driver("left") is None
    assert "left" not in plugin._conn_snapshot
    assert "left" not in plugin._cond_drivers
