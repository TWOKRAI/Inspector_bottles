"""Предупреждение об отклонённом ``purge_interval_sec`` (задача JIW, пункты W1-W6, слепой RED).

Источник ожиданий — текст задачи ``docs/reports/2026-12-02_journal-interval-warn-spec.md``: «Acceptance criteria»,
блок «Обёртка process_module». Реализации при написании не было; все значения и тексты записей — литералы.

Перехват — ``caplog`` и логгер ``ow.__name__`` (синглтон ``LoggerManager`` сбрасывает ``modules/conftest.py``).
Резерв для W6 — подмена писателя ``ow._unwired_log``. Каждое «записи нет» идёт в паре с достижимостью:
на негодном входе запись ЕСТЬ, иначе «нет записи» зелёное и без реализации. Вызовы синхронные, ожиданий нет.
"""

from __future__ import annotations

import logging

import pytest

from multiprocess_framework.modules.process_module.managers import observability_wiring as ow

_NAN = float("nan")
_INF = float("inf")
_NINF = float("-inf")
_DEFAULT = 3600.0

# W2: значение -> причина (таблица H1-H6)
_W2 = [
    pytest.param(True, "bool, нужно число", id="true"),
    pytest.param(False, "bool, нужно число", id="false"),
    pytest.param(_NAN, "не конечное число", id="nan"),
    pytest.param(_INF, "не конечное число", id="inf"),
    pytest.param(_NINF, "не конечное число", id="minus-inf"),
    pytest.param(-1.0, "не больше 0", id="minus-one"),
    pytest.param(0, "не больше 0", id="int-zero"),
    pytest.param(0.0, "не больше 0", id="float-zero"),
    pytest.param(604800.5, "больше 604800", id="above-week"),
    pytest.param(10**400, "не конечное число", id="huge-int"),
    pytest.param(None, "тип NoneType, нужно число", id="none"),
    pytest.param([1], "тип list, нужно число", id="list"),
    pytest.param("abc", "строка, нужно число", id="str-abc"),
]


def _line(reason: str) -> str:
    return f"documents: purge_interval_sec негоден — {reason}; взято 3600.0"


@pytest.fixture
def warnings_of(caplog):
    """Вызываемая выборка: тексты WARNING логгера обёртки с момента прошлого вызова (очередь сбрасывается)."""
    caplog.set_level(logging.DEBUG)

    def take() -> list[str]:
        lines = [r.getMessage() for r in caplog.records if r.name == ow.__name__ and r.levelno == logging.WARNING]
        caplog.clear()
        return lines

    caplog.clear()
    return take


def _assert_channel_is_live(warnings_of) -> None:
    """Достижимость: на негодном входе запись ЕСТЬ — перехват не пуст из-за стенда."""
    assert ow._sane_interval("60") == _DEFAULT
    assert warnings_of() == [_line("строка, нужно число")]


# -- W1 ----------------------------------------------------------------------------------


def test_w1_string_interval_gives_default_and_one_warning(warnings_of):
    assert ow._sane_interval("60") == _DEFAULT
    assert warnings_of() == ["documents: purge_interval_sec негоден — строка, нужно число; взято 3600.0"]


# -- W2 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("raw", "reason"), _W2)
def test_w2_each_bad_value_gives_default_and_exactly_one_warning_with_its_reason(warnings_of, raw, reason):
    assert ow._sane_interval(raw) == _DEFAULT
    assert warnings_of() == [_line(reason)]


# -- W3 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(60, 60.0), (60.0, 60.0), (3600, 3600.0), (1, 1.0), (604800, 604800.0), (0.001, 0.001)],
    ids=["int-60", "float-60", "int-3600", "int-1", "week-edge", "milli"],
)
def test_w3_good_interval_is_returned_as_float_without_a_record(warnings_of, raw, expected):
    result = ow._sane_interval(raw)
    assert result == expected
    assert type(result) is float
    assert warnings_of() == []
    _assert_channel_is_live(warnings_of)


# -- W4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("config", [{}, None, "x"], ids=["empty-dict", "none", "not-a-dict"])
def test_w4_absent_key_or_non_dict_config_is_silent(warnings_of, config):
    assert ow._purge_interval(config) == _DEFAULT
    assert warnings_of() == []
    _assert_channel_is_live(warnings_of)


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        ({"purge_interval_sec": "60"}, "строка, нужно число"),
        ({"purge_interval_sec": None}, "тип NoneType, нужно число"),
    ],
    ids=["string-value", "none-value"],
)
def test_w4_present_bad_key_gives_default_and_one_warning(warnings_of, config, reason):
    assert ow._purge_interval(config) == _DEFAULT
    assert warnings_of() == [_line(reason)]


def test_w4_present_good_key_is_returned_without_a_record(warnings_of):
    assert ow._purge_interval({"purge_interval_sec": 120}) == 120.0
    assert warnings_of() == []
    _assert_channel_is_live(warnings_of)


def test_w4_config_check_off_silences_the_bad_key(warnings_of):
    # достижимость: тот же ключ без режима пишет
    assert ow._purge_interval({"purge_interval_sec": "60"}) == _DEFAULT
    assert warnings_of() == [_line("строка, нужно число")]
    assert ow._purge_interval({"purge_interval_sec": "60", "config_check": "off"}) == _DEFAULT
    assert warnings_of() == []


# -- W5 ----------------------------------------------------------------------------------


def test_w5_mode_off_keeps_the_result_and_writes_nothing(warnings_of):
    # достижимость идёт первой: без реализации падает здесь, а не на неизвестном ``mode``
    assert ow._sane_interval("60") == _DEFAULT
    assert warnings_of() == [_line("строка, нужно число")]
    assert ow._sane_interval("60", mode="off") == _DEFAULT
    assert warnings_of() == []


# -- W6 ----------------------------------------------------------------------------------


def test_w6_failing_writer_does_not_change_the_result(monkeypatch):
    attempts: list[str] = []

    class _Boom:
        def warning(self, msg, *args, **kwargs):
            attempts.append(msg % args if args else msg)
            raise RuntimeError("писатель упал")

    monkeypatch.setattr(ow, "_unwired_log", _Boom())
    assert ow._sane_interval("60") == _DEFAULT
    assert len(attempts) == 1  # писатель был позван (достижимость), и результат не отменён
