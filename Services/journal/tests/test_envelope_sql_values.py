"""Значение писателя в конверте не роняет чужие записи пачки (ревью 1.3e).

SQL-хранилище пишет пачку одной транзакцией: строка с суррогатом или целое вне int64 в любой колонке
теряло всю пачку. Проверяется наблюдаемое: соседи той же пачки читаются из хранилища, ``lost_sink`` 0.
Ожидаемые значения — литералы.
"""

from __future__ import annotations

from typing import Any

import pytest

from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

BROKEN = "a\ud800b"


@pytest.fixture
def journal(tmp_path):
    built = make_journal_sink(
        {
            "default_storage": "main",
            "storages": {
                "main": {
                    "factory": "Services.documents.wiring:make_journal_storage",
                    "config": {"db_path": str(tmp_path / "journal.db")},
                }
            },
            "journals": {"j": {}, "refusals": {"delivery": "queued", "retry": 0}},
            "commands": {"default": "refusals"},
        }
    )
    try:
        yield built
    finally:
        built.close()
        reset_current_journal()


def _batch(journal, probe: dict) -> int:
    """Одна пачка: сосед, проверяемая запись, сосед."""
    before = {"journal": "j", "event": "before"}
    after = {"journal": "j", "event": "after"}
    return journal.append_records([before, {"journal": "j", "event": "probe", **probe}, after])


def _records(journal, name: str = "j") -> list[dict]:
    page = journal.read({"journal": name})
    assert page["error"] is None, page
    return page["records"]


def _lost(journal) -> int:
    return sum(counters["lost_sink"] for counters in journal.stats()["journals"].values())


@pytest.mark.parametrize(
    "field",
    [
        "event",
        "level",
        "summary",
        "origin",
        "author",
        "subject",
        "subject_kind",
        "op",
        "job_id",
        "outcome",
        "reason_code",
        "reason",
        "source",
    ],
)
def test_surrogate_in_a_string_column_keeps_the_batch(journal, field: str) -> None:
    assert _batch(journal, {field: BROKEN}) == 3

    records = _records(journal)
    assert len(records) == 3
    assert (records[0]["event"], records[2]["event"]) == ("before", "after")
    assert records[1][field] == "a?b"
    assert _lost(journal) == 0


def test_surrogate_in_process_name_keeps_the_batch(journal) -> None:
    journal.bind_process(BROKEN)

    assert _batch(journal, {}) == 3

    assert [(r["process"], r["source"]) for r in _records(journal)] == [("a?b", "a?b")] * 3
    assert _lost(journal) == 0


def test_surrogate_in_journal_name_keeps_the_batch(journal) -> None:
    """Необъявленное имя пишется в хранилище по умолчанию — в одной пачке с объявленными."""
    assert _batch(journal, {"journal": BROKEN}) == 3

    assert [r["event"] for r in _records(journal)] == ["before", "after"]
    assert [r["event"] for r in _records(journal, "a?b")] == ["probe"]
    assert _lost(journal) == 0


@pytest.mark.parametrize(
    "value",
    [2**70, -(2**70), 2**63, -(2**63) - 1, 1e300],
    ids=["2_70", "minus_2_70", "int64_max_plus_1", "int64_min_minus_1", "float_1e300"],
)
def test_ref_seq_outside_int64_keeps_the_batch(journal, value: Any) -> None:
    assert _batch(journal, {"ref_seq": value}) == 3

    assert [(r["event"], r["ref_seq"]) for r in _records(journal)] == [("before", 0), ("probe", 0), ("after", 0)]
    assert journal.stats()["bad_field_values"] == 1
    assert _lost(journal) == 0


@pytest.mark.parametrize("value", [9223372036854775807, -9223372036854775808], ids=["max", "min"])
def test_ref_seq_at_int64_bounds_is_kept(journal, value: int) -> None:
    assert _batch(journal, {"ref_seq": value}) == 3

    assert _records(journal)[1]["ref_seq"] == value
    assert journal.stats()["bad_field_values"] == 0


def test_surrogate_subject_in_a_refusal_loses_no_other_refusal(journal) -> None:
    """Воспроизведение ревью: ``queued``, ``retry: 0``, суррогат в ``data["subject"]`` одного отказа."""
    for index in range(11):
        ctx = {
            "command": f"cmd.{index}",
            "refused_by": "key_missing",
            "tag": "",
            "sender": "",
            "data": {"subject": "\ud800" if index == 5 else f"item-{index}"},
        }
        journal.command_observer("refused", ctx)
    assert journal.flush(timeout=10.0) == {"written": 11, "lost": 0, "pending": 0}

    records = _records(journal, "refusals")
    assert [r["op"] for r in records] == [f"cmd.{index}" for index in range(11)]
    assert (records[5]["subject"], records[6]["subject"]) == ("?", "item-6")
    assert _lost(journal) == 0
