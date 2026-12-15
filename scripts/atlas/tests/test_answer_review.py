from copy import deepcopy

import pytest

from scripts.evaluate_atlas_search import summarize_answers


@pytest.fixture
def review():
    case = dict(id="q", conditions=["known", "unknown"], refusal="no run", edit="a.py")
    row = dict(
        id="q",
        refs=["a.py:1", "b.md:2"],
        support=[[1], [2]],
        rejected=[],
        false_binding=False,
        false_claim=False,
        useful_refusal=True,
        edit="a.py",
        first=2,
        calls=[dict(bytes=3, ms=10, hidden=False), dict(bytes=8, ms=20, hidden=False)],
        answer_ms=35,
    )
    return dict(cases=[case], answers=[dict(deepcopy(row), mode=m) for m in ("git", "atlas", "next")])


def test_separate_conditions_refusals_edits_and_cost(review):
    review["answers"][1].update(edit="b.md", support=[[1], []], rejected=[2])
    review["answers"][2].update(false_binding=True)
    stats = summarize_answers(review)
    git, atlas, other = (stats[m] for m in ("git", "atlas", "next"))
    assert git["complete"] == git["useful_refusal"] == git["correct_edit"] == 1
    assert git["median_bytes"] == 11 and git["median_first_ms"] == 20
    assert atlas["supported"] == atlas["refs_ok"] == 1
    assert atlas["correct_edit"] == atlas["complete"] == 0
    assert other["false_binding"] == other["false_claim"] == 1
    assert other["useful_refusal"] == other["complete"] == 0


def test_refusal_without_evidence_is_not_useful(review):
    review["answers"][0].update(first=0, refs=[], support=[[], []])
    git = summarize_answers(review)["git"]
    assert git["median_first_ms"] is None
    assert git["complete"] == git["useful_refusal"] == git["first_count"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"support": [[1]]},
        {"support": [[0], [1]]},
        {"rejected": [2]},
        {"false_binding": None},
        {"first": 3},
        {"first": 0},
        {"refs": [], "support": [[], []]},
        {"support": [[True], [2]]},
        {"calls": [dict(bytes=3, ms=10, hidden=False), dict(bytes=8, ms=20, hidden=True)]},
        {"answer_ms": 19},
        {"id": "unknown"},
        {"mode": "next"},
    ],
)
def test_bad_answer_record(review, change):
    review["answers"][0].update(change)
    with pytest.raises(ValueError):
        summarize_answers(review)


def test_missing_control(review):
    review["answers"].pop(0)
    with pytest.raises(ValueError, match="incomplete comparison"):
        summarize_answers(review)


def test_reading_does_not_mix_with_search(review):
    review["comparison"] = "reading"
    with pytest.raises(ValueError):
        summarize_answers(review)
    for row, name in zip(review["answers"], ("plain", "near", "read"), strict=True):
        row["mode"] = name
    assert summarize_answers(review)["read"]["complete"] == 1
