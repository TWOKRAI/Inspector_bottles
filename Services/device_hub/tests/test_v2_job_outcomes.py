"""R2-A1d. Exercise both ends of a bounded queue and stale keyed work through the V2 driver."""

from __future__ import annotations

import pytest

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
