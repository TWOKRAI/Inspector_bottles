"""Purpose: Проверить вход оператора при отсутствии кадров после запуска и при гонке с остановкой."""

import time
from itertools import permutations

import pytest

from .outcome_fixture import complete
from .test_state_progress import _disc, _feed, _make

__all__ = []


def test_register_after_boot_before_any_frame():
    layout, _, state = _make("МИР")
    layout._reg.target_word = "ИРА"
    p = layout._progress
    layout.receive_outcomes(
        "execution",
        layout._test_sources["execution"].snapshot(
            time.time(), owner=p.owner, arm=p.arm, run_token=p.token, accepting=True, active=[]
        ),
    )
    assert state.last()["word"] == "ИРА" and not state.last()["pending_word"]
    assert _feed(layout, _disc("И", 3))["robot_job"]["slot"] == 0


@pytest.mark.parametrize("order", list(permutations(("placement", "return", "change", "shutdown"))))
def test_change_return_and_done_race(order):
    layout, _, state = _make("МИР", {"word_source": "new_word"})
    out = _feed(layout, _disc("М", 1))
    closed = False
    for step in order:
        if step == "placement":
            complete(layout, out)
        elif step == "shutdown":
            layout.request_stop(layout._ctx)
            closed = True
        else:
            result = _feed(layout, {"signal_1": True} if step == "return" else {"new_word": "ИРА"})
            assert "robot_job" not in result
            if closed:
                assert not {"robot_return_jobs", "return_intent"} & result.keys()
            if "robot_return_jobs" in result:
                assert result["robot_return_jobs"][0]["char"] == "М"
        assert state.last()["jobs_emitted"] == 1
        if state.last()["word"] == "ИРА":
            assert state.last()["cells"] == "..." and state.last()["in_flight"] == 0
    assert layout._closed and not layout._progress.ready(time.time())
