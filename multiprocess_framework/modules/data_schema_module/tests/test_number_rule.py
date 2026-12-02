"""Общая проверка числового ключа конфига: ``NumberRule`` / ``check_number`` / ``read_number`` / ``check_mode``.

Слепые приёмочные тесты задачи JIW (пункты H1-H14). Источник ожиданий — текст задачи
``docs/reports/2026-12-02_journal-interval-warn-spec.md``: раздел «DESIGN §1» и «Acceptance criteria».
Реализации при написании не было. Все ожидаемые значения и тексты записей — литералы.

Писатель — собственный список ``warn`` (``calls.append``), ``caplog`` не нужен: помощник сам ничего не логирует.
Имена, которых ещё нет, берутся внутри тестов: каждый тест краснеет отдельно, а не весь файл на сборе.
Каждое «записи нет» идёт в паре с достижимостью: на негодном входе запись ЕСТЬ.
"""

from __future__ import annotations

import pytest

SCOPE = "documents"
DEFAULT = 3600.0
_NAN = float("nan")
_INF = float("inf")
_NINF = float("-inf")

# (значение, причина) — таблица H1-H6, на ней же строятся H9 и H12/H13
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
    pytest.param(-1.0, "не больше 0", id="minus-one"),
    pytest.param(0, "не больше 0", id="int-zero"),
    pytest.param(0.0, "не больше 0", id="float-zero"),
    pytest.param(-0.0, "не больше 0", id="minus-zero"),
    pytest.param(604800.5, "больше 604800", id="above-week"),
    pytest.param(1e10, "больше 604800", id="huge-float"),
]


def _line(reason: str, key: str = "k", taken: str = "3600.0") -> str:
    return f"{SCOPE}: {key} негоден — {reason}; взято {taken}"


def _rule():
    from multiprocess_framework.modules.data_schema_module import NumberRule

    return NumberRule("k", 3600.0, lo=0.0, hi=604800.0)


@pytest.fixture
def calls() -> list[str]:
    return []


# -- H1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [True, False], ids=["true", "false"])
def test_h1_bool_is_rejected(calls, raw):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(raw, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == ["documents: k негоден — bool, нужно число; взято 3600.0"]


# -- H2 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["60", "abc"], ids=["digits", "letters"])
def test_h2_string_is_rejected_even_if_numeric(calls, raw):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(raw, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]


# -- H3 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "reason"),
    [(None, "тип NoneType, нужно число"), ([1], "тип list, нужно число")],
    ids=["none", "list"],
)
def test_h3_other_type_names_the_type(calls, raw, reason):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(raw, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]


# -- H4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [_NAN, _INF, _NINF, 10**400], ids=["nan", "inf", "minus-inf", "huge-int"])
def test_h4_not_finite_is_rejected_before_bounds(calls, raw):
    """``-inf`` — «не конечное число», а не «не больше 0»: конечность проверяется раньше нижней границы."""
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(raw, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("не конечное число")]


# -- H5 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [-1.0, 0, 0.0, -0.0], ids=["minus-one", "int-zero", "float-zero", "minus-zero"])
def test_h5_lower_bound_is_strict(calls, raw):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(raw, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("не больше 0")]


# -- H6 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [604800.5, 1e10], ids=["just-above-week", "huge"])
def test_h6_upper_bound_is_rejected_with_integer_looking_number(calls, raw):
    """Число в тексте — ``.15g``: ``604800``, а не ``604800.0`` и не ``6.048e+05``."""
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(raw, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("больше 604800")]


# -- H7 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(60, 60.0), (60.0, 60.0), (3600, 3600.0), (1, 1.0), (604800, 604800.0), (0.001, 0.001)],
    ids=["int-60", "float-60", "int-3600", "int-1", "week-edge", "milli"],
)
def test_h7_valid_value_is_returned_as_float_and_silent(calls, raw, expected):
    """Достижимость: на негодном входе тот же ``warn`` пишет, так что тишина здесь не от мёртвого писателя."""
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    result = check_number(raw, rule, scope=SCOPE, warn=calls.append)
    assert result == expected
    assert type(result) is float
    assert calls == []
    check_number("x", rule, scope=SCOPE, warn=calls.append)  # достижимость
    assert calls == [_line("строка, нужно число")]


