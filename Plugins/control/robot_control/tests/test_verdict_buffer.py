"""An admitted decision is different from a durably confirmed inspection."""

import threading
from types import SimpleNamespace

import pytest

from multiprocess_framework.modules.process_module.generic.inspection_progress import InspectionProgress

from .test_t47d4_marker_policy import _plugin


def item(source, seq, *, reject=True):
    return {"inspection_key": (source, "e", seq), "detections": [{"area": 2000}] if reject else []}


@pytest.mark.parametrize("reply", [True, False, 1, {"success": False}])
def test_uncommitted_reject_blocks_only_its_source_prefix(reply):
    plugin, ctx = _plugin()
    ctx.services = SimpleNamespace(document_sink=SimpleNamespace(can_confirm=lambda name: True))
    ctx.log_error = lambda message: None
    blocked, release = threading.Event(), threading.Event()

    def commit(*args, **kwargs):
        blocked.set()
        assert release.wait(2)
        return reply

    ctx.write_confirmed_document = commit
    validate, buffer = plugin.prepare_inspection_commits()
    progress = InspectionProgress(["a", "b"], validate, commits=buffer)
    try:
        for frame in [item("a", 1), item("a", 2, reject=False), item("b", 1, reject=False)]:
            keys = progress.begin([frame])
            progress.complete(keys, plugin.process([frame]))
        assert blocked.wait(1)
        assert not progress.error
        assert progress.snapshot()["positions"] == {"a": None, "b": ("e", 1)}
    finally:
        release.set()
        plugin.shutdown(ctx)
    final = progress.snapshot()
    assert final["positions"]["a"] == (("e", 2) if reply is True else None)
    assert final["error"] == ("" if reply is True else "commit_refused")


def test_two_reject_fronts_and_another_after_resume():
    plugin, ctx = _plugin()
    for frame in [item("a", 1), item("b", 1), item("a", 2), item("b", 2)]:
        assert plugin.confirms_inspection(plugin.process([frame])[0])
    plugin.resume(ctx)
    plugin.process([item("a", 3)])
    assert [doc["inspection_key"] for doc in ctx.documents] == [["a", "e", 1], ["b", "e", 1], ["a", "e", 3]]


def test_wrong_first_epoch_fails_before_actuation():
    plugin, _ = _plugin()
    progress = InspectionProgress(["a"], plugin.confirms_inspection, epochs={"a": "different"})
    assert progress.begin([item("a", 1)]) is None
    assert progress.error == "unexpected_source_epoch"
    assert plugin._total_rejected == 0


def test_missing_transit_timestamp_refuses_confirmation():
    plugin, _ = _plugin({"transit_ms": 100})
    result = plugin.process([item("a", 1)])[0]
    assert result["inspection_result"]["actuation"] == "unscheduled"
    assert not plugin.confirms_inspection(result)
