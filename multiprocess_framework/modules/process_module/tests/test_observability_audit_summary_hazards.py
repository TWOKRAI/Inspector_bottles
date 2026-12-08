# -*- coding: utf-8 -*-
"""Опасности ``summary`` документа аудита (Task 2.10), тесты автора.

Приёмку литералов держит ``test_observability_audit_summary_keys.py``. Здесь — то, что ломается тише:
построение строки не вправе отменить документ, строка берётся из записи, а не из подогнанного документа,
длина ограничена при любом входе, и уточнения лида а) — г).
"""

from __future__ import annotations

from typing import Any

import pytest

from multiprocess_framework.modules.process_module.configs.observability_audit import (
    ObservabilityAudit,
)


def _emit(action: str, **fields: Any) -> tuple[dict, dict]:
    """Одна запись на свежем аудите: ``(документ приёмника, запись)``."""
    documents: list[dict] = []
    audit = ObservabilityAudit(sink=documents.append, clock=lambda: 1.0)
    entry = audit.record(action, origin="command:test", **fields)
    assert len(documents) == 1, "документ не дошёл до приёмника"
    return documents[0], entry


class _NoStr:
    """Объект, чей ``str()`` бросает; ``repr()`` обычный, поэтому ``_clip`` отдаёт список как есть."""

    def __str__(self) -> str:
        raise RuntimeError("str() сломан")


def test_summary_failure_does_not_cancel_the_document() -> None:
    """``removed`` не приводится к ``str``: смена уже произошла, документ обязан уйти."""
    bad = _NoStr()

    document, entry = _emit("touch", keys=["x"], removed=[bad])

    assert document["summary"] == "touch (summary failed)"
    assert document["keys"] == ["x"]
    assert document["removed"] == [bad]
    assert "document_failed" not in entry


def test_summary_is_built_from_the_record_not_from_the_fitted_document() -> None:
    """Список больше бюджета документа: в ``data`` маркер обрезки, а имена в строке остаются."""
    keys = [f"logger.leaf_{i:05d}" for i in range(2000)]

    document, _ = _emit("touch", keys=keys)

    assert document["keys"]["_truncated"] is True, "предусловие: документ подогнан под бюджет"
    assert document["summary"] == (
        "touch logger.leaf_00000, logger.leaf_00001, logger.leaf_00002, logger.leaf_00003, logger.leaf_00004 +1995"
    )


def test_summary_length_is_bounded_for_huge_names() -> None:
    """Журнал ``summary`` по длине не режет: потолок держат только пределы имени и списка."""
    keys = [f"{i}" + "k" * 10_000 for i in range(50)]
    removed = [f"{i}r" for i in range(7)]

    document, _ = _emit("touch", key="q" * 10_000, keys=keys, removed=removed, ok=False)

    # "touch " 6 + key 80 + ": " 2 + 5 имён по 80 + 4 разделителя по 2 + " +45" 4
    # + "; removed 0r, 1r, 2r, 3r, 4r +2" 31 + " (failed)" 9
    assert len(document["summary"]) == 540


def test_key_is_compared_before_the_length_cut() -> None:
    """Два длинных имени с общими 79 знаками — разные: совпадающее с ``key`` выброшено, другое названо."""
    head = "h" * 79

    document, _ = _emit("set", key=head + "AA", keys=[head + "AA", head + "BB"])

    assert document["summary"] == "set " + head + "…: " + head + "…"


def test_key_is_compared_after_whitespace_collapse() -> None:
    document, _ = _emit("reset", key="a  b", keys=["a\nb", "c"])

    assert document["summary"] == "reset a b: c"


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        pytest.param({"key": "log_level", "keys": [""]}, "reset log_level", id="blank-element"),
        pytest.param({"key": "log_level"}, "reset log_level", id="no-keys"),
    ],
)
def test_nothing_removed_needs_a_present_and_empty_list(fields: dict, expected: str) -> None:
    document, _ = _emit("reset", **fields)

    assert document["summary"] == expected


def test_nothing_removed_is_only_for_reset() -> None:
    document, _ = _emit("clear", keys=[])

    assert document["summary"] == "clear"


@pytest.mark.parametrize(
    ("removed", "expected"),
    [
        pytest.param(["", " \n "], "touch x", id="all-blank"),
        pytest.param(["  a \n b ", "", "r" * 81], "touch x; removed a b, " + "r" * 79 + "…", id="flat-and-cut"),
        pytest.param(["", "1", "2", "3", "4", "5"], "touch x; removed 1, 2, 3, 4, 5", id="limit-after-blank"),
    ],
)
def test_removed_names_follow_the_name_rules(removed: list, expected: str) -> None:
    document, _ = _emit("touch", keys=["x"], removed=removed)

    assert document["summary"] == expected


def test_repeated_names_are_kept() -> None:
    document, _ = _emit("touch", keys=["a", "a"])

    assert document["summary"] == "touch a, a"


def test_values_never_reach_the_summary() -> None:
    """Только имена: значение (в том числе секрет) остаётся в ``data``."""
    document, _ = _emit("set", key="auth.token", value="s3cr3t")

    assert document["summary"] == "set auth.token"
    assert document["value"] == "s3cr3t"