# -- H8 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "type_in_text"),
    [("секрет-60", False), (["секрет-60"], True)],
    ids=["string", "list"],
)
def test_h8_value_never_enters_the_text(calls, raw, type_in_text):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    check_number(raw, rule, scope=SCOPE, warn=calls.append)
    assert len(calls) == 1  # без «вызван ровно один раз» проверка «не содержит» пуста
    assert "секрет-60" not in calls[0]
    if type_in_text:
        assert "тип list" in calls[0]


# -- H9 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("raw", "reason"), _INVALID)
def test_h9_mode_off_and_no_writer_keep_the_result_and_stay_silent(calls, raw, reason):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    # достижимость: в режиме warn на этом же входе запись есть
    assert check_number(raw, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]

    assert check_number(raw, rule, scope=SCOPE, mode="off", warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]  # вторая запись не появилась

    assert check_number(raw, rule, scope=SCOPE, warn=None) == DEFAULT
    assert check_number(raw, rule, scope=SCOPE, mode="off", warn=None) == DEFAULT


@pytest.mark.parametrize("mode", ["мусор", "OFF", "", None], ids=["garbage", "upper-off", "empty", "none"])
def test_h9_any_mode_except_off_behaves_as_warn(calls, mode):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number("60", rule, scope=SCOPE, mode=mode, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]


# -- H10 ---------------------------------------------------------------------------------


def test_h10_failing_writer_does_not_change_the_result():
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    attempts: list[str] = []

    def boom(text: str) -> None:
        attempts.append(text)
        raise RuntimeError("писатель упал")

    assert check_number("60", rule, scope=SCOPE, warn=boom) == DEFAULT
    assert attempts == [_line("строка, нужно число")]  # писатель был позван (достижимость), и результат не отменён


# -- H11 ---------------------------------------------------------------------------------


def test_h11_rule_without_bounds_accepts_negative(calls):
    from multiprocess_framework.modules.data_schema_module import NumberRule, check_number

    free = NumberRule("k", 5.0)
    assert check_number(-7, free, scope=SCOPE, warn=calls.append) == -7.0
    assert calls == []
    check_number("x", free, scope=SCOPE, warn=calls.append)  # достижимость
    assert calls == [_line("строка, нужно число", taken="5.0")]


def test_h11_rule_without_bounds_accepts_huge(calls):
    from multiprocess_framework.modules.data_schema_module import NumberRule, check_number

    free = NumberRule("k", 5.0)
    assert check_number(1e12, free, scope=SCOPE, warn=calls.append) == 1e12
    assert calls == []
    check_number("x", free, scope=SCOPE, warn=calls.append)  # достижимость
    assert len(calls) == 1


def test_h11_rule_without_bounds_still_rejects_a_string(calls):
    from multiprocess_framework.modules.data_schema_module import NumberRule, check_number

    free = NumberRule("k", 5.0)
    assert check_number("x", free, scope=SCOPE, warn=calls.append) == 5.0
    assert calls == [_line("строка, нужно число", taken="5.0")]


