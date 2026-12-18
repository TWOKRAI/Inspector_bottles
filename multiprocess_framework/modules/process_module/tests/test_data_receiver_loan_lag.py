"""Discarded SHM views in the chain_queue return their loan to the original owner."""

from __future__ import annotations

import gc
import queue
import threading
import time
import uuid

import numpy as np
import pytest

from multiprocess_framework.modules.process_module.generic.data_receiver import DataReceiver
from multiprocess_framework.modules.process_module.generic.pipeline_executor import PipelineExecutor
from multiprocess_framework.modules.router_module.middleware.frame_shm_middleware import FrameShmMiddleware
from multiprocess_framework.modules.shared_resources_module.memory.core.manager import MemoryManager


@pytest.fixture
def rings():
    made = []

    def make(*, consumers=1, loan=True):
        memory = MemoryManager()
        middleware = FrameShmMiddleware(
            memory, owner=f"lag_{uuid.uuid4().hex[:12]}", coll=2, loan_protocol=loan, num_consumers=consumers
        )
        made.append((middleware, memory))
        return middleware

    yield make
    gc.collect()
    for middleware, memory in reversed(made):
        middleware.close_handle_cache()
        middleware.release_owned_memory()
        memory.close_all()


@pytest.mark.parametrize("refs", [None, [], "bad", {"frame": []}, {"frame": {"name": "invalid", "gen": True}}])
def test_malformed_refs_never_reach_the_inspector(rings, refs):
    reader = rings(consumers=0, loan=False)
    msg = reader.restore_frame({"data": {"_shm_refs": refs}})
    assert DataReceiver._is_shm_dropped(msg)
    assert reader.frame_restore_failures == 1


@pytest.mark.parametrize("broken_key", ["frame", "mask"])
def test_failed_restore_returns_both_slots(rings, broken_key, monkeypatch):
    owner, reader = rings(), rings(consumers=0)
    message = _wire(owner, 1, multiple_keys=True)
    read_ref = reader._read_ref
    monkeypatch.setattr(
        reader,
        "_read_ref",
        lambda ref, label, allow_view: (None, False) if label == broken_key else read_ref(ref, label, allow_view),
    )
    stop = threading.Event()

    def receive(**kwargs):
        stop.set()
        return message

    def release(target, msg):
        owner.release_slots(msg["data"]["releases"])
        return True

    chain = queue.Queue(maxsize=2)
    receiver = DataReceiver(receive, reader, None, chain, node_name="reader", overflow="every", release_send_fn=release)
    receiver.run_loop(stop, threading.Event())
    assert owner.frame_slots_released == 2
    assert "frame" not in message and "mask" not in message["data"]
    assert chain.get_nowait()[0]["inspection_status"] == "not_inspected"


def _wire(owner, seq, *, multiple_keys):
    item = {"frame": np.full((256, 256, 3), seq, np.uint8), "seq_id": seq}
    if multiple_keys:
        item["mask"] = np.full((256, 256, 3), seq + 1, np.uint8)
    return owner.strip_data_frame_on_send({"type": "data", "data": item})


@pytest.mark.parametrize("overflow", ["every", "latest"])
@pytest.mark.parametrize("multiple_keys", [False, True])
def test_real_loan_ring_reusable_after_chain_queue_eviction_and_drain(rings, overflow, multiple_keys):
    owner = rings()
    reader = rings(consumers=0)
    chain = queue.Queue(maxsize=8)
    releases = []

    def send(target, msg):
        # A release send must not hold the queue mutex, even when the owner
        # or system transport is slow.
        assert chain.mutex.acquire(blocking=False)
        chain.mutex.release()
        assert target == owner._owner
        assert msg["queue_type"] == "system"
        assert msg.get("type") == "shm_release"
        assert not msg["data"].get("evicted")  # generation-protected release path
        releases.extend(msg["data"]["releases"])
        owner.release_slots(msg["data"]["releases"])
        return True

    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        None,
        chain,
        max_lag_items=1,
        node_name="reader",
        overflow=overflow,
        release_send_fn=send,
    )
    executor = PipelineExecutor([], [], reader, send, node_name="reader", overflow=overflow)
    view_count = 2 if multiple_keys else 1
    for seq in (1, 2):
        message = _wire(owner, seq, multiple_keys=multiple_keys)
        receiver.on_items_ready([receiver._build_item(reader.restore_frame(message))])
        del message
    assert receiver.get_cycle_metrics()["lag_dropped_items"] == 1
    assert owner.frame_slots_released == view_count
    assert len(releases) == view_count
    assert all(ticket["reader"] == "reader" and isinstance(ticket["generation"], int) for ticket in releases)
    while not chain.empty():
        executor._run_batch(chain.get_nowait(), time.perf_counter())
    executor._flush_releases()
    assert owner.frame_slots_released == 2 * view_count

    # Both slots should be available on every ring. Before the fix, the
    # first write succeeds and the second permanently exhausts the leaked ring.
    for seq in (3, 4):
        assert _wire(owner, seq, multiple_keys=multiple_keys) is not None
    assert owner.frame_loan_exhausted == 0


