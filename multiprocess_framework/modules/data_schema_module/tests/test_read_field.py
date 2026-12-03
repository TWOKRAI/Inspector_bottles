"""Общий читатель одного ключа по полю схемы: ``read_field`` и надстройки (задача JIW, слепая приёмка v4.2).

Приёмка — раздел «v4» файла ``docs/reports/2026-12-02_journal-interval-warn-spec.md`` («DESIGN v4», «Acceptance v4»).
Перевод пунктов H1-H14 старого ``test_number_rule.py`` (``NumberRule`` / ``check_number`` / ``read_number``) на
``read_field`` / ``warn_rejected`` / ``check_field`` / ``read_config_key`` / ``check_mode``. Реализации при написании
не было; все ожидаемые значения и тексты — литералы, ни одно не вычислено кодом под проверкой.

Судья — поле схемы ``Annotated[float, Field(gt=0, le=604800, strict=True, allow_inf_nan=False)] = 3600.0``;
схемы теста объявлены на уровне модуля (``SchemaBase`` уже есть, их сборка не зависит от реализации).
Писатель — собственный список ``warn`` (``calls.append``): читатель сам ничего не логирует, ``caplog`` не нужен.
Имена, которых ещё нет, берутся внутри тестов (``_api``): каждый тест краснеет отдельно, а не весь файл на сборе.
Каждое «записи нет» идёт в паре с достижимостью: на негодном входе запись ЕСТЬ.
Всё синхронное, ожиданий и потоков нет: тест не может заблокироваться (кроме подпроцесса храповика — у него срок).

Состав: H1-H14 (перевод), ``KeyError``, запасной текст, ``Decimal``/``Fraction``, ``warn_rejected(None)``,
``check_field``, ``read_config_key``, свойство-оракул (Hypothesis), фасад, храповик ``NumberRule``.
"""

from __future__ import annotations

import enum
import math
import subprocess
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Annotated

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import Field

from multiprocess_framework.modules.data_schema_module import SchemaBase

SCOPE = "documents"
DEFAULT = 3600.0
_NAN = float("nan")
_INF = float("inf")
_NINF = float("-inf")

_FACADE = "multiprocess_framework.modules.data_schema_module"


# -- схемы теста: «судья» объявляет границы один раз -----------------------------------------------------


class _S(SchemaBase):
    """Схема таблицы v4: ``0 < k <= 604800``, умолчание 3600.0."""

    k: Annotated[float, Field(gt=0, le=604800, strict=True, allow_inf_nan=False)] = 3600.0


class _Free(SchemaBase):
    """Схема без границ (H11): любое конечное число; умолчание 5.0."""

    k: Annotated[float, Field(strict=True, allow_inf_nan=False)] = 5.0


class _Closed(SchemaBase):
    """Нижняя граница включена (H14): ``0 <= k <= 60``; умолчание 2.0."""

    k: Annotated[float, Field(ge=0, le=60, strict=True, allow_inf_nan=False)] = 2.0


class _OpenLow(SchemaBase):
    """Нижняя граница исключена (H14): ``0 < k <= 60``; умолчание 2.0."""

    k: Annotated[float, Field(gt=0, le=60, strict=True, allow_inf_nan=False)] = 2.0


class _Multiple(SchemaBase):
    """Тип ошибки ``multiple_of`` вне таблицы причин: проверка запасного текста."""

    k: Annotated[float, Field(multiple_of=5, strict=True, allow_inf_nan=False)] = 10.0


class _One(enum.IntEnum):
    A = 1


def _api(name: str):
    """Имя из фасада ``data_schema_module``; отсутствие даёт ``AttributeError`` внутри теста (красный по одному)."""
    import multiprocess_framework.modules.data_schema_module as facade

    return getattr(facade, name)


def _line(reason: str, key: str = "k", taken: str = "3600.0", scope: str = SCOPE) -> str:
    return f"{scope}: {key} негоден — {reason}; взято {taken}"


@pytest.fixture
def calls() -> list[str]:
    return []


