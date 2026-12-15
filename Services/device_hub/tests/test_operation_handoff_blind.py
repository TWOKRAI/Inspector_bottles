"""Purpose: Проверить F7a через контракты DeviceKind, драйвера и снимка без сети или оборудования."""

from __future__ import annotations

import threading
import time

import pytest

from multiprocess_framework.modules.state_store_module.core.event_window import WindowCursor
from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.kinds import DEFAULT_KINDS, DeviceKind
from Services.device_hub.manager import DeviceManager
from Services.device_hub.spi import OpSpec
from Services.device_hub.tests.test_robot_driver_v2 import _FakeClient, _FakeTransport, driver_scope  # noqa: F401
from Services.device_hub.tests.test_v2_job_outcomes import _OWNER, _job
from Services.robot_comm.core.client_v2 import RobotClientV2

__all__ = []


class _Sorter(BaseDeviceDriver):
    kind = "sorter"
    ASYNC_OPS = frozenset({"bin"})
    OP_SPECS = (OpSpec("bin", result_key="ticket", output="sorting.{device_id}.outcomes"),)
    connected = False
    pending = None

    @property
    def is_connected(self):
        return self.connected

    def connect(self):
        self.connected = True
        return True

    def disconnect(self):
        self.connected = False

    def tick(self, stop_event=None):
        pass

    def call(self, op, args):
        with self.operations.lock:
            item, reply = self.operations.admit(op, args)
            if item is not None:
                self.pending = item
            return reply

    def record(self, stage, reason=""):
        with self.operations.lock:
            return self.operations.transition(self.pending, stage, reason)


def _sorter(subject="left", mode=2):
    return dict(id=subject, name=subject, kind="sorter", params={"mode": mode}, origin="recipe:sort")


def _ticket(key="abc", token="t1"):
    return dict(ticket=key, bin=1, run_token=token)


def _open(driver, arm="a1", token="t1"):
    return driver.open_operations(_OWNER, arm, token, time.monotonic() + 30)


@pytest.fixture
def routes(driver_scope):  # noqa: F811
    kinds = (*DEFAULT_KINDS, DeviceKind(kind="sorter", drivers={"*": _Sorter}, prefix="sort"))
    mgr = DeviceManager(store=None, spawn=driver_scope.spawn, kinds=kinds)
    assert mgr.initialize()
    try:
        for subject in ("left", "right"):
            mgr.upsert(_sorter(subject, 1))
            assert mgr.connect(subject)
            assert _open(mgr.get_driver(subject))
        yield mgr
    finally:
        mgr.shutdown()


@pytest.mark.parametrize("sent", [False, True])
def test_freeze_drains_old_receipt_and_keeps_neighbor_open(routes, sent):
    old = routes.get_driver("left")
    neighbor = routes.get_driver("right")
    with old.observe_operation("bin", _ticket()) as receipt:
        assert routes.call("left", "bin", _ticket())["stage"] == "queued"
        assert receipt.accepted and receipt.terminal is None
    if sent:
        assert old.record("sent")
    lease = old.pending.revoked
    handoff = routes.begin_handoff("left")
    assert _open(old) and not lease.is_set()
    assert not routes.handoff_ready(handoff)
    assert old.call("bin", _ticket("next"))["stage"] == "refused"
    assert routes.call("right", "bin", _ticket())["stage"] == "queued"
    assert neighbor.record("sent") and neighbor.record("done")
    assert routes.get_driver("right") is neighbor
    with pytest.raises(RuntimeError):
        routes.replace_driver(handoff, _sorter())
    assert routes.get_driver("left") is old and old.is_connected
    if not sent:
        assert old.record("sent")
    assert not routes.handoff_ready(handoff)
    assert old.record("done") and routes.handoff_ready(handoff)
    assert receipt.terminal["ticket"] == "abc" and receipt.terminal["stage"] == "done"
    assert not old.record("done")
    assert [event["stage"] for event in old.operation_snapshot(0)[0]["events"]] == ["queued", "sent", "done"]


def test_observer_before_admit_blocks_handoff_until_exit(routes):
    old = routes.get_driver("left")
    with old.observe_operation("bin", _ticket()) as receipt:
        assert receipt.prior is None
        handoff = routes.begin_handoff("left")
        assert not routes.handoff_ready(handoff)
        assert not receipt.accepted and receipt.terminal is None
    assert routes.handoff_ready(handoff)


def test_unknown_is_not_permission_to_replace_even_after_disconnect(routes):
    old = routes.get_driver("left")
    with old.observe_operation("bin", _ticket()) as receipt:
        assert old.call("bin", _ticket())["stage"] == "queued"
    assert old.record("sent")
    handoff = routes.begin_handoff("left")
    assert old.record("unknown", "ack.lost")
    assert receipt.terminal["stage"] == "unknown"
    routes.disconnect("left")
    assert not routes.handoff_ready(handoff)
    with pytest.raises(RuntimeError):
        routes.replace_driver(handoff, _sorter())
    assert routes.get_driver("left") is old and not _open(old, "a2", "t2")


def test_only_disconnected_writer_can_be_replaced_and_finish_requires_link(routes):
    old = routes.get_driver("left")
    handoff = routes.begin_handoff("left")
    assert routes.handoff_ready(handoff)
    with pytest.raises(RuntimeError):
        routes.replace_driver(handoff, _sorter())
    assert old.is_connected and routes.get_driver("left") is old
    routes.disconnect("left")
    new = routes.replace_driver(handoff, _sorter())
    assert new is not old and not new.is_connected
    with pytest.raises(RuntimeError):
        routes.finish_handoff(handoff)
    assert not _open(new, "a2", "t2")


