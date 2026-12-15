"""Purpose: Проверить переходы ячейки и причину удержания по двум независимым окнам P5b."""

import threading
import time
from types import SimpleNamespace

import pytest

from .. import outcomes, plugin

from .outcome_fixture import complete, publish
from .test_state_progress import _disc, _feed, _make

__all__ = []


def _reserve(operation, extra=None):
    layout, _, state = _make("М", extra)
    item = _feed(layout, _disc("М", 1))
    if operation == "enqueue_job":
        return layout, state, item["robot_job"]["job_id"]
    complete(layout, item)
    assert state.last()["cells"] == "#"
    (job,) = _feed(layout, {"signal_1": True})["robot_return_jobs"]
    assert job["job_id"] != item["robot_job"]["job_id"]
    return layout, state, job["job_id"]


def test_new_late_done_requires_clearance_even_after_history_wraps():
    progress = outcomes.JobProgress("robot", {})
    progress.last_recovery_id = "cleared"
    for cmd_seq in range(1, 130):
        event = dict(
            job_id=str(cmd_seq),
            owner=progress.owner,
            arm="arm",
            run_token="test",
            subject="robot",
            op="enqueue_job",
            cmd_seq=cmd_seq,
            stage="done",
        )
        progress._remember(event, "unknown")
        progress.blocked = False
        progress._check_late("execution", event, None)
        assert progress.blocked
    assert len(progress.late_outcomes) == 128
    assert progress.late_outcome_rev == 129
    progress.blocked = False
    progress._check_late("execution", event, None)
    assert not progress.blocked and progress.late_outcome_rev == 129


@pytest.mark.parametrize("operation", ["enqueue_job", "return_job"])
@pytest.mark.parametrize(
    "source,stage,cause,placement,returned",
    [
        ("transfer", "dropped", "transfer.evicted", ".", "#"),
        ("transfer", "refused", "transfer.rejected", ".", "#"),
        ("transfer", "cancelled", "transfer.preempted", ".", "#"),
        ("transfer", "unknown", "transfer.timeout", "!", "!"),
        ("execution", "cancelled", "operation.stopped", ".", "#"),
        ("execution", "refused", "operation.rejected", ".", "#"),
        ("execution", "unknown", "operation.lost_done", "!", "!"),
        ("execution", "done", "", "#", "."),
    ],
)
def test_all_placement_and_return_terminals(operation, source, stage, cause, placement, returned):
    layout, state, key = _reserve(operation)
    placing = operation == "enqueue_job"
    start = "r" if placing else "#"
    final = placement if placing else returned
    fields = dict(op=operation, job_id=key)
    seq = {"cmd_seq": 73} if placing else {}
    assert state.last()["cells"] == start
    if source == "execution":
        publish(layout, source, **fields, stage="queued")
        if stage in ("unknown", "done"):
            publish(layout, source, **fields, stage="sent", **seq)
        assert state.last()["cells"] == start
        assert state.last()["slots_filled"] == (0 if placing else 1)
    before = state.last()
    details = seq if stage == "done" else {"reason_code": cause}
    publish(layout, source, **fields, stage=stage, **details)
    publish(layout, source, **fields, stage=stage, **details)
    after = state.last()
    assert after["cells"] == final
    assert after["slots_filled"] == (1 if final == "#" else 0)
    assert after["done"] is (final == "#")
    assert after["assembled"] == ("М" if final == "#" else "·")
    assert after["next_letter"] == ("М" if final == "." else "")
    assert after["jobs_emitted"] == 1
    assert after["last_job_outcome"] == (f"{key} {stage}: {cause}" if cause else f"{key} done")
    assert before["in_flight"] == 1 and after["in_flight"] == 0
    assert after["recovery_required"] is (final == "!")
    assert bool(after["hold_reason"]) is (final == "!")
    assert bool(layout.readiness(layout._ctx)) is (final == "!")


