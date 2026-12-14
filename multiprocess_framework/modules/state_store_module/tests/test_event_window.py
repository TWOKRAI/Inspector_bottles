"""Purpose: Cross-process windows are snapshots, each subscriber has its own cursor."""

from __future__ import annotations

import pytest

__all__ = []


def test_two_publishers_two_readers_and_wrap():
    from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow, WindowCursor

    a, b = EventWindow(limit=2), EventWindow(limit=2)
    slow, fast, other = WindowCursor(), WindowCursor(), WindowCursor()
    empty = a.snapshot(1.0)
    assert empty[0]["events"] == [] and empty[0]["first"] == 1
    assert fast.read(empty, 1.0, a.epoch) == ([], False)
    assert slow.read(empty, 1.0, a.epoch) == ([], False)
    for i in range(3):
        a.append({"n": i, "meta": {"slot": 0}})
        event, gap = fast.read(a.snapshot(1.0), 1.0, a.epoch)
        assert not gap and event[0]["n"] == i
        event[0]["meta"]["slot"] = -1
    b.append({"n": 9})
    block = a.snapshot(1.0)
    events, gap = slow.read(block, 1.0, a.epoch)
    assert gap and [x["n"] for x in events] == [1, 2]
    assert all(x["meta"]["slot"] == 0 for x in events)
    assert other.read(b.snapshot(1.0), 1.0, b.epoch) == ([{"n": 9, "seq": 1}], False)
    assert fast.read(block, 1.0, a.epoch) == ([], False)
    with pytest.raises(ValueError):
        fast.read(block, 1.0, b.epoch)
    with pytest.raises(ValueError):
        fast.read(a.snapshot(2.0), 1.0, a.epoch)
    with pytest.raises(ValueError):
        fast.read(a.snapshot(1.0), 100.0, a.epoch)
    damaged = a.snapshot(1.0)
    damaged[0]["events"][0]["seq"] = 99
    with pytest.raises(ValueError):
        fast.read(damaged, 1.0, a.epoch)


def test_snapshot_isolates_nested_values_and_preserves_aliases():
    from multiprocess_framework.modules.state_store_module.core.tree_store import TreeStore

    leaf = [bytearray(b"abc")]
    value = {"first": leaf, "second": (leaf,), "nested": [{1: leaf}]}
    value["loop"] = value
    store = TreeStore()
    delta = store.set("sample", value)
    leaf[0].clear()
    delta.new_value["first"][0].clear()
    result = store.get("sample")
    assert result["loop"] is result
    assert result["first"] is result["second"][0] is result["nested"][0][1]
    assert result["first"] == [bytearray(b"abc")]
    result["first"].clear()
    assert store.get("sample")["first"] == [bytearray(b"abc")]
