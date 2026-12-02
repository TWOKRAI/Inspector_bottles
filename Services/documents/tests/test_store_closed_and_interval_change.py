"""Закрытое хранилище и смена периода уборки между проходами (1.5i, ревью этапа 5, п. 5б, 5в).

(б) Закреплено поведение кода на сегодня (``Services/documents/store.py``): проверка аргументов — до проверки
«закрыто», затем ``StorageFailure`` с ``failure_cause="StoreClosed"``; отметка и строки в файле не меняются.

(в) ``contract/retention.md`` L189–191: ``min_age`` считает вызывающий — ``interval − min(60, interval / 10)``.
Период 3600 → 3540, период 600 → 540. Хранилище периода не знает: решает только переданный ``min_age`` и отметка.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from Services.documents.wiring import make_journal_storage
from Services.journal.interfaces import StorageFailure


def _sql(path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute(query).fetchall()


def _stamp(db) -> dict:
    rows = _sql(db, "SELECT value FROM journal_meta WHERE key = 'sweep_stamp'")
    assert len(rows) == 1, rows
    return json.loads(rows[0][0])


def _count(db) -> int:
    return _sql(db, "SELECT COUNT(*) FROM documents")[0][0]


class _Now:
    """``now`` для ``claim_pass``: отдаёт заданное значение и считает вызовы."""

    def __init__(self, value: float) -> None:
        self.value = value
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return self.value


# -- (б) закрытое хранилище --------------------------------------------------------------


def test_claim_pass_on_a_closed_store(tmp_path):
    """Закрыто: ``StorageFailure`` ``claim_pass``/``StoreClosed``, ``now()`` не зван, отметка в файле прежняя."""
    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db)})
    try:
        assert store.claim_pass("r1", 3540.0, _Now(1000.0)) is True
        store.close()
        now = _Now(99_999.0)
        with pytest.raises(StorageFailure) as caught:
            store.claim_pass("r1", 0.0, now)
        failure = caught.value
        assert (str(failure), failure.action, failure.failure_cause, failure.failure_code, failure.removed) == (
            "DocumentStore закрыто: отметка прохода не берётся",
            "claim_pass",
            "StoreClosed",
            "",
            0,
        )
        assert now.calls == 0
        assert _stamp(db)["rev"] == "r1"
        assert _stamp(db)["mono"] == 1000.0
        # Аргументы проверяются раньше «закрыто»: на закрытом — ValueError, как на открытом.
        with pytest.raises(ValueError, match="rev"):
            store.claim_pass("", 0.0, now)
        with pytest.raises(ValueError, match="min_age_sec"):
            store.claim_pass("r1", -1.0, now)
        with pytest.raises(ValueError, match="min_age_sec"):
            store.claim_pass("r1", float("nan"), now)
        assert now.calls == 0
    finally:
        store.close()


def test_write_batch_sync_on_a_closed_store(tmp_path):
    """Закрыто: ``StorageFailure`` ``write_batch``/``StoreClosed`` и для пустой пачки; строк в файле не прибавилось."""
    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db)})
    try:
        assert store.write_batch_sync([{"journal": "verdict", "event": "e"}], 2.0) == 1
        store.close()
        for records in ([{"journal": "verdict", "event": "e"}] * 3, []):
            with pytest.raises(StorageFailure) as caught:
                store.write_batch_sync(records, 2.0)
            failure = caught.value
            assert (str(failure), failure.action, failure.failure_cause, failure.failure_code) == (
                "DocumentStore закрыто: запись не принимается",
                "write_batch",
                "StoreClosed",
                "",
            )
        assert _count(db) == 1
        # Срок проверяется раньше «закрыто».
        with pytest.raises(ValueError, match="wait_sec"):
            store.write_batch_sync([{"journal": "verdict", "event": "e"}], float("inf"))
        # Повторное закрытие — не ошибка.
        store.close()
        assert _count(db) == 1
    finally:
        store.close()


# -- (в) смена периода между проходами ---------------------------------------------------


def test_interval_change_between_passes(tmp_path):
    """Период 3600 → 600 → 3600 на одной ревизии: каждый проход решает свой ``min_age`` от последней отметки."""
    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db)})
    try:
        # Период 3600 → min_age 3540.
        assert store.claim_pass("r1", 3540.0, _Now(1000.0)) is True
        assert _stamp(db)["mono"] == 1000.0
        assert store.claim_pass("r1", 3540.0, _Now(1539.0)) is False

        # Период 600 → min_age 540: граница от отметки прохода периода 3600.
        assert store.claim_pass("r1", 540.0, _Now(1539.0)) is False
        assert _stamp(db)["mono"] == 1000.0
        assert store.claim_pass("r1", 540.0, _Now(1540.0)) is True
        assert _stamp(db)["mono"] == 1540.0
        assert store.claim_pass("r1", 540.0, _Now(2079.0)) is False
        assert store.claim_pass("r1", 540.0, _Now(2080.0)) is True
        assert _stamp(db)["mono"] == 2080.0

        # Снова 3600 → min_age 3540: срок периода 600 уже не пускает.
        assert store.claim_pass("r1", 3540.0, _Now(2620.0)) is False
        assert store.claim_pass("r1", 3540.0, _Now(5619.0)) is False
        assert _stamp(db)["mono"] == 2080.0
        assert store.claim_pass("r1", 3540.0, _Now(5620.0)) is True
        stamp = _stamp(db)
        assert (stamp["rev"], stamp["mono"]) == ("r1", 5620.0)
    finally:
        store.close()