def test_unknown_survives_neighbor_cancellation_and_blocks_even_a_free_slot():
    layout, _, state = _make("МИ")
    first = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    second = _feed(layout, _disc("И", 2))["robot_job"]["job_id"]
    for key in (first, second):
        publish(layout, "execution", op="enqueue_job", job_id=key, stage="queued")
    publish(layout, "execution", op="enqueue_job", job_id=first, stage="sent", cmd_seq=17)
    publish(layout, "execution", op="enqueue_job", job_id=first, stage="unknown", reason_code="operation.lost_done")
    fault = state.last()
    publish(layout, "execution", op="enqueue_job", job_id=second, stage="cancelled", reason_code="operation.stopped")
    after = state.last()
    assert after["last_job_outcome"] == fault["last_job_outcome"] == f"{first} unknown: operation.lost_done"
    assert (fault["cells"], after["cells"]) == ("!r", "!.")
    assert (fault["in_flight"], after["in_flight"]) == (1, 0)
    assert after["recovery_required"] is True
    assert after["hold_reason"] and after["hold_reason"] == fault["hold_reason"]
    assert after["slots_filled"] == 0 and not after["done"]
    assert after["next_letter"] == "И"
    assert "robot_job" not in _feed(layout, _disc("И", 3))
    assert state.last()["jobs_emitted"] == 2
    assert any(r["severity"] == "failure" and r["subject"] == "robot_main" for r in layout.readiness(layout._ctx))


@pytest.mark.parametrize("operation", ["enqueue_job", "return_job"])
def test_late_done_after_transfer_loss_requires_explicit_reconciliation(operation):
    layout, state, key = _reserve(operation)
    publish(layout, "transfer", op=operation, job_id=key, stage="unknown", reason_code="transfer.timeout")
    fault = state.last()
    assert fault["cells"] == "!"
    seq = {"cmd_seq": 73} if operation == "enqueue_job" else {}
    publish(layout, "execution", op=operation, job_id=key, stage="done", **seq)
    after = state.last()
    assert after["cells"] == "!" and after["slots_filled"] == 0 and not after["done"]
    assert after["last_job_outcome"] == f"{key} unknown: transfer.timeout"
    assert after["in_flight"] == 0
    assert after["hold_reason"] and after["hold_reason"] == fault["hold_reason"]
    assert after["recovery_required"] is True
    assert layout.cmd_reset({})["status"] == "error"
    assert after["late_outcomes"][0]["job_id"] == key
    assert after["late_outcomes"][0]["stage"] == "done"
    assert "robot_job" not in _feed(layout, _disc("М", 2))
    assert state.last()["cells"] == "!"


def test_nine_fifo_jobs_no_false_timeout(monkeypatch):
    layout, _, state = _make("ПЕРЕМИРИЕ")
    clock = SimpleNamespace(now=time.monotonic())
    monkeypatch.setattr(outcomes, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time))
    jobs = [_feed(layout, _disc(ch, i))["robot_job"] for i, ch in enumerate("ПЕЕРМИРИЕ", 1)]
    assert [j["slot"] for j in jobs] == [0, 1, 3, 2, 4, 5, 6, 7, 8]
    assert state.last()["cells"] == "rrrrrrrrr"
    for job in jobs:
        publish(layout, "execution", op="enqueue_job", job_id=job["job_id"], stage="queued")
    for seq, job in enumerate(jobs, 1):
        fields = dict(op="enqueue_job", job_id=job["job_id"], cmd_seq=seq)
        assert not layout._progress.expire(layout._assembler, clock.now)
        publish(layout, "execution", stage="sent", **fields)
        clock.now += 3.1
        assert not layout._progress.expire(layout._assembler, clock.now)
        publish(layout, "execution", stage="done", **fields)
        assert state.last()["slots_filled"] == seq
        assert state.last()["done"] is (seq == 9)
        if seq == 8:
            assert state.last()["cells"] == "########r"
    assert state.last()["cells"] == "#########" and state.last()["in_flight"] == 0


