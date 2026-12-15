"""Purpose: P5a. Real request, state delivery and subscription teardown, with no camera or hardware."""

from __future__ import annotations

import multiprocessing
import threading
import time
from types import SimpleNamespace

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.router_module import QueueChannel, RouterManager
from multiprocess_framework.modules.state_store_module.manager.state_store_manager import StateStoreManager
from multiprocess_framework.modules.state_store_module.proxy.state_proxy import StateProxy
from multiprocess_framework.modules.state_store_module.tests.test_integration_u1_delivery import _RealQueueRegistry
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import (
    _start_receive_loop,
    _state_changed_envelope,
    _wait_until,
)
from multiprocess_framework.modules.state_store_module.core.freshness import classify, stamp
from multiprocess_framework.modules.state_store_module.tests.test_state_proxy import _make_delta
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _Rig
from Plugins.processing.word_layout.tests.test_state_progress import _disc, _feed, _make

__all__ = []
_LOCAL = "processes.layout.state.robot_io.job_outcomes"
_REMOTE = "devices.state.robot_main.job_outcomes"


def _router(name, registry, manager=None):
    registry.register(name)
    proc = SimpleNamespace(name=name, command_manager=manager)
    router = RouterManager(manager_name=name, process=proc, queue_registry=registry)
    for channel in ("system", "state"):
        router.register_channel(QueueChannel(f"{name}_{channel}", registry._q(name, channel)))
    router.initialize()
    return router


def _snapshot(rev):
    events = [] if rev == 1 else [dict(seq=i + 1, slot=0, char="М", stage="done", job_id=f"job-{i}") for i in range(64)]
    return [dict(rev=rev, epoch="e1", events=events)]


def _publish_remote(system, pipe):
    registry = _RealQueueRegistry()
    registry._queues["ProcessManager", "system"] = system
    router = _router("devices", registry)
    proxy = StateProxy("devices", router)
    try:
        while pipe.poll(12):
            rev = pipe.recv()
            if rev is None:
                break
            proxy.set(_REMOTE, _snapshot(rev))
    finally:
        router.shutdown()
        pipe.close()


@pytest.fixture
def route(request):
    ctx = multiprocessing.get_context("spawn")
    registry = _RealQueueRegistry()
    system = ctx.Queue()
    registry._queues["ProcessManager", "system"] = system
    manager = CommandManager("pm")
    manager.initialize()
    pm = _router("ProcessManager", registry, manager)
    name = getattr(request, "param", "layout")
    layout = _router(name, registry)
    server = StateStoreManager(router=pm, auto_register_ipc=False)
    server.initialize()
    server.register_commands(manager)
    proxy = StateProxy(name, layout)
    proxy._SYNC_REQUEST_TIMEOUT = 1
    layout.register_message_handler("state.changed", proxy.on_state_changed)
    stop = threading.Event()
    pumps = [_start_receive_loop(r, stop) for r in (pm, layout)]
    try:
        yield proxy, server.subscription_manager, system
    finally:
        stop.set()
        for thread in pumps:
            thread.join(2)
        server.shutdown()
        layout.shutdown()
        pm.shutdown()
        manager.shutdown()
        system.close()
        system.join_thread()
        assert not any(t.is_alive() for t in pumps)


def _read(proxy, path):
    return proxy._send_sync(
        dict(
            type="command",
            sender=proxy._process_name,
            targets=["ProcessManager"],
            command="state.get",
            data={"path": path},
        )
    )


def test_self_and_remote_state_real_delivery(route):
    proxy, subs, system = route
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    devices = ctx.Process(target=_publish_remote, args=(system, reader))
    devices.start()
    reader.close()
    try:
        rig = _Rig()
        rig.services.state_proxy = proxy
        for cycle in range(3):
            if cycle == 1:
                rig.plugin.pause(rig.ctx)
            elif cycle == 2:
                rig.plugin.resume(rig.ctx)
            got = {path: [] for path in (_LOCAL, _REMOTE)}

            def receive(deltas, target=got):
                for delta in deltas:
                    target[delta.path].append(delta.new_value)

            ids = [proxy.subscribe(path, receive, sync=True, exclude_self=path == _REMOTE) for path in got]
            assert proxy.confirmed_pattern_count == subs.subscription_count == 2
            try:
                for rev in (cycle * 2 + 1, cycle * 2 + 2):
                    proxy.set(_LOCAL, _snapshot(rev))
                    writer.send(rev)
                    assert _wait_until(lambda: all(_snapshot(rev) in seen for seen in got.values()), 8), {
                        path: [v[0]["rev"] for v in seen] for path, seen in got.items()
                    }
                    assert _read(proxy, _REMOTE)["value"] == _snapshot(rev)
            finally:
                for key in ids:
                    proxy.unsubscribe(key)
            assert _wait_until(lambda: subs.subscription_count == 0, 2)
    finally:
        try:
            writer.send(None)
        except (BrokenPipeError, OSError):
            pass
        writer.close()
        devices.join(5)
        if devices.is_alive():
            devices.terminate()
            devices.join(2)
        assert devices.exitcode == 0
        devices.close()


