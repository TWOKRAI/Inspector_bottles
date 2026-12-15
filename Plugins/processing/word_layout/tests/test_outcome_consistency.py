"""Purpose: Перестановки двух источников и инциденты после завершения резерва."""

__all__ = []

import threading
import time
from types import SimpleNamespace

import pytest

from .outcome_fixture import publish
from .test_state_progress import _disc, _feed, _make


@pytest.mark.parametrize("value", [True, "3.2", float("inf"), float("nan")])
def test_invalid_pick_is_rejected_before_numeric_conversion(value):
    layout, _, _ = _make("М", {"require_pick": True})
    item = _disc("М", 1)
    item["pick_xy"]["x_mm"] = value
    assert "robot_job" not in _feed(layout, item)
    assert not layout._progress.pending


def test_reader_reports_missing_ack_without_next_frame_and_retries_cleanup():
    layout, _, state = _make("М", start=False)
    calls, failures = [], []

    def unsubscribe(key, *, timeout):
        calls.append(key)
        if len(calls) == 1:
            raise TimeoutError("lost reply")
        return True

    layout._state_proxy = SimpleNamespace(
        subscribe=lambda *args, **kwargs: "pending",
        is_subscription_confirmed=lambda _: False,
        unsubscribe=unsubscribe,
    )
    layout._ctx.health.report_error = lambda exc, **fields: failures.append(fields)
    layout._result_loop(threading.Event(), threading.Event())
    assert len(failures) == 1
    assert calls == ["pending", "pending"] and not layout._unconfirmed
    assert layout.readiness(layout._ctx)[0]["code"] == "window.unavailable"
    layout._state_proxy = state
    layout._publish_state()
    assert len(failures) == 1 and failures[0]["reason_code"] == "window.unavailable"
    assert failures[0]["device_id"] == "robot_main"


def _terminal(layout, key, stage):
    details = dict(cmd_seq=7) if stage == "done" else dict(reason_code="transfer.rejected")
    publish(
        layout, "execution" if stage == "done" else "transfer", job_id=key, op="enqueue_job", stage=stage, **details
    )


@pytest.mark.parametrize("first,second", [("done", "refused"), ("refused", "done")])
def test_conflicting_terminals_hold_in_both_orders(first, second):
    layout, _, state = _make("МИ")
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    _terminal(layout, key, first)
    _terminal(layout, key, first)
    assert not layout.readiness(layout._ctx)
    _terminal(layout, key, second)
    (reason,) = layout.readiness(layout._ctx)
    assert (reason["severity"], reason["code"], reason["subject"]) == ("failure", "operation.conflict", "robot_main")
    assert key in reason["reason"]
    assert "robot_job" not in _feed(layout, _disc("И", 2))
    assert state.last()["cells"] == "!." and not state.last()["done"]
    assert state.last()["slots_filled"] == 0
    assert [e["stage"] for e in state.last()["conflicting_outcomes"]] == [first, second]
    assert layout.cmd_reset({})["status"] == "error"


def test_done_before_reply_no_regression():
    layout, _, state = _make("М")
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    _terminal(layout, key, "done")
    _terminal(layout, key, "unknown")
    publish(
        layout,
        "transfer",
        op="enqueue_job",
        job_id=key,
        stage="refused",
        reason_code="transfer.failed",
        run_token="retired",
    )
    assert not layout.readiness(layout._ctx)
    assert state.last()["done"] and state.last()["cells"] == "#"
    assert state.last()["last_job_outcome"] == f"{key} done"


def test_proven_execution_survives_transfer_timeout():
    layout, _, state = _make("М")
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    publish(layout, "execution", op="enqueue_job", job_id=key, stage="queued")
    _terminal(layout, key, "unknown")
    assert state.last()["pending_jobs"] == 1
    _terminal(layout, key, "done")
    assert state.last()["done"] and not layout.readiness(layout._ctx)


@pytest.mark.parametrize("source", ["transfer", "execution"])
@pytest.mark.parametrize("stage", ["dropped", "refused", "cancelled"])
def test_repeat_cannot_release_an_accepted_slot(source, stage):
    layout, _, state = _make("М")
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    publish(layout, source, op="enqueue_job", job_id=key, stage="queued")
    _terminal(layout, key, stage)
    assert state.last()["cells"] == "r"
    assert "robot_job" not in _feed(layout, _disc("М", 2))
    _terminal(layout, key, "done")
    assert state.last()["done"] and state.last()["slots_filled"] == 1


def test_refusal_exposes_cause_and_allows_new_attempt():
    layout, _, state = _make("М")
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    _terminal(layout, key, "refused")
    assert state.last()["last_job_outcome"] == f"{key} refused: transfer.rejected"
    assert state.last()["cells"] == "."
    retry = _feed(layout, _disc("М", 2))["robot_job"]["job_id"]
    assert retry != key
    _terminal(layout, key, "done")
    assert state.last()["cells"] == "r" and state.last()["pending_jobs"] == 1
    assert layout.readiness(layout._ctx)[0]["code"] == "operation.conflict"


def test_incomplete_handshake_is_not_ready_indefinitely():
    layout, _, _ = _make("М")
    p = layout._progress
    p.headers["execution"]["accepting"] = False
    p._start_deadline = time.monotonic() - 0.1
    assert not p.level(time.time())[0]["enabled"]
    assert layout.readiness(layout._ctx)[0]["code"] == "operation.start_timeout"


@pytest.mark.parametrize("role,source", [("transfer", "отправитель"), ("execution", "хаб")])
def test_admission_loss_reports_first_observed_source_after_stop(role, source):
    layout, _, state = _make("М")
    p = layout._progress
    assert p.level(time.time())[0]["ready_for_jobs"]
    p.headers[role]["accepting"] = False
    assert not p.level(time.time())[0]["ready_for_jobs"]
    assert not p.blocked
    for header in p.headers.values():
        header["accepting"] = False
    p._start_deadline = time.monotonic() - 0.1
    assert not p.level(time.time())[0]["enabled"]
    layout.pause(layout._ctx)
    layout._publish_state()
    (reason,) = layout.readiness(layout._ctx)
    assert reason["code"] == state.last()["hold_reason"] == "operation.start_timeout"
    assert f"потерян допуск к выдаче заданий ({source})" in reason["reason"]
    assert state.last()["recovery_required"] and state.last()["in_flight"] == 0
    assert layout.cmd_reset({})["status"] == "error"


def test_initial_timeout_does_not_inherit_loss_from_previous_arm():
    layout, _, _ = _make("М")
    p = layout._progress
    assert p.level(time.time())[0]["ready_for_jobs"]
    p.headers["transfer"]["accepting"] = False
    p.level(time.time())
    layout.pause(layout._ctx)
    for role, window in layout._test_sources.items():
        layout.receive_outcomes(
            role, window.snapshot(time.time(), owner=p.owner, arm="", run_token="", accepting=False, active=[])
        )
    layout.resume(layout._ctx)
    p._start_deadline = time.monotonic() - 0.1
    assert not p.level(time.time())[0]["enabled"]
    assert "нет подтверждения пуска" in layout.readiness(layout._ctx)[0]["reason"]