def test_eviction_release_even_when_marker_replacement_keeps_chain_queue_full(rings):
    owner = rings()
    reader = rings(consumers=0)
    chain = queue.Queue(maxsize=1)
    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        None,
        chain,
        max_lag_items=1,
        node_name="reader",
        overflow="every",
        release_send_fn=lambda target, msg: owner.release_slots(msg["data"]["releases"]),
    )
    first = receiver._build_item(reader.restore_frame(_wire(owner, 1, multiple_keys=False)))
    second = receiver._build_item(reader.restore_frame(_wire(owner, 2, multiple_keys=False)))
    assert receiver._bound_lag([first])
    # The old collection becomes a marker occupying the same slot. The caller
    # will use the normal backpressure path to put the second collection.
    assert not receiver._bound_lag([second])
    assert owner.frame_slots_released == 1
    marker = chain.get_nowait()[0]
    assert marker["inspection_status"] == "not_inspected"


def test_no_release_send_without_loan_protocol(rings):
    owner = rings(loan=False)
    reader = rings(consumers=0, loan=False)
    chain = queue.Queue(maxsize=3)
    sent = []
    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        None,
        chain,
        max_lag_items=1,
        release_send_fn=lambda *args: sent.append(args),
    )
    for seq in (1, 2):
        receiver.on_items_ready([receiver._build_item(reader.restore_frame(_wire(owner, seq, multiple_keys=False)))])
    assert receiver.get_cycle_metrics()["lag_dropped_items"] == 1
    assert not sent


def test_fanin_victim_releases_to_every_owner_outside_queue_mutex(rings):
    owners = [rings(), rings()]
    reader = rings(consumers=0)
    chain = queue.Queue(maxsize=3)
    sent = []

    def send(target, msg):
        assert chain.mutex.acquire(blocking=False)
        chain.mutex.release()
        sent.append(target)
        owner = next(owner for owner in owners if owner._owner == target)
        owner.release_slots(msg["data"]["releases"])
        return True

    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        None,
        chain,
        max_lag_items=1,
        node_name="reader",
        overflow="every",
        release_send_fn=send,
    )
    for seq in (1, 2):
        receiver.on_items_ready(
            [receiver._build_item(reader.restore_frame(_wire(owner, seq, multiple_keys=False))) for owner in owners]
        )
    assert receiver.get_cycle_metrics()["lag_dropped_items"] == 2
    assert sorted(sent) == sorted(owner._owner for owner in owners)
    assert all(owner.frame_slots_released == 1 for owner in owners)


def test_release_delivery_failure_is_visible_and_does_not_remove_new_collection(rings):
    owner = rings()
    reader = rings(consumers=0)
    chain = queue.Queue(maxsize=3)
    errors = []
    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        None,
        chain,
        max_lag_items=1,
        log_error=errors.append,
        release_send_fn=lambda target, msg: False,
    )
    for seq in (1, 2):
        receiver.on_items_ready([receiver._build_item(reader.restore_frame(_wire(owner, seq, multiple_keys=False)))])
    assert chain.get_nowait()[0]["seq_id"] == 2
    assert any("lag release delivery failed" in error for error in errors)


@pytest.mark.parametrize("kind", ["join", "regions"])
def test_collector_duplicate_and_shutdown_return_loans(rings, kind):
    from Plugins._shared.fanin.inspector_manager import InspectorManager
    from Plugins._shared.fanin.join_inspector_manager import JoinInspectorManager

    owner, reader = rings(), rings(consumers=0)
    collector = JoinInspectorManager(["frame", "overlay"]) if kind == "join" else InspectorManager()
    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        collector,
        queue.Queue(),
        node_name="reader",
        release_send_fn=lambda target, msg: owner.release_slots(msg["data"]["releases"]),
    )
    first = receiver._build_item(reader.restore_frame(_wire(owner, 1, multiple_keys=False)))
    second = receiver._build_item(reader.restore_frame(_wire(owner, 2, multiple_keys=False)))
    for item in (first, second):
        item.update(seq_id=1, region_name="r0", total_regions=2, data_type="overlay")
    collector.on_item(first)
    collector.on_item(dict(first))  # repeated message still referring to the retained loan
    assert owner.frame_slots_released == 0
    collector.on_item(second)
    assert owner.frame_slots_released == 1
    stop = threading.Event()
    stop.set()
    receiver.run_loop(stop, threading.Event())
    assert collector.pending_count == 0
    assert owner.frame_slots_released == 2


