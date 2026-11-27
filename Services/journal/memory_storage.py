"""Хранилище журнала в памяти ``MemoryStorage`` — реализация ``IJournalStorage``.

Строка фабрики для конфига: ``Services.journal.memory_storage:make``.
Объём 1.1 и способности — ``contract-v1.md``, раздел «Хранилище в памяти»: запись пачкой,
чтение по ``journal`` / ``after`` / ``limit`` в порядке ``pos``, курсоры, уборка. ``where``,
``since``, ``until``, ``order`` (кроме ``[["pos", "asc"]]``) и ``text`` → ``unsupported``
(``where``/``since``/``until``/``order`` — задача 1.2).

Данные видит только свой процесс. Все операции — под одним замком экземпляра.
"""

from __future__ import annotations

import bisect
import json
import threading
import uuid
from typing import Any

from .interfaces import (
    ERROR_BAD_QUERY,
    ERROR_UNSUPPORTED,
    LIMIT_DEFAULT,
    LIMIT_MAX,
    QUERY_KEYS,
)

# Ключи запроса, которых хранилище в 1.1 не умеет (``order`` — кроме порядка по ``pos``).
_UNSUPPORTED_KEYS = ("where", "since", "until", "text", "fields")
_POS_ASC = [["pos", "asc"]]


def _pos_of(record: dict) -> int:
    return record["pos"]