def test_generation_fences_stale_writer_and_preserves_window_cursor(routes):
    old = routes.get_driver("left")
    with old.observe_operation("bin", _ticket()) as receipt:
        assert old.call("bin", _ticket())["stage"] == "queued"
    assert old.record("sent")
    before = old.operation_snapshot(time.time())
    cursor = WindowCursor()
    epoch = before[0]["epoch"]
    events, gap = cursor.read(before, time.time(), epoch)
    assert not gap and [event["stage"] for event in events] == ["queued", "sent"]
    handoff = routes.begin_handoff("left")
    assert old.record("done") and routes.handoff_ready(handoff)
    terminal = receipt.terminal.copy()
    routes.disconnect("left")
    new = routes.replace_driver(handoff, _sorter())
    assert new.entry.params == {"mode": 2} and old.entry.params == {"mode": 1}
    assert new.operations.lock is old.operations.lock
    assert old.pending.revoked.is_set()
    assert new.connect()
    assert not _open(new, "a2", "t2")
    routes.finish_handoff(handoff)
    assert not _open(old, "a2", "t2")
    assert not _open(new) and not _open(new, "a1", "t2")
    assert _open(new, "a2", "t2")
    old.close_operations("late.callback")
    assert old.call("bin", _ticket("next", "t2"))["stage"] == "refused"
    assert new.call("bin", _ticket("late", "t1"))["stage"] == "refused"
    assert not old.record("done") and receipt.terminal == terminal
    with new.observe_operation("bin", _ticket("next", "t2")) as second:
        assert second is not receipt
        assert new.call("bin", _ticket("next", "t2"))["stage"] == "queued"
    assert new.record("sent") and new.record("done")
    assert second.terminal["ticket"] == "next" and receipt.terminal == terminal
    events, gap = cursor.read(new.operation_snapshot(time.time()), time.time(), epoch)
    assert not gap
    assert [(e["seq"], e["ticket"], e["stage"], e["run_token"]) for e in events] == [
        (3, "abc", "done", "t1"),
        (4, "next", "queued", "t2"),
        (5, "next", "sent", "t2"),
        (6, "next", "done", "t2"),
    ]
    with pytest.raises(RuntimeError):
        routes.replace_driver(handoff, _sorter(mode=3))
    assert routes.get_driver("left") is new


def test_ticket_relabelled_with_new_token_cannot_execute_twice(routes):
    old = routes.get_driver("left")
    assert old.call("bin", _ticket())["stage"] == "queued"
    assert old.record("sent") and old.record("done")
    handoff = routes.begin_handoff("left")
    assert routes.handoff_ready(handoff)
    routes.disconnect("left")
    new = routes.replace_driver(handoff, _sorter())
    assert new.connect()
    routes.finish_handoff(handoff)
    assert _open(new, "a2", "t2")
    assert new.call("bin", _ticket(token="t2"))["stage"] == "unknown"
    assert new.pending is None
    assert not _open(new, "a3", "t3")


def _install_robot_client(mgr):
    client = _FakeClient()
    client.supports_revocation = True
    client._admission_local = threading.local()
    client._stop_fence = threading.Event()
    client.admitted = RobotClientV2.admitted.__get__(client)
    mgr.set_driver_options("robot", "delta_v2", transport=_FakeTransport(), client_factory=lambda _t, _c: client)
    return client


def test_v2_drains_original_fifo_once_and_retains_ordered_key_boundary(routes):
    raw = dict(
        id="rv2",
        kind="robot",
        name="rv2",
        protocol="delta_v2",
        params={"on_connect": {"servo": True}, "servo_off_running": "warning"},
        origin="recipe:picker",
    )
    first = _install_robot_client(routes)
    routes.upsert(raw)
    assert routes.connect("rv2")
    old = routes.get_driver("rv2")
    old.desired_connected = True
    assert _open(old)
    receipts = []
    for n in (3, 5):
        with old.observe_operation("enqueue_job", _job(n)) as receipt:
            assert old.call("enqueue_job", _job(n))["stage"] == "queued"
            receipts.append(receipt)
    handoff = routes.begin_handoff("rv2")
    assert not routes.handoff_ready(handoff)
    assert old.call("enqueue_job", _job(6))["stage"] == "refused"
    old.tick(None)
    assert not routes.handoff_ready(handoff)
    old.tick(None)
    assert routes.handoff_ready(handoff)
    assert [row[1] for row in first.cvt] == [303.0, 305.0]
    assert [r.terminal["job_id"] for r in receipts] == [_job(3)["job_id"], _job(5)["job_id"]]
    assert all(r.terminal["stage"] == "done" for r in receipts)
    old.desired_connected = False
    routes.disconnect("rv2")
    second = _install_robot_client(routes)
    new = routes.replace_driver(handoff, dict(raw, params=dict(raw["params"], servo_off_running="stop")))
    assert new.connect()
    new.desired_connected = True
    routes.finish_handoff(handoff)
    assert _open(new, "a2", "t2")
    old.close_operations("late.shutdown")
    assert new.call("enqueue_job", dict(_job(4), run_token="t2"))["stage"] == "unknown"
    new.tick(None)
    assert not second.cvt and len(first.cvt) == 2
