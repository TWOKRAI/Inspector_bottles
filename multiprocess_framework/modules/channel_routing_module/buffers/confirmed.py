"""Bounded FIFO with an explicit commit boundary, independent of any storage."""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable, Hashable
from typing import Any

from ..observability.batch_drain import BatchDrainWorker
from ..observability.bounded_channel import DROP_NEWEST


def _encode(record: Any) -> bytes:
    return json.dumps(record, ensure_ascii=False, allow_nan=False).encode()


class ConfirmedBuffer:
    """One ordered writer, concurrent submissions. A successful submit is admission only.

    The sink must return literal True after committing. Never retry an ambiguous
    write automatically. A fault seals intake and freezes the confirmed prefix.
    In-flight records count towards both limits. Keys must be immutable small IDs.
    The default codec snapshots JSON values. Supply a bytes codec for other data.
    """

    def __init__(
        self,
        commit: Callable[[Any], bool],
        *,
        name: str = "confirmed",
        capacity: int = 64,
        byte_limit: int = 256 * 1024,
        deadline_s: float = 2.0,
        encode: Callable[[Any], bytes] = _encode,
        decode: Callable[[bytes], Any] = json.loads,
    ) -> None:
        if type(capacity) is not int or capacity < 1 or type(byte_limit) is not int or byte_limit < 1:
            raise ValueError("capacity and byte_limit must be positive integers")
        if not math.isfinite(deadline_s) or deadline_s <= 0:
            raise ValueError("deadline_s must be finite and positive")
        self._commit = commit
        self._encode, self._decode = encode, decode
        self._capacity, self._limit, self._deadline = capacity, byte_limit, deadline_s
        self._lock = threading.Condition(threading.Lock())
        self._abandoned = False
        self._writer_id = None
        self._pending: dict[Hashable, tuple[float, int, int]] = {}
        self._bytes = self._peak = self._submitted = self._confirmed = self._refused = 0
        self._max_ms = 0.0
        self._error = ""
        self._closed = False
        self._worker = BatchDrainWorker(
            self._deliver,
            capacity=capacity,
            name=name,
            counter_name="refused",
            batch_size=1,
            overflow=DROP_NEWEST,
        )

    def _check_age(self, now: float) -> float:
        first = next(iter(self._pending.values()), None)
        age = now - first[0] if first else 0.0
        if age >= self._deadline:
            self._error = self._error or "commit_timeout"
        return age

    @property
    def error(self) -> str:
        with self._lock:
            self._check_age(time.monotonic())
            return self._error

    def submit(self, key: Hashable, record: Any) -> bool:
        """Freeze and enqueue a record. Never wait for the sink or evict another record."""
        packet = self._encode(record)
        if not isinstance(packet, bytes):
            raise TypeError("encode must return bytes")
        with self._lock:
            now = time.monotonic()
            self._check_age(now)
            if self._closed or self._error:
                self._refused += 1
                return False
            if key in self._pending:
                self._error = "duplicate_pending_key"
            elif len(self._pending) >= self._capacity or self._bytes + len(packet) > self._limit:
                self._error = "buffer_full"
            if self._error:
                self._refused += 1
                return False
            result = self._worker.write({"key": key, "packet": packet}, voice=False)
            if result.get("status") != "success" or result.get("thread_failed"):
                self._error = "writer_unavailable"
                self._refused += 1
                return False
            self._submitted += 1
            self._pending[key] = (now, len(packet), self._submitted)
            self._bytes += len(packet)
            self._peak = max(self._peak, len(self._pending))
            return True

    def _deliver(self, items: list[dict]) -> int:
        # BatchDrainWorker calls the sink serially with one record. This lock
        # also fences publication by submit, including an unsuccessful start.
        (item,) = items
        key = item["key"]
        with self._lock:
            if key not in self._pending:
                return 0
            if self._abandoned or time.monotonic() - self._pending[key][0] >= self._deadline:
                self._error = self._error or "commit_timeout"
                self._lock.notify_all()
                return 0
            self._writer_id = threading.get_ident()
        try:
            ok = self._commit(self._decode(item["packet"])) is True
        except Exception:
            ok = False
        with self._lock:
            self._writer_id = None
            self._lock.notify_all()
            if self._abandoned:
                return 0
            now = time.monotonic()
            started, size, ordinal = self._pending[key]
            self._max_ms = max(self._max_ms, (now - started) * 1000)
            if not ok or now - started >= self._deadline:
                self._error = self._error or ("commit_timeout" if ok else "commit_refused")
                # Retain this key as a permanent barrier. Later successes
                # cannot close the hole or hide the unconfirmed prefix.
                return 0
            del self._pending[key]
            self._bytes -= size
            if self._confirmed + 1 == ordinal:
                self._confirmed = ordinal
            return 1

    def snapshot(self) -> dict:
        with self._lock:
            age = self._check_age(time.monotonic())
            return {
                "error": self._error,
                "closed": self._closed,
                "pressure": (
                    len(self._pending) * 4 >= self._capacity * 3
                    or self._bytes * 4 >= self._limit * 3
                    or age >= self._deadline * 0.75
                ),
                "pending_keys": tuple(self._pending),
                "pending": len(self._pending),
                "bytes": self._bytes,
                "peak": self._peak,
                "submitted": self._submitted,
                "confirmed": self._confirmed,
                "refused": self._refused,
                "oldest_ms": round(age * 1000, 3),
                "max_commit_ms": round(self._max_ms, 3),
            }

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait for the prefix accepted on entry, without closing intake."""
        with self._lock:
            if self._writer_id == threading.get_ident():
                return False
            target = self._submitted
            deadline = time.monotonic() + timeout
            while self._confirmed < target and not self._error:
                now = time.monotonic()
                age = self._check_age(now)
                if self._error or now >= deadline:
                    break
                self._lock.wait(min(deadline - now, self._deadline - age))
            return not self._error and self._confirmed >= target

    def close(self, timeout: float = 2.0) -> bool:
        with self._lock:
            if self._writer_id == threading.get_ident():
                raise RuntimeError("writer cannot close its own buffer")
            if self._closed:
                return not self._error and self._confirmed == self._submitted
            self._closed = True
        self._worker.close(timeout)
        with self._lock:
            if self._pending:
                self._abandoned = True
                self._error = self._error or "unconfirmed_on_close"
                self._lock.notify_all()
            return not self._error and self._confirmed == self._submitted
