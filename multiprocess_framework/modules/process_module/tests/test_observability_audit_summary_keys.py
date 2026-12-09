# -*- coding: utf-8 -*-
"""Приёмочные тесты задачи 2.10: ``summary`` документа аудита называет изменённые ключи.

Написаны вслепую, до реализации. Источник — ``plans/2026-11-27_journal-unified-service/tasks/2.10.md``
(DESIGN и «Литералы»). Проверяется только поле ``summary`` документа, который ``ObservabilityAudit``
отдаёт приёмнику, и то, что остальные поля документа и запись кольца остались как были.

Каждый случай идёт на свежем объекте: одинаковые подряд записи схлопываются и вторую в приёмник не дают.
Ожидаемые строки записаны литералами.
"""

from __future__ import annotations

from typing import Any

import pytest

from multiprocess_framework.modules.process_module.configs.observability_audit import (
    ObservabilityAudit,
)

#: 80 знаков — ещё целиком; 81 — первые 79 и «…». Хвост различим, чтобы сдвиг на знак был виден.
_NAME_79 = "0123456789" * 7 + "012345678"
_NAME_80 = _NAME_79 + "9"
_NAME_81 = _NAME_80 + "Z"


def _emit(action: str, **fields: Any) -> tuple[dict, dict, ObservabilityAudit]:
    """Одна запись на свежем аудите: ``(документ приёмника, возвращённая запись, аудит)``."""
    documents: list[dict] = []

    def sink(document: dict) -> bool:
        documents.append(document)
        return True

    audit = ObservabilityAudit(sink=sink, clock=lambda: 1.0)
    entry = audit.record(action, origin="command:test", **fields)
    assert "document_failed" not in entry, entry
    assert len(documents) == 1, "предусловие: документ дошёл до приёмника"
    return documents[0], entry, audit


# ---------------------------------------------------------------------------
# Строки, которые отличаются от нынешних (красные до реализации)
# ---------------------------------------------------------------------------

_CHANGED = [
    # --- «Литералы» карточки ---
    pytest.param("touch", {"keys": ["a.b"]}, "touch a.b", id="lit-touch-one-key"),
    pytest.param(
        "reset",
        {"key": "logger", "keys": ["logger.a", "logger.b"]},
        "reset logger: logger.a, logger.b",
        id="lit-reset-key-and-leaves",
    ),
    pytest.param(
        "reset", {"key": "log_level", "keys": []}, "reset log_level (nothing removed)", id="lit-reset-nothing-removed"
    ),
    pytest.param("touch", {"keys": ["x"], "removed": ["y"]}, "touch x; removed y", id="lit-touch-removed"),
    pytest.param("expire", {"keys": ["a", "b"], "ok": False}, "expire a, b (failed)", id="lit-expire-failed"),
    pytest.param("touch", {"key": "", "keys": ["a"]}, "touch a", id="lit-empty-key"),
    pytest.param("reset", {"key": "a\nb", "keys": ["a\nb"]}, "reset a b", id="lit-newline-in-key-and-keys"),
    # --- какие действия берут список ---
    pytest.param("set", {"keys": ["a", "b"]}, "set a, b", id="list-set"),
    pytest.param("clear", {"keys": ["a", "b"]}, "clear a, b", id="list-clear"),
    pytest.param("persist", {"keys": ["a", "b"]}, "persist a, b", id="list-persist"),
    pytest.param("reset", {"keys": ["a", "b"]}, "reset a, b", id="list-reset-without-key"),
    pytest.param("persist", {"key": "p", "keys": ["a", "b"]}, "persist p: a, b", id="list-with-key"),
    pytest.param("touch", {"keys": ["b", "c", "a"]}, "touch b, c, a", id="list-keeps-record-order"),
    pytest.param(
        "reset",
        {"key": "logger", "keys": ["logger.a", "logger", "logger.b"]},
        "reset logger: logger.a, logger.b",
        id="list-drops-element-equal-to-key",
    ),
    # --- предел 5 имён ---
    pytest.param(
        "touch", {"keys": ["k1", "k2", "k3", "k4", "k5"]}, "touch k1, k2, k3, k4, k5", id="limit-exactly-five"
    ),
    pytest.param(
        "touch",
        {"keys": ["k1", "k2", "k3", "k4", "k5", "k6"]},
        "touch k1, k2, k3, k4, k5 +1",
        id="limit-six",
    ),
    pytest.param(
        "touch",
        {"keys": ["k1", "k2", "k3", "k4", "k5", "k6", "k7"]},
        "touch k1, k2, k3, k4, k5 +2",
        id="limit-seven",
    ),
    pytest.param(
        "set",
        {"key": "p", "keys": ["p", "k1", "k2", "k3", "k4", "k5"]},
        "set p: k1, k2, k3, k4, k5",
        id="limit-counts-after-dropping-key",
    ),
    pytest.param(
        "touch",
        {"keys": ["", "k1", "  ", "k2", "k3", "k4", "k5"]},
        "touch k1, k2, k3, k4, k5",
        id="limit-counts-after-dropping-empty",
    ),
    # --- приведение имени: пробельные, пустое, длина ---
    pytest.param("set", {"key": "  a \t\r\n  b  "}, "set a b", id="name-key-whitespace"),
    pytest.param("touch", {"keys": ["  x \n\t y  ", "z"]}, "touch x y, z", id="name-element-whitespace"),
    pytest.param("touch", {"keys": ["", " \n ", "a"]}, "touch a", id="name-blank-elements-dropped"),
    pytest.param("touch", {"keys": [_NAME_80]}, "touch " + _NAME_80, id="name-element-80-kept"),
    pytest.param("touch", {"keys": [_NAME_81]}, "touch " + _NAME_79 + "…", id="name-element-81-cut"),
    pytest.param("set", {"key": _NAME_80, "keys": ["z"]}, "set " + _NAME_80 + ": z", id="name-key-80-kept"),
    pytest.param("set", {"key": _NAME_81}, "set " + _NAME_79 + "…", id="name-key-81-cut"),
    pytest.param(
        "set",
        # 84 знака до схлопывания пробелов, 80 после: длина меряется по приведённому имени.
        {"key": "a" * 40 + "     " + "b" * 39, "keys": ["z"]},
        "set " + "a" * 40 + " " + "b" * 39 + ": z",
        id="name-length-after-whitespace",
    ),
    # --- removed: только touch ---
    pytest.param("touch", {"removed": ["y", "z"]}, "touch; removed y, z", id="removed-without-keys"),
    pytest.param("touch", {"keys": [], "removed": ["y"]}, "touch; removed y", id="removed-with-empty-keys"),
    pytest.param("touch", {"keys": ["x"], "removed": []}, "touch x", id="removed-empty-not-shown"),
    pytest.param(
        "touch",
        {"keys": ["x"], "removed": ["r1", "r2", "r3", "r4", "r5"]},
        "touch x; removed r1, r2, r3, r4, r5",
        id="removed-exactly-five",
    ),
    pytest.param(
        "touch",
        {"keys": ["x"], "removed": ["r1", "r2", "r3", "r4", "r5", "r6", "r7"]},
        "touch x; removed r1, r2, r3, r4, r5 +2",
        id="removed-limit",
    ),
    pytest.param("touch", {"keys": ["x"], "removed": {"clipped": 7}}, "touch x; removed …", id="removed-not-a-list"),
    pytest.param("set", {"keys": ["a"], "removed": ["ttl.a"]}, "set a", id="removed-hidden-for-set"),
    pytest.param("clear", {"keys": ["a"], "removed": ["b"]}, "clear a", id="removed-hidden-for-clear"),
    # --- пометки в конце строки ---
    pytest.param("set", {"key": "log_level", "ok": False}, "set log_level (failed)", id="failed-key-only"),
    pytest.param("rebuild", {"keys": ["a", "b"], "ok": False}, "rebuild (failed)", id="failed-rebuild"),
    pytest.param(
        "reset", {"key": "log_level", "keys": [], "ok": False}, "reset log_level (failed)", id="failed-beats-nothing"
    ),
    pytest.param(
        "touch",
        {"keys": ["x"], "removed": ["y"], "ok": False},
        "touch x; removed y (failed)",
        id="failed-after-removed",
    ),
]