@pytest.mark.parametrize("operation,queue_s,outcome_s", [("enqueue_job", 60, 10), ("return_job", 75, 15)])
@pytest.mark.parametrize("stage", ["reserved", "queued", "sent"])
def test_reserved_queued_and_sent_have_bounded_deadlines(monkeypatch, stage, operation, queue_s, outcome_s):
    clock = SimpleNamespace(now=time.monotonic())
    monkeypatch.setattr(outcomes, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time))
    layout, state, key = _reserve(
        operation,
        dict(
            placement_queue_timeout_s=60,
            placement_outcome_timeout_s=10,
            return_queue_timeout_s=75,
            return_outcome_timeout_s=15,
        ),
    )
    start = clock.now
    fields = dict(op=operation, job_id=key, **({"cmd_seq": 39} if operation == "enqueue_job" else {}))
    if stage != "reserved":
        clock.now += 3
        publish(layout, "execution", stage=stage, **fields)
        clock.now += 1
        publish(layout, "execution", stage=stage, **fields)
    if stage == "sent":
        deadline = start + 3 + outcome_s
        detail = f"нет итога за {outcome_s} с"
    else:
        deadline = start + queue_s
        detail = f"нет отправки за {queue_s} с"
    assert not layout._progress.expire(layout._assembler, deadline - 0.001)
    assert layout._progress.expire(layout._assembler, deadline)
    assert not layout._progress.expire(layout._assembler, deadline + 1)
    publish(layout, "execution", stage="done", **fields)
    assert state.last()["cells"] == "!" and state.last()["recovery_required"]
    assert not state.last()["done"]
    assert state.last()["hold_reason"] == "operation.timeout"
    assert state.last()["last_job_outcome"] == f"{key} unknown: {detail}"
    assert detail in layout.readiness(layout._ctx)[0]["reason"]


@pytest.mark.parametrize("operation", ["enqueue_job", "return_job"])
def test_reader_memory_error_holds_open_job_without_next_frame(operation):
    layout, state, key = _reserve(operation)
    failures = []

    def exhausted(*args, **kwargs):
        raise MemoryError("window read")

    state.subscribe = lambda path, *args, **kwargs: path
    state.is_subscription_confirmed = lambda key: True
    state.unsubscribe = lambda *args, **kwargs: True
    state.get_many = exhausted
    layout._ctx.health.report_error = lambda exc, **fields: failures.append(fields)
    layout._result_loop(threading.Event(), threading.Event())
    assert layout._reg.cells == "!" and layout._reg.in_flight == 0
    assert layout._reg.last_job_outcome == f"{key} unknown: window.unavailable"
    assert layout.readiness(layout._ctx)[0]["severity"] == "failure"
    assert layout.cmd_reset({})["status"] == "error"
    layout._publish_state()
    assert len(failures) == 1 and failures[0]["job_id"] == key
    assert state.last()["recovery_required"] and not layout._progress.can_start(time.time())


def test_gap_preserves_confirmed_terminal_and_active_but_holds_missing_key():
    layout, _, state = _make("МИР")
    keys = [_feed(layout, _disc(ch, i))["robot_job"]["job_id"] for i, ch in enumerate("МИР", 1)]
    p = layout._progress
    header = dict(owner=p.owner, arm=p.arm, run_token=p.token)
    record = dict(header, subject=p.subject, op="enqueue_job")
    window = layout._test_sources["execution"]
    for i in range(65):
        window.append(dict(record, job_id=f"old-{i}", stage="queued"))
    window.append(dict(record, job_id=keys[0], stage="done", cmd_seq=97))
    active = dict(record, job_id=keys[1], stage="queued")
    layout.receive_outcomes("execution", window.snapshot(time.time(), **header, accepting=True, active=[active]))
    assert state.last()["cells"] == "#r!"
    assert state.last()["fault_job_id"] == keys[2] and state.last()["in_flight"] == 1
    publish(layout, "execution", op="enqueue_job", job_id=keys[1], stage="done", cmd_seq=98)
    assert state.last()["cells"] == "##!" and state.last()["recovery_required"]


