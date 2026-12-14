"""Purpose: 4.4. Слепые проверки связности истории переходов на настоящем хабе и журнале в памяти."""

from __future__ import annotations

__all__ = []

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from Plugins.hub.device_hub.plugin import _conn_of
from Plugins.hub.device_hub.tests.test_command_journal import _real_journal, _rows
from Plugins.hub.device_hub.tests.test_stop_not_blocked import make_rig  # noqa: F401


@pytest.fixture
def hub(make_rig, monkeypatch):  # noqa: F811
    sink = _real_journal(monkeypatch)
    try:
        yield make_rig(), sink
    finally:
        sink.close(timeout=3)


def _events(sink):
    return [row for row in _rows(sink) if row["event"] == "link"]


def _chain(sink):
    return [(row["subject"], row["data"]["from"], row["data"]["to"]) for row in _events(sink)]


def test_link_lost_then_up_two_records(hub):
    rig, sink = hub
    drive = rig.add("v1")
    assert _events(sink) == []
    drive.disconnect()
    rig.plugin._set_conn("v1", _conn_of(drive, None), ts=1)
    assert drive.connect()
    rig.plugin._set_conn("v1", _conn_of(drive, {"quality": "good"}), ts=2)
    assert _chain(sink) == [("v1", "up", "down"), ("v1", "down", "up")]
    lost, _up = _events(sink)
    assert lost["reason"].strip(), "Обрыв связи должен иметь причину в отдельном поле"


def test_same_state_not_repeated(hub):
    rig, sink = hub
    rig.add("r1", "robot")
    rig.add("v1")
    for ts in range(1, 21):
        rig.plugin._set_conn("r1", "connected", ts=ts)
        rig.plugin._set_conn("v1", "connected", ts=ts)
    assert _events(sink) == []
    for dev in ("r1", "v1"):
        path = f"devices.state.{dev}.conn"
        stamps = [d["ts"] for op, p, d in rig.proxy.calls if op == "set" and p == path and "ts" in d]
        assert stamps == list(range(1, 21)), "Дедупликация журнала не должна подавлять тики в StateProxy"
    for ts in range(21, 41):
        rig.plugin._set_conn("r1", "error", ts=ts)
        rig.plugin._set_conn("v1", "disconnected", ts=ts)
    assert _chain(sink) == [("r1", "up", "error"), ("v1", "up", "down")]


def test_bad_quality_and_recovery(hub):
    rig, sink = hub
    drv = rig.add("r1", "robot")
    for ts, quality in enumerate(("good", "bad", "bad", "good", "good"), 1):
        rig.plugin._set_conn("r1", _conn_of(drv, {"quality": quality}), ts=ts)
    assert drv.is_connected
    assert _chain(sink) == [("r1", "up", "error"), ("r1", "error", "up")]


def test_manual_disconnect_and_connect_do_not_duplicate_manager_callback(hub):
    rig, sink = hub
    rig.add("v1")
    for command in ("device_disconnect", "device_connect"):
        assert rig.cmd(command, {"device_id": "v1"})["status"] == "ok"
        rig.drain()
    assert _chain(sink) == [
        ("v1", "up", "disconnecting"),
        ("v1", "disconnecting", "down"),
        ("v1", "down", "connecting"),
        ("v1", "connecting", "up"),
    ]


def test_first_sample_is_baseline_and_readding_device_resets_it(hub):
    rig, sink = hub
    rig.add("v1")
    assert rig.cmd("device_remove", {"device_id": "v1"})["status"] == "ok"
    before = _chain(sink)
    rig.add("v1")
    assert _chain(sink) == before, "Новый экземпляр не наследует связь снятого прибора"
    rig.plugin._set_conn("v1", "failed")
    assert _chain(sink) == [*before, ("v1", "up", "failed")]


def test_first_down_and_unknown_values_use_translated_state(hub):
    rig, sink = hub
    for value in ("disconnected", "disconnected", "unexpected", "error", "other", "failed", "failed"):
        rig.plugin._set_conn("v1", value)
    assert _chain(sink) == [("v1", "down", "error"), ("v1", "error", "failed")]