@pytest.mark.parametrize(("action", "fields", "expected"), _CHANGED)
def test_summary_names_what_changed(action: str, fields: dict, expected: str) -> None:
    document, _, _ = _emit(action, **fields)

    assert document["summary"] == expected


def test_summary_marks_removed_that_audit_clipped() -> None:
    """Настоящий путь: огромный ``removed`` аудит сам заменяет меткой обрезки, не списком."""
    removed = [f"logger.removed_leaf_{i:05d}" for i in range(5000)]

    document, _, _ = _emit("touch", keys=["x"], removed=removed)

    assert not isinstance(document["removed"], list), "предусловие: аудит заменил список меткой обрезки"
    assert document["summary"] == "touch x; removed …"


# ---------------------------------------------------------------------------
# Сторожа: зелёные до реализации и обязаны остаться зелёными
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "fields", "expected"),
    [
        pytest.param("rebuild", {"keys": ["a", "b"]}, "rebuild", id="guard-rebuild-keys-not-named"),
        pytest.param("layer", {"key": "recipe", "keys": ["a", "b"]}, "layer recipe", id="guard-layer-keys-not-named"),
        pytest.param(
            "reset", {"key": "log_level", "keys": ["log_level"]}, "reset log_level", id="guard-reset-single-leaf"
        ),
        pytest.param("set", {"key": "log_level"}, "set log_level", id="guard-set-key"),
        # Ключ из одних пробельных: нынешний код уже отдаёт «set»; требование DESIGN 1 держим сторожем.
        pytest.param("set", {"key": " \n\t "}, "set", id="guard-blank-key-dropped"),
        pytest.param("expire", {"key": "scopes.SYSTEM"}, "expire scopes.SYSTEM", id="guard-expire-key-no-keys"),
    ],
)
def test_summary_guard(action: str, fields: dict, expected: str) -> None:
    document, _, _ = _emit(action, **fields)

    assert document["summary"] == expected


def test_guard_record_fields_and_ring_are_not_rewritten() -> None:
    """Приведение имён и пределы касаются только ``summary``: сами поля записи остаются сырыми."""
    raw_keys = ["a\nb", "  spaced  ", "", "n" * 81, "k1", "k2", "k3", "k4", "k5", "k6"]
    raw_removed = ["r1\nr2", "r" * 81, "", "r3", "r4", "r5", "r6"]

    document, entry, audit = _emit("touch", key="a\nb", keys=list(raw_keys), removed=list(raw_removed), ok=False)

    expected = {"key": "a\nb", "keys": raw_keys, "removed": raw_removed, "ok": False}
    assert {name: document[name] for name in expected} == expected
    assert len(audit.ring) == 1
    assert {name: audit.ring[-1][name] for name in expected} == expected
    assert {name: entry[name] for name in expected} == expected
