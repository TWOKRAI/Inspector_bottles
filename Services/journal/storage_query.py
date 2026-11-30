"""Разбор запроса ``read`` и строки записи — общее для хранилищ журнала (память, SQL).

Перенесено из ``memory_storage.py`` без смены поведения (задача 1.4 плана
``plans/2026-11-27_journal-unified-service``): хранилище в памяти и ``DocumentStore`` разбирают
запрос и строку одним кодом, поэтому негодный запрос, курсор и отказ пачки у них одни.
Литералы — ``contract-v1.md``: «Чтение», дополнения поправок 35, 39, 42.

- ``plan_read(q, epoch) -> ReadPlan`` — разобранный запрос; негодный → ``BadQuery(code, detail)``.
  Отбор ``where`` — данные: кортежи ``(поле, операция, значение)``, операция — ``eq``, ``in``
  (значение — список) или одна из ``FILTER_OPS``. Предикаты строит само хранилище.
- ``stored_row(record) -> dict`` — строка хранилища из конверта: все поля конверта кроме ``data``,
  ``data`` текстом JSON; негодная запись → ``ValueError``.
- ``export_cursor(epoch, row, fields) -> str`` — курсор записи в порядке запроса.
- ``say_or_collect(log, message, *args)`` и ``collecting_notices()`` — строка лога хранилища, сказанная изнутри
  ``write_batch``: журнал забирает её и выводит после своих замков (1.5g).

Данных записей модуль не хранит и замков не берёт; состояние — только сборщик строк своего потока.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import sys
import threading
import traceback
from collections.abc import Iterator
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

__all__ = [
    "FILTER_KINDS",
    "OUTPUT_KEYS",
    "SORT_KINDS",
    "BadQuery",
    "Notice",
    "ReadPlan",
    "collecting_notices",
    "export_cursor",
    "page",
    "plan_read",
    "say_notice",
    "say_or_collect",
    "stored_row",
]

# Отложенная строка лога: (объект лога, шаблон, аргументы).
type Notice = tuple[Any, str, tuple]

_thread = threading.local()  # .box — открытый сборщик строк этого потока или его нет


def say_notice(notice: Notice) -> None:
    """Вывести собранную строку. Бросающий обработчик не меняет исход и счёт записи: строка уже после неё."""
    log, message, args = notice
    try:
        log.warning(message, *args)
    except Exception:  # noqa: BLE001 — как logging.Handler.handleError: сказать в stderr, не бросать дальше
        if logging.raiseExceptions and sys.stderr:
            traceback.print_exc()


def say_or_collect(log: Any, message: str, *args: Any) -> None:
    """Строка лога из ``write_batch``: открыт сборщик на этом потоке — отдать ему, иначе сказать сразу."""
    box = getattr(_thread, "box", None)
    if box is None:
        say_notice((log, message, args))
    else:
        box.append((log, message, args))


@contextlib.contextmanager
def collecting_notices() -> Iterator[list[Notice]]:
    """Сборщик строк на время вызова хранилища; зовущий выводит полученный список после своих замков.

    Вложенный сборщик (хранилище пишет в журнал изнутри ``write_batch``) на выходе отдаёт строки внешнему и
    остаётся пустым: внешние замки ещё держатся. Прежний сборщик восстанавливается и при исключении; уже
    собранные строки остаются в списке.
    """
    previous = getattr(_thread, "box", None)
    box: list[Notice] = []
    _thread.box = box
    try:
        yield box
    finally:
        _thread.box = previous
        if previous is not None:
            previous.extend(box)
            box.clear()


# Ключи, которые ставит хранилище; на записи их значения писателя отбрасываются.
OUTPUT_KEYS = ("pos", "cursor")
_NAME_MAX = 64  # имя поля или ключа в ``detail`` — не длиннее
_NAMES_MAX = 10  # неизвестных ключей в ``detail`` — не больше


def _kind_of(default: object) -> str:
    """Вид поля конверта по его умолчанию: ``bool``, ``num`` (int и float) или ``str``."""
    if isinstance(default, bool):
        return "bool"
    if isinstance(default, int | float):
        return "num"
    return "str"


# Поля отбора — все поля конверта кроме ``data``; поля порядка — они же и ``pos``.
FILTER_KINDS: dict[str, str] = {
    name: _kind_of(default) for name, default in ENVELOPE_V1_FIELDS.items() if name != "data"
}
SORT_KINDS: dict[str, str] = {**FILTER_KINDS, "pos": "num"}


class BadQuery(Exception):
    """Негодный запрос: ``code`` страницы и ``detail`` без значений из запроса."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(slots=True, frozen=True)