def test_join_timeout_returns_secondary_only_loan(rings):
    from Plugins._shared.fanin.join_inspector_manager import JoinInspectorManager

    owner, reader = rings(), rings(consumers=0)
    collector = JoinInspectorManager(["frame", "overlay"], timeout_sec=-1)
    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        collector,
        queue.Queue(),
        node_name="reader",
        release_send_fn=lambda target, msg: owner.release_slots(msg["data"]["releases"]),
    )
    item = receiver._build_item(reader.restore_frame(_wire(owner, 1, multiple_keys=False)))
    item["data_type"] = "overlay"
    collector.on_item(item)
    collector.check_timeouts()
    assert collector.drop_count == 1
    assert owner.frame_slots_released == 1


def test_executor_releases_after_send_and_retries_ambiguous_delivery(rings):
    owner, reader = rings(), rings(consumers=0)
    receiver = DataReceiver(lambda **kw: None, reader, None, queue.Queue(), node_name="reader")
    events = []

    def send(target, msg):
        events.append(target)
        if target == owner._owner:
            owner.release_slots(msg["data"]["releases"])
            return events.count(target) > 1  # first release delivered but reported failure
        assert owner.frame_slots_released == 0
        return True

    executor = PipelineExecutor([], ["next"], reader, send, node_name="reader")
    executor._release_batch_threshold = 1
    item = receiver._build_item(reader.restore_frame(_wire(owner, 1, multiple_keys=False)))
    executor._run_batch([item], time.perf_counter())
    assert events == ["next", owner._owner, owner._owner]
    assert owner.frame_slots_released == 1


def test_old_allocation_release_does_not_free_slot_of_new_ring(rings):
    owner = rings()
    old = _wire(owner, 1, multiple_keys=False)["data"]["_shm_refs"]["frame"]
    bigger = owner.strip_data_frame_on_send({"type": "data", "data": {"frame": np.zeros((512, 512, 3), np.uint8)}})
    new = bigger["data"]["_shm_refs"]["frame"]
    assert new["idx"] == old["idx"] and new["gen"] == old["gen"] and new["name"] != old["name"]
    from multiprocess_framework.modules.router_module.middleware.frame_shm_middleware import loan_release_ticket

    owner.release_slots([loan_release_ticket(old, "reader")])
    assert owner.frame_slots_released == 0
    owner.release_slots([loan_release_ticket(new, "reader")])
    assert owner.frame_slots_released == 1


def test_tagged_frame_reaches_executor_and_releases_without_gap_count(rings):
    from multiprocess_framework.modules.process_module.generic.collector_registry import PassThroughCollector

    owner, reader = rings(), rings(consumers=0)
    message = _wire(owner, 1, multiple_keys=False)
    message["data"].update(overflow_marker=True, inspection_status="not_inspected", count=47)
    stop = threading.Event()

    def receive(**kwargs):
        stop.set()
        return message

    collector = PassThroughCollector()
    chain = queue.Queue()
    receiver = DataReceiver(receive, reader, collector, chain, node_name="reader", overflow="every")
    collector._on_ready = receiver.on_items_ready
    receiver.run_loop(stop, threading.Event())
    batch = chain.get_nowait()
    assert receiver._is_frame_collection(batch)
    assert batch[0]["frame"].shape == (256, 256, 3)

    sent = []

    def send(target, msg):
        if target == owner._owner:
            owner.release_slots(msg["data"]["releases"])
        else:
            sent.append(msg["data"])
        return True

    executor = PipelineExecutor([], ["next"], reader, send, node_name="reader", overflow="every")
    executor._run_batch(batch, time.perf_counter())
    executor._flush_releases()
    assert owner.frame_slots_released == 1
    assert executor.get_cycle_metrics()["not_inspected_handled"] == 0
    assert sent[0]["count"] == 47 and "trace_ids" not in sent[0]


@pytest.mark.parametrize("inline_key", ["frame", "mask"])
def test_inline_conflict_rejects_atomic_item_and_returns_all_loans(rings, inline_key):
    owner, reader = rings(), rings(consumers=0)
    message = _wire(owner, 1, multiple_keys=True)
    message["data"][inline_key] = np.full((2, 2), 255, np.uint8)
    stop = threading.Event()

    def receive(**kwargs):
        stop.set()
        return message

    chain = queue.Queue()
    receiver = DataReceiver(
        receive,
        reader,
        None,
        chain,
        node_name="reader",
        overflow="every",
        release_send_fn=lambda target, msg: owner.release_slots(msg["data"]["releases"]),
    )
    receiver.run_loop(stop, threading.Event())
    assert owner.frame_slots_released == 2
    assert reader.frame_restore_failures == 1
    marker = chain.get_nowait()[0]
    assert marker["reason"] == "stale_restore" and "frame" not in marker and "mask" not in marker


