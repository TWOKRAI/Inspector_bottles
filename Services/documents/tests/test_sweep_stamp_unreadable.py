"""Нечитаемая отметка прохода пускает проход (1.5i, ревью этапа 5, находка 2).

Контракт ``retention.md``: отметка не читается или не конечна → проход берётся. Целое ``mono`` больше
``1e308`` бросало ``OverflowError`` из ``float()`` мимо перехвата: ``claim_pass`` бросал всегда, и общее
хранилище не убиралось никогда.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from Services.documents.wiring import make_journal_storage


@pytest.mark.parametrize(
    "raw",
    [
        '{"rev": "r1", "mono": 1' + "0" * 400 + "}",
        '{"rev": "r1", "mono": 1e999}',
        '{"rev": "r1", "mono": "x"}',
        '{"rev": "r1", "mono": true}',
        "[]",
        "null",
        "{",
    ],
    ids=["int-1e400", "float-inf", "str", "bool", "list", "null", "broken"],
)
def test_unreadable_stamp_lets_the_pass(tmp_path, raw):
    db = tmp_path / "documents.db"
    storage = make_journal_storage({"db_path": str(db)})
    try:
        assert storage.claim_pass("r1", 100.0, lambda: 1000.0) is True
        # Читаемая отметка (r1, 1000.0) при 1010.0 не пустила бы: 10 < 100.
        assert storage.claim_pass("r1", 100.0, lambda: 1010.0) is False
        with closing(sqlite3.connect(str(db), timeout=10.0)) as conn, conn:
            assert conn.execute("UPDATE journal_meta SET value = ? WHERE key = 'sweep_stamp'", (raw,)).rowcount == 1
        assert storage.claim_pass("r1", 100.0, lambda: 1010.0) is True
    finally:
        storage.close()
