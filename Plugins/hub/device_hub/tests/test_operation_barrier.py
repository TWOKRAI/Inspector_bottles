"""Purpose: Проверить F7a в очереди device_io с настоящим исполнителем, STOP и потерей подтверждения."""

from __future__ import annotations

import threading
import time

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager
from Plugins.hub.device_hub import operation_barrier
from Plugins.hub.device_hub.operation_barrier import OperationBarrier

__all__ = []


@pytest.fixture
def rig():
    wm = WorkerManager("barrier-wm")
    wm.initialize()
    em = ExecutorManager("barrier-executors", worker_manager=wm)
    em.initialize()
    cm = CommandManager("barrier-cmd", executors=em)
    cm.initialize()
    run = threading.Event()
    run.set()
    services = MockProcessServices(name="devices")
    services._run_event = run
    services.executor_manager = em
    services.command_manager = cm
    gates = []

    def block(key):
        entered, release = threading.Event(), threading.Event()
        gates.append(release)

        def work():
            entered.set()
            return release.wait(5)

        assert io.submit(work, key, lambda _: None)
        assert entered.wait(2)
        return release

    try:
        io = em.create("device_io", {"max_workers": 4, "max_pending_per_key": 2, "preempt_on_pause": True})
        yield PluginContext(services), io, block, run
    finally:
        for gate in gates:
            gate.set()
        cm.shutdown()
        em.shutdown()
        wm.shutdown()


def _result(fence):
    deadline = time.monotonic() + 2
    while (value := fence.poll()) is None:
        assert time.monotonic() < deadline
        time.sleep(0.002)
    return value


def test_overlapping_keys_include_waiting_commands_but_not_independent_devices(rig):
    ctx, io, block, _ = rig
    left = block(frozenset({"left", "motor"}))
    feeder = block(frozenset({"feeder"}))
    block(frozenset({"unrelated"}))
    event = threading.Event()
    assert io.submit(lambda: 42, frozenset({"feeder", "bridge"}), lambda _: event.set())
    fence = OperationBarrier(ctx, ("motor", "bridge"), time.monotonic() + 5)
    assert fence.poll() is None
    # Отдельный маршрут не ждёт границы носителя, даже когда его команда стоит за двумя другими.
    neighbor = OperationBarrier(ctx, ("other",), time.monotonic() + 5)
    assert _result(neighbor) is True
    left.set()
    assert not event.is_set() and fence.poll() is None
    feeder.set()
    assert _result(fence) is True and event.is_set()


def test_key_none_meets_every_route(rig):
    ctx, _, block, _ = rig
    release = block(None)
    fence = OperationBarrier(ctx, ("sorter",), time.monotonic() + 5)
    assert fence.poll() is None
    release.set()
    assert _result(fence) is True


@pytest.mark.parametrize("reason", ["key_stop", "global_stop", "hold", "shutdown", "cancel", "run_off"])
def test_stop_wins_before_callback_and_late_success_cannot_reopen(rig, reason):
    ctx, io, block, run = rig
    release = block(frozenset({"carrier"}))
    fence = OperationBarrier(ctx, ("bridge", "carrier"), time.monotonic() + 5)
    assert fence.poll() is None
    if reason == "key_stop":
        called = threading.Event()

        def stop(data):
            called.set()
            return {"status": "ok"}

        assert ctx.command_manager.register_command("stop", stop, preempts="device_io", key_from="device_id")
        ctx.command_manager.handle_command({"command": "stop", "data": {"device_id": "bridge"}})
        assert called.is_set()
    elif reason == "global_stop":
        assert io.cancel_pending(None)[0] == 1
    elif reason == "hold":
        assert io.hold()[0] == 1
        io.release()
    elif reason == "shutdown":
        io.request_stop()
    elif reason == "cancel":
        fence.cancel()
    else:
        run.clear()
    assert fence.poll() is False
    run.set()
    release.set()
    if reason != "shutdown":
        assert _result(OperationBarrier(ctx, ("carrier",), time.monotonic() + 5)) is True
    assert fence.poll() is False


def test_full_key_does_not_bypass_capacity_or_cancel_prior_work(rig):
    ctx, io, block, _ = rig
    key = frozenset({"device"})
    release = block(key)
    replies = []
    done = threading.Event()
    assert io.submit(lambda: 1, key, replies.append)
    assert io.submit(lambda: 2, key, lambda n: (replies.append(n), done.set()))
    fence = OperationBarrier(ctx, ("device",), time.monotonic() + 5)
    assert fence.poll() is False and fence.reason == "executor_busy"
    release.set()
    assert done.wait(2) and replies == [1, 2]


def test_barrier_cannot_be_submitted_from_inside_the_executor(rig):
    ctx, io, _, _ = rig
    replies = []
    done = threading.Event()

    def nested():
        return OperationBarrier(ctx, ("device",), time.monotonic() + 5).poll()

    assert io.submit(nested, frozenset({"device"}), lambda answer: (replies.append(answer), done.set()))
    assert done.wait(2) and replies == [False]


@pytest.mark.parametrize("reason", ["cancel", "run_off", "held", "executor_replaced"])
def test_stop_or_loss_of_owner_invalidates_confirmed_barrier(rig, reason):
    ctx, io, _, run = rig
    fence = OperationBarrier(ctx, ("device",), time.monotonic() + 5)
    assert _result(fence) is True
    if reason == "cancel":
        fence.cancel()
    elif reason == "run_off":
        run.clear()
    elif reason == "executor_replaced":
        ctx.services.executor_manager = None
    else:
        io.hold()
    assert fence.poll() is False


def test_delayed_response_must_identify_the_same_barrier(rig, monkeypatch):
    ctx, io, _, _ = rig
    pending = []

    def delay(action, key, reply):
        pending.append((action(), reply))
        return True

    monkeypatch.setattr(io, "submit", delay)
    a, b, c = [OperationBarrier(ctx, ("device",), time.monotonic() + 5) for _ in range(3)]
    assert a.poll() is b.poll() is c.poll() is None
    first, second, third = pending
    first[1](second[0])
    second[1]({"success": True})
    third[1](third[0])
    assert a.poll() is b.poll() is False
    assert c.poll() is True


def test_timeout_and_submit_exception_cannot_become_success(rig, monkeypatch):
    ctx, io, _, _ = rig
    late = []

    def delay(action, key, reply):
        late.append((action(), reply))
        return True

    monkeypatch.setattr(io, "submit", delay)
    now = 1.0
    monkeypatch.setattr(operation_barrier, "monotonic", lambda: now)
    fence = OperationBarrier(ctx, ("device",), 2.0)
    assert fence.poll() is None
    now = 2.0
    assert fence.poll() is False and fence.reason == "operation.timeout"
    token, reply = late.pop()
    reply(token)
    assert fence.poll() is False

    def broken(action, key, reply):
        reply(action())
        raise RuntimeError("lost confirmation")

    monkeypatch.setattr(io, "submit", broken)
    assert OperationBarrier(ctx, ("device",), time.monotonic() + 5).poll() is False


@pytest.mark.parametrize("subjects", [(), ("",), ("left", None), "left"])
def test_no_implicit_global_or_partial_barrier(rig, subjects):
    ctx, _, _, _ = rig
    assert OperationBarrier(ctx, subjects, time.monotonic() + 5).poll() is False