@pytest.mark.parametrize("final", ["cancelled", "wrong_done", "done"])
def test_sent_in_active_after_gap_preserves_number_and_possible_effect(final):
    layout, state, key = _reserve("enqueue_job")
    p = layout._progress
    header = dict(owner=p.owner, arm=p.arm, run_token=p.token)
    window = layout._test_sources["execution"]
    record = dict(header, subject=p.subject, op="enqueue_job", job_id=key, stage="sent", cmd_seq=17)
    for i in range(65):
        window.append(dict(record, job_id=f"old-{i}"))
    deadline = p.pending[key].deadline
    layout.receive_outcomes("execution", window.snapshot(time.time(), **header, accepting=True, active=[record]))
    assert p.pending[key].deadline == deadline and p.pending[key].sent and p.pending[key].cmd_seq == 17
    assert p.pending[key].deadline_detail == "время отправки неизвестно, срок от резерва 60 с"
    if final == "cancelled":
        publish(layout, "execution", op="enqueue_job", job_id=key, stage=final, reason_code="operation.stopped")
    else:
        publish(layout, "execution", op="enqueue_job", job_id=key, stage="done", cmd_seq=17 if final == "done" else 18)
    assert state.last()["cells"] == ("#" if final == "done" else "!")


def test_invalid_terminal_does_not_move_cursor_or_become_late_proof():
    layout, state, key = _reserve("enqueue_job")
    fields = dict(op="enqueue_job", job_id=key)
    publish(layout, "execution", stage="sent", cmd_seq=17, **fields)
    before = layout._progress.cursors["execution"].rev
    publish(layout, "execution", stage="done", cmd_seq=18, **fields)
    assert layout._progress.cursors["execution"].rev == before
    assert state.last()["cells"] == "!"
    publish(layout, "execution", stage="done", cmd_seq=0, **fields)
    assert not state.last()["late_outcomes"]
    publish(layout, "execution", stage="done", cmd_seq=17, **fields)
    assert [r["cmd_seq"] for r in state.last()["late_outcomes"]] == [17]
    assert state.last()["cells"] == "!"


@pytest.mark.parametrize("offset", [0.01, 0, -0.01])
def test_tick_applies_available_execution_before_expiry(monkeypatch, offset):
    layout, state, key = _reserve("enqueue_job")
    p = layout._progress
    header = dict(owner=p.owner, arm=p.arm, run_token=p.token)
    window = layout._test_sources["execution"]
    window.append(dict(header, job_id=key, subject=p.subject, op="enqueue_job", stage="done", cmd_seq=17))
    stop = threading.Event()
    start = time.monotonic()
    clock = SimpleNamespace(now=start)
    monkeypatch.setattr(plugin, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time))
    p.pending[key].deadline = start + offset
    reads = []

    def read(paths, *, timeout):
        reads.append((tuple(paths), timeout))
        clock.now += 0.02
        assert "robot_job" not in _feed(layout, _disc("М", 2))
        layout.migration_status("probe")
        assert key in p.pending and not p.blocked
        return {
            role: layout._test_sources[role].snapshot(time.time(), **header, accepting=True, active=[])
            for role in paths
        }

    monkeypatch.setattr(state, "get_many", read, raising=False)
    monkeypatch.setattr(state, "set", lambda *args: stop.set(), raising=False)
    layout._read_results(stop, dict(execution="execution", transfer="transfer"), "owner")
    assert reads == [(("execution", "transfer"), 0.08)]
    assert state.last()["cells"] == "#" and not state.last()["recovery_required"]