def test_lost_reply_does_not_leave_orphans(route, monkeypatch):
    proxy, subs, _ = route
    neighbor = proxy.subscribe(_REMOTE, lambda ds: None, sync=True)
    assert subs.subscription_count == 1
    original = proxy._send_sync

    def drop_after_creation(msg, **kwargs):
        result = original(msg, **kwargs)
        if msg["command"] == "state.subscribe":
            assert result["status"] == "ok" and result["sub_id"]
            return None
        return result

    monkeypatch.setattr(proxy, "_send_sync", drop_after_creation)
    remaining = []
    for _attempt in range(3):
        key = proxy.subscribe(_REMOTE, lambda ds: None, sync=True)
        # state.get идёт напрямую и может обогнать асинхронную отписку.
        # Как и читатель результатов, требуем подтверждение конкретного ID.
        assert key != neighbor and not proxy.is_subscription_confirmed(key)
        assert subs.subscription_count == 2
        assert proxy.unsubscribe(key, timeout=0.4)
        assert proxy.is_subscription_confirmed(neighbor)
        remaining.append(subs.subscription_count)
    assert proxy.unsubscribe(neighbor, timeout=0.4)
    assert _wait_until(lambda: subs.subscription_count == 0, 1), remaining
    assert remaining == [1, 1, 1]


def test_reader_reuses_cleanup_id_across_outage(route, monkeypatch):
    proxy, subs, _ = route
    neighbor = proxy.subscribe(_REMOTE, lambda ds: None)
    layout, _, _ = _make("М", start=False)
    layout._state_proxy = proxy
    original = proxy._send_sync
    attempts = []
    offline = True
    stop = threading.Event()

    def interrupt(msg, **kwargs):
        if msg["command"] == "state.unsubscribe" and offline:
            return None
        if msg["command"] == "state.subscribe":
            attempts.append(subs.subscription_count)
            if offline:
                original(msg, **kwargs)
                return None
            stop.set()
        return original(msg, **kwargs)

    monkeypatch.setattr(proxy, "_send_sync", interrupt)
    for _ in range(3):
        layout._result_loop(stop, threading.Event())
        assert subs.subscription_count == 2 and len(layout._unconfirmed) == 1
    offline = False
    layout._result_loop(stop, threading.Event())
    assert attempts == [1, 1]
    assert not layout._unconfirmed and subs.subscription_count == 1
    assert proxy.unsubscribe(neighbor, timeout=0.4)


def test_confirm_exact_id_and_resolve_lost_close(route, monkeypatch):
    proxy, subs, _ = route
    neighbor = proxy.subscribe(_REMOTE, lambda ds: None)
    original = proxy._send_sync

    def lose(msg, **kwargs):
        response = original(msg, **kwargs)
        if msg["command"] == "state.subscribe":
            return dict(response, sub_id=neighbor)
        return None

    monkeypatch.setattr(proxy, "_send_sync", lose)
    key = proxy.subscribe(_REMOTE, lambda ds: None, timeout=0.4)
    assert key != neighbor
    assert proxy.is_subscription_confirmed(neighbor)
    assert not proxy.is_subscription_confirmed(key)
    assert not proxy.unsubscribe(key, timeout=0.4)
    monkeypatch.setattr(proxy, "_send_sync", original)
    assert proxy.unsubscribe(key, timeout=0.4)
    assert subs.subscription_count == 1
    assert proxy.unsubscribe(neighbor, timeout=0.4)
    assert subs.subscription_count == proxy.confirmed_pattern_count == 0


