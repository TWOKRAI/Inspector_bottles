"""Purpose: R2-A1d. Exercise both ends of a bounded queue and stale keyed work through the V2 driver."""

from __future__ import annotations

import threading
import time

import pytest
from Services.robot_comm.core.client_v2 import RobotClientV2

from Services.device_hub.tests.test_robot_driver_v2 import _E_BUSY, _fake_driver, _Rec, driver_scope  # noqa: F401
from Services.robot_comm.errors import RobotNak

__all__ = []


def _pose(n):
    return {"x_mm": 300.0 + n, "y_mm": -250.0, "place_x": 450.0, "place_y": -300.0}


@pytest.mark.parametrize("busy", [False, True])
def test_capacity_two_four_jobs_and_full_requeue(busy):
    driver, client, _ = _fake_driver(_Rec(), job_queue_maxlen=2)
    original = client.cvt_job

    def put(n):
        assert driver.call("enqueue_job", _pose(n))["status"] == "ok"

    def refill(*args):
        client.cvt_job = original
        put(3)
        put(4)
        raise RobotNak(_E_BUSY, None, "busy", None, ())

    put(1)
    put(2)
    if busy:
        client.cvt_job = refill
        driver.tick(None)
    else:
        put(3)
        put(4)
    for _ in range(2):
        driver.tick(None)
    assert [call[1] for call in client.cvt] == ([301.0, 303.0] if busy else [303.0, 304.0])


@pytest.mark.parametrize("token", ["old-run", None])
def test_no_admission_never_reaches_motion(token):
    driver, client, _ = _fake_driver(_Rec())
    args = dict(_pose(1), job_id="ab12" * 8 + "-1")
    if token:
        args["run_token"] = token
    result = driver.call("enqueue_job", args)
    driver.tick(None)
    assert not client.cvt, (result, client.cvt)
    assert result["status"] == "error"


_OWNER = "ab12" * 8


def _armed(**kwargs):
    driver, client, _ = _fake_driver(_Rec(), **kwargs)
    client.supports_revocation = True
    client._admission_local = threading.local()
    client._stop_fence = threading.Event()
    client.admitted = RobotClientV2.admitted.__get__(client)
    assert driver.open_operations(_OWNER, "a1", "t1", time.monotonic() + 10)
    return driver, client


def _job(n):
    return dict(_pose(n), char="М", slot=n - 1, job_id=f"{_OWNER}-{n}", run_token="t1", e_capture=0)


def _events(driver):
    return [(e["job_id"].split("-")[-1], e["stage"]) for e in driver.operation_snapshot(time.time())[0]["events"]]


@pytest.mark.parametrize("defect", ["out_of_order", "conflict", "expired_history"])
def test_unprovable_replay_revokes_current_run(defect):
    driver, client = _armed()
    if defect == "expired_history":
        for n in range(1, 67):
            assert driver.call("enqueue_job", _job(n))["stage"] == "queued"
            driver.tick(None)
        assert len(client.cvt) == 66
    else:
        assert driver.call("enqueue_job", _job(2))["stage"] == "queued"
    replay = dict(_job(2), x_mm=320.0) if defect == "conflict" else _job(1)
    reply = driver.call("enqueue_job", replay)
    assert reply["stage"] == "unknown" and reply["job_id"] == replay["job_id"]
    assert not driver.open_operations(_OWNER, "a1", "t1", time.monotonic() + 10)
    assert driver.call("enqueue_job", _job(67))["stage"] == "refused"
    driver.tick(None)
    assert len(client.cvt) == (66 if defect == "expired_history" else 0)
    assert driver.operations_quiescent()


@pytest.mark.parametrize("busy", [False, True])
def test_keyed_fifo_identifies_evicted_end_and_no_replay(busy):
    driver, client = _armed(job_queue_maxlen=2)
    original = client.cvt_job

    def put(n):
        reply = driver.call("enqueue_job", _job(n))
        assert reply["stage"] == "queued" and reply["job_id"] == _job(n)["job_id"], reply

    def refill(*args):
        client.cvt_job = original
        put(3)
        put(4)
        raise RobotNak(_E_BUSY, None, "busy", None, ())

    put(1)
    put(2)
    if busy:
        client.cvt_job = refill
        driver.tick(None)
    else:
        put(3)
        put(4)
    for _ in range(2):
        driver.tick(None)
    assert [call[1] for call in client.cvt] == ([301.0, 303.0] if busy else [303.0, 304.0])
    events = _events(driver)
    assert [k for k, s in events if s == "cancelled"] == (["2", "4"] if busy else ["1", "2"])
    assert [k for k, s in events if s == "done"] == (["1", "3"] if busy else ["3", "4"])
    assert driver.call("enqueue_job", _job(3))["duplicate"]
    driver.tick(None)
    assert len(client.cvt) == 2 and not driver.operation_snapshot(time.time())[0]["active"]


