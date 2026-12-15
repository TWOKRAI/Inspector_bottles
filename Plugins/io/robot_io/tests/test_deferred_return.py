"""Purpose: Проверить партию возврата на двух настоящих окнах и одной очереди RIO."""

from copy import deepcopy
from collections import deque
import time

import pytest

from Plugins.processing.word_layout.tests.test_route_migration import _Line
from Plugins.processing.word_layout.tests.test_state_progress import _disc, _feed

__all__ = []


def _pending():
    line = _Line()
    jobs = [_feed(line.layout, _disc(ch, idx))["robot_job"] for idx, ch in enumerate("МИ")]
    item = _feed(line.layout, {"signal_1": True})
    assert "return_intent" in item and "robot_return_jobs" not in item
    assert "return_intent" not in _feed(line.layout, {"signal_1": True})
    line.io.process([item])
    assert not line.io._deque
    for seq, job in enumerate(jobs, 1):
        line.outcome(job["job_id"], seq=seq)
    line.pulse()
    assert line.state.last()["cells"] == "##."
    assert line.state.last()["in_flight"] == 2
    return line, item


def _dispatch(line, change=None):
    level = line.pulse()
    if change:
        change(level["return_batch"])
    now = time.time()
    with line.io._deque_lock:
        line.io._consume_return(level, line.window.snapshot(now)[0], now)


def test_one_edge_no_frame_partial_return():
    line, item = _pending()
    _dispatch(line)
    returns = list(line.io._deque)
    assert [j["slot"] for j in returns] == [0, 1]
    line.io.process([item])
    _dispatch(line)
    assert list(line.io._deque) == returns
    line.outcome(returns[0]["job_id"], op="return_job")
    line.outcome(returns[1]["job_id"], stage="refused", op="return_job", reason_code="busy")
    line.pulse()
    assert line.state.last()["cells"] == ".#." and line.state.last()["in_flight"] == 0
    assert "robot_return_jobs" not in _feed(line.layout, {"signal_1": True})


def test_return_waits_for_checkpoint_after_migration():
    line = _Line()
    line.layout._release = ("change", "revision", line.progress.arm)
    calls = []
    line.layout._save_reservations = lambda release, jobs: calls.append(jobs) or True
    job = _feed(line.layout, _disc("М", 1))["robot_job"]
    item = _feed(line.layout, {"signal_1": True})
    line.io.process([item])
    line.outcome(job["job_id"])
    line.pulse()
    level = line.pulse()
    assert len(calls) == 2 and calls[-1][0]["op"] == "return_job"
    assert calls[-1][0]["key"] == level["return_batch"]["jobs"][0]["job_id"]


def test_return_without_candidates_does_not_block_next_edge():
    line = _Line()
    job = _feed(line.layout, _disc("М", 1))["robot_job"]
    line.io.process([_feed(line.layout, {"signal_1": True})])
    line.outcome(job["job_id"], stage="refused", reason_code="busy")
    line.pulse()
    _dispatch(line)
    assert not line.io._deque and line.io._return_intent is None
    job = _feed(line.layout, _disc("М", 2))["robot_job"]
    line.io.process([_feed(line.layout, {"signal_1": True})])
    line.outcome(job["job_id"], seq=2)
    line.pulse()
    _dispatch(line)
    assert [job["slot"] for job in line.io._deque] == [0]


def test_stop_after_front_does_not_allow_new_admission_of_old_intent():
    line, item = _pending()
    line.io.pause(line.rig.ctx)
    line.io.resume(line.rig.ctx)
    line.io.process([item])
    assert line.io._return_intent is None


def test_duplicate_slot_in_immediate_batch_is_not_partially_accepted():
    line = _Line()
    for seq, ch in enumerate("МИ", 1):
        job = _feed(line.layout, _disc(ch, seq))["robot_job"]
        line.outcome(job["job_id"], seq=seq)
        line.pulse()
    item = _feed(line.layout, {"signal_1": True})
    item["robot_return_jobs"][1]["slot"] = 0
    line.io.process([item])
    assert not line.io._deque


@pytest.mark.parametrize(
    "case", ["missing", "key", "slot", "subset", "swap", "char", "pause", "full", "expired", "stop"]
)
def test_unreserved_or_paused_return_rejected(case):
    line, item = _pending()
    io = line.io
    if case == "missing":
        io._return_intent = None
    if case == "pause":
        io.pause(line.rig.ctx)
    if case == "stop":
        io.request_stop(line.rig.ctx)
    if case == "full":
        io._deque = deque(maxlen=1)
    if case == "expired":
        io._return_intent["until"] = time.time() - 1

    def change(batch):
        pairs = batch["jobs"]
        if case == "key":
            pairs[0]["job_id"] = line.progress.owner + "-50"
        elif case == "slot":
            pairs[0]["slot"] = 2
        elif case == "subset":
            pairs.pop()
        elif case == "swap":
            pairs[0]["job_id"], pairs[1]["job_id"] = pairs[1]["job_id"], pairs[0]["job_id"]
        elif case == "char":
            pairs[0]["char"] = "А"

    _dispatch(line, change)
    assert not io._deque


def test_immediate_batch_cannot_evict_queue_or_insert_prefix():
    line = _Line()
    for seq, ch in enumerate("МИ", 1):
        job = _feed(line.layout, _disc(ch, seq))["robot_job"]
        line.outcome(job["job_id"], seq=seq)
        line.pulse()
    line.io._deque = deque(maxlen=1)
    item = _feed(line.layout, {"signal_1": True})
    assert len(item["robot_return_jobs"]) == 2
    line.io.process([deepcopy(item)])
    assert not line.io._deque
    line.pulse()
    assert line.state.last()["cells"] == "##." and not line.progress.pending