# -- H12 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("cfg", [{}, None, "не словарь"], ids=["empty-dict", "none", "not-a-dict"])
def test_h12_absent_key_or_non_dict_gives_default_silently(calls, cfg):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import read_number

    assert read_number(cfg, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == []
    read_number({"k": "60"}, rule, scope=SCOPE, warn=calls.append)  # достижимость
    assert calls == [_line("строка, нужно число")]


@pytest.mark.parametrize(
    ("cfg", "reason"),
    [({"k": None}, "тип NoneType, нужно число"), ({"k": "60"}, "строка, нужно число")],
    ids=["none-value", "string-value"],
)
def test_h12_present_bad_key_gives_default_and_one_line(calls, cfg, reason):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import read_number

    assert read_number(cfg, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line(reason)]


def test_h12_present_good_key_is_returned_silently(calls):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import read_number

    assert read_number({"k": 120}, rule, scope=SCOPE, warn=calls.append) == 120.0
    assert calls == []
    read_number({"k": "60"}, rule, scope=SCOPE, warn=calls.append)  # достижимость
    assert len(calls) == 1


# -- H13 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("off", "off"), ("warn", "warn"), (None, "warn"), ("OFF", "warn"), ("мусор", "warn"), (5, "warn")],
    ids=["off", "warn", "none", "upper-off", "garbage", "int"],
)
def test_h13_check_mode_table(raw, expected):
    from multiprocess_framework.modules.data_schema_module import check_mode

    assert check_mode(raw) == expected


def test_h13_config_check_off_silences_read_number(calls):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import read_number

    # достижимость: тот же ключ без режима пишет
    assert read_number({"k": "60"}, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]
    assert read_number({"k": "60", "config_check": "off"}, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]  # вторая запись не появилась


def test_h13_garbage_config_check_means_warn_not_an_error(calls):
    rule = _rule()
    from multiprocess_framework.modules.data_schema_module import read_number

    cfg = {"k": "60", "config_check": "мусор"}
    assert read_number(cfg, rule, scope=SCOPE, warn=calls.append) == DEFAULT
    assert calls == [_line("строка, нужно число")]  # одна запись про значение, про режим записи нет


# -- H14 ---------------------------------------------------------------------------------


def _bridge_rule():
    from multiprocess_framework.modules.data_schema_module import FieldMeta, NumberRule

    return NumberRule.from_field("k", 2.0, FieldMeta("x", min=0, max=60))


def test_h14_inclusive_lower_bound_accepts_the_bound(calls):
    bridge_rule = _bridge_rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(0, bridge_rule, scope=SCOPE, warn=calls.append) == 0.0
    assert calls == []
    check_number("x", bridge_rule, scope=SCOPE, warn=calls.append)  # достижимость
    assert len(calls) == 1


def test_h14_below_inclusive_lower_bound_is_rejected(calls):
    bridge_rule = _bridge_rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(-1, bridge_rule, scope=SCOPE, warn=calls.append) == 2.0
    assert calls == [_line("меньше 0", taken="2.0")]


def test_h14_above_upper_bound_is_rejected(calls):
    bridge_rule = _bridge_rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(61, bridge_rule, scope=SCOPE, warn=calls.append) == 2.0
    assert calls == [_line("больше 60", taken="2.0")]


def test_h14_upper_bound_itself_is_valid(calls):
    bridge_rule = _bridge_rule()
    from multiprocess_framework.modules.data_schema_module import check_number

    assert check_number(60, bridge_rule, scope=SCOPE, warn=calls.append) == 60.0
    assert calls == []
    check_number(61, bridge_rule, scope=SCOPE, warn=calls.append)  # достижимость
    assert len(calls) == 1


def test_h14_lo_exclusive_rejects_the_bound(calls):
    from multiprocess_framework.modules.data_schema_module import FieldMeta, NumberRule, check_number

    strict = NumberRule.from_field("k", 2.0, FieldMeta("x", min=0, max=60), lo_exclusive=True)
    assert check_number(0, strict, scope=SCOPE, warn=calls.append) == 2.0
    assert calls == [_line("не больше 0", taken="2.0")]


def test_h14_field_without_bounds_accepts_any_finite_number(calls):
    from multiprocess_framework.modules.data_schema_module import FieldMeta, NumberRule, check_number

    free = NumberRule.from_field("k", 2.0, FieldMeta("x"))
    assert check_number(-1e9, free, scope=SCOPE, warn=calls.append) == -1e9
    assert check_number(1e12, free, scope=SCOPE, warn=calls.append) == 1e12
    assert calls == []
    check_number("x", free, scope=SCOPE, warn=calls.append)  # достижимость и «строка — брак» без границ
    assert calls == [_line("строка, нужно число", taken="2.0")]