# (значение, причина) — таблица H1-H6 на схеме ``_S``; на ней же строятся H9 и check_field
_INVALID = [
    pytest.param(True, "bool, нужно число", id="true"),
    pytest.param(False, "bool, нужно число", id="false"),
    pytest.param("60", "строка, нужно число", id="str-60"),
    pytest.param("abc", "строка, нужно число", id="str-abc"),
    pytest.param(None, "тип NoneType, нужно число", id="none"),
    pytest.param([1], "тип list, нужно число", id="list"),
    pytest.param(_NAN, "не конечное число", id="nan"),
    pytest.param(_INF, "не конечное число", id="inf"),
    pytest.param(_NINF, "не конечное число", id="minus-inf"),
    pytest.param(10**400, "не конечное число", id="huge-int"),
    pytest.param(-(10**400), "не конечное число", id="huge-negative-int"),
    pytest.param(-1.0, "не больше 0", id="minus-one"),
    pytest.param(0, "не больше 0", id="int-zero"),
    pytest.param(0.0, "не больше 0", id="float-zero"),
    pytest.param(-0.0, "не больше 0", id="minus-zero"),
    pytest.param(604800.5, "больше 604800", id="above-week"),
    pytest.param(1e10, "больше 604800", id="huge-float"),
    pytest.param(10**308, "больше 604800", id="huge-int-below-overflow"),
]


# -- H1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [True, False], ids=["true", "false"])
def test_h1_bool_is_rejected(raw):
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, "bool, нужно число")


# -- H2 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["60", "abc"], ids=["digits", "letters"])
def test_h2_string_is_rejected_even_if_numeric(raw):
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, "строка, нужно число")


# -- H3 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (None, "тип NoneType, нужно число"),
        ([1], "тип list, нужно число"),
        ({}, "тип dict, нужно число"),
        ((1,), "тип tuple, нужно число"),
        (b"1", "тип bytes, нужно число"),
        (1j, "тип complex, нужно число"),
    ],
    ids=["none", "list", "dict", "tuple", "bytes", "complex"],
)
def test_h3_other_type_names_the_type(raw, reason):
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, reason)


# -- H4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [_NAN, _INF, _NINF, 10**400, -(10**400)],
    ids=["nan", "inf", "minus-inf", "huge-int", "huge-negative-int"],
)
def test_h4_not_finite_is_rejected_before_bounds(raw):
    """``-inf`` — «не конечное число», а не «не больше 0»: конечность проверяется раньше нижней границы."""
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, "не конечное число")


# -- H5 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [-1.0, 0, 0.0, -0.0], ids=["minus-one", "int-zero", "float-zero", "minus-zero"])
def test_h5_lower_bound_is_strict(raw):
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, "не больше 0")


# -- H6 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [604800.5, 1e10, 10**308], ids=["just-above-week", "huge", "huge-int"])
def test_h6_upper_bound_is_rejected_with_integer_looking_number(raw):
    """Число в тексте — ``.15g``: ``604800``, а не ``604800.0`` и не ``6.048e+05``."""
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, "больше 604800")


# -- H7 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (60, 60.0),
        (60.0, 60.0),
        (3600, 3600.0),
        (1, 1.0),
        (604800, 604800.0),
        (0.001, 0.001),
        (_One.A, 1.0),
    ],
    ids=["int-60", "float-60", "int-3600", "int-1", "week-edge", "milli", "int-enum"],
)
def test_h7_valid_value_is_returned_as_float_without_reason(raw, expected):
    """Достижимость: на негодном входе причина ЕСТЬ, так что «причины нет» здесь не от мёртвого читателя."""
    read_field = _api("read_field")
    value, reason = read_field(_S, "k", raw)
    assert (value, reason) == (expected, None)
    assert type(value) is float
    assert read_field(_S, "k", "x") == (DEFAULT, "строка, нужно число")  # достижимость


# -- H8 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "reason"),
    [("секрет-60", "строка, нужно число"), (["секрет-60"], "тип list, нужно число")],
    ids=["string", "list"],
)
def test_h8_value_never_enters_the_text(calls, raw, reason):
    value, got_reason = _api("read_field")(_S, "k", raw)
    assert (value, got_reason) == (DEFAULT, reason)
    _api("warn_rejected")(got_reason, key="k", default=value, scope=SCOPE, warn=calls.append)
    assert len(calls) == 1  # без «вызван ровно один раз» проверка «не содержит» пуста
    assert "секрет-60" not in calls[0]
    assert calls == [_line(reason)]


