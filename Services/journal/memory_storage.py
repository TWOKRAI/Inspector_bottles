"""Хранилище журнала в памяти ``MemoryStorage`` — реализация ``IJournalStorage``.

Строка фабрики для конфига: ``Services.journal.memory_storage:make``; ключ конфига ``max_rows_per_journal``
(1.5g, поправка 73) — потолок строк на журнал, умолчание 100 000, ``None`` — без потолка.
Литералы — ``contract-v1.md`` плана ``plans/2026-11-27_journal-unified-service``: «Чтение»,
«Хранилище в памяти», «Порядок и тождество», «Политика хранилища через порт», дополнения
поправок 35 и 39 (новее всех). Умеет: запись пачкой, чтение с ``where`` / ``since`` / ``until`` /
``order`` / ``after`` / ``limit``, ``lost``, уборку, политику. ``text``, ``fields`` и список
журналов → ``unsupported``.

Данные видит только свой процесс. Изменения — под одним замком экземпляра; чтение берёт под
замком только снимок списка строк и отметку уборки, отбор и сортировка идут без замка (строку
после вставки никто не меняет). Писатель и читатель объектов с хранилищем не делят: ``data``
хранится текстом JSON, поля конверта — скаляры своего типа (иное — отказ всей пачки).
"""

from __future__ import annotations

import bisect
import functools
import json
import operator
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from multiprocess_framework.modules._fallback import FallbackLogger

from .interfaces import FILTER_OPS
from .storage_query import (
    FILTER_KINDS,
    SORT_KINDS,
    BadQuery,
    ReadPlan,
    export_cursor,
    page,
    plan_read,
    say_or_collect,
    stored_row,
)

_log = FallbackLogger(__name__)

# Потолок строк на журнал по умолчанию (1.5g).
_CAP_DEFAULT = 100_000

# Разбор запроса и строки — ``storage_query.py`` (общий с SQL-хранилищем, задача 1.4); здесь —
# предикаты отбора, порядок и хранение.
_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "gte": operator.ge,
    "lte": operator.le,
    "gt": operator.gt,
    "lt": operator.lt,
}


@dataclass(slots=True)
class _Plan:
    """Разобранный запрос ``read`` и предикаты его отбора."""

    q: ReadPlan
    conditions: list[tuple[str, Callable[[Any], bool]]]


def _pos_of(record: dict) -> int:
    return record["pos"]


