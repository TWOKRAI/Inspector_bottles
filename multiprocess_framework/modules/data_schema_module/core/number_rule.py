# -*- coding: utf-8 -*-
"""Правило числового ключа конфига: проверка границ, умолчание, строка WARNING и режим ``warn``/``off``.

Один помощник на все числовые ключи словарей-конфигов фабрик (задача JIW, решение владельца 2026-12-02):
негодное значение заменяется умолчанием правила, причина уходит писателю ``warn`` одной строкой. Режим
задаёт ключ ``config_check`` в том же словаре, где лежит проверяемый ключ (:func:`read_number`).

Граница слоя: помощник ничего не логирует сам и не импортирует ``logger_module`` — писатель приходит
параметром ``warn``. Значение ключа в текст записи не подставляется (только причина и имя типа).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .field_meta import FieldMeta

__all__ = ["NumberRule", "check_mode", "check_number", "read_number"]

#: Имя ключа режима проверки в словаре-конфиге.
MODE_KEY = "config_check"

_MODE_OFF = "off"
_MODE_WARN = "warn"


@dataclass(frozen=True)
class NumberRule:
    """Правило числового ключа: имя, умолчание, границы.

    ``lo`` — нижняя граница: по умолчанию значение должно быть СТРОГО больше ``lo``; при
    ``lo_inclusive=True`` значение, равное ``lo``, годно. ``hi`` — верхняя граница, включительная.
    ``None`` — граница не применяется.
    """

    key: str
    default: float
    lo: float | None = None
    hi: float | None = None
    lo_inclusive: bool = False

    @classmethod
    def from_field(cls, key: str, default: float, meta: FieldMeta, *, lo_exclusive: bool = False) -> NumberRule:
        """Правило из объявленного ``FieldMeta``: ``lo = meta.min`` (включительная), ``hi = meta.max``.

        ``lo_exclusive=True`` делает нижнюю границу строгой. ``meta.min``/``meta.max`` равные ``None`` —
        граница не применяется.
        """
        return cls(key, default, lo=meta.min, hi=meta.max, lo_inclusive=not lo_exclusive)


def _fmt(number: float) -> str:
    """Граница в тексте причины: ``.15g`` (``:g`` дал бы 6 цифр: ``5184000.0`` -> ``5.184e+06``)."""
    return format(number, ".15g")


def _reject_reason(raw: Any, rule: NumberRule) -> str | None:
    """Причина брака (ровно одна, первая по порядку проверок) или ``None``, если значение годно."""
    if isinstance(raw, bool):
        return "bool, нужно число"
    if isinstance(raw, str):
        return "строка, нужно число"
    if not isinstance(raw, int | float):
        return f"тип {type(raw).__name__}, нужно число"
    try:
        value = float(raw)
    except OverflowError:  # int за пределами float
        return "не конечное число"
    if not math.isfinite(value):
        return "не конечное число"
    lo = rule.lo
    if lo is not None:
        if rule.lo_inclusive:
            if value < lo:
                return f"меньше {_fmt(lo)}"
        elif value <= lo:
            return f"не больше {_fmt(lo)}"
    if rule.hi is not None and value > rule.hi:
        return f"больше {_fmt(rule.hi)}"
    return None


def check_number(
    raw: Any,
    rule: NumberRule,
    *,
    scope: str,
    mode: str = _MODE_WARN,
    warn: Callable[[str], None] | None = None,
) -> float:
    """Годное ``raw`` -> ``float(raw)``; негодное -> ``rule.default`` и одна строка в ``warn``.

    Годное: ``int`` или ``float`` (не ``bool``), конечное, в границах правила. ``mode`` — любое значение,
    кроме ``"off"``, ведёт себя как ``"warn"``; при ``"off"`` и при ``warn=None`` ничего не пишется,
    возврат тот же. Падение ``warn`` не меняет результат.
    """
    reason = _reject_reason(raw, rule)
    if reason is None:
        return float(raw)
    if mode != _MODE_OFF and warn is not None:
        try:
            warn(f"{scope}: {rule.key} негоден — {reason}; взято {rule.default}")
        except Exception:  # nosec B110 — отказ писателя не отменяет замену на умолчание
            pass
    return rule.default


def check_mode(raw: Any) -> str:
    """Режим из ключа ``config_check``: ``"off"`` -> ``"off"``; всё прочее (в том числе мусор) -> ``"warn"``."""
    return _MODE_OFF if isinstance(raw, str) and raw == _MODE_OFF else _MODE_WARN


def read_number(
    cfg: Any,
    rule: NumberRule,
    *,
    scope: str,
    warn: Callable[[str], None] | None = None,
) -> float:
    """Число по ``rule.key`` из словаря-конфига; режим — ключ ``config_check`` того же словаря.

    ``cfg`` не словарь или ключа нет -> ``rule.default`` молча. Ключ есть (в том числе со значением
    ``None``) -> :func:`check_number`.
    """
    if not isinstance(cfg, dict) or rule.key not in cfg:
        return rule.default
    return check_number(cfg[rule.key], rule, scope=scope, mode=check_mode(cfg.get(MODE_KEY)), warn=warn)