@pytest.mark.parametrize(
    ("raw", "forbidden"),
    [
        ("секрет-60", "секрет"),
        (["секрет-60"], "секрет"),
        ({"секрет-60": 1}, "секрет"),
        (("секрет-60",), "секрет"),
        (b"secret-60", "secret"),
        (987654.321, "987654"),
        (-987654.321, "987654"),
        (123456789012345678, "1234567"),
    ],
    ids=["str", "list", "dict", "tuple", "bytes", "above-upper", "below-lower", "huge-int-above"],
)
def test_h8_reason_from_read_field_never_contains_the_input(raw, forbidden):
    """Причина — из типа ошибки и класса входа; ни ``msg``, ни ``input`` Pydantic в текст не идут."""
    value, reason = _api("read_field")(_S, "k", raw)
    assert reason is not None  # достижимость: все входы выше негодны
    assert value == DEFAULT
    assert forbidden not in reason


# -- H9 ----------------------------------------------------------------------------------

_REASONS = [
    "bool, нужно число",
    "строка, нужно число",
    "тип NoneType, нужно число",
    "не конечное число",
    "не больше 0",
    "меньше 0",
    "больше 604800",
    "значение не подходит",
]


@pytest.mark.parametrize("reason", _REASONS)
def test_h9_warn_rejected_mode_off_and_no_writer_stay_silent(calls, reason):
    warn_rejected = _api("warn_rejected")
    # достижимость: в режиме warn на той же причине запись есть
    assert warn_rejected(reason, key="k", default=DEFAULT, scope=SCOPE, warn=calls.append) is None
    assert calls == [_line(reason)]

    warn_rejected(reason, key="k", default=DEFAULT, scope=SCOPE, mode="off", warn=calls.append)
    assert calls == [_line(reason)]  # вторая запись не появилась

    warn_rejected(reason, key="k", default=DEFAULT, scope=SCOPE, warn=None)  # писателя нет: не бросает
    warn_rejected(reason, key="k", default=DEFAULT, scope=SCOPE, mode="off", warn=None)
    warn_rejected(reason, key="k", default=DEFAULT, scope=SCOPE)  # warn по умолчанию — None
    assert calls == [_line(reason)]


@pytest.mark.parametrize(("raw", "reason"), _INVALID)
def test_h9_check_field_mode_off_and_no_writer_keep_the_result_and_stay_silent(calls, raw, reason):
    check_field = _api("check_field")
    # достижимость: в режиме warn на этом же входе запись есть
    assert check_field(_S, "k", raw, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]

    assert check_field(_S, "k", raw, scope=SCOPE, mode="off", warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]  # вторая запись не появилась

    assert check_field(_S, "k", raw, scope=SCOPE, warn=None) == DEFAULT
    assert check_field(_S, "k", raw, scope=SCOPE, mode="off", warn=None) == DEFAULT


@pytest.mark.parametrize("mode", ["мусор", "OFF", "", None], ids=["garbage", "upper-off", "empty", "none"])
def test_h9_any_mode_except_off_behaves_as_warn_in_warn_rejected(calls, mode):
    _api("warn_rejected")("строка, нужно число", key="k", default=DEFAULT, scope=SCOPE, mode=mode, warn=calls.append)
    assert calls == [_line("строка, нужно число")]


@pytest.mark.parametrize("mode", ["мусор", "OFF", "", None], ids=["garbage", "upper-off", "empty", "none"])
def test_h9_any_mode_except_off_behaves_as_warn_in_check_field(calls, mode):
    assert _api("check_field")(_S, "k", "60", scope=SCOPE, mode=mode, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]


# -- строка записи целиком (отдельный тест warn_rejected) ------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "key", "default", "scope", "expected"),
    [
        ("строка, нужно число", "k", 3600.0, "documents", "documents: k негоден — строка, нужно число; взято 3600.0"),
        (
            "не больше 0",
            "purge_interval_sec",
            3600.0,
            "documents",
            "documents: purge_interval_sec негоден — не больше 0; взято 3600.0",
        ),
        (
            "больше 60",
            "sync_busy_timeout_sec",
            2.0,
            "documents",
            "documents: sync_busy_timeout_sec негоден — больше 60; взято 2.0",
        ),
        (
            "значение не подходит",
            "run_gate",
            False,
            "pm",
            "pm: run_gate негоден — значение не подходит; взято False",
        ),
    ],
    ids=["k", "purge", "sync-wait", "other-scope-bool-default"],
)
def test_warn_rejected_line_is_exact_and_single(calls, reason, key, default, scope, expected):
    _api("warn_rejected")(reason, key=key, default=default, scope=scope, warn=calls.append)
    assert calls == [expected]