@pytest.mark.parametrize("kind", ["raises", "zero"])
def test_failed_record_does_not_change_connection_or_retry_same_transition(hub, monkeypatch, kind):
    rig, sink = hub
    rig.add("v1")
    original = sink.record
    failed = []

    def fail_once(name, event, /, **fields):
        if event == "link" and not failed:
            failed.append(fields)
            if kind == "raises":
                raise OSError("no sink")
            return 0
        return original(name, event, **fields)

    monkeypatch.setattr(sink, "record", fail_once)
    rig.plugin._set_conn("v1", "disconnected", ts=1)
    assert rig.plugin._conn_snapshot["v1"] == "disconnected"
    assert rig.proxy.statuses("v1")[-1] == "disconnected"
    rig.plugin._set_conn("v1", "disconnected", ts=2)
    rig.plugin._set_conn("v1", "connected", ts=3)
    assert len(failed) == 1
    assert _chain(sink) == [("v1", "down", "up")]


def test_tick_not_blocked_by_journal(hub, monkeypatch):
    rig, sink = hub
    rig.add("v1")
    storage = sink._storage_of("device_command")
    original = storage.write_batch
    entered, release = threading.Event(), threading.Event()

    def slow_batch(records):
        if any(r["event"] == "link" for r in records):
            entered.set()
            assert release.wait(5)
        return original(records)

    monkeypatch.setattr(storage, "write_batch", slow_batch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            down = pool.submit(rig.plugin._set_conn, "v1", "disconnected", ts=1)
            assert entered.wait(2), "Реальный писатель не получил link"
            down.result(timeout=1)
            pool.submit(rig.plugin._set_conn, "v1", "connected", ts=2).result(timeout=1)
            assert rig.plugin._conn_snapshot["v1"] == "connected"
            assert rig.proxy.statuses("v1") == ["connected", "disconnected", "connected"]
        finally:
            release.set()
    assert _chain(sink) == [("v1", "up", "down"), ("v1", "down", "up")]


@pytest.mark.parametrize("boundary", ["record", "publish"])
def test_concurrent_transitions_have_one_order_in_journal_snapshot_and_state(hub, monkeypatch, boundary):
    rig, sink = hub
    rig.add("v1")
    entered, release, started, finished = (threading.Event() for _ in range(4))
    owner, method = (sink, "record") if boundary == "record" else (rig.proxy, "set")
    original = getattr(owner, method)

    def pause_first(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(*args, **kwargs)

    def second():
        started.set()
        try:
            rig.plugin._set_conn("v1", "error", ts=2)
        finally:
            finished.set()

    monkeypatch.setattr(owner, method, pause_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            one = pool.submit(rig.plugin._set_conn, "v1", "disconnected", ts=1)
            assert entered.wait(2), f"Не достигнута граница {boundary}"
            two = pool.submit(second)
            assert started.wait(2)
            finished.wait(0.25)  # при последовательной публикации второй писатель закончит после release
        finally:
            release.set()
        one.result(timeout=3)
        two.result(timeout=3)
    seen = rig.proxy.statuses("v1")
    assert seen in (["connected", "disconnected", "error"], ["connected", "error", "disconnected"])
    assert seen[-1] == rig.plugin._conn_snapshot["v1"]
    states = {"connected": "up", "disconnected": "down", "error": "error"}
    assert _chain(sink) == [("v1", states[a], states[b]) for a, b in zip(seen, seen[1:])]


def test_manual_disconnect_during_tick(hub, monkeypatch):
    rig, sink = hub
    drive = rig.add("v1")
    rig.plugin._desired_connected["v1"] = True
    targets = {}
    stop = threading.Event()
    entered, finish = threading.Event(), threading.Event()

    def create(name, func, *a, **k):
        targets[name] = func
        return True

    def disconnect():
        entered.set()
        assert finish.wait(4)
        drive.up = False

    original_wait = stop.wait
    tick_completed = threading.Event()

    def after_tick(timeout=None):
        tick_completed.set()
        return original_wait(timeout)

    def run_tick():
        try:
            targets["dev_v1"](stop, threading.Event())
        finally:
            tick_completed.set()

    monkeypatch.setattr(rig.ctx.worker_manager, "create_worker", create)
    monkeypatch.setattr(rig.ctx.worker_manager, "remove_worker", lambda name: stop.set())
    monkeypatch.setattr(drive, "disconnect", disconnect)
    monkeypatch.setattr(stop, "wait", after_tick)
    rig.plugin._ensure_device_workers()
    assert rig.cmd("device_disconnect", {"device_id": "v1"})["status"] == "ok"

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            release = pool.submit(rig.plugin._process_conn_queue)
            assert entered.wait(1)
            ticking = pool.submit(run_tick)
            assert tick_completed.wait(1)
        finally:
            finish.set()
            stop.set()
        ticking.result(timeout=3)
        release.result(timeout=3)
    assert not drive.is_connected
    assert _chain(sink) == [("v1", "up", "disconnecting"), ("v1", "disconnecting", "down")], (
        rig.proxy.statuses("v1"),
        _chain(sink),
    )


def test_no_sync_delivery_no_wait(hub, monkeypatch):
    rig, sink = hub
    rig.add("v1")
    seen = []
    audit = rig.plugin._operation_audit
    before = audit.errors
    monkeypatch.setattr(sink, "passport", lambda *a, **k: {"delivery": "sync"})
    monkeypatch.setattr(sink, "record", lambda *a, **k: seen.append(1))
    rig.plugin._set_conn("v1", "disconnected")
    rig.plugin._set_conn("v1", "connected")
    assert not seen and audit.errors == before + 2
    assert rig.proxy.statuses("v1") == ["connected", "disconnected", "connected"]


def test_removed_while_journal_submit_waits(hub, monkeypatch):
    rig, sink = hub
    rig.add("v1")
    rig.add("v2")
    original = sink.record
    entered, finish = threading.Event(), threading.Event()

    def hold_first(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert finish.wait(6)
        return original(*args, **kwargs)

    monkeypatch.setattr(sink, "record", hold_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            original_tick = pool.submit(rig.plugin._set_conn, "v1", "error", ts=1)
            assert entered.wait(1)
            pool.submit(rig.plugin._set_conn, "v2", "error", ts=1).result(timeout=1)
            assert rig.cmd("device_remove", {"device_id": "v1"})["status"] == "ok"
            rig.add("v1")
            rig.plugin._set_conn("v1", "failed", ts=1)
        finally:
            finish.set()
        original_tick.result(timeout=3)
    assert not rig.plugin._conn_deliveries
    assert rig.plugin._conn_snapshot["v1"] == "failed"
    assert rig.proxy.statuses("v1")[-1] == "failed"
    assert [r for r in _chain(sink) if r[0] == "v1"] == [
        ("v1", "up", "error"),
        ("v1", "error", "down"),
        ("v1", "up", "failed"),
    ]


def test_late_tick_cannot_undo_disconnect(hub, monkeypatch):
    rig, sink = hub
    drive = rig.add("v1")
    rig.plugin._desired_connected["v1"] = True
    targets = {}
    stop = threading.Event()
    entered, finish = threading.Event(), threading.Event()

    def create(name, func, *a, **k):
        targets[name] = func
        return True

    def idle_join(name):
        stop.set()
        finish.set()
        ticking.result(timeout=3)
        return True

    original = rig.proxy.merge

    def merge(path, data, **kwargs):
        original(path, data, **kwargs)
        if path == "devices.state.v1" and "status" in data:
            entered.set()
            assert finish.wait(5)

    monkeypatch.setattr(rig.ctx.worker_manager, "create_worker", create)
    monkeypatch.setattr(rig.ctx.worker_manager, "remove_worker", idle_join)
    monkeypatch.setattr(drive, "tick", lambda event: {"quality": "good"})
    monkeypatch.setattr(rig.proxy, "merge", merge)
    rig.plugin._ensure_device_workers()

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            ticking = pool.submit(targets["dev_v1"], stop, threading.Event())
            assert entered.wait(1)
            assert rig.cmd("device_disconnect", {"device_id": "v1"})["status"] == "ok"
            rig.drain()
        finally:
            finish.set()
            stop.set()
        ticking.result(timeout=3)
    assert not drive.is_connected
    assert _chain(sink) == [("v1", "up", "disconnecting"), ("v1", "disconnecting", "down")], (
        rig.proxy.statuses("v1"),
        _chain(sink),
    )
    assert rig.plugin._conn_snapshot["v1"] == "disconnected"
