"""Purpose: Проверить версии одноразовой сверки в паузе и потерю доказательств."""

from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from .outcome_fixture import publish
from .test_state_progress import _disc, _feed, _make

__all__ = []


def _proof(layout, *, receipt="", active=False, challenge="check"):
    p = layout._progress
    for role, window in layout._test_sources.items():
        fields = {}
        if p.clearance:
            fields["clearance_probe"] = p.clearance["probe"]
            if role == "execution":
                fields.update(recovery_id=challenge, last_recovery_id=receipt)
        layout.receive_outcomes(
            role,
            window.snapshot(
                time.time(),
                owner=p.owner,
                arm="",
                run_token="",
                accepting=False,
                active=[{"job_id": "busy"}] if active else [],
                **fields,
            ),
        )


def _unknown():
    layout, _, state = _make("МИР")
    p = layout._progress
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    job = dict(job_id=key, op="enqueue_job", arm=p.arm, run_token=p.token)
    publish(layout, "transfer", **job, stage="unknown", reason_code="transfer.timeout")
    layout.pause(layout._ctx)
    _proof(layout)
    _proof(layout)
    view = state.last()
    assert view["recovery_id"] == "check"
    data = dict(
        cleared=True, recovery_id="check", owner=p.owner, generation=view["generation"], request_id=view["request_id"]
    )
    return layout, state, data, job


@pytest.mark.parametrize("case", ["late", "word", "stale", "active", "resume", "shutdown", "owner", "revision"])
def test_clearance_refuses_changed_proof(case):
    layout, state, data, job = _unknown()
    if case == "late":
        publish(layout, "execution", **job, stage="done", cmd_seq=23)
    if case == "word":
        layout._reg.target_word = "ИРА"
    if case == "stale":
        layout._progress.headers["transfer"]["ts"] -= 1
    if case == "active":
        _proof(layout, active=True)
    if case == "resume":
        layout.resume(layout._ctx)
    if case == "shutdown":
        layout.request_stop(layout._ctx)
    if case == "owner":
        data["owner"] = "stranger"
    if case == "revision":
        data["generation"] += 1
    assert layout.cmd_reset(data)["status"] == "error"
    assert layout._progress.blocked and state.last()["cells"] == "!.."


def test_same_word_confirm_once_after_drain():
    layout, state, data, job = _unknown()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(layout.cmd_reset, [data, data]))
    assert sorted(result["status"] for result in results) == ["error", "pending"]
    assert layout._progress.blocked
    _proof(layout)
    assert layout._progress.blocked and state.last()["generation"] == data["generation"]
    _proof(layout, receipt="check")
    assert state.last()["generation"] == data["generation"] + 1 and state.last()["cells"] == "..."
    assert layout._progress.paused and not layout._progress.ready(time.time())
    assert layout.cmd_reset(data)["status"] == "error"
    publish(layout, "execution", **job, stage="done", cmd_seq=23)
    assert state.last()["recovery_required"] and layout._progress.blocked
    assert not state.last()["done"]