# -- warn_rejected(None, ...) — пустая операция -----------------------------------------------------------


@pytest.mark.parametrize("mode", ["warn", "off", "мусор"], ids=["warn", "off", "garbage"])
def test_warn_rejected_with_no_reason_is_a_no_op(calls, mode):
    warn_rejected = _api("warn_rejected")
    assert warn_rejected(None, key="k", default=DEFAULT, scope=SCOPE, mode=mode, warn=calls.append) is None
    assert calls == []
    warn_rejected(None, key="k", default=DEFAULT, scope=SCOPE, mode=mode, warn=None)  # не бросает
    # достижимость: те же параметры с причиной пишут (кроме off)
    warn_rejected("не больше 0", key="k", default=DEFAULT, scope=SCOPE, mode=mode, warn=calls.append)
    assert calls == ([] if mode == "off" else [_line("не больше 0")])


# -- H10 ---------------------------------------------------------------------------------


def _boom_writer(attempts: list[str]):
    def boom(text: str) -> None:
        attempts.append(text)
        raise RuntimeError("писатель упал")

    return boom


def test_h10_failing_writer_does_not_break_warn_rejected():
    attempts: list[str] = []
    result = _api("warn_rejected")(
        "строка, нужно число", key="k", default=DEFAULT, scope=SCOPE, warn=_boom_writer(attempts)
    )
    assert result is None
    assert attempts == [_line("строка, нужно число")]  # писатель был позван (достижимость), и исключения нет


def test_h10_failing_writer_does_not_change_the_check_field_result():
    attempts: list[str] = []
    assert _api("check_field")(_S, "k", "60", scope=SCOPE, warn=_boom_writer(attempts)) == DEFAULT
    assert attempts == [_line("строка, нужно число")]


def test_h10_failing_writer_does_not_change_the_read_config_key_result():
    attempts: list[str] = []
    assert _api("read_config_key")(_S, {"k": "60"}, "k", scope=SCOPE, warn=_boom_writer(attempts)) == DEFAULT
    assert attempts == [_line("строка, нужно число")]


def test_h10_read_field_without_voice_returns_the_default():
    assert _api("read_field")(_S, "k", "60") == (DEFAULT, "строка, нужно число")


# -- H11 ---------------------------------------------------------------------------------


def test_h11_schema_without_bounds_accepts_negative():
    read_field = _api("read_field")
    assert read_field(_Free, "k", -7) == (-7.0, None)
    assert read_field(_Free, "k", "x") == (5.0, "строка, нужно число")  # достижимость


def test_h11_schema_without_bounds_accepts_huge():
    read_field = _api("read_field")
    assert read_field(_Free, "k", 1e12) == (1e12, None)
    assert read_field(_Free, "k", "x") == (5.0, "строка, нужно число")  # достижимость


def test_h11_schema_without_bounds_still_rejects_a_string(calls):
    assert _api("read_field")(_Free, "k", "x") == (5.0, "строка, нужно число")
    assert _api("check_field")(_Free, "k", "x", scope=SCOPE, warn=calls.append) == 5.0
    assert calls == [_line("строка, нужно число", taken="5.0")]


# -- H12 (read_number -> read_config_key) -------------------------------------------------