class ReadPlan:
    """Разобранный запрос ``read``."""

    journal: str
    limit: int
    where: list[tuple[str, str, Any]]  # (поле, eq | in | gte | lte | gt | lt | prefix, значение)
    since: float | None
    until: float | None
    fields: list[str]  # поля ``order``; ``[]`` — порядок по ``pos``
    desc: tuple[bool, ...]  # направление каждого поля ``fields`` и хвостового ``pos``
    cursor_key: list | None  # ``key`` курсора (при порядке по ``pos`` — пустой)
    cursor_pos: int | None  # ``pos`` курсора; ``None`` — читать с начала
    foreign_epoch: bool  # курсор чужой эпохи: ``lost``, чтение с начала
    pos_asc: bool  # порядок ``[["pos", "asc"]]`` (и по умолчанию)


def page(records: list[dict], next_cursor: str, has_more: bool, lost: bool, error: dict | None) -> dict:
    """Страница ``read`` v1; ``dropped`` ставит журнал."""
    return {
        "v": 1,
        "records": records,
        "next": next_cursor,
        "has_more": has_more,
        "lost": lost,
        "dropped": 0,
        "error": error,
    }


# -- чтение: разбор запроса -----------------------------------------------


def plan_read(q: Any, epoch: str) -> ReadPlan:
    """Разобрать запрос; негодный → ``BadQuery``. Проверки — в порядке ключей ниже.

    ``epoch`` — эпоха хранилища: курсор другой эпохи даёт ``foreign_epoch`` и чтение с начала.
    """
    if not isinstance(q, dict):
        raise BadQuery(ERROR_BAD_QUERY, "запрос не dict")
    unknown = sorted(_name(k) for k in q if k not in QUERY_KEYS)
    if unknown:
        more = f" и ещё {len(unknown) - _NAMES_MAX}" if len(unknown) > _NAMES_MAX else ""
        raise BadQuery(ERROR_BAD_QUERY, f"неизвестные ключи запроса: {unknown[:_NAMES_MAX]}{more}")
    journal = q.get("journal")
    if isinstance(journal, list):
        raise BadQuery(ERROR_UNSUPPORTED, "список журналов — задача 2.5")
    if not isinstance(journal, str) or not journal:
        raise BadQuery(ERROR_BAD_QUERY, "нет 'journal'")
    limit = q.get("limit", LIMIT_DEFAULT)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= LIMIT_MAX:
        raise BadQuery(ERROR_BAD_QUERY, f"'limit' вне 1…{LIMIT_MAX}")
    after = q.get("after")
    if after is not None and not isinstance(after, str):
        raise BadQuery(ERROR_BAD_QUERY, "'after' не строка")
    for key in ("text", "fields"):
        if key in q:
            raise BadQuery(ERROR_UNSUPPORTED, f"'{key}' хранилище не умеет")
    where = _parse_where(q.get("where", {}))
    since = _parse_bound(q, "since")
    until = _parse_bound(q, "until")
    pairs = _parse_order(q["order"]) if "order" in q else [("pos", False)]
    if pairs[0][0] == "pos":  # из курсора берётся только pos; прочие поля порядка не нужны
        fields: list[str] = []
        desc: tuple[bool, ...] = (pairs[0][1],)
    else:
        fields = [name for name, _ in pairs]
        desc = (*(down for _, down in pairs), pairs[0][1])
    cursor_key, cursor_pos, foreign = _parse_cursor(after, fields, epoch)
    return ReadPlan(
        journal=journal,
        limit=limit,
        where=where,
        since=since,
        until=until,
        fields=fields,
        desc=desc,
        cursor_key=cursor_key,
        cursor_pos=cursor_pos,
        foreign_epoch=foreign,
        pos_asc=pairs[0] == ("pos", False),
    )


