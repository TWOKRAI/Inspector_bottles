"""Хранилище журнала в памяти ``MemoryStorage`` — реализация ``IJournalStorage``.

Строка фабрики для конфига: ``Services.journal.memory_storage:make``.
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
import math
import operator
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from .interfaces import (
    ENVELOPE_V1_FIELDS,
    ERROR_BAD_QUERY,
    ERROR_UNSUPPORTED,
    FILTER_OPS,
    LIMIT_DEFAULT,
    LIMIT_MAX,
    QUERY_KEYS,
)

# Ключи, которые ставит хранилище; на записи их значения писателя отбрасываются.
_OUTPUT_KEYS = ("pos", "cursor")
_NAME_MAX = 64  # имя поля или ключа в ``detail`` — не длиннее
_NAMES_MAX = 10  # неизвестных ключей в ``detail`` — не больше
_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "gte": operator.ge,
    "lte": operator.le,
    "gt": operator.gt,
    "lt": operator.lt,
}


def _kind_of(default: object) -> str:
    """Вид поля конверта по его умолчанию: ``bool``, ``num`` (int и float) или ``str``."""
    if isinstance(default, bool):
        return "bool"
    if isinstance(default, int | float):
        return "num"
    return "str"


# Поля отбора — все поля конверта кроме ``data``; поля порядка — они же и ``pos``.
_FILTER_KINDS: dict[str, str] = {
    name: _kind_of(default) for name, default in ENVELOPE_V1_FIELDS.items() if name != "data"
}
_SORT_KINDS: dict[str, str] = {**_FILTER_KINDS, "pos": "num"}


class _BadQuery(Exception):
    """Негодный запрос: ``code`` страницы и ``detail`` без значений из запроса."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(slots=True)
class _Plan:
    """Разобранный запрос ``read``."""

    journal: str
    limit: int
    conditions: list[tuple[str, Callable[[Any], bool]]]
    since: float | None
    until: float | None
    fields: list[str]  # поля ``order``; ``[]`` — порядок по ``pos``
    desc: tuple[bool, ...]  # направление каждого поля ``fields`` и хвостового ``pos``
    cursor_key: list | None  # ``key`` курсора (при порядке по ``pos`` — пустой)
    cursor_pos: int | None  # ``pos`` курсора; ``None`` — читать с начала
    foreign_epoch: bool  # курсор чужой эпохи: ``lost``, чтение с начала
    pos_asc: bool  # порядок ``[["pos", "asc"]]`` (и по умолчанию)


def _pos_of(record: dict) -> int:
    return record["pos"]