@pytest.mark.parametrize(
    "cfg",
    [{}, None, "не словарь", [], 5, [("k", "60")]],
    ids=["empty-dict", "none", "not-a-dict", "list", "int", "pairs"],
)
def test_h12_absent_key_or_non_dict_gives_default_silently(calls, cfg):
    read_config_key = _api("read_config_key")
    assert read_config_key(_S, cfg, "k", scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == []
    read_config_key(_S, {"k": "60"}, "k", scope=SCOPE, warn=calls.append)  # достижимость
    assert calls == [_line("строка, нужно число")]


@pytest.mark.parametrize(
    ("cfg", "reason"),
    [({"k": None}, "тип NoneType, нужно число"), ({"k": "60"}, "строка, нужно число")],
    ids=["none-value", "string-value"],
)
def test_h12_present_bad_key_gives_default_and_one_line(calls, cfg, reason):
    assert _api("read_config_key")(_S, cfg, "k", scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]


def test_h12_present_good_key_is_returned_silently(calls):
    read_config_key = _api("read_config_key")
    value = read_config_key(_S, {"k": 120}, "k", scope=SCOPE, warn=calls.append)
    assert value == 120.0
    assert type(value) is float
    assert calls == []
    read_config_key(_S, {"k": "60"}, "k", scope=SCOPE, warn=calls.append)  # достижимость
    assert len(calls) == 1


def test_h12_other_keys_of_the_dict_are_ignored(calls):
    cfg = {"k": 120, "other": "мусор", "x": None}
    assert _api("read_config_key")(_S, cfg, "k", scope=SCOPE, warn=calls.append) == 120.0
    assert calls == []


def test_h12_scope_goes_into_the_line(calls):
    _api("read_config_key")(_S, {"k": "60"}, "k", scope="journal", warn=calls.append)
    assert calls == [_line("строка, нужно число", scope="journal")]


def test_h12_bad_key_without_writer_gives_default_and_does_not_raise():
    read_config_key = _api("read_config_key")
    assert read_config_key(_S, {"k": "60"}, "k", scope=SCOPE) == DEFAULT
    assert read_config_key(_S, {"k": "60"}, "k", scope=SCOPE, warn=None) == DEFAULT


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [({}, 2.0), ({"k": 5}, 5.0)],
    ids=["absent-gives-field-default", "present"],
)
def test_h12_default_comes_from_the_field_not_from_a_constant(calls, cfg, expected):
    """Умолчание берётся из поля схемы (здесь 2.0, не 3600.0 и не 5.0): ключа нет -> умолчание ЭТОЙ схемы."""
    assert _api("read_config_key")(_Closed, cfg, "k", scope=SCOPE, warn=calls.append) == expected
    assert calls == []


# -- H13 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("off", "off"), ("warn", "warn"), (None, "warn"), ("OFF", "warn"), ("мусор", "warn"), (5, "warn"), ("", "warn")],
    ids=["off", "warn", "none", "upper-off", "garbage", "int", "empty"],
)
def test_h13_check_mode_table(raw, expected):
    assert _api("check_mode")(raw) == expected


def test_h13_config_check_off_silences_read_config_key(calls):
    read_config_key = _api("read_config_key")
    # достижимость: тот же ключ без режима пишет
    assert read_config_key(_S, {"k": "60"}, "k", scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]
    assert read_config_key(_S, {"k": "60", "config_check": "off"}, "k", scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]  # вторая запись не появилась


def test_h13_garbage_config_check_means_warn_not_an_error(calls):
    cfg = {"k": "60", "config_check": "мусор"}
    assert _api("read_config_key")(_S, cfg, "k", scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]  # одна запись про значение, про режим записи нет


@pytest.mark.parametrize(
    "mode", [5, None, ["off"], {"a": 1}, "Off"], ids=["int", "none", "list", "dict", "capital-off"]
)
def test_h13_config_check_is_not_judged_by_the_schema_whatever_it_holds(calls, mode):
    """``config_check`` — не поле схемы: мусор в нём не отказ и не вторая запись, годное значение читается."""
    read_config_key = _api("read_config_key")
    assert read_config_key(_S, {"k": 120, "config_check": mode}, "k", scope=SCOPE, warn=calls.append) == 120.0
    assert calls == []
    assert read_config_key(_S, {"k": "60", "config_check": mode}, "k", scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]


