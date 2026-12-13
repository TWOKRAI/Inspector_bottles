"""Order the real V2 client's writes against STOP on an in-memory simulator."""

from __future__ import annotations

import threading

import pytest

from Services.robot_comm.core.client_v2 import StopResult
from Services.robot_comm.errors import RobotAborted, RobotNak
from Services.robot_comm.tests.test_client_v2_chunks import HARD, PARAMS, SC_BASE, HALF, STOP_REQ, Rig, circle

__all__ = []


@pytest.mark.parametrize(
    ("operation", "cut"),
    [(op, cut) for op in ("cmd", "return") for cut in ("before_entry", "before_transaction", "after_write")]
    + [("return", "second_upload")],
)
def test_same_session_stop_order(operation, cut, monkeypatch):
    rig = Rig()
    transport = rig.transport
    monkeypatch.setattr(transport, "session", 7, raising=False)
    original = transport.transaction
    writes = []
    waiting, release = threading.Event(), threading.Event()
    errors = []

    def barrier():
        waiting.set()
        assert release.wait(5), "stop path blocked behind admitted work"

    def transaction(ops, *, expected_session=None):
        stop = ops[0][1] == STOP_REQ
        if not stop:
            assert expected_session == transport.session
            if cut == "second_upload" and ops[0][1] == SC_BASE + HALF * 6 and not waiting.is_set():
                barrier()
            if cut == "before_transaction" and not waiting.is_set():
                barrier()
        ok = original(ops)
        if ok:
            writes.append("stop" if stop else "work")
        if not stop and cut == "after_write" and not waiting.is_set():
            barrier()
        return ok

    monkeypatch.setattr(transport, "transaction", transaction)

    def perform():
        try:
            with rig.client.admitted(transport.session):
                if cut == "before_entry":
                    barrier()
                if operation == "cmd":
                    rig.client.cvt_job(0, 300, 0, -50, 0, 0, 0, 0, 0)
                else:
                    rig.client.run_chunks(circle(30 if cut == "second_upload" else 3), params=PARAMS)
        except (RobotAborted, RobotNak):
            # Neither a NAK nor a compensating STOP can undo a late write.
            pass
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=perform, daemon=True)
    worker.start()
    try:
        assert waiting.wait(3), errors
        assert rig.client.stop(HARD) == StopResult.ACKED
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert not errors
    assert "stop" in writes
    if cut == "after_write":
        assert writes[0] == "work"
    assert "work" not in writes[writes.index("stop") + 1 :], writes
