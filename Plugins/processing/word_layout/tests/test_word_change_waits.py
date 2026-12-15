"""Purpose: Спорная укладка не исчезает при обычной смене конфигурации или сбросе."""

import pytest

from .outcome_fixture import complete, publish
from .test_state_progress import _disc, _feed, _make

__all__ = []


def test_alpha_d_change_preserves_count_and_disk_identity():
    layout, _, state = _make("ПЕРЕМИРИЕ", {"word_source": "new_word"})
    for tid, ch in enumerate("ПЕРЕМИРИЕ", 1):
        complete(layout, _feed(layout, _disc(ch, tid)))
    assert state.last()["cells"] == "#########"
    _feed(layout, {"new_word": "МИР"})
    assert "robot_job" not in _feed(layout, _disc("М", 9))
    for tid, ch in enumerate("МИР", 10):
        complete(layout, _feed(layout, _disc(ch, tid)))
    assert state.last()["jobs_emitted"] == 12 and state.last()["cells"] == "###"
    assert state.last()["assembled"] == "МИР" and state.last()["done"]


def test_timeout_becomes_visible_hold_not_infinite_wait():
    layout, _, state = _make("МИР", {"word_source": "new_word"})
    key = _feed(layout, _disc("И", 3))["robot_job"]["job_id"]
    _feed(layout, {"new_word": "РОТ"})
    layout._progress.pending[key].deadline = 0
    _feed(layout, {})
    assert state.last()["pending_action"] == "recovery"
    assert state.last()["pending_word"] == "РОТ" and state.last()["cells"] == ".!."
    assert layout.cmd_reset({})["status"] == "error"


def test_two_in_flight_skip_and_commit_without_item():
    layout, _, state = _make("МИР", {"word_source": "new_word"})
    first, second = [_feed(layout, _disc(ch, i))["robot_job"] for i, ch in enumerate("МИ")]
    before = state.last()
    skipped = _disc("Р", 3)
    assert "robot_job" not in _feed(layout, dict(skipped, new_word="РОТ"))
    assert state.last()["pending_word"] == "РОТ" and state.last()["in_flight"] == 2
    for index, job in enumerate((second, first)):
        publish(layout, "execution", op="enqueue_job", job_id=job["job_id"], stage="cancelled", reason_code="stop")
        assert state.last()["word"] == ("МИР" if index == 0 else "РОТ")
    assert state.last()["generation"] == before["generation"] + 1
    assert state.last()["jobs_emitted"] == 2 and not state.last()["pending_word"]
    assert "robot_job" not in _feed(layout, skipped)
    assert _feed(layout, _disc("Р", 4))["robot_job"]["slot"] == 0


def test_port_register_latest_valid_wins_once():
    layout, _, state = _make("МИР", {"word_source": "new_word"})
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    layout._reg.target_word = "ИРА"
    _feed(layout, {"new_word": "РОТ"})
    assert state.last()["pending_word"] == "РОТ"
    layout._reg.target_word = "КОТ"
    _feed(layout, {"new_word": "   "})
    request = state.last()["request_id"]
    assert state.last()["pending_word"] == "КОТ"
    publish(layout, "execution", op="enqueue_job", job_id=key, stage="refused", reason_code="busy")
    assert state.last()["word"] == "КОТ" and state.last()["request_id"] == request


def test_late_placement_requires_clearance_even_after_repeated_request():
    layout, _, state = _make("МИР", {"word_source": "new_word"})
    job = _feed(layout, _disc("М", 1))
    _feed(layout, {"new_word": "РОТ"})
    complete(layout, job)
    assert "robot_job" not in _feed(layout, dict(_disc("Р", 2), new_word="РОТ"))
    assert state.last()["word"] == "МИР" and state.last()["cells"] == "#.."
    assert state.last()["pending_action"] == "clearance"
    assert layout.cmd_reset({})["status"] == "error"


def test_geometry_does_not_forget_old_positions():
    layout, _, state = _make("МИР")
    out = _feed(layout, _disc("И", 1))
    complete(layout, out)
    pose = out["robot_job"]
    layout._reg.pitch_mm += 50
    layout._reg.place_z_mm += 10
    assert "robot_job" not in _feed(layout, _disc("М", 2))
    assert state.last()["cells"] == ".#."
    batch = _feed(layout, {"signal_1": True})
    (returned,) = batch["robot_return_jobs"]
    for axis in ("x_mm", "y_mm", "z_mm"):
        assert returned[axis] == pose["place_" + axis]
    complete(layout, batch)
    assert state.last()["cells"] == "..." and not state.last()["pending_action"]
    assert _feed(layout, _disc("И", 3))["robot_job"]["place_z_mm"] == pose["place_z_mm"] + 10


@pytest.mark.parametrize("change", ["port", "register", "geometry", "same", "return", "resume"])
def test_hold_survives_all_implicit_resets(change):
    layout, _, state = _make("МИР", {"word_source": "new_word"})
    key = _feed(layout, _disc("М", 1))["robot_job"]["job_id"]
    # Ушедшая на исполнение команда имеет прежнюю пару, даже когда пауза очистила заголовок.
    arm, token = layout._progress.arm, layout._progress.token
    publish(layout, "transfer", op="enqueue_job", job_id=key, stage="unknown", reason_code="transfer.timeout")
    before = state.last()
    assert before["cells"] == "!.." and before["recovery_required"]
    item = _disc("И", 2)
    if change == "port":
        item["new_word"] = "ИРА"
    elif change == "register":
        layout._reg.target_word = "ИРА"
    elif change == "geometry":
        layout._reg.pitch_mm += 5
    elif change == "same":
        item["new_word"] = "МИР"
    elif change == "return":
        item["signal_1"] = True
    else:
        layout.pause(layout._ctx)
        layout.resume(layout._ctx)
    out = _feed(layout, item)
    assert not {"robot_job", "robot_return_jobs", "return_intent"} & out.keys()
    assert layout.cmd_reset({})["status"] == "error"
    publish(layout, "execution", op="enqueue_job", job_id=key, arm=arm, run_token=token, stage="done", cmd_seq=73)
    after = state.last()
    assert after["late_outcomes"][-1]["job_id"] == key
    for field in ("cells", "hold_reason", "fault_job_id", "jobs_emitted", "recovery_required", "last_job_outcome"):
        assert after[field] == before[field], field
    assert not after["done"] and after["slots_filled"] == 0
    assert layout.cmd_reset({})["status"] == "error"
    assert layout.readiness(layout._ctx)[0]["subject"] == "robot_main"