def test_h13_config_check_off_alone_is_silent_and_gives_default(calls):
    assert _api("read_config_key")(_S, {"config_check": "off"}, "k", scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == []


# -- H14 (from_field отменён: границы читает схема) ------------------------------------------------------


def test_h14_inclusive_lower_bound_accepts_the_bound():
    read_field = _api("read_field")
    assert read_field(_Closed, "k", 0) == (0.0, None)
    assert read_field(_Closed, "k", "x") == (2.0, "строка, нужно число")  # достижимость


def test_h14_below_inclusive_lower_bound_is_rejected(calls):
    assert _api("read_field")(_Closed, "k", -1) == (2.0, "меньше 0")
    assert _api("check_field")(_Closed, "k", -1, scope=SCOPE, warn=calls.append) == 2.0
    assert calls == [_line("меньше 0", taken="2.0")]


def test_h14_above_upper_bound_is_rejected(calls):
    assert _api("read_field")(_Closed, "k", 61) == (2.0, "больше 60")
    assert _api("check_field")(_Closed, "k", 61, scope=SCOPE, warn=calls.append) == 2.0
    assert calls == [_line("больше 60", taken="2.0")]


def test_h14_upper_bound_itself_is_valid():
    read_field = _api("read_field")
    assert read_field(_Closed, "k", 60) == (60.0, None)
    assert read_field(_Closed, "k", 61) == (2.0, "больше 60")  # достижимость


def test_h14_exclusive_lower_bound_rejects_the_bound(calls):
    assert _api("read_field")(_OpenLow, "k", 0) == (2.0, "не больше 0")
    assert _api("check_field")(_OpenLow, "k", 0, scope=SCOPE, warn=calls.append) == 2.0
    assert calls == [_line("не больше 0", taken="2.0")]


def test_h14_schema_without_bounds_accepts_any_finite_number():
    read_field = _api("read_field")
    assert read_field(_Free, "k", -1e9) == (-1e9, None)
    assert read_field(_Free, "k", 1e12) == (1e12, None)
    assert read_field(_Free, "k", "x") == (5.0, "строка, нужно число")  # достижимость и «строка — брак» без границ


def test_h14_bound_text_follows_the_schema_bound_not_a_constant():
    """Граница в тексте — из ``ctx`` поля: ``60`` у ``_Closed``, ``604800`` у ``_S`` (не одна зашитая строка)."""
    read_field = _api("read_field")
    assert read_field(_Closed, "k", 1e6)[1] == "больше 60"
    assert read_field(_S, "k", 1e6)[1] == "больше 604800"


# -- KeyError: чужой ключ -----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [5, None, "x", 120.0], ids=["int", "none", "str", "float"])
def test_read_field_foreign_key_raises_key_error(raw):
    """Первая строка читателя — ``model_fields[key]``: чужой ключ — ошибка вызывающего при любом входе."""
    with pytest.raises(KeyError):
        _api("read_field")(_S, "нет_такого", raw)


@pytest.mark.parametrize("key", ["model_dump", "model_fields", "__class__"], ids=["method", "model-fields", "dunder"])
def test_read_field_attribute_that_is_not_a_field_raises_key_error_not_attribute_error(key):
    """Реализация через ``getattr`` дала бы ``AttributeError`` или чужой атрибут: нужен именно ``KeyError``."""
    with pytest.raises(KeyError):
        _api("read_field")(_S, key, 5)


def test_read_field_foreign_key_is_not_a_soft_failure():
    """Достижимость к тестам выше: свой ключ с тем же входом — обычный результат, исключения нет."""
    assert _api("read_field")(_S, "k", 5) == (5.0, None)


def test_check_field_foreign_key_raises_key_error(calls):
    with pytest.raises(KeyError):
        _api("check_field")(_S, "нет_такого", 5, scope=SCOPE, warn=calls.append)
    assert calls == []


@pytest.mark.parametrize("cfg", [{"нет_такого": 5}, {}], ids=["present", "absent"])
def test_read_config_key_foreign_key_raises_key_error(calls, cfg):
    with pytest.raises(KeyError):
        _api("read_config_key")(_S, cfg, "нет_такого", scope=SCOPE, warn=calls.append)
    assert calls == []


# -- запасной текст -----------------------------------------------------------------------------------------


def test_fallback_text_for_an_error_type_outside_the_table():
    """``multiple_of`` вне таблицы причин: запасной текст, не исключение и не текст Pydantic."""
    read_field = _api("read_field")
    assert read_field(_Multiple, "k", 7) == (10.0, "значение не подходит")
    assert read_field(_Multiple, "k", 15) == (15.0, None)  # достижимость


@pytest.mark.parametrize("raw", ["yes", 1, None, 0], ids=["str", "one", "none", "zero"])
def test_fallback_text_for_strict_bool_field_of_run_config(raw):
    """``RunConfig.run_gate`` (``StrictBool``): тип ошибки ``bool_type`` вне таблицы; умолчание — ``False``."""
    from multiprocess_framework.modules.process_manager_module.process.run_config import RunConfig

    value, reason = _api("read_field")(RunConfig, "run_gate", raw)
    assert (value, reason) == (False, "значение не подходит")
    assert value is False
    assert "yes" not in reason


@pytest.mark.parametrize(("raw", "expected"), [(True, True), (False, False)], ids=["true", "false"])
def test_strict_bool_field_valid_value_is_returned_as_bool(raw, expected):
    from multiprocess_framework.modules.process_manager_module.process.run_config import RunConfig

    value, reason = _api("read_field")(RunConfig, "run_gate", raw)
    assert (value, reason) == (expected, None)
    assert type(value) is bool


# -- настоящая схема: цифровые поля RunConfig ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "raw", "expected"),
    [
        ("run_stop_timeout_s", "x", (10.0, "строка, нужно число")),
        ("run_stop_timeout_s", 0, (10.0, "не больше 0")),
        ("run_stop_timeout_s", True, (10.0, "bool, нужно число")),
        ("run_stop_timeout_s", 5, (5.0, None)),
        ("run_stop_timeout_s", 1e9, (1e9, None)),
        ("run_restart_grace_s", -1, (30.0, "не больше 0")),
        ("run_restart_grace_s", _NAN, (30.0, "не конечное число")),
        ("run_restart_grace_s", None, (30.0, "тип NoneType, нужно число")),
        ("run_restart_grace_s", 12, (12.0, None)),
    ],
    ids=[
        "stop-str",
        "stop-zero",
        "stop-bool",
        "stop-ok",
        "stop-no-upper",
        "grace-minus",
        "grace-nan",
        "grace-none",
        "grace-ok",
    ],
)
def test_read_field_over_the_real_run_config_schema(key, raw, expected):
    """Читатель работает на настоящей схеме проекта, не только на схемах теста; ``None`` — обычное значение."""
    from multiprocess_framework.modules.process_manager_module.process.run_config import RunConfig

    assert _api("read_field")(RunConfig, key, raw) == expected