def _parse_cursor(after: str | None, fields: list[str], epoch: str) -> tuple[list | None, int | None, bool]:
    """``(key, pos, чужая_эпоха)``. Сперва эпоха (другая → с начала), потом форма (поправка 39)."""
    if after is None or after == "":
        return None, None, False
    try:
        cursor = json.loads(after)
        cursor_epoch, pos = cursor["epoch"], cursor["pos"]
    except (ValueError, TypeError, KeyError, RecursionError):  # «[" * 200000 → RecursionError
        raise BadQuery(ERROR_BAD_QUERY, "неразборчивый курсор 'after'") from None
    if not isinstance(cursor_epoch, str) or not isinstance(pos, int) or isinstance(pos, bool) or pos < 0:
        raise BadQuery(ERROR_BAD_QUERY, "неразборчивый курсор 'after'")
    if cursor_epoch != epoch:
        return None, None, True
    if not fields:
        return [], pos, False
    key = cursor.get("key")
    if not isinstance(key, list) or len(key) != len(fields):
        raise BadQuery(ERROR_BAD_QUERY, "курсор 'after' другой формы, чем 'order'")
    decoded = [_cursor_value_in(SORT_KINDS[name], value) for name, value in zip(fields, key, strict=True)]
    if any(value is _MISFIT for value in decoded):
        raise BadQuery(ERROR_BAD_QUERY, "курсор 'after' другой формы, чем 'order'")
    return decoded, pos, False


def _fits(kind: str, value: Any) -> bool:
    """Значение запроса подходит полю: число — int или float без bool и NaN; строка; bool."""
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return not (isinstance(value, float) and math.isnan(value))


def _parse_where(where: Any) -> list[tuple[str, str, Any]]:
    if not isinstance(where, dict):
        raise BadQuery(ERROR_BAD_QUERY, "'where' не dict")
    conditions: list[tuple[str, str, Any]] = []
    for field, cond in where.items():
        kind = FILTER_KINDS.get(field) if isinstance(field, str) else None
        if kind is None:
            raise BadQuery(
                ERROR_UNSUPPORTED,
                f"поле отбора вне filter: {_name(field)!r}" if isinstance(field, str) else "поле отбора не строка",
            )
        if isinstance(cond, dict):
            if not cond:
                raise BadQuery(ERROR_BAD_QUERY, f"пустой dict операций у поля {_name(field)!r}")
            if any(op not in FILTER_OPS for op in cond):
                raise BadQuery(ERROR_UNSUPPORTED, f"операция вне filter_ops у поля {_name(field)!r}")
            if kind == "bool":
                raise BadQuery(ERROR_BAD_QUERY, f"операции порядка над bool-полем {_name(field)!r}")
            if "prefix" in cond and kind != "str":
                raise BadQuery(ERROR_BAD_QUERY, f"'prefix' над нестроковым полем {_name(field)!r}")
            if not all(_fits(kind, value) for value in cond.values()):
                raise BadQuery(ERROR_BAD_QUERY, f"тип значения не подходит полю {_name(field)!r}")
            conditions.extend((field, op, _exact(value)) for op, value in cond.items())
        elif isinstance(cond, list):
            if not all(_fits(kind, value) for value in cond):
                raise BadQuery(ERROR_BAD_QUERY, f"тип значения не подходит полю {_name(field)!r}")
            conditions.append((field, "in", [_exact(value) for value in cond]))
        elif _fits(kind, cond):
            conditions.append((field, "eq", _exact(cond)))
        else:
            raise BadQuery(ERROR_BAD_QUERY, f"тип значения не подходит полю {_name(field)!r}")
    return conditions