class MemoryStorage:
    """Хранилище в памяти своего процесса; контракт — ``IJournalStorage``.

    ``epoch`` — uuid экземпляра; ``pos`` — сквозной счётчик, уборка его не сбрасывает.
    ``close`` данных не стирает: чтение и ``policy`` после него работают, ``write_batch`` и
    ``set_policy`` бросают.

    ``max_rows_per_journal`` (1.5g) — потолок строк на каждый журнал (``int`` >= 1) или ``None`` — без
    потолка; негодные значения конфига отсеивает ``make``. Запись сверх потолка вытесняет самые старые по
    ``pos`` строки этого журнала; курсор, не видевший вытесненного, читается с ``lost``.
    """

    def __init__(self, max_rows_per_journal: int | None = _CAP_DEFAULT) -> None:
        self._cap = max_rows_per_journal
        self._evicted: dict[str, int] = {}  # журнал → сколько строк вытеснил потолок (не purge)
        self._lock = threading.Lock()
        self._epoch = uuid.uuid4().hex
        self._pos = 0
        self._rows: dict[str, list[dict]] = {}  # журнал → записи по возрастанию pos
        self._purged: dict[str, int] = {}  # журнал → наибольшая pos, удалённая уборкой или потолком
        self._policy = "{}"  # текст JSON последней политики
        self._closed = False

    # -- запись ------------------------------------------------------------

    def write_batch(self, records: list[dict]) -> int:
        """Всё или ничего: вся пачка проверяется и сериализуется ДО первой вставки.

        ``data`` сериализуется строго (``ensure_ascii=False``, ``allow_nan=False``, без ``default``):
        не-JSON, NaN, цикл → исключение, не записано ничего. Отсутствующее поле конверта получает
        умолчание ``ENVELOPE_V1_FIELDS``; ключ вне конверта (кроме ``pos``, ``cursor``) уходит в
        ``data`` (поправки 35 и 39). Поле конверта не своего типа (число — конечное ``int``/``float``,
        представимое ``float``, не ``bool``; строка — ``str``; ``bool`` — ``bool``) → ``ValueError``,
        пачка не записана (ревью 1 задачи 1.2).
        Возврат — длина пачки, даже если потолок тут же вытеснил часть её строк.
        """
        rows = [stored_row(record) for record in list(records)]
        first_evicted: list[str] = []
        with self._lock:
            if self._closed:
                raise RuntimeError("MemoryStorage закрыто: запись не принимается")
            for row in rows:
                self._pos += 1
                row["pos"] = self._pos
                self._rows.setdefault(row["journal"], []).append(row)
            if self._cap is not None:  # вытеснение — в той же секции замка, что вставка
                first_evicted = self._evict(dict.fromkeys(row["journal"] for row in rows))
        # Строка лога — после замка хранилища; под замками имён журнала её не говорят: забирает сборщик.
        for journal in first_evicted:
            say_or_collect(
                _log,
                "хранилище журнала в памяти: журнал %r достиг потолка %d строк — старые вытесняются",
                journal[:128],
                self._cap,
            )
        return len(rows)

    def _evict(self, journals: dict[str, None]) -> list[str]:
        """Срезать начало списков сверх потолка; вернуть журналы, вытесненные впервые. Зовётся под ``_lock``.

        ``purge`` отсюда не зовётся: замок не реентерабельный, и ``purge`` проходит весь список. Удаление
        среза на месте безопасно для читателя — ``read`` берёт свою копию списка под этим же замком.
        """
        first: list[str] = []
        for journal in journals:
            rows = self._rows[journal]
            excess = len(rows) - self._cap
            if excess <= 0:
                continue
            self._purged[journal] = max(self._purged.get(journal, 0), rows[excess - 1]["pos"])
            del rows[:excess]
            if journal not in self._evicted:
                first.append(journal)
            self._evicted[journal] = self._evicted.get(journal, 0) + excess
        return first

    def evicted(self, journal: str) -> int:
        """Сколько строк журнала вытеснил потолок за жизнь экземпляра (``purge`` не считается); нет такого → 0."""
        with self._lock:
            return self._evicted.get(journal, 0)

    # -- чтение ------------------------------------------------------------

    def read(self, q: dict) -> dict:
        after = q.get("after") if isinstance(q, dict) else None
        echo = after if isinstance(after, str) else ""
        try:
            q_plan = plan_read(q, self._epoch)
        except BadQuery as bad:
            return page([], echo, False, False, {"code": bad.code, "detail": bad.detail})
        plan = _Plan(q=q_plan, conditions=[_condition(field, op, value) for field, op, value in q_plan.where])
        # Под замком — только снимок списка и отметки уборки: строку после вставки никто не меняет
        # (``purge`` заменяет список, а не правит строки), отбор и сортировка идут без замка.
        with self._lock:
            rows = list(self._rows.get(q_plan.journal, ()))
            purged = self._purged.get(q_plan.journal, 0)
        chosen: list[dict] = []
        has_more = False
        for row in self._ordered(rows, plan):
            if len(chosen) == q_plan.limit:
                has_more = True
                break
            chosen.append(row)
        out = [self._export(row, q_plan.fields) for row in chosen]
        lost = q_plan.foreign_epoch or (q_plan.pos_asc and q_plan.cursor_pos is not None and q_plan.cursor_pos < purged)
        next_cursor = out[-1]["cursor"] if out else echo
        return page(out, next_cursor, has_more, lost, None)

    def _ordered(self, rows: list[dict], plan: _Plan) -> Iterator[dict]:
        """Подходящие записи строго после курсора, в порядке ``order``. Работает по снимку, без замка."""
        q = plan.q
        # ``_matches`` — через модуль: тесты 1.2 подменяют его атрибутом модуля.
        if not q.fields:  # порядок по pos: записи уже лежат по возрастанию pos
            if q.desc[0]:
                end = len(rows) if q.cursor_pos is None else bisect.bisect_left(rows, q.cursor_pos, key=_pos_of)
                candidates: Iterator[dict] = (rows[i] for i in range(end - 1, -1, -1))
            else:
                start = 0 if q.cursor_pos is None else bisect.bisect_right(rows, q.cursor_pos, key=_pos_of)
                candidates = (rows[i] for i in range(start, len(rows)))
            return (row for row in candidates if _matches(row, plan))
        keyed = [(_row_key(row, q.fields), row) for row in rows if _matches(row, plan)]
        if q.cursor_pos is not None:
            mark = _cursor_key(q.cursor_key or [], q.cursor_pos)
            keyed = [(key, row) for key, row in keyed if _compare(key, mark, q.desc) > 0]
        keyed.sort(key=functools.cmp_to_key(lambda a, b: _compare(a[0], b[0], q.desc)))
        return (row for _, row in keyed)

    def _export(self, row: dict, fields: list[str]) -> dict:
        """Копия записи для читателя и её курсор в порядке запроса (поля конверта — скаляры)."""
        out = {name: value for name, value in row.items() if name != "data"}
        out["data"] = json.loads(row["data"])  # каждому читателю — своя копия
        out["cursor"] = export_cursor(self._epoch, row, fields)
        return out

    # -- способности, уборка, политика, закрытие ---------------------------

    def capabilities(self) -> dict:
        return {
            "shared": False,
            "durable": False,
            "filter": list(FILTER_KINDS),
            "filter_ops": list(FILTER_OPS),
            "sort": list(SORT_KINDS),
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
            kept = rows
            if older_than_ts is not None:
                kept = [row for row in kept if not _ts_of(row) < older_than_ts]
            if keep_last is not None and len(kept) > max(0, keep_last):
                kept = kept[len(kept) - max(0, keep_last) :]
            if len(kept) == len(rows):
                return 0
            kept_ids = {id(row) for row in kept}
            removed_max = max(row["pos"] for row in rows if id(row) not in kept_ids)
            self._purged[journal] = max(self._purged.get(journal, 0), removed_max)
            self._rows[journal] = kept
            return len(rows) - len(kept)

    def policy(self) -> dict:
        """Глубокая копия последней политики; без политики — ``{}``. Работает и после ``close``."""
        with self._lock:
            text = self._policy
        return json.loads(text)

    def set_policy(self, policy: dict, /) -> None:
        """Заменить политику целиком; хранится как ``json.loads(json.dumps(p, allow_nan=False))``.

        Не dict, не-JSON, NaN, закрытое хранилище → исключение, прежняя политика остаётся.
        """
        if not isinstance(policy, dict):
            raise TypeError(f"MemoryStorage.set_policy: политика не dict, а {type(policy).__name__}")
        text = json.dumps(policy, ensure_ascii=False, allow_nan=False)
        with self._lock:
            if self._closed:
                raise RuntimeError("MemoryStorage закрыто: политика не принимается")
            self._policy = text

    def close(self) -> None:
        with self._lock:
            self._closed = True


# -- чтение: предикаты отбора ---------------------------------------------


def _condition(field: str, op: str, value: Any) -> tuple[str, Callable[[Any], bool]]:
    """Предикат одного условия ``where`` из данных ``plan_read``: ``eq``, ``in``, ``prefix`` или операция порядка."""
    if op == "eq":
        return field, _eq_test(value)
    if op == "in":
        return field, _in_test(value)
    if op == "prefix":
        return field, _prefix_test(value)
    return field, _ops_test([(_OPS[op], value)])


def _eq_test(expected: Any) -> Callable[[Any], bool]:
    return lambda value: value == expected


def _in_test(allowed: list) -> Callable[[Any], bool]:
    members = frozenset(allowed)  # точные str/int/float/bool (plan_read): хешируемы
    return lambda value: value in members


def _prefix_test(prefix: str) -> Callable[[Any], bool]:
    """Поддерево по границе точки: значение равно ``prefix`` или начинается с ``prefix + "."``; ``""`` — всё."""
    if not prefix:
        return lambda value: True
    below = prefix + "."
    return lambda value: value == prefix or value.startswith(below)


def _ops_test(tests: list[tuple[Callable[[Any, Any], bool], Any]]) -> Callable[[Any], bool]:
    def test(value: Any) -> bool:
        try:
            return all(op(value, bound) for op, bound in tests)
        except TypeError:  # значение в записи не того типа (не от журнала) — не подходит
            return False

    return test


# -- чтение: отбор и порядок ----------------------------------------------


def _matches(row: dict, plan: _Plan) -> bool:
    if plan.q.since is not None and _ts_of(row) < plan.q.since:
        return False
    if plan.q.until is not None and _ts_of(row) > plan.q.until:
        return False
    return all(test(row[field]) for field, test in plan.conditions)


def _comparable(value: Any) -> tuple:
    """Ключ сравнения: числа, затем строки (по кодовым точкам), затем прочее — без TypeError."""
    if isinstance(value, int | float):
        return (0, value)
    if isinstance(value, str):
        return (1, value)
    return (2, repr(value))


def _row_key(row: dict, fields: list[str]) -> tuple:
    return (*(_comparable(row[name]) for name in fields), (0, row["pos"]))


def _cursor_key(key: list, pos: int) -> tuple:
    return (*(_comparable(value) for value in key), (0, pos))


def _compare(a: tuple, b: tuple, desc: tuple[bool, ...]) -> int:
    """-1 / 0 / 1: ``a`` раньше, вровень, позже ``b`` в порядке запроса (хвост — ``pos``)."""
    for x, y, down in zip(a, b, desc, strict=True):
        if x == y:
            continue
        sign = -1 if x < y else 1
        return -sign if down else sign
    return 0


def _ts_of(row: dict) -> float:
    ts = row.get("ts", 0.0)
    return float(ts) if isinstance(ts, int | float) and not isinstance(ts, bool) else 0.0


def make(config: dict[str, Any]) -> MemoryStorage:
    """Фабрика хранилища: ``storages.<имя> = {"factory": "...memory_storage:make", "config": {...}}``.

    ``config["max_rows_per_journal"]``: нет ключа — 100 000; ``int`` >= 1 — потолок; ``None`` — без потолка;
    иное (в том числе ``bool``) — 100 000 и строка лога с именем типа (без значения).
    """
    cap = config.get("max_rows_per_journal", _CAP_DEFAULT)
    if cap is None or (isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1):
        return MemoryStorage(cap)
    _log.warning(
        "хранилище журнала в памяти: 'max_rows_per_journal' негоден (%s) — потолок %d",
        type(cap).__name__,
        _CAP_DEFAULT,
    )
    return MemoryStorage()