# -- Decimal / Fraction (приняты, предпроверки isinstance нет) --------------------------------------------------


def test_decimal_valid_is_accepted_as_float():
    value, reason = _api("read_field")(_S, "k", Decimal("5"))
    assert (value, reason) == (5.0, None)
    assert type(value) is float


def test_decimal_nan_is_not_finite():
    assert _api("read_field")(_S, "k", Decimal("NaN")) == (DEFAULT, "не конечное число")


def test_decimal_signalling_nan_is_rejected_by_type():
    assert _api("read_field")(_S, "k", Decimal("sNaN")) == (DEFAULT, "тип Decimal, нужно число")


@pytest.mark.parametrize(
    "raw", [Decimal("Infinity"), Decimal("-Infinity"), Decimal("1E+400")], ids=["inf", "-inf", "huge"]
)
def test_decimal_not_finite_or_not_representable(raw):
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, "не конечное число")


@pytest.mark.parametrize("raw", [Decimal("0"), Decimal("1E-400")], ids=["zero", "tiny"])
def test_decimal_zero_or_underflow_is_not_above_zero(raw):
    assert _api("read_field")(_S, "k", raw) == (DEFAULT, "не больше 0")


def test_fraction_valid_is_accepted_as_float():
    value, reason = _api("read_field")(_S, "k", Fraction(1, 2))
    assert (value, reason) == (0.5, None)
    assert type(value) is float


def test_fraction_zero_is_not_above_zero():
    assert _api("read_field")(_S, "k", Fraction(0, 1)) == (DEFAULT, "не больше 0")


# -- check_field ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(60, 60.0), (604800, 604800.0), (0.001, 0.001), (Decimal("5"), 5.0)],
    ids=["60", "edge", "milli", "decimal"],
)
def test_check_field_valid_value_is_returned_as_float_and_silent(calls, raw, expected):
    check_field = _api("check_field")
    value = check_field(_S, "k", raw, scope=SCOPE, warn=calls.append)
    assert value == expected
    assert type(value) is float
    assert calls == []
    check_field(_S, "k", "x", scope=SCOPE, warn=calls.append)  # достижимость
    assert calls == [_line("строка, нужно число")]


@pytest.mark.parametrize(("raw", "reason"), _INVALID)
def test_check_field_bad_value_gives_default_and_exactly_one_line(calls, raw, reason):
    assert _api("check_field")(_S, "k", raw, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]


def test_check_field_line_names_key_scope_and_the_field_default(calls):
    """Ключ, область и умолчание в строке — не зашитые: берутся из вызова и из поля схемы (здесь 2.0)."""
    assert _api("check_field")(_Closed, "k", -1, scope="journal", warn=calls.append) == 2.0
    assert calls == [_line("меньше 0", taken="2.0", scope="journal")]