def _parse_bound(q: dict, key: str) -> float | None:
    """``since`` / ``until``: ``None`` — как нет ключа (поправка 39); иначе число без bool и NaN."""
    value = q.get(key)
    if value is None:
        return None
    if not _fits("num", value):
        raise BadQuery(ERROR_BAD_QUERY, f"'{key}' не число")
    return value


def _parse_order(order: Any) -> list[tuple[str, bool]]:
    """``[[поле, "asc"|"desc"], ...]`` → ``[(поле, desc)]``."""
    if not isinstance(order, list) or not order:
        raise BadQuery(ERROR_BAD_QUERY, "'order' — непустой список пар [поле, 'asc'|'desc']")
    pairs: list[tuple[str, bool]] = []
    for pair in order:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or pair[1] not in ("asc", "desc")
        ):
            raise BadQuery(ERROR_BAD_QUERY, "'order' — непустой список пар [поле, 'asc'|'desc']")
        if pair[0] not in SORT_KINDS:
            raise BadQuery(ERROR_UNSUPPORTED, f"поле порядка вне sort: {_name(pair[0])!r}")
        pairs.append((pair[0], pair[1] == "desc"))
    return pairs


def _name(value: Any) -> str:
    """Имя из запроса для ``detail``: строка — не длиннее ``_NAME_MAX``, иное — имя типа."""
    return value[:_NAME_MAX] if isinstance(value, str) else f"<{type(value).__name__}>"


# -- курсор: ключ без потерь ----------------------------------------------

_MISFIT = object()  # значение ключа курсора не подходит полю


def export_cursor(epoch: str, row: dict, fields: list[str]) -> str:
    """Курсор записи ``row`` (поля конверта — скаляры, есть ``pos``) в порядке ``fields``."""
    pos = row["pos"]
    key = [_cursor_value_out(row[name]) for name in fields] if fields else [pos]
    return json.dumps({"epoch": epoch, "key": key, "pos": pos}, separators=(",", ":"))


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


# -- запись: строка хранилища ---------------------------------------------


def stored_row(record: Any) -> dict:
    """Строка хранилища из конверта: все поля конверта, ``data`` текстом JSON. Негодно → исключение.

    ``data`` сериализуется строго (``ensure_ascii=False``, ``allow_nan=False``, без ``default``).
    Отсутствующее поле конверта получает умолчание ``ENVELOPE_V1_FIELDS``; ключ вне конверта (кроме
    ``pos``, ``cursor``) уходит в ``data`` (поправки 35 и 39). Поле конверта не своего типа
    (число — конечное ``int``/``float``, представимое ``float``, не ``bool``; строка — ``str``;
    ``bool`` — ``bool``) → ``ValueError`` (поправка 42).
    """
    if not isinstance(record, dict) or not isinstance(record.get("journal"), str):
        raise ValueError("write_batch: запись без строкового 'journal'")
    data = record.get("data", {})
    extras = [(key, value) for key, value in record.items() if key not in ENVELOPE_V1_FIELDS and key not in OUTPUT_KEYS]
    if extras:
        if not isinstance(data, dict):
            raise ValueError("write_batch: ключ вне конверта, а 'data' не dict")
        data = dict(data)
        for key, value in extras:
            if not isinstance(key, str):
                raise ValueError("write_batch: ключ записи не строка")
            name = key
            while name in data:  # занято — приставка «extra.» ещё раз (поправка 39)
                name = f"extra.{name}"
            data[name] = value
    row = {}
    for name, kind in FILTER_KINDS.items():
        if name not in record:
            row[name] = ENVELOPE_V1_FIELDS[name]
        elif _stored_fits(kind, record[name]):
            row[name] = _exact(record[name])
        else:
            raise ValueError(f"write_batch: поле {name!r} не своего типа")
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