@pytest.mark.parametrize("stop", ["busy", "waiting", "queued"])
def test_stop_revokes_queue_and_cannot_reopen_same_token(stop):
    driver, client = _armed()

    def halt():
        assert driver.call("stop", {"level": "SOFT"})["echo"] is True

    def busy(*args):
        halt()
        raise RobotNak(_E_BUSY, None, "busy", None, ())

    def waiting(_poll):
        assert _events(driver)[-1] == ("1", "sent")
        halt()
        raise RuntimeError("no DONE")

    driver.call("enqueue_job", _job(1))
    if stop == "busy":
        client.cvt_job = busy
    elif stop == "waiting":
        client.wait = waiting
    else:
        halt()
    driver.tick(None)
    assert _events(driver)[-1] == ("1", "unknown" if stop == "waiting" else "cancelled")
    assert not driver.open_operations(_OWNER, "a1", "t1", time.monotonic() + 10)
    assert driver.call("enqueue_job", _job(2))["stage"] == "refused"
    assert not driver.operation_snapshot(time.time())[0]["active"]


@pytest.mark.parametrize("fail", [False, True])
def test_return_has_own_terminal_after_program(fail):
    driver, client = _armed()
    entered = threading.Event()
    release = threading.Event()

    def run():
        assert client._admission_local.guards[-1] is driver.operations.revoked
        entered.set()
        assert release.wait(2)
        if fail:
            raise OSError("interrupted")

    client.run = run
    assert driver.call("return_job", _job(1))["stage"] == "queued"
    try:
        driver.tick(None)
        assert entered.wait(1), _events(driver)
        assert _events(driver) == [("1", "queued"), ("1", "sent")]
    finally:
        release.set()
    deadline = time.monotonic() + 1
    while driver.operation_snapshot(time.time())[0]["active"] and time.monotonic() < deadline:
        time.sleep(0.005)
    assert _events(driver)[-1] == ("1", "unknown" if fail else "done")


def test_keyed_return_preserves_queue_length_and_refusal_message():
    driver, _ = _armed()
    refused = driver.call("return_job", dict(_job(1), run_token="retired"))
    assert refused["stage"] == "refused" and refused["reason_code"] and refused["message"]
    for n in (1, 2):
        queued = driver.call("return_job", _job(n))
        assert queued["stage"] == "queued"
        assert queued["position"] == queued["queue_len"] == queued["return_queue_len"] == n


def test_link_loss_during_return_revokes_before_next_write_and_cancels_queue():
    from types import SimpleNamespace

    driver, client = _armed()
    entered, release, attempted = threading.Event(), threading.Event(), threading.Event()
    writes = []

    def write(ops, **kwargs):
        writes.extend(ops)
        return True

    def run():
        entered.set()
        assert release.wait(2)
        try:
            RobotClientV2._wr_admitted(client, [("w", 123, 1)])
        finally:
            attempted.set()

    def lost():
        raise OSError("HB link failure")

    client._t = SimpleNamespace(transaction=write)
    client.admission = RobotClientV2.admission.__get__(client)
    client.run = run
    assert driver.call("return_job", _job(1))["stage"] == "queued"
    assert driver.call("enqueue_job", _job(2))["stage"] == "queued"
    try:
        driver.tick(None)
        assert entered.wait(1)
        client.kick_heartbeat = lost
        driver.tick(None)
        assert not driver.is_connected
        snapshot = driver.operation_snapshot(time.time())[0]
    finally:
        release.set()
    assert attempted.wait(1)
    assert not writes
    assert not snapshot["accepting"]
    assert [(e["job_id"], e["stage"]) for e in snapshot["active"]] == [(_job(1)["job_id"], "sent")]
    deadline = time.monotonic() + 1
    while driver.operation_snapshot(time.time())[0]["active"] and time.monotonic() < deadline:
        time.sleep(0.005)
    assert _events(driver) == [
        ("1", "queued"),
        ("2", "queued"),
        ("1", "sent"),
        ("2", "cancelled"),
        ("1", "unknown"),
    ]


@pytest.mark.parametrize(
    ("where", "case", "stage"),
    [
        ("cvt", "session", "cancelled"),
        ("cvt", "nak", "refused"),
        ("cvt", "lost_ack", "unknown"),
        ("cvt", "link", "unknown"),
        ("cvt", "bad_reply", "unknown"),
        ("done", "session", "unknown"),
        ("done", "lost_done", "unknown"),
        ("done", "aborted", "unknown"),
        ("done", "error", "unknown"),
        ("done", "link", "unknown"),
    ],
)
def test_session_nak_timeout_abort_matrix(where, case, stage):
    from Services.robot_comm.core.client_v2 import SessionChanged
    from Services.robot_comm.errors import RobotAborted, RobotCommandError, RobotNak, RobotTimeout

    driver, client = _armed()
    error = {
        "session": SessionChanged("link changed"),
        "nak": RobotNak(999, None, "rejected", None, ()),
        "lost_ack": RobotTimeout("response"),
        "lost_done": RobotTimeout("done", 1),
        "link": OSError("link"),
        "bad_reply": ValueError("invalid after entry"),
        "aborted": RobotAborted(1, None, "aborted"),
        "error": RobotCommandError(1, None, "fault"),
    }[case]

    def lost(_poll):
        raise error

    if where == "cvt":
        client.cvt_raises.append(error)
    else:
        client.wait = lost
    assert driver.call("enqueue_job", _job(1))["stage"] == "queued"
    driver.tick(None)
    expected = [("1", "queued")]
    if where == "done":
        expected.append(("1", "sent"))
    expected.append(("1", stage))
    assert _events(driver) == expected
    if stage == "unknown":
        assert driver.operations_quiescent()
        assert driver.call("enqueue_job", _job(2))["stage"] == "refused"
    driver.tick(None)
    assert len(client.cvt) == 1
    assert _events(driver) == expected