def test_check_field_has_no_writer_by_default():
    assert _api("check_field")(_S, "k", "60", scope=SCOPE) == DEFAULT


def test_check_field_returns_the_value_that_read_field_returns(calls):
    """Сборка «читатель -> голос» не меняет значение: ``check_field`` == первый элемент ``read_field``."""
    read_field, check_field = _api("read_field"), _api("check_field")
    for raw in (60, "60", None, -1, 604800.5, _NAN, True, 1e300):
        assert check_field(_S, "k", raw, scope=SCOPE, warn=calls.append) == read_field(_S, "k", raw)[0]


def test_check_field_over_the_real_run_config_schema(calls):
    from multiprocess_framework.modules.process_manager_module.process.run_config import RunConfig

    assert _api("check_field")(RunConfig, "run_gate", "yes", scope="pm", warn=calls.append) is False
    assert calls == ["pm: run_gate негоден — значение не подходит; взято False"]


# -- свойство-оракул: read_field не бросает, результат по таблице v4 --------------------------------------------


def _oracle(raw):
    """Таблица v4 для схемы ``_S``, записанная вручную (не из кода под проверкой): ``None`` — годно."""
    if isinstance(raw, bool):
        return "bool, нужно число"
    if isinstance(raw, str):
        return "строка, нужно число"
    if isinstance(raw, float) and (math.isnan(raw) or math.isinf(raw)):
        return "не конечное число"
    if isinstance(raw, (int, float)):
        if raw <= 0:
            return "не больше 0"
        if raw > 604800:
            return "больше 604800"
        return None
    return f"тип {type(raw).__name__}, нужно число"


_ANY = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**300), max_value=10**300),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=8),
    st.binary(max_size=4),
    st.lists(st.integers(), max_size=3),
    st.tuples(st.integers()),
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
)


@settings(max_examples=300, deadline=None)
@given(raw=_ANY)
def test_property_read_field_never_raises_and_matches_the_v4_table(raw):
    expected_reason = _oracle(raw)
    value, reason = _api("read_field")(_S, "k", raw)
    assert reason == expected_reason
    if expected_reason is None:
        assert type(value) is float
        assert value == float(raw)
    else:
        assert value == DEFAULT


# -- фасад: пять имён есть, три старых нет -------------------------------------------------------------------


@pytest.mark.parametrize("name", ["read_field", "check_field", "read_config_key", "warn_rejected", "check_mode"])
def test_facade_exports_the_five_functions_defined_in_validators(name):
    obj = _api(name)
    assert callable(obj)
    assert obj.__module__ == f"{_FACADE}.core.validators"


@pytest.mark.parametrize("name", ["NumberRule", "check_number", "read_number"])
def test_facade_does_not_export_the_removed_number_rule_api(name):
    import multiprocess_framework.modules.data_schema_module as facade

    assert not hasattr(facade, name)


def test_number_rule_module_is_gone():
    import importlib.util

    assert importlib.util.find_spec(f"{_FACADE}.core.number_rule") is None


# -- храповик NumberRule --------------------------------------------------------------------------------------

_RATCHET_PATHS = [
    "multiprocess_framework/**/*.py",
    "Services/**/*.py",
    "Plugins/**/*.py",
    "multiprocess_prototype/**/*.py",
]


def _repo_root() -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=Path(__file__).resolve().parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return Path(out.stdout.strip())


@pytest.mark.timeout(120)
def test_ratchet_no_number_rule_outside_tests():
    """``git grep -F -n NumberRule`` вне ``**/tests/**`` — 0 вхождений: вывод пуст, код возврата 1 (не 0 и не 128)."""
    root = _repo_root()
    cmd = ["git", "grep", "-F", "-n", "NumberRule", "--", *_RATCHET_PATHS, ":!**/tests/**"]
    done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=100)
    assert (done.returncode, done.stdout) == (1, ""), done.stdout + done.stderr


@pytest.mark.timeout(120)
def test_ratchet_command_is_alive_it_sees_this_file_without_the_tests_mask():
    """Достижимость храповика: без маски ``:!**/tests/**`` та же команда находит слово в ЭТОМ файле (в нём оно есть)."""
    root = _repo_root()
    cmd = ["git", "grep", "--untracked", "-F", "-n", "NumberRule", "--", *_RATCHET_PATHS]
    done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=100)
    assert done.returncode == 0, done.stderr
    assert "data_schema_module/tests/test_read_field.py" in done.stdout