def test_process_queue_teardown_releases_only_pending_and_late_batches(rings):
    from multiprocess_framework.modules.process_module.generic.generic_process import GenericProcess

    owner, reader = rings(), rings(consumers=0)
    chain = queue.Queue()
    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        None,
        chain,
        node_name="reader",
        release_send_fn=lambda target, msg: owner.release_slots(msg["data"]["releases"]),
    )

    def enqueue(seq):
        receiver.on_items_ready([receiver._build_item(reader.restore_frame(_wire(owner, seq, multiple_keys=False)))])

    enqueue(1)
    active = chain.get_nowait()  # executor owns the first batch
    enqueue(2)
    entries = []

    class Work:
        def own(self, close, **kwargs):
            entries.append((kwargs["name"], close))

    process = GenericProcess.__new__(GenericProcess)
    process._data_receiver = receiver
    process._own_work(Work())
    close = dict(entries)["chain_queue"]
    close()
    assert chain.empty() and owner.frame_slots_released == 1
    assert reader.frame_view_valid(active[0]["_shm_views"][0])
    enqueue(3)  # late worker completion after teardown must also return its loan
    assert chain.empty() and owner.frame_slots_released == 2
    receiver._release_discarded_items(active, [])
    assert owner.frame_slots_released == 3


def test_queue_teardown_racing_late_put_returns_the_loan(rings):
    owner, reader = rings(), rings(consumers=0)
    before_put, continue_put = threading.Event(), threading.Event()

    class PausedPut(queue.Queue):
        def put(self, item, *args, **kwargs):
            before_put.set()
            assert continue_put.wait(3)
            super().put(item, *args, **kwargs)

    chain = PausedPut()
    receiver = DataReceiver(
        lambda **kw: None,
        reader,
        None,
        chain,
        node_name="reader",
        release_send_fn=lambda target, msg: owner.release_slots(msg["data"]["releases"]),
    )
    item = receiver._build_item(reader.restore_frame(_wire(owner, 1, multiple_keys=False)))
    worker = threading.Thread(target=receiver.on_items_ready, args=([item],), daemon=True)
    worker.start()
    try:
        assert before_put.wait(3)
        receiver.close_queue()
    finally:
        continue_put.set()
        worker.join(3)
    assert not worker.is_alive()
    assert chain.empty() and owner.frame_slots_released == 1


def test_malformed_allocation_name_is_never_treated_as_legacy(rings):
    from multiprocess_framework.modules.router_module.middleware.frame_shm_middleware import loan_release_ticket

    owner = rings()
    ref = _wire(owner, 1, multiple_keys=False)["data"]["_shm_refs"]["frame"]
    ticket = loan_release_ticket(dict(ref, name=""), "reader")
    owner.release_slots([ticket])
    owner.release_slots([ticket], evicted=True)
    assert owner.frame_slots_released == 0 and owner.frame_loans_released_on_evict == 0
    owner.release_slots([loan_release_ticket(ref, "reader")])
    assert owner.frame_slots_released == 1


@pytest.mark.parametrize("reallocate", [True, False])
def test_delayed_eviction_cannot_release_new_allocation_or_generation(rings, reallocate):
    from types import SimpleNamespace
    from multiprocess_framework.modules.router_module.core.router_manager import RouterManager
    from multiprocess_framework.modules.router_module.middleware.frame_shm_middleware import loan_release_ticket

    owner = rings()
    old_message = _wire(owner, 1, multiple_keys=False)
    old = old_message["data"]["_shm_refs"]["frame"]
    if reallocate:
        new_message = owner.strip_data_frame_on_send(
            {"type": "data", "data": {"frame": np.zeros((512, 512, 3), np.uint8)}}
        )
    else:
        owner.release_slots([loan_release_ticket(old, "reader")])
        _wire(owner, 2, multiple_keys=False)
        new_message = _wire(owner, 3, multiple_keys=False)
    new = new_message["data"]["_shm_refs"]["frame"]
    assert new["idx"] == old["idx"]
    assert (new["name"] != old["name"]) is reallocate
    if not reallocate:
        assert new["gen"] != old["gen"]

    def send(target, qtype, msg):
        assert target == owner._owner and qtype == "system"
        owner.release_slots(msg["data"]["releases"], evicted=True)
        return True

    router = SimpleNamespace(queue_registry=SimpleNamespace(send_to_queue=send), _log_debug=lambda *_: None)
    RouterManager._on_frame_evicted(router, old_message, "reader")
    assert owner.frame_loans_released_on_evict == 0
    RouterManager._on_frame_evicted(router, new_message, "reader")
    assert owner.frame_loans_released_on_evict == 1