def test_shutdown_overtakes_create_without_removing_neighbor(route, monkeypatch):
    proxy, subs, _ = route
    neighbor = proxy.subscribe(_REMOTE, lambda ds: None)
    other = StateProxy("layout", proxy._router)
    other.initialize()
    entered, resume = threading.Event(), threading.Event()
    original = other._send_sync
    keys = []
    removed = threading.Event()
    unsubscribe = subs.unsubscribe
    pending = []

    def observe_removal(key, **kwargs):
        result = unsubscribe(key, **kwargs)
        if key in pending:
            removed.set()
        return result

    monkeypatch.setattr(subs, "unsubscribe", observe_removal)

    def delay(msg, **kwargs):
        pending.append(msg["data"]["sub_id"])
        entered.set()
        assert resume.wait(2)
        return original(msg, **kwargs)

    monkeypatch.setattr(other, "_send_sync", delay)
    worker = threading.Thread(target=lambda: keys.append(other.subscribe(_REMOTE, lambda ds: None, timeout=1)))
    worker.start()
    try:
        assert entered.wait(1)
        other.shutdown()
        assert removed.wait(1), "PM не обработал снятие до запоздалого создания"
    finally:
        resume.set()
        worker.join(3)
    assert not worker.is_alive() and len(keys) == 1
    assert not other.is_subscription_confirmed(keys[0])
    assert subs.subscription_count == 1
    assert proxy.unsubscribe(neighbor, timeout=1)
    assert subs.subscription_count == 0


def test_mir_done_without_next_disk_and_turn():
    plugin, _, state = _make("МИР")
    jobs = [_feed(plugin, _disc(ch, idx))["robot_job"] for idx, ch in enumerate("МИР", 1)]
    assert [job["slot"] for job in jobs] == [0, 1, 2]
    progress = state.last()
    assert progress["done"] is False and progress["slots_filled"] == 0, progress
    assert len({job["job_id"] for job in jobs}) == 3


def test_stale_leaf_and_lost_delta_recovered_by_explicit_get(route, monkeypatch):
    proxy, subs, _ = route
    seen = []
    key = proxy.subscribe(_LOCAL, lambda ds: seen.extend(d.new_value for d in ds), sync=True, exclude_self=False)
    try:
        old = [dict(rev=1, _fresh=stamp(1, 90.0, "e1", 0.2), events=[])]
        proxy.set(_LOCAL, old)
        assert _wait_until(lambda: seen == [old], 2)
        assert classify(seen[-1][0], 100.0, "e1") == "stale"
        dropped = threading.Event()
        dispatch = proxy._router.queue_registry
        send = dispatch.send_to_queue

        def deliver(process, qtype, msg):
            if process == "layout" and qtype == "state" and msg.get("command") == "state.changed":
                dropped.set()
                return True
            return send(process, qtype, msg)

        monkeypatch.setattr(dispatch, "send_to_queue", deliver)
        refreshed = [dict(rev=2, _fresh=stamp(2, 100.0, "e1", 0.2), events=[])]
        proxy.set(_LOCAL, refreshed)
        assert dropped.wait(2)
        assert proxy.get(_LOCAL) == old
        assert proxy.get_many((_LOCAL, _REMOTE), timeout=0.4) == {_LOCAL: refreshed}
        assert proxy.get(_LOCAL) == old
        assert proxy.get(_LOCAL, refresh=True, timeout=0.4) == refreshed
        reply = _read(proxy, _LOCAL)
        assert reply["value"] == refreshed
        assert classify(reply["value"][0], 100.0, "e1") == "fresh"
        assert classify(reply["value"][0], 100.0, "replacement") == "writer_gone"
    finally:
        proxy.unsubscribe(key)
        assert _wait_until(lambda: subs.subscription_count == 0, 2)


def test_missing_reply_is_bounded_and_unconfirmed(route, monkeypatch):
    proxy, subs, _ = route
    proxy._SYNC_REQUEST_TIMEOUT = 0.15
    dispatch = proxy._router.queue_registry
    send = dispatch.send_to_queue

    def drop_reply(process, qtype, msg):
        if process == "layout" and msg.get("type") == "response":
            return True
        return send(process, qtype, msg)

    monkeypatch.setattr(dispatch, "send_to_queue", drop_reply)
    started = time.monotonic()
    key = proxy.subscribe(_LOCAL, lambda ds: None, sync=True, exclude_self=False)
    elapsed = time.monotonic() - started
    assert 0.1 <= elapsed < 1
    assert proxy.confirmed_pattern_count == 0 and subs.subscription_count == 1
    monkeypatch.setattr(dispatch, "send_to_queue", send)
    proxy.unsubscribe(key)
    assert _wait_until(lambda: subs.subscription_count == 0, 1)


