"""Purpose: Order the real V2 client's writes against STOP on an in-memory simulator."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from Services.modbus.core.config import ModbusConfig
from Services.modbus.core.device import ModbusDevice
from Services.robot_comm.core.client_v2 import SessionChanged, StopResult
from Services.robot_comm.errors import RobotAborted, RobotNak
from Services.robot_comm.tests.test_client_v2_chunks import HARD, PARAMS, SC_BASE, HALF, STOP_REQ, Rig, circle

__all__ = []


@pytest.mark.parametrize(
    ("operation", "cut"),
    [(op, cut) for op in ("cmd", "return") for cut in ("before_entry", "before_transaction", "after_write")]
    + [
        ("return", "second_upload"),
        ("cmd", "before_generation"),
        ("cmd", "failed_stop"),
        ("cmd", "waiting_on_lock"),
        ("return", "waiting_on_lock"),
    ],
)
def test_same_session_stop_order(operation, cut, monkeypatch):
    rig = Rig()
    transport = rig.transport
    writes = []

    def write(address, values):
        if address == STOP_REQ and cut == "failed_stop":
            raise OSError("STOP failed")
        writes.append("stop" if address == STOP_REQ else "work")
        rig.core.write(address, values)

    memory = SimpleNamespace(write_register=lambda a, v: write(a, [v]), write_registers=write)
    device = ModbusDevice(ModbusConfig(), client=memory)
    monkeypatch.setattr(transport, "session", device.session, raising=False)
    monkeypatch.setattr(transport, "supports_revocation", True, raising=False)
    waiting, release = threading.Event(), threading.Event()
    done = threading.Event()
    errors = []

    if cut == "waiting_on_lock":
        lock = device._lock

        class ObservedLock:
            def __enter__(self):
                waiting.set()
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()

        monkeypatch.setattr(device, "_lock", ObservedLock())
        lock.acquire()

    def barrier():
        waiting.set()
        assert release.wait(5), "stop path blocked behind admitted work"

    def transaction(ops, *, expected_session=None, **kwargs):
        stop = ops[0][1] == STOP_REQ
        if not stop:
            assert expected_session == transport.session
            if cut == "second_upload" and ops[0][1] == SC_BASE + HALF * 6 and not waiting.is_set():
                barrier()
            if cut in ("before_transaction", "before_generation", "failed_stop") and not waiting.is_set():
                barrier()
        ok = device.transaction(ops, expected_session=expected_session, **kwargs)
        if stop and cut == "before_generation":
            # STOP is on the wire, but _issue_stop_locked hasn't incremented
            # the generation yet. The obsolete writer must not take _stop_lock.
            release.set()
            assert done.wait(3)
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
        finally:
            done.set()

    worker = threading.Thread(target=perform, daemon=True)
    worker.start()
    try:
        assert waiting.wait(3), errors
        if cut == "failed_stop":
            with pytest.raises(OSError):
                rig.client.stop(HARD)
        else:
            assert rig.client.stop(HARD) == StopResult.ACKED
    finally:
        release.set()
        if cut == "waiting_on_lock":
            lock.release()
        worker.join(5)
    assert not worker.is_alive()
    assert not errors
    if cut == "failed_stop":
        assert not writes
        return
    assert "stop" in writes
    if cut == "after_write":
        assert writes[0] == "work"
    assert "work" not in writes[writes.index("stop") + 1 :], writes


def test_revoked_work_without_link_counter_and_fresh_call(monkeypatch):
    rig = Rig()
    stop = threading.Event()
    with pytest.raises(SessionChanged, match="cannot check admission"):
        with rig.client.admitted(None, revoked=stop):
            pytest.fail("unprotected transport admitted")

    monkeypatch.setattr(rig.transport, "supports_revocation", True, raising=False)
    calls = []

    def transaction(ops, **kwargs):
        calls.append(kwargs["revoked"])
        return True

    monkeypatch.setattr(rig.transport, "transaction", transaction)
    stop.set()
    with rig.client.admitted(None, revoked=stop), pytest.raises(RobotAborted):
        rig.client._wr_admitted([("w", 1, 0)])
    fresh = threading.Event()
    with rig.client.admitted(None, revoked=fresh):
        rig.client._wr_admitted([("w", 1, 0)])
    assert len(calls) == 1 and fresh in calls[0]
