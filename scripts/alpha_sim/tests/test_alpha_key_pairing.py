"""Purpose: Проверить пары диск → ключ → номер команды в α по открытым входам судьи P5c."""

import pytest

from scripts.alpha_sim import logic
from scripts.alpha_sim.tests import test_p4_alpha_logic as legacy

__all__ = []


def _case():
    # В случае D взяты М, И, Р на позициях 2, 4, 5. Остальные диски пропущены.
    data = legacy._d_inputs()
    for pos, number in ((1, 10), (3, 11), (4, 12)):
        data["lines"][pos] += f" job=owner-{number}"
    blocks = [
        ["# job=owner-10 cmd_seq=40", *legacy._cvt_block(40, 61136, 64236)],
        ["# job=owner-11 cmd_seq=53", *legacy._cvt_block(53, 62236, 63636)],
        ["# job=owner-12 cmd_seq=67", *legacy._cvt_block(67, 63336, 65136)],
    ]
    return data, blocks


def _judge(data, blocks):
    jobs = logic.parse_cvt_jobs([line for block in blocks for line in block])
    return logic.judge_case("D", [data["word_line"], *data["lines"]], jobs, data["regs"], data["feed"], data["before"])


def test_missing_second_disk_does_not_shift_remaining_pairs():
    data, blocks = _case()
    del data["lines"][1]  # Потеряна только строка М. Задание М осталось в обмене.
    result = _judge(data, blocks)
    assert not result.ok
    assert [row.index for row in result.rows] == [1, 2, 3, 4, 5]
    assert [row.index for row in result.rows if not row.ok] == [2]
    assert any(c.check == "lines.count" and not c.ok for c in result.checks)


def test_matching_uses_keys_even_if_exchange_order_differs():
    data, blocks = _case()
    assert _judge(data, blocks).ok
    assert _judge(data, [blocks[2], blocks[0], blocks[1]]).ok
    # Координаты в исходном порядке по-прежнему верны, но ключи переставлены.
    data["lines"][1] = data["lines"][1].replace("owner-10", "owner-11")
    data["lines"][3] = data["lines"][3].replace("owner-11", "owner-10")
    result = _judge(data, blocks)
    assert not result.ok
    assert [row.index for row in result.rows if not row.ok] == [2, 4]


@pytest.mark.parametrize("damage", ["missing", "foreign", "seq", "duplicate_job", "duplicate_disk", "ambiguous_seq"])
def test_broken_key_chain_never_falls_back_to_position(damage):
    data, blocks = _case()
    if damage == "missing":
        del blocks[1][0]
    elif damage == "foreign":
        blocks[1][0] = "# job=other-11 cmd_seq=53"
    elif damage == "seq":
        blocks[1][0] = "# job=owner-11 cmd_seq=530"
    elif damage == "duplicate_job":
        blocks[1][0] = "# job=owner-10 cmd_seq=53"
    elif damage == "duplicate_disk":
        data["lines"][3] = data["lines"][3].replace("owner-11", "owner-10")
    else:
        blocks[1].insert(0, "# job=other-11 cmd_seq=53")
    result = _judge(data, blocks)
    assert not result.ok
    assert any(row.index == 4 and not row.ok for row in result.rows)
    assert any(row.index == 5 and row.ok for row in result.rows)


def test_repeated_full_block_cannot_be_counted_as_another_disk():
    data, blocks = _case()
    blocks.insert(2, blocks[1].copy())
    result = _judge(data, blocks)
    assert not result.ok
    assert any(c.check == "jobs.count" and not c.ok for c in result.checks)
    assert any(row.index == 5 and row.ok for row in result.rows)


def test_legacy_journals_without_keys_remain_readable():
    data, blocks = _case()
    assert _judge(legacy._d_inputs(), [block[1:] for block in blocks]).ok
    assert not _judge(data, [block[1:] for block in blocks]).ok
    assert not _judge(legacy._d_inputs(), blocks).ok


def test_invalid_key_in_both_logs_is_not_a_valid_pair():
    data, blocks = _case()
    data["lines"][1] = data["lines"][1].replace("owner-10", "bad/key")
    blocks[0][0] = "# job=bad/key cmd_seq=40"
    result = _judge(data, blocks)
    assert [row.index for row in result.rows if not row.ok] == [2]