@pytest.mark.parametrize("expired", ["execution", "transfer"])
def test_fresh_pair_after_expiry_proves_done_but_cannot_reopen_admission(monkeypatch, expired):
    layout, _, state = _make("МИ")
    first, second = [_feed(layout, _disc(ch, i))["robot_job"]["job_id"] for i, ch in enumerate("МИ", 1)]
    p = layout._progress
    header = dict(owner=p.owner, arm=p.arm, run_token=p.token)
    layout._test_sources["execution"].append(
        dict(header, subject=p.subject, op="enqueue_job", job_id=first, stage="done", cmd_seq=17)
    )
    now = time.time()
    p.headers[expired]["ts"] = now - 0.401
    monkeypatch.setattr(plugin, "time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic))
    for _ in range(2):
        layout._receive_windows(
            {
                role: window.snapshot(now, **header, accepting=True, active=[])
                for role, window in layout._test_sources.items()
            }
        )
        level = p.level(now, layout._assembler)[0]
        assert not level["enabled"] and not level["ready_for_jobs"]
    layout._publish_state()
    assert state.last()["cells"] == "#!"
    assert p.fault == "window.stale" and p.fault_job == second and not p.pending


def test_missing_snapshot_advances_next_cycle_without_retry_or_extending_lease(monkeypatch):
    layout, state, _ = _reserve("enqueue_job")
    p = layout._progress
    clock = SimpleNamespace(now=time.time())
    offset = clock.now - time.monotonic()
    deadline = clock.now + 0.2
    p.headers["transfer"]["ts"] = deadline - 0.4
    monkeypatch.setattr(plugin, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now - offset))
    stop = threading.Event()
    reads, levels = [], []

    def read(paths, *, timeout):
        reads.append(clock.now)
        if len(reads) == 1:
            clock.now += timeout
            return {}
        clock.now += 0.05
        return {
            role: window.snapshot(clock.now, owner=p.owner, arm=p.arm, run_token=p.token, accepting=True, active=[])
            for role, window in layout._test_sources.items()
        }

    def publish_level(path, value):
        levels.append(value[0]["ready_for_jobs"])
        if len(levels) == 2:
            stop.set()

    monkeypatch.setattr(layout._wake, "wait", lambda delay: setattr(clock, "now", clock.now + delay))
    monkeypatch.setattr(state, "get_many", read, raising=False)
    monkeypatch.setattr(state, "set", publish_level, raising=False)
    layout._read_results(stop, dict(execution="execution", transfer="transfer"), "owner")
    assert levels == [True, True] and len(reads) == 2
    assert reads[1] - reads[0] == pytest.approx(0.08, abs=1e-6)
    assert reads[1] < deadline - 0.05


def test_slow_timeout_consumes_minimum_poll_interval(monkeypatch):
    """После первого снимка старшему окну 173 мс, как в трассе bin07."""
    layout, state, _ = _reserve("enqueue_job")
    p = layout._progress
    clock = SimpleNamespace(now=time.time())
    offset = clock.now - time.monotonic()
    monkeypatch.setattr(plugin, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now - offset))
    stop = threading.Event()
    levels = []
    start = clock.now

    def read(paths, *, timeout):
        if len(levels) == 1:
            clock.now += timeout + 0.004
            return {}
        if levels:
            clock.now += 0.053
        return {
            role: window.snapshot(
                clock.now - (0.173 if not levels and role == "transfer" else 0),
                owner=p.owner,
                arm=p.arm,
                run_token=p.token,
                accepting=True,
                active=[],
            )
            for role, window in layout._test_sources.items()
        }

    def publish(path, value):
        levels.append(value[0]["ready_for_jobs"])
        if len(levels) == 3:
            stop.set()

    def wait(delay):
        if not stop.is_set():
            clock.now += delay + 0.006

    monkeypatch.setattr(layout._wake, "wait", wait)
    monkeypatch.setattr(state, "get_many", read, raising=False)
    monkeypatch.setattr(state, "set", publish, raising=False)
    layout._read_results(stop, dict(execution="execution", transfer="transfer"), "owner")
    assert levels == [True, True, True]
    assert clock.now < start + 0.227