def test_direct_disconnect_revokes_job_before_stop_echo():
    from Services.robot_comm.tests.test_client_v2_chunks import Rig, CMD_SEQ, STOP_REQ

    driver, client = _armed()
    rig = Rig()
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_write = rig.transport.transaction
    writes = []

    def delayed(session, *, revoked=None):
        if revoked is not None:
            entered.set()
            assert release.wait(3)
        return rig.client.admitted(session, revoked=revoked)

    def write(ops, **kwargs):
        writes.extend(addr for _, addr, _ in ops)
        return real_write(ops)

    def echo(value, level, *, deadline):
        result = rig.client.await_stop_echo(value, level, deadline=rig.now + 1)
        release.set()
        assert finished.wait(2)
        return result

    def tick():
        try:
            driver.tick(None)
        finally:
            finished.set()

    rig.transport.supports_revocation = True
    rig.transport.transaction = write
    client.admitted = delayed
    client.cvt_job = rig.client.cvt_job
    client.issue_stop = rig.client.issue_stop
    client.await_stop_echo = echo
    assert driver.call("enqueue_job", _job(1))["stage"] == "queued"
    thread = threading.Thread(target=tick, daemon=True)
    thread.start()
    try:
        assert entered.wait(1)
        driver.disconnect()
        assert release.is_set()
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive()
    assert STOP_REQ in writes
    assert CMD_SEQ not in writes, (writes, _events(driver))
    assert _events(driver) == [("1", "queued"), ("1", "cancelled")]


def test_program_abort_revokes_captured_return_before_run_chunks():
    from Services.robot_comm.tests.test_client_v2_chunks import Rig, STOP_REQ

    driver, client = _armed()
    rig = Rig()
    entered, release = threading.Event(), threading.Event()
    real_write = rig.transport.transaction
    writes = []

    def delayed(session, *, revoked=None):
        if revoked is not None:
            entered.set()
            assert release.wait(3)
        return rig.client.admitted(session, revoked=revoked)

    def write(ops, **kwargs):
        writes.extend((addr, value) for _, addr, value in ops)
        return real_write(ops)

    rig.transport.supports_revocation = True
    rig.transport.transaction = write
    client.admitted = delayed
    client.run_chunks = rig.client.run_chunks
    client.issue_stop = rig.client.issue_stop
    assert driver.call("return_job", _job(1))["stage"] == "queued"
    try:
        driver.tick(None)
        assert entered.wait(1)
        assert driver.call("program_abort", {})["stopped"] is True
        value = writes[0][1]
        rig.client.await_stop_echo(value, 1, deadline=rig.now + 1)
    finally:
        release.set()
    deadline = time.monotonic() + 2
    while driver.operation_snapshot(time.time())[0]["active"] and time.monotonic() < deadline:
        time.sleep(0.005)
    assert [addr for addr, _ in writes] == [STOP_REQ], (writes, _events(driver))
    assert _events(driver) == [("1", "queued"), ("1", "sent"), ("1", "unknown")]


@pytest.mark.parametrize("how", ["park", "park_failure", "disconnect", "stop", "servo_off", "shutdown"])
def test_each_clear_terminates_each_key(how):
    driver, client = _armed(job_queue_maxlen=2)
    for n, op in enumerate(("enqueue_job", "return_job", "enqueue_job", "return_job"), 1):
        assert driver.call(op, _job(n))["stage"] == "queued"
    if how in ("park", "park_failure"):
        accepted = driver.call("park", {})
        assert accepted["accepted"]
        assert driver.state.park_end(accepted["seq"], ok=how == "park") == (True, 2, 2)
    elif how == "disconnect":
        driver.request_disconnect()
        driver.disconnect()
    elif how == "stop":
        assert driver.call("stop", {"level": "HARD"})["echo"] is True
    elif how == "servo_off":
        client.servo = lambda on: None
        assert driver.call("servo", {"on": False})["status"] == "ok"
    else:
        driver.request_stop()
    assert driver.operations_quiescent()
    events = _events(driver)
    for n in range(1, 5):
        assert [s for k, s in events if k == str(n)] == ["queued", "cancelled"]
    assert not client.cvt
