"""Purpose: Проверить подтверждение плоскостей по текущей сессии без запуска сокета."""

from __future__ import annotations

__all__ = []

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from multiprocess_framework.modules.state_store_module.manager.state_store_manager import StateStoreManager
from multiprocess_framework.modules.process_manager_module.process.observability_broker import (
    ObservabilitySubscriptionBroker,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import forward_tap_names

from backend_ctl.driver import BackendDriver
from backend_ctl.events import EventHub


def _driver(monkeypatch):
    driver = BackendDriver()
    driver._session, driver._running = "one", True
    driver._subscriber = "test.one"

    def send(target, command, args, **kwargs):
        if command == "state.subscribe":
            return {"success": True, "result": {"status": "ok", "sub_id": "id"}}
        if command == "observability.tail.subscribe_all":
            return {
                "success": True,
                "subscriber": args["subscriber"],
                "reached": 1,
                "orchestrator": {
                    "success": True,
                    "subscriber": args["subscriber"],
                    "taps": list(forward_tap_names(args["subscriber"])[1:]),
                },
            }
        return {"success": True}

    monkeypatch.setattr(driver, "send_command", send)
    monkeypatch.setattr(driver, "_discover_processes", lambda **kwargs: [])
    return driver


def test_live_empty_is_observing(monkeypatch):
    d = _driver(monkeypatch)
    d.subscribe(lambda event: None)
    assert d.events_page("state")["observing"] is False
    d.state_subscribe("devices.**")
    for plane in ("state", "telemetry"):
        result = d.events_page(plane)
        assert result["observing"] is True and result["items"] == []
        assert result["last_record_ts"] is None
    for plane in (None, "errors", "logs", "ui", "other"):
        result = d.events_page(plane)
        assert result["observing"] is False and result["observation_reason"]


def test_orphaned_subscription_not_observing(monkeypatch):
    d = _driver(monkeypatch)
    d.watch_like_gui(patterns=("devices.**",))
    d._hub.emit({"command": "state.changed", "data": {"deltas": [{"path": "devices.state.r", "new_value": 0}]}})
    before = d.events_page("state")
    assert before["observing"] and before["last_record_ts"] > 0
    d._conn_lost = True
    d._on_conn_lost()
    after = d.events_page("state", cursor=before["next_cursor"])
    assert after["items"] == [] and after["last_record_ts"] == before["last_record_ts"]
    assert not after["observing"] and after["observation_reason"]
    assert not d.events_page("logs")["observing"]


def test_old_keys_unchanged():
    hub = EventHub()
    page = hub.page("state")
    assert (page["items"], page["count"], page["dropped"]) == ([], 0, 0)
    assert page["bookmark"] == page["next_cursor"]
    assert not page["observing"] and page["last_record_ts"] is None


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"success": False},
        {"success": True, "result": {"status": "error"}},
        {"success": True, "result": {"status": "ok"}},
    ],
)
def test_no_proof_for_failed_start(monkeypatch, reply):
    d = _driver(monkeypatch)
    monkeypatch.setattr(d, "send_command", lambda *a, **kw: reply)
    d.watch_like_gui(patterns=("devices.**",))
    assert not d.events_page("state")["observing"]
    assert not d.events_page("logs")["observing"]


def test_watch_stop_and_partial_failure(monkeypatch):
    d = _driver(monkeypatch)
    d.watch_like_gui(patterns=("devices.**",))
    assert d.events_page("state")["observing"]
    assert d.events_page("logs")["observing"]
    assert not d.events_page("ui")["observing"]
    d.unwatch()
    assert not d.events_page("state")["observing"]
    assert not d.events_page("logs")["observing"]


def test_explicit_replay_only_after_reply(monkeypatch):
    d = _driver(monkeypatch)
    d.state_subscribe("devices.**")
    manifest = d.export_subscriptions()
    d._session, d._subscriber = "two", "test.two"
    assert not d.events_page("state")["observing"]
    manifest[0]["args"]["subscriber"] = d._subscriber
    d.import_subscriptions(manifest)
    assert not d.events_page("state")["observing"]
    d.replay_subscriptions()
    assert d.events_page("state")["observing"]
    d.state_unsubscribe("devices.**")
    assert not d.events_page("state")["observing"]