@pytest.mark.parametrize("changed", ["execution", "transfer"])
def test_epoch_change_after_read_prevents_owner_publication_and_forwarding(monkeypatch, changed):
    layout, state, key = _reserve("enqueue_job")
    p = layout._progress
    stop = threading.Event()
    levels = []

    def replace_source():
        assert p.can_forward(time.time(), {key})
        p.note_publication(changed, [{"epoch": "replacement"}])
        assert not p.can_forward(time.time(), {key}) and not p.ready(time.time())

    def publish_level(path, value):
        levels.append(value[0])
        stop.set()

    monkeypatch.setattr(layout, "_observe_release", replace_source)
    monkeypatch.setattr(state, "get_many", lambda paths, **kwargs: {}, raising=False)
    monkeypatch.setattr(state, "set", publish_level, raising=False)
    layout._read_results(stop, dict(execution="execution", transfer="transfer"), "owner")
    assert not levels[0]["enabled"] and not levels[0]["ready_for_jobs"]
    assert p.blocked and state.last()["cells"] == "!"


@pytest.mark.parametrize("operation", ["enqueue_job", "return_job"])
@pytest.mark.parametrize("missing", ["execution", "transfer", "both"])
def test_silent_publisher_holds_unresolved_job_after_two_ticks(monkeypatch, operation, missing):
    layout, state, key = _reserve(operation)
    p = layout._progress
    event = dict(job_id=key, op=operation)
    publish(layout, "execution", stage="queued", **event)
    # Отсутствие ответа при чтении отличается от полученного невалидного снимка.
    clock = SimpleNamespace(now=1.4)
    for header in p.headers.values():
        header["ts"] = 1.0
    monkeypatch.setattr(plugin, "time", SimpleNamespace(time=lambda: clock.now, monotonic=time.monotonic))
    stop = threading.Event()

    def read(paths, *, timeout):
        return {
            role: layout._test_sources[role].snapshot(
                clock.now, owner=p.owner, arm=p.arm, run_token=p.token, accepting=True, active=[]
            )
            for role in paths
            if missing not in (role, "both")
        }

    monkeypatch.setattr(state, "get_many", read, raising=False)
    monkeypatch.setattr(state, "set", lambda *args: stop.set(), raising=False)
    paths = dict(execution="execution", transfer="transfer")
    layout._read_results(stop, paths, "owner")
    assert key in p.pending and not p.blocked
    stop.clear()
    clock.now += 0.000001
    layout._read_results(stop, paths, "owner")
    held = state.last()
    assert held["recovery_required"] and held["hold_reason"] == "window.stale"
    assert layout.readiness(layout._ctx)[0]["code"] == "job.feedback_lost"
    assert held["cells"] == "!" and held["fault_job_id"] == key and not held["in_flight"]
    assert layout.cmd_reset({})["status"] == "error"
    monkeypatch.setattr(plugin, "time", time)
    publish(layout, "execution", stage="done", **event, **({"cmd_seq": 73} if operation == "enqueue_job" else {}))
    assert state.last()["cells"] == "!" and state.last()["late_outcomes"][-1]["job_id"] == key


@pytest.mark.parametrize(
    "cause,code",
    [
        ("operation.unknown", "job.unknown"),
        ("window.gap", "job.feedback_lost"),
        ("window.invalid", "job.recovery_required"),
    ],
)
def test_job_condition_keeps_original_cause_and_key(cause, code):
    from multiprocess_framework.modules.process_module.health.codes import FRAMEWORK_CODES, merge_codes

    layout, state, key = _reserve("enqueue_job")
    layout._progress.block(cause, key)
    layout._publish_state()
    (reason,) = layout.readiness(layout._ctx)
    assert reason["code"] == code
    assert code in merge_codes(FRAMEWORK_CODES, outcomes.JOB_CODES)
    assert reason["subject"] == "robot_main" and reason["severity"] == "failure"
    assert key in reason["reason"] and cause in reason["reason"]
    assert state.last()["hold_reason"] == cause
