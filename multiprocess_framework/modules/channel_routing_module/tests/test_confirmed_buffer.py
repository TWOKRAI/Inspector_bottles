"""The contract is independent of journal, cameras, and process manager."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from multiprocess_framework.modules.channel_routing_module.buffers import ConfirmedBuffer


def test_frozen_records_inflight_bytes_and_pressure():
    entered, release = threading.Event(), threading.Event()
    seen = []

    def store(record):
        entered.set()
        assert release.wait(2)
        seen.append(record)
        return True

    buf = ConfirmedBuffer(store, capacity=4, byte_limit=9)
    try:
        record = [0]
        assert buf.submit("a", record)
        record[0] = 77
        assert entered.wait(1)
        assert buf.submit("b", [1])
        assert buf.submit("c", [2])
        status = buf.snapshot()
        assert status["pressure"] and status["bytes"] == 9
        assert status["pending_keys"] == ("a", "b", "c")
        assert not buf.flush(0.01)
        assert not buf.submit("d", [3])
        assert buf.error == "buffer_full"
    finally:
        release.set()
        assert not buf.close()
    assert seen == [[0], [1], [2]]
    assert buf.snapshot()["confirmed"] == 3


@pytest.mark.parametrize("reply", [False, None, 1, RuntimeError("full")])
def test_failure_never_repairs_prefix(reply):
    release = threading.Event()

    def commit(record):
        assert release.wait(2)
        if record == 2:
            if isinstance(reply, Exception):
                raise reply
            return reply
        return True

    buf = ConfirmedBuffer(commit)
    try:
        for i in range(1, 4):
            assert buf.submit(i, i)
    finally:
        release.set()
        assert not buf.close()
    status = buf.snapshot()
    assert status["confirmed"] == 1
    assert status["error"] == "commit_refused"
    assert status["pending_keys"] == (2,)
    assert not buf.submit(4, 4)


def test_late_commit_and_close_timeout():
    blocked, release = threading.Event(), threading.Event()

    def hold(record):
        blocked.set()
        return release.wait(2)

    buf = ConfirmedBuffer(hold, deadline_s=0.02)
    try:
        assert buf.submit(1, "first")
        assert blocked.wait(1)
        time.sleep(0.03)
        assert buf.error == "commit_timeout"
        assert not buf.close(0.01)
    finally:
        release.set()
    assert not buf.flush(1)
    assert buf.snapshot()["confirmed"] == 0


def test_concurrent_producers_binary_codec_and_shutdown():
    seen = []

    def store(blob):
        seen.append(blob)
        return True

    buf = ConfirmedBuffer(store, capacity=512, encode=bytes, decode=bytes)
    with ThreadPoolExecutor(4) as pool:
        assert all(pool.map(lambda i: buf.submit(i, bytes([i])), range(256)))
    assert buf.flush() and buf.close() and buf.close()
    assert sorted(seen) == [bytes([i]) for i in range(256)]
    assert buf.snapshot()["confirmed"] == 256
    assert not buf.submit(300, b"closed")


def test_writer_start_failure_does_not_send_rejected_record(monkeypatch):
    received = []

    def refuse(_):
        raise RuntimeError("unavailable")

    buf = ConfirmedBuffer(received.append)
    monkeypatch.setattr(threading.Thread, "start", refuse)
    assert not buf.submit(1, "never")
    assert buf.error == "writer_unavailable"
    assert not buf.close()
    assert not received


def test_close_timeout_prevents_late_ack():
    entered, release, exited = threading.Event(), threading.Event(), threading.Event()

    def store(_):
        entered.set()
        release.wait(2)
        exited.set()
        return True

    buf = ConfirmedBuffer(store)
    try:
        assert buf.submit("receipt", {})
        assert entered.wait(1)
        assert not buf.close(0.01)
    finally:
        release.set()
    assert exited.wait(1)
    buf._worker.flush(1)
    assert buf.snapshot()["pending_keys"] == ("receipt",)
    assert buf.snapshot()["confirmed"] == 0


def test_reentrant_flush_cannot_reorder():
    ordered = []

    def store(payload):
        assert not buf.flush(1)
        ordered.append(payload)
        return True

    buf = ConfirmedBuffer(store)
    for i in range(3):
        assert buf.submit(i, i)
    assert buf.close()
    assert ordered == [0, 1, 2]


def test_flush_observes_deadline_and_never_starts_an_expired_record():
    release, entered = threading.Event(), threading.Event()
    seen = []

    def store(payload):
        seen.append(payload)
        entered.set()
        return release.wait(2)

    buf = ConfirmedBuffer(store, deadline_s=0.1)
    try:
        assert buf.submit(1, "first")
        assert entered.wait(1)
        assert buf.submit(2, "second")
        start = time.monotonic()
        assert not buf.flush(1)
        assert time.monotonic() - start < 0.6
        time.sleep(0.03)
    finally:
        release.set()
        assert not buf.close()
    assert seen == ["first"]
    assert buf.snapshot()["pending_keys"] == (1, 2)
