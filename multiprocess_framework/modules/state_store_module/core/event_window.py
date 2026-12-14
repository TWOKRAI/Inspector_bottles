"""Purpose: Bounded snapshots for StateStore leaves. The producer owns synchronization."""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any

from .freshness import classify, stamp
from .value_copy import copy_value

__all__ = ["EventWindow", "WindowCursor"]


class EventWindow:
    """Single writer. No I/O, timers or consumer registrations."""

    def __init__(self, limit: int = 64) -> None:
        if type(limit) is not int or limit <= 0:
            raise ValueError("positive window limit required")
        self.epoch = uuid.uuid4().hex
        self._events: deque[dict] = deque(maxlen=limit)
        self._last = 0
        self._rev = 0

    def append(self, event: dict) -> int:
        record = copy_value(event)
        self._last += 1
        record["seq"] = self._last
        self._events.append(record)
        return self._last

    def snapshot(self, now: float, *, tick_sec: float = 0.2, **fields: Any) -> list[dict]:
        """Fresh copy for a single set(). A pulse does not create an event."""
        self._rev += 1
        return [
            dict(
                copy_value(fields),
                epoch=self.epoch,
                rev=self._rev,
                _fresh=stamp(self._rev, now, self.epoch, tick_sec),
                first=self._last - len(self._events) + 1,
                last=self._last,
                events=copy_value(list(self._events)),
            )
        ]


@dataclass(slots=True)
class WindowCursor:
    """One cursor per source and reader. Changing epoch requires an explicit new cursor."""

    epoch: str = ""
    rev: int = 0
    last: int = 0

    def read(self, value: object, now: float, expected_epoch: str) -> tuple[list[dict], bool]:
        if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
            raise ValueError("expected one snapshot")
        snap = value[0]
        epoch, rev, fresh = (snap.get(k) for k in ("epoch", "rev", "_fresh"))
        if not isinstance(epoch, str) or not epoch or epoch != expected_epoch or self.epoch not in ("", epoch):
            raise ValueError("publisher changed")
        if (
            type(rev) is not int
            or rev < 1
            or classify(snap, now, epoch) != "fresh"
            or not isinstance(fresh, dict)
            or type(fresh.get("seq")) is not int
            or fresh["seq"] != rev
            or fresh["src_ts"] > now
        ):
            raise ValueError("invalid or stale publication")
        first, last, events = (snap.get(k) for k in ("first", "last", "events"))
        if (
            type(first) is not int
            or first < 1
            or type(last) is not int
            or not isinstance(events, list)
            or last != first + len(events) - 1
            or any(
                not isinstance(e, dict) or type(e.get("seq")) is not int or e["seq"] != i
                for i, e in enumerate(events, first)
            )
        ):
            raise ValueError("broken event window")
        if rev <= self.rev:
            return [], False
        if last < self.last:
            raise ValueError("sequence regressed")
        gap = first > self.last + 1
        records = copy_value(events[max(0, self.last + 1 - first) :])
        self.epoch, self.rev, self.last = epoch, rev, last
        return records, gap