@pytest.mark.parametrize("stop", ["reconnect", "unwatch"])
def test_late_reply_cannot_revive_observation(monkeypatch, stop):
    d = _driver(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    real = d.send_command

    def delay(target, command, args, **kwargs):
        if command == "state.subscribe":
            entered.set()
            assert release.wait(3)
        return real(target, command, args, **kwargs)

    monkeypatch.setattr(d, "send_command", delay)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(d.watch_like_gui, patterns=("devices.**",))
        try:
            assert entered.wait(1)
            assert not d.events_page("state")["observing"]
            if stop == "reconnect":
                d._session, d._subscriber = "two", "test.two"
            else:
                d.unwatch()
        finally:
            release.set()
        future.result(timeout=3)
    assert not d.events_page("state")["observing"]
    assert not d.events_page("logs")["observing"]


@pytest.mark.parametrize("at", ["tail", "second_state"])
def test_unwatch_wins_before_next_subscription(monkeypatch, at):
    d = _driver(monkeypatch)
    entered, finish = threading.Event(), threading.Event()
    name = "observability_tail_all" if at == "tail" else "state_subscribe"
    original = getattr(d, name)

    def delayed(*args, **kwargs):
        if at == "tail" or args[0] == "system.**":
            entered.set()
            assert finish.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(d, name, delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(d.watch_like_gui, patterns=("devices.**", "system.**"))
        try:
            assert entered.wait(1)
            assert d.unwatch()["success"]
        finally:
            finish.set()
        result = future.result(timeout=3)
    assert d.watch_manifest() == {"active": False}
    observed = [
        plane for plane in ("logs", "errors", "stats", "state", "telemetry") if d.events_page(plane)["observing"]
    ]
    assert not observed and d.export_subscriptions() == [], (observed, d.export_subscriptions(), result)


def test_broker_fanout_without_child_ack_not_proof(monkeypatch):
    d = _driver(monkeypatch)
    queue = []

    def broadcast(command, payload):
        queue.append((command, payload))
        return 1

    broker = ObservabilitySubscriptionBroker(
        broadcast=broadcast,
        send_to=lambda *a: False,
        subscribe_self=lambda *a, **k: {"success": False, "reason": "no hub"},
    )

    def send(target, command, args, **kwargs):
        assert command == "observability.tail.subscribe_all"
        return broker.subscribe_all(args["subscriber"])

    monkeypatch.setattr(d, "send_command", send)
    result = d.observability_tail_all()
    assert result["reached"] == 1 and len(queue) == 1
    assert not result["orchestrator"]["success"]
    observed = [p for p in ("logs", "stats", "errors") if d.events_page(p)["observing"]]
    assert observed == [], (observed, result)


@pytest.mark.parametrize("kind", ["ui", "logs"])
def test_missing_plane_ack_is_not_observation(monkeypatch, kind):
    d = _driver(monkeypatch)
    monkeypatch.setattr(d, "send_command", lambda *a, **k: {"success": True})
    if kind == "ui":
        d.ui_tap()
    else:
        d.log_tail("devices")
    assert not d.events_page(kind)["observing"]


def test_rejected_state_source_does_not_confirm_wrong_session(monkeypatch):
    d = _driver(monkeypatch)
    arrived = threading.Event()

    class Sink:
        def send_async(self, message, **kwargs):
            d._handle_push(message)
            arrived.set()

    m = StateStoreManager(router=Sink(), auto_register_ipc=False)
    m.initialize()

    def send(target, command, args, **kwargs):
        return {
            "success": True,
            "result": m.handle_state_subscribe(dict(command=command, session=d._session, sender=d._sender, data=args)),
        }

    monkeypatch.setattr(d, "send_command", send)
    try:
        assert not d.events_page("state")["observing"]
        d.state_subscribe("devices.**", subscriber="wrong.session")
        assert not d.events_page("state")["observing"]
        d.state_subscribe("devices.**")
        assert d.events_page("state")["observing"]
        assert d.events_page("telemetry")["observing"]
        assert m.subscription_manager.subscription_count == 1
        m.handle_state_set({"data": {"path": "devices.state.r.conn", "value": "connected", "source": "devices"}})
        assert arrived.wait(2)
        page = d.events_page("state")
        assert page["count"] == 1 and page["last_record_ts"] > 0
        assert d.events_page("telemetry")["last_record_ts"] == page["last_record_ts"]
        d._on_conn_lost()
        after = d.events_page("state", cursor=page["next_cursor"])
        assert not after["observing"] and after["last_record_ts"] == page["last_record_ts"]
    finally:
        m.shutdown()