def test_own_id_survives_repeat_and_rejects_rebinding(route):
    proxy, subs, _ = route
    key = "5b14" * 8

    def request(pattern):
        # _send_sync deliberately maps failed envelopes to None. Verify the
        # actual rejection, not a timeout or transport failure.
        return proxy._router.request(
            dict(
                type="command",
                sender="layout",
                targets=["ProcessManager"],
                command="state.subscribe",
                data=dict(pattern=pattern, subscriber="layout", sub_id=key),
            ),
            timeout=1,
        )["result"]

    first = request(_LOCAL)
    repeat = request(_LOCAL)
    conflict = request(_REMOTE)
    try:
        assert first["status"] == repeat["status"] == "ok"
        assert first["sub_id"] == repeat["sub_id"] == key
        assert conflict["status"] == "error"
        assert subs.subscription_count == 1
        assert subs.get_subscribers(_LOCAL) == {"layout"}
        assert not subs.get_subscribers(_REMOTE)
    finally:
        for response in (first, repeat, conflict):
            if response.get("sub_id"):
                proxy.unsubscribe(response["sub_id"])


def test_late_callback_cannot_fire_after_close(route):
    proxy, subs, _ = route
    seen = []
    key = proxy.subscribe(_LOCAL, seen.extend, sync=True, exclude_self=False)
    try:
        for rev in (1, 2):
            if rev == 2:
                proxy.unsubscribe(key)
                assert _wait_until(lambda: subs.subscription_count == 0, 1)
            delta = _make_delta(path=_LOCAL, new=_snapshot(rev), source="layout")
            proxy.on_state_changed(_state_changed_envelope([delta], rev, rev, "layout"))
            assert [d.new_value[0]["rev"] for d in seen] == [1]
    finally:
        if subs.subscription_count:
            proxy.unsubscribe(key)


def test_missing_receive_pump_cannot_confirm_subscription(route):
    proxy, subs, _ = route
    registry = proxy._router.queue_registry
    idle = _router("idle", registry)
    waiting = StateProxy("idle", idle)
    waiting._SYNC_REQUEST_TIMEOUT = 0.3
    try:
        start = time.monotonic()
        key = waiting.subscribe(_REMOTE, lambda ds: None, sync=True)
        assert time.monotonic() - start < 1
        assert waiting.confirmed_pattern_count == 0
        assert _wait_until(lambda: subs.subscription_count == 1, 1)
        waiting.unsubscribe(key)
        assert _wait_until(lambda: subs.subscription_count == 0, 1)
    finally:
        idle.shutdown()


def test_mir_waits_for_last_execution_even_without_another_frame():
    from .outcome_fixture import publish

    plugin, _, state = _make("МИР")
    keys = [_feed(plugin, _disc(ch, i))["robot_job"]["job_id"] for i, ch in enumerate("МИР", 1)]
    for key in keys:
        publish(plugin, "transfer", job_id=key, op="enqueue_job", stage="queued")
        publish(plugin, "execution", job_id=key, op="enqueue_job", stage="sent", cmd_seq=keys.index(key) + 1)
    assert state.last()["slots_filled"] == 0 and not state.last()["done"]
    assert plugin.cmd_reset({})["status"] == "error"
    for i, key in enumerate(reversed(keys), 1):
        publish(plugin, "execution", job_id=key, op="enqueue_job", stage="done", cmd_seq=keys.index(key) + 1)
        assert state.last()["slots_filled"] == i and state.last()["done"] == (i == 3)
    assert state.last()["assembled"] == "МИР"


@pytest.mark.parametrize(
    "defect", ["wrong_device", "wrong_key", "transfer", "unknown", "timeout", "missing_seq", "wrong_seq"]
)
def test_uncertain_job_never_fills_or_resets(defect):
    from .outcome_fixture import publish

    plugin, _, state = _make("М")
    key = _feed(plugin, _disc("М", 1))["robot_job"]["job_id"]
    fields = dict(job_id=key, op="enqueue_job", stage="done", cmd_seq=7)
    if defect == "wrong_seq":
        publish(plugin, "execution", job_id=key, op="enqueue_job", stage="sent", cmd_seq=6)
    if defect == "missing_seq":
        del fields["cmd_seq"]
    if defect == "wrong_device":
        fields.update(subject="other")
    elif defect == "wrong_key":
        fields.update(job_id="other")
    elif defect == "unknown":
        fields.update(stage="unknown", reason_code="link")
    elif defect == "timeout":
        plugin._progress.pending[key].deadline = time.monotonic() - 1
    publish(plugin, "transfer" if defect == "transfer" else "execution", **fields)
    assert state.last()["slots_filled"] == 0 and not state.last()["done"]
    assert plugin.cmd_reset({})["status"] == "error"
    if defect != "wrong_key":
        assert state.last()["fault_job_id"] == key and state.last()["outcome_fault"]
        assert state.last()["slots_state"] == "!"
        publish(plugin, "execution", job_id=key, op="enqueue_job", stage="done", cmd_seq=7)
        assert not state.last()["done"]