class MemoryStorage:
    """Хранилище в памяти своего процесса; контракт — ``IJournalStorage``.

    ``epoch`` — uuid экземпляра; ``pos`` — сквозной счётчик, уборка его не сбрасывает.
    ``close`` данных не стирает: чтение после него работает, запись — нет.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._epoch = uuid.uuid4().hex
        self._pos = 0
        self._rows: dict[str, list[dict]] = {}  # журнал → записи по возрастанию pos
        self._closed = False

    # -- запись ------------------------------------------------------------

    def write_batch(self, records: list[dict]) -> int:
        """Всё или ничего: вся пачка проверяется и сериализуется ДО первой вставки.

        ``data`` сериализуется строго (``ensure_ascii=False``, ``allow_nan=False``, без ``default``):
        не-JSON, NaN, цикл → исключение, не записано ничего. Хранится текст JSON — писатель с
        хранилищем объектов не делит.
        """
        rows: list[dict] = []
        for record in list(records):
            if not isinstance(record, dict) or not isinstance(record.get("journal"), str):
                raise ValueError("MemoryStorage.write_batch: запись без строкового 'journal'")
            row = dict(record)
            row.pop("cursor", None)
            row["data"] = json.dumps(row.get("data", {}), ensure_ascii=False, allow_nan=False)
            rows.append(row)
        with self._lock:
            if self._closed:
                raise RuntimeError("MemoryStorage закрыто: запись не принимается")
            for row in rows:
                self._pos += 1
                row["pos"] = self._pos
                self._rows.setdefault(row["journal"], []).append(row)
        return len(rows)

    # -- чтение ------------------------------------------------------------

    def read(self, q: dict) -> dict:
        after = q.get("after") if isinstance(q, dict) else None
        echo = after if isinstance(after, str) else ""
        problem = self._check_query(q)
        if problem is not None:
            code, detail = problem
            return _page([], echo, False, {"code": code, "detail": detail})
        limit = q.get("limit", LIMIT_DEFAULT)
        after_pos = self._parse_after(after)
        if after_pos is None:
            return _page([], echo, False, {"code": ERROR_BAD_QUERY, "detail": "неразборчивый курсор 'after'"})
        with self._lock:
            rows = self._rows.get(q["journal"], [])
            start = bisect.bisect_right(rows, after_pos, key=_pos_of)
            chosen = rows[start : start + limit]
            has_more = start + limit < len(rows)
            out = [self._export(row) for row in chosen]
        next_cursor = out[-1]["cursor"] if out else echo
        return _page(out, next_cursor, has_more, None)

    def _check_query(self, q: Any) -> tuple[str, str] | None:
        if not isinstance(q, dict):
            return ERROR_BAD_QUERY, "запрос не dict"
        unknown = sorted(str(k) for k in q if k not in QUERY_KEYS)
        if unknown:
            return ERROR_BAD_QUERY, f"неизвестные ключи запроса: {unknown}"
        journal = q.get("journal")
        if isinstance(journal, list):
            return ERROR_UNSUPPORTED, "список журналов — задача 2.5"
        if not isinstance(journal, str) or not journal:
            return ERROR_BAD_QUERY, "нет 'journal'"
        limit = q.get("limit", LIMIT_DEFAULT)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= LIMIT_MAX:
            return ERROR_BAD_QUERY, f"'limit' вне 1…{LIMIT_MAX}"
        after = q.get("after")
        if after is not None and not isinstance(after, str):
            return ERROR_BAD_QUERY, "'after' не строка"
        for key in _UNSUPPORTED_KEYS:
            if key in q:
                return ERROR_UNSUPPORTED, f"'{key}' хранилище в памяти не умеет"
        if "order" in q and q["order"] != _POS_ASC:
            return ERROR_UNSUPPORTED, "порядок кроме [['pos', 'asc']] — задача 1.2"
        return None

    def _parse_after(self, after: str | None) -> int | None:
        """Позиция после курсора: ``None``/``""`` → 0 (с начала), неразборчиво → ``None``.

        Курсор чужой эпохи (хранилище создано заново) читается с начала; признак
        ``lost`` для этого — задача 1.2.
        """
        if after is None or after == "":
            return 0
        try:
            cursor = json.loads(after)
            epoch, pos = cursor["epoch"], cursor["pos"]
        except (ValueError, TypeError, KeyError, RecursionError):  # «[" * 200000 → RecursionError
            return None
        if not isinstance(epoch, str) or not isinstance(pos, int) or isinstance(pos, bool) or pos < 0:
            return None
        return pos if epoch == self._epoch else 0

    def _export(self, row: dict) -> dict:
        out = dict(row)
        out["data"] = json.loads(row["data"])  # каждому читателю — своя копия
        pos = row["pos"]
        out["cursor"] = json.dumps({"epoch": self._epoch, "key": [pos], "pos": pos}, separators=(",", ":"))
        return out

    # -- способности, уборка, закрытие ------------------------------------

    def capabilities(self) -> dict:
        return {
            "shared": False,
            "durable": False,
            "filter": [],
            "filter_ops": [],
            "sort": ["pos"],
            "text": False,
            "data_filter": False,
            "count": False,
            "cap": True,
            "retention": True,
        }

    def purge(
        self,
        journal: str,
        *,
        older_than_ts: float | None = None,
        keep_last: int | None = None,
    ) -> int:
        if older_than_ts is None and keep_last is None:
            return 0
        with self._lock:
            rows = self._rows.get(journal)
            if not rows:
                return 0
            before = len(rows)
            if older_than_ts is not None:
                rows = [row for row in rows if not _ts_of(row) < older_than_ts]
            if keep_last is not None and len(rows) > max(0, keep_last):
                rows = rows[len(rows) - max(0, keep_last) :]
            self._rows[journal] = rows
            return before - len(rows)

    def close(self) -> None:
        with self._lock:
            self._closed = True


def _ts_of(row: dict) -> float:
    ts = row.get("ts", 0.0)
    return float(ts) if isinstance(ts, int | float) and not isinstance(ts, bool) else 0.0


def _page(records: list[dict], next_cursor: str, has_more: bool, error: dict | None) -> dict:
    return {
        "v": 1,
        "records": records,
        "next": next_cursor,
        "has_more": has_more,
        "lost": False,
        "dropped": 0,
        "error": error,
    }


def make(config: dict[str, Any]) -> MemoryStorage:
    """Фабрика хранилища: ``storages.<имя> = {"factory": "...memory_storage:make", "config": {...}}``."""
    return MemoryStorage()