class MemoryStorage:
    """Хранилище в памяти своего процесса; контракт — ``IJournalStorage``.

    ``epoch`` — uuid экземпляра; ``pos`` — сквозной счётчик, уборка его не сбрасывает.
    ``close`` данных не стирает: чтение и ``policy`` после него работают, ``write_batch`` и
    ``set_policy`` бросают.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._epoch = uuid.uuid4().hex
        self._pos = 0
        self._rows: dict[str, list[dict]] = {}  # журнал → записи по возрастанию pos
        self._purged: dict[str, int] = {}  # журнал → наибольшая pos, удалённая уборкой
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
        """
        rows = [_stored_row(record) for record in list(records)]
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
        try:
            plan = self._plan(q)
        except _BadQuery as bad:
            return _page([], echo, False, False, {"code": bad.code, "detail": bad.detail})
        # Под замком — только снимок списка и отметки уборки: строку после вставки никто не меняет
        # (``purge`` заменяет список, а не правит строки), отбор и сортировка идут без замка.
        with self._lock:
            rows = list(self._rows.get(plan.journal, ()))
            purged = self._purged.get(plan.journal, 0)
        chosen: list[dict] = []
        has_more = False
        for row in self._ordered(rows, plan):
            if len(chosen) == plan.limit:
                has_more = True
                break
            chosen.append(row)
        out = [self._export(row, plan.fields) for row in chosen]
        lost = plan.foreign_epoch or (plan.pos_asc and plan.cursor_pos is not None and plan.cursor_pos < purged)
        next_cursor = out[-1]["cursor"] if out else echo
        return _page(out, next_cursor, has_more, lost, None)

    def _ordered(self, rows: list[dict], plan: _Plan) -> Iterator[dict]:
        """Подходящие записи строго после курсора, в порядке ``order``. Работает по снимку, без замка."""
        if not plan.fields:  # порядок по pos: записи уже лежат по возрастанию pos
            if plan.desc[0]:
                end = len(rows) if plan.cursor_pos is None else bisect.bisect_left(rows, plan.cursor_pos, key=_pos_of)
                candidates: Iterator[dict] = (rows[i] for i in range(end - 1, -1, -1))
            else:
                start = 0 if plan.cursor_pos is None else bisect.bisect_right(rows, plan.cursor_pos, key=_pos_of)
                candidates = (rows[i] for i in range(start, len(rows)))
            return (row for row in candidates if _matches(row, plan))
        keyed = [(_row_key(row, plan.fields), row) for row in rows if _matches(row, plan)]
        if plan.cursor_pos is not None:
            mark = _cursor_key(plan.cursor_key or [], plan.cursor_pos)
            keyed = [(key, row) for key, row in keyed if _compare(key, mark, plan.desc) > 0]
        keyed.sort(key=functools.cmp_to_key(lambda a, b: _compare(a[0], b[0], plan.desc)))
        return (row for _, row in keyed)

    def _plan(self, q: Any) -> _Plan:
        """Разобрать запрос; негодный → ``_BadQuery``. Проверки — в порядке ключей ниже."""
        if not isinstance(q, dict):
            raise _BadQuery(ERROR_BAD_QUERY, "запрос не dict")
        unknown = sorted(_name(k) for k in q if k not in QUERY_KEYS)
        if unknown:
            more = f" и ещё {len(unknown) - _NAMES_MAX}" if len(unknown) > _NAMES_MAX else ""
            raise _BadQuery(ERROR_BAD_QUERY, f"неизвестные ключи запроса: {unknown[:_NAMES_MAX]}{more}")
        journal = q.get("journal")
        if isinstance(journal, list):
            raise _BadQuery(ERROR_UNSUPPORTED, "список журналов — задача 2.5")
        if not isinstance(journal, str) or not journal:
            raise _BadQuery(ERROR_BAD_QUERY, "нет 'journal'")
        limit = q.get("limit", LIMIT_DEFAULT)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= LIMIT_MAX:
            raise _BadQuery(ERROR_BAD_QUERY, f"'limit' вне 1…{LIMIT_MAX}")
        after = q.get("after")
        if after is not None and not isinstance(after, str):
            raise _BadQuery(ERROR_BAD_QUERY, "'after' не строка")
        for key in ("text", "fields"):
            if key in q:
                raise _BadQuery(ERROR_UNSUPPORTED, f"'{key}' хранилище в памяти не умеет")
        conditions = _parse_where(q.get("where", {}))
        since = _parse_bound(q, "since")
        until = _parse_bound(q, "until")
        pairs = _parse_order(q["order"]) if "order" in q else [("pos", False)]
        if pairs[0][0] == "pos":  # из курсора берётся только pos; прочие поля порядка не нужны
            fields: list[str] = []
            desc: tuple[bool, ...] = (pairs[0][1],)
        else:
            fields = [name for name, _ in pairs]
            desc = (*(down for _, down in pairs), pairs[0][1])
        cursor_key, cursor_pos, foreign = self._parse_cursor(after, fields)
        return _Plan(
            journal=journal,
            limit=limit,
            conditions=conditions,
            since=since,
            until=until,
            fields=fields,
            desc=desc,
            cursor_key=cursor_key,
            cursor_pos=cursor_pos,
            foreign_epoch=foreign,
            pos_asc=pairs[0] == ("pos", False),
        )

    def _parse_cursor(self, after: str | None, fields: list[str]) -> tuple[list | None, int | None, bool]:
        """``(key, pos, чужая_эпоха)``. Сперва эпоха (другая → с начала), потом форма (поправка 39)."""
        if after is None or after == "":
            return None, None, False
        try:
            cursor = json.loads(after)
            epoch, pos = cursor["epoch"], cursor["pos"]
        except (ValueError, TypeError, KeyError, RecursionError):  # «[" * 200000 → RecursionError
            raise _BadQuery(ERROR_BAD_QUERY, "неразборчивый курсор 'after'") from None
        if not isinstance(epoch, str) or not isinstance(pos, int) or isinstance(pos, bool) or pos < 0:
            raise _BadQuery(ERROR_BAD_QUERY, "неразборчивый курсор 'after'")
        if epoch != self._epoch:
            return None, None, True
        if not fields:
            return [], pos, False
        key = cursor.get("key")
        if not isinstance(key, list) or len(key) != len(fields):
            raise _BadQuery(ERROR_BAD_QUERY, "курсор 'after' другой формы, чем 'order'")
        decoded = [_cursor_value_in(_SORT_KINDS[name], value) for name, value in zip(fields, key, strict=True)]
        if any(value is _MISFIT for value in decoded):
            raise _BadQuery(ERROR_BAD_QUERY, "курсор 'after' другой формы, чем 'order'")
        return decoded, pos, False

    def _export(self, row: dict, fields: list[str]) -> dict:
        """Копия записи для читателя и её курсор в порядке запроса (поля конверта — скаляры)."""
        out = {name: value for name, value in row.items() if name != "data"}
        out["data"] = json.loads(row["data"])  # каждому читателю — своя копия
        pos = row["pos"]
        key = [_cursor_value_out(row[name]) for name in fields] if fields else [pos]
        out["cursor"] = json.dumps({"epoch": self._epoch, "key": key, "pos": pos}, separators=(",", ":"))
        return out

    # -- способности, уборка, политика, закрытие ---------------------------

    def capabilities(self) -> dict:
        return {
            "shared": False,
            "durable": False,
            "filter": list(_FILTER_KINDS),
            "filter_ops": list(FILTER_OPS),
            "sort": list(_SORT_KINDS),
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


# -- запись: строка хранилища ---------------------------------------------


def _stored_row(record: Any) -> dict:
    """Строка хранилища из конверта: все поля конверта, ``data`` текстом JSON. Негодно → исключение."""
    if not isinstance(record, dict) or not isinstance(record.get("journal"), str):
        raise ValueError("MemoryStorage.write_batch: запись без строкового 'journal'")
    data = record.get("data", {})
    extras = [
        (key, value) for key, value in record.items() if key not in ENVELOPE_V1_FIELDS and key not in _OUTPUT_KEYS
    ]
    if extras:
        if not isinstance(data, dict):
            raise ValueError("MemoryStorage.write_batch: ключ вне конверта, а 'data' не dict")
        data = dict(data)
        for key, value in extras:
            if not isinstance(key, str):
                raise ValueError("MemoryStorage.write_batch: ключ записи не строка")
            name = key
            while name in data:  # занято — приставка «extra.» ещё раз (поправка 39)
                name = f"extra.{name}"
            data[name] = value
    row = {}
    for name, kind in _FILTER_KINDS.items():
        if name not in record:
            row[name] = ENVELOPE_V1_FIELDS[name]
        elif _stored_fits(kind, record[name]):
            row[name] = _exact(record[name])
        else:
            raise ValueError(f"MemoryStorage.write_batch: поле {name!r} не своего типа")
    row["data"] = json.dumps(data, ensure_ascii=False, allow_nan=False)
    return row


def _exact(value: Any) -> Any:
    """Скаляр — точным встроенным типом: подкласс писателя (свои ``__hash__``, ``__eq__``) не уходит дальше."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, int):
        return int.__index__(value)
    if isinstance(value, float):
        return float.__float__(value)
    return value


def _stored_fits(kind: str, value: Any) -> bool:
    """Значение поля конверта на записи: число — конечное int/float, представимое float, без bool."""
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # целое больше float (10**400)
        return False


# -- курсор: ключ без потерь ----------------------------------------------

_MISFIT = object()  # значение ключа курсора не подходит полю


def _cursor_value_out(value: Any) -> Any:
    """Строка ключа — списком кодовых точек: JSON-слой с экранированием ``ensure_ascii`` не склеит два суррогата."""
    return [ord(char) for char in value] if isinstance(value, str) else value


def _cursor_value_in(kind: str, value: Any) -> Any:
    if kind != "str":
        return value if _fits(kind, value) else _MISFIT
    if not isinstance(value, list) or not all(
        isinstance(point, int) and not isinstance(point, bool) and 0 <= point <= 0x10FFFF for point in value
    ):
        return _MISFIT
    return "".join(map(chr, value))


def _name(value: Any) -> str:
    """Имя из запроса для ``detail``: строка — не длиннее ``_NAME_MAX``, иное — имя типа."""
    return value[:_NAME_MAX] if isinstance(value, str) else f"<{type(value).__name__}>"


# -- чтение: разбор запроса -----------------------------------------------


def _fits(kind: str, value: Any) -> bool:
    """Значение запроса подходит полю: число — int или float без bool и NaN; строка; bool."""
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return not (isinstance(value, float) and math.isnan(value))


def _parse_where(where: Any) -> list[tuple[str, Callable[[Any], bool]]]:
    if not isinstance(where, dict):
        raise _BadQuery(ERROR_BAD_QUERY, "'where' не dict")
    conditions: list[tuple[str, Callable[[Any], bool]]] = []
    for field, cond in where.items():
        kind = _FILTER_KINDS.get(field) if isinstance(field, str) else None
        if kind is None:
            raise _BadQuery(
                ERROR_UNSUPPORTED,
                f"поле отбора вне filter: {_name(field)!r}" if isinstance(field, str) else "поле отбора не строка",
            )
        if isinstance(cond, dict):
            if not cond:
                raise _BadQuery(ERROR_BAD_QUERY, f"пустой dict операций у поля {_name(field)!r}")
            if any(op not in _OPS for op in cond):
                raise _BadQuery(ERROR_UNSUPPORTED, f"операция вне filter_ops у поля {_name(field)!r}")
            if kind == "bool":
                raise _BadQuery(ERROR_BAD_QUERY, f"операции порядка над bool-полем {_name(field)!r}")
            if not all(_fits(kind, value) for value in cond.values()):
                raise _BadQuery(ERROR_BAD_QUERY, f"тип значения не подходит полю {_name(field)!r}")
            conditions.append((field, _ops_test([(_OPS[op], _exact(value)) for op, value in cond.items()])))
        elif isinstance(cond, list):
            if not all(_fits(kind, value) for value in cond):
                raise _BadQuery(ERROR_BAD_QUERY, f"тип значения не подходит полю {_name(field)!r}")
            conditions.append((field, _in_test([_exact(value) for value in cond])))
        elif _fits(kind, cond):
            conditions.append((field, _eq_test(_exact(cond))))
        else:
            raise _BadQuery(ERROR_BAD_QUERY, f"тип значения не подходит полю {_name(field)!r}")
    return conditions


def _eq_test(expected: Any) -> Callable[[Any], bool]:
    return lambda value: value == expected


def _in_test(allowed: list) -> Callable[[Any], bool]:
    members = frozenset(allowed)  # точные str/int/float/bool (_exact): хешируемы
    return lambda value: value in members


def _ops_test(tests: list[tuple[Callable[[Any, Any], bool], Any]]) -> Callable[[Any], bool]:
    def test(value: Any) -> bool:
        try:
            return all(op(value, bound) for op, bound in tests)
        except TypeError:  # значение в записи не того типа (не от журнала) — не подходит
            return False

    return test


def _parse_bound(q: dict, key: str) -> float | None:
    """``since`` / ``until``: ``None`` — как нет ключа (поправка 39); иначе число без bool и NaN."""
    value = q.get(key)
    if value is None:
        return None
    if not _fits("num", value):
        raise _BadQuery(ERROR_BAD_QUERY, f"'{key}' не число")
    return value


def _parse_order(order: Any) -> list[tuple[str, bool]]:
    """``[[поле, "asc"|"desc"], ...]`` → ``[(поле, desc)]``."""
    if not isinstance(order, list) or not order:
        raise _BadQuery(ERROR_BAD_QUERY, "'order' — непустой список пар [поле, 'asc'|'desc']")
    pairs: list[tuple[str, bool]] = []
    for pair in order:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or pair[1] not in ("asc", "desc")
        ):
            raise _BadQuery(ERROR_BAD_QUERY, "'order' — непустой список пар [поле, 'asc'|'desc']")
        if pair[0] not in _SORT_KINDS:
            raise _BadQuery(ERROR_UNSUPPORTED, f"поле порядка вне sort: {_name(pair[0])!r}")
        pairs.append((pair[0], pair[1] == "desc"))
    return pairs


# -- чтение: отбор и порядок ----------------------------------------------


def _matches(row: dict, plan: _Plan) -> bool:
    if plan.since is not None and _ts_of(row) < plan.since:
        return False
    if plan.until is not None and _ts_of(row) > plan.until:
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


def _page(records: list[dict], next_cursor: str, has_more: bool, lost: bool, error: dict | None) -> dict:
    return {
        "v": 1,
        "records": records,
        "next": next_cursor,
        "has_more": has_more,
        "lost": lost,
        "dropped": 0,
        "error": error,
    }


def make(config: dict[str, Any]) -> MemoryStorage:
    """Фабрика хранилища: ``storages.<имя> = {"factory": "...memory_storage:make", "config": {...}}``."""
    return MemoryStorage()
