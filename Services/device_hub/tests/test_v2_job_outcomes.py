"""R2-A1d. Exercise both ends of a bounded queue and stale keyed work through the V2 driver."""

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
    assert driver.open_operations(_OWNER, "a1", "t1", driver._clock() + 10)
    return driver, client


def _job(n):
    return dict(_pose(n), char="М", slot=n - 1, job_id=f"{_OWNER}-{n}", run_token="t1", e_capture=0)


def _events(driver):
    return [(e["job_id"].split("-")[-1], e["stage"]) for e in driver.operation_snapshot(time.time())[0]["events"]]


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
    assert not driver.open_operations(_OWNER, "a1", "t1", driver._clock() + 10)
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