@pytest.mark.parametrize("interrupt", ["epoch", "stop"])
def test_reader_remembers_transient_replacement_and_stops_before_second_get(interrupt):
    from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow

    layout, _, state = _make("М")
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    progress = layout._progress
    callbacks, reads, levels = {}, [], []
    stop = threading.Event()

    def subscribe(path, callback, *, exclude_self, sync=True, **kwargs):
        callbacks[path] = callback, exclude_self, sync
        return path

    def read(paths, *, timeout):
        reads.append(tuple(paths))
        if interrupt == "stop":
            stop.set()
            return {}
        for writer in (EventWindow(), layout._test_sources["execution"]):
            value = writer.snapshot(
                time.time(), owner=progress.owner, arm=progress.arm, run_token=progress.token, accepting=True, active=[]
            )
            callbacks[_REMOTE][0]([_make_delta(_REMOTE, new=value, source="devices")])
        return {_REMOTE: value}

    def publish(path, value):
        levels.append(value[0])
        stop.set()

    state.subscribe = subscribe
    state.is_subscription_confirmed = lambda key: True
    state.unsubscribe = lambda *a, **k: True
    state.get_many = read
    state.set = publish
    layout._result_loop(stop, threading.Event())
    assert reads == [(_REMOTE, _LOCAL)]
    if interrupt == "stop":
        assert not levels
    else:
        assert not levels[0]["enabled"] and not levels[0]["ready_for_jobs"]
        assert progress.fault_job == key and state.last()["cells"] == "!"
    assert callbacks[_REMOTE][1:] == (True, True)
    assert callbacks[_LOCAL][1:] == (False, True)
    before = len(state.calls)
    layout.request_stop(layout._ctx)
    callbacks[_REMOTE][0]([_make_delta(_REMOTE, new=[])])
    assert len(state.calls) == before


def test_layout_worker_handles_real_state_without_next_frame(route):
    from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow

    proxy, subs, _ = route
    plugin, _, _ = _make("М", start=False)
    plugin._state_proxy = proxy
    progress = plugin._progress
    sources = {_LOCAL: EventWindow(), _REMOTE: EventWindow()}
    stopped = threading.Event()
    worker = threading.Thread(target=plugin._result_loop, args=(stopped, threading.Event()))

    def publish(token="", accepting=False):
        for path, window in sources.items():
            proxy.set(
                path,
                window.snapshot(
                    time.time(), owner=progress.owner, arm=progress.arm, run_token=token, accepting=accepting, active=[]
                ),
            )

    plugin.pause(plugin._ctx)
    worker.start()
    try:
        assert _wait_until(lambda: subs.subscription_count == 2, 2)
        assert _wait_until(
            lambda: proxy.get("processes.layout.state.word_layout.owner", None, refresh=True) is not None, 2
        )
        publish()
        assert _wait_until(lambda: len(progress.headers) == 2, 2)
        plugin.resume(plugin._ctx)
        assert progress.arm
        publish("grant")
        assert _wait_until(lambda: progress.token == "grant", 2)
        publish("grant", True)
        assert _wait_until(lambda: progress.ready(time.time()), 2)
        job = _feed(plugin, _disc("М", 1))["robot_job"]
        assert plugin._reg.slots_filled == 0 and not plugin._reg.done
        sources[_REMOTE].append(
            dict(
                op="enqueue_job",
                subject="robot_main",
                owner=progress.owner,
                arm=progress.arm,
                run_token="grant",
                job_id=job["job_id"],
                stage="done",
                cmd_seq=5,
            )
        )
        publish("grant", True)
        path = "processes.layout.state.word_layout.done"
        assert _wait_until(lambda: proxy.get(path, False, refresh=True) is True, 2)
        assert plugin._reg.slots_filled == 1
    finally:
        plugin.shutdown(plugin._ctx)
        stopped.set()
        worker.join(2)
    assert not worker.is_alive() and not plugin._unconfirmed
    assert subs.subscription_count == 0
