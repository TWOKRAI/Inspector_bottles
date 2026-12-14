"""Слепые приёмочные тесты F3: грамматика и словарь кодов состояний и отказов.

Интерфейс импортируется внутри каждого теста: файл собирается и до реализации,
а каждый тест краснеет сам по себе.
"""

from collections.abc import Mapping

import pytest

# Плоские (из одного сегмента) коды из критериев приёмки.
_FLAT_CODES = (
    "key_missing",
    "executor_busy",
    "system_stopping",
    "unknown_command",
    "unknown",
    "running",
)

# Точный состав словаря фреймворка.
_EXPECTED_FRAMEWORK_CODES = {
    "key_missing",
    "executor_busy",
    "system_stopping",
    "unknown_command",
    "unknown",
    "preempted",
    "running",
    "link.down",
    "link.error",
    "link.failed",
    "link.stale",
    "readiness.hook_failed",
    "readiness.malformed",
    "readiness.truncated",
    "readiness.leaf_invalid",
    "config.invalid",
    "plugin.not_up",
    "plugin.requires_missing",
    "plugin.pause_resume_failed",
    "process.not_alive",
    "process.no_report",
    "process.not_ready",
    "process.restarting",
    "process.restart_timeout",
    "process.restart_given_up",
    "process.restart_pending",
    "process.stop_unconfirmed",
    "run.auto_restart_config",
}


class _StrSubclass(str):
    """Подкласс str: значение годное, но тип не ровно str."""


def test_grammar_accepts_and_refuses():
    from multiprocess_framework.modules.process_module.health import is_valid_code

    accepted = (
        "servo.off",
        "a.b.c.d",
        "x" * 64,
        # Цифры и подчёркивание после первой буквы, в любом сегменте.
        "a1_.b2_",
        # Граница общей длины с точкой: ровно 64 символа.
        "a" * 32 + "." + "b" * 31,
    )
    for code in accepted:
        assert is_valid_code(code) is True, f"должен приниматься: {code!r}"

    refused = (
        "Servo.off",
        "servo..off",
        ".servo",
        "servo.",
        "a.b.c.d.e",
        "1abc",
        "",
        "servo.off\n",
        5,
        None,
        "x" * 65,
        _StrSubclass("servo.off"),
        # Общая длина 65 при коротких сегментах: лимит на весь код, а не на сегмент.
        "a" * 32 + "." + "b" * 32,
        # Каждый сегмент (не только первый) начинается со строчной латинской буквы.
        "servo.Off",
        "servo.1off",
        "servo._off",
        "_servo",
        "ы",
        "servo.ы",
        # Посторонние символы.
        "servo-off",
        "servo off",
        b"servo.off",
    )
    for code in refused:
        assert is_valid_code(code) is False, f"должен отклоняться: {code!r}"


def test_flat_journal_codes_valid():
    from multiprocess_framework.modules.process_module.health import is_valid_code

    for code in _FLAT_CODES:
        assert is_valid_code(code) is True, f"плоский код должен приниматься: {code!r}"


def test_framework_codes_exact_set():
    from multiprocess_framework.modules.process_module.health import FRAMEWORK_CODES, is_valid_code

    assert isinstance(FRAMEWORK_CODES, Mapping)
    assert set(FRAMEWORK_CODES) == _EXPECTED_FRAMEWORK_CODES
    for code, description in FRAMEWORK_CODES.items():
        assert is_valid_code(code) is True, f"код словаря не проходит грамматику: {code!r}"
        assert isinstance(description, str), f"описание не str у {code!r}"
        assert description.strip(), f"пустое описание у {code!r}"


def test_executor_codes_in_dictionary():
    from multiprocess_framework.modules.process_module.health import FRAMEWORK_CODES
    from multiprocess_framework.modules.worker_module.keyed_executor import (
        EXECUTOR_BUSY,
        SYSTEM_STOPPING,
    )

    # Литералы-якоря: константы исполнителя не должны разъехаться со словарём молча.
    assert SYSTEM_STOPPING == "system_stopping"
    assert EXECUTOR_BUSY == "executor_busy"
    assert SYSTEM_STOPPING in FRAMEWORK_CODES
    assert EXECUTOR_BUSY in FRAMEWORK_CODES


def test_codes_immutable():
    from multiprocess_framework.modules.process_module.health import FRAMEWORK_CODES

    before = dict(FRAMEWORK_CODES)
    # Предусловия: иначе проверки записи и удаления ничего не доказывают.
    assert "running" in before
    assert "x" not in before

    with pytest.raises(TypeError):
        FRAMEWORK_CODES["x"] = "y"
    with pytest.raises(TypeError):
        del FRAMEWORK_CODES["running"]
    with pytest.raises(TypeError):
        FRAMEWORK_CODES["running"] = "y"

    assert dict(FRAMEWORK_CODES) == before


def test_merge_same_pair_ok():
    from multiprocess_framework.modules.process_module.health import merge_codes

    empty = merge_codes()
    assert type(empty) is dict
    assert empty == {}

    assert merge_codes({"a.b": "x"}, {"a.b": "x"}) == {"a.b": "x"}

    first = {"a.b": "x"}
    second = {"c": "y"}
    merged = merge_codes(first, second)
    assert type(merged) is dict
    assert merged == {"a.b": "x", "c": "y"}
    assert merged is not first
    assert merged is not second
    assert first == {"a.b": "x"}
    assert second == {"c": "y"}

    # Даже для одной таблицы результат — новый dict: его правка не задевает вход.
    single = {"a.b": "x"}
    copy = merge_codes(single)
    assert copy == {"a.b": "x"}
    assert copy is not single
    copy["d"] = "z"
    assert single == {"a.b": "x"}


def test_merge_conflict_raises():
    from multiprocess_framework.modules.process_module.health import merge_codes

    first = {"a.b": "x"}
    second = {"a.b": "y"}
    with pytest.raises(ValueError) as adjacent:
        merge_codes(first, second)
    assert "a.b" in str(adjacent.value)
    assert first == {"a.b": "x"}
    assert second == {"a.b": "y"}

    # Конфликт не только между соседними таблицами.
    with pytest.raises(ValueError) as distant:
        merge_codes({"a.b": "x"}, {"c": "y"}, {"a.b": "y"})
    assert "a.b" in str(distant.value)


def test_merge_bad_code_hides_value():
    from multiprocess_framework.modules.process_module.health import merge_codes

    with pytest.raises(ValueError):
        merge_codes({"A": "x"})
    with pytest.raises(ValueError):
        merge_codes({5: "x"})
    # Плохой код во второй таблице тоже отклоняется.
    with pytest.raises(ValueError):
        merge_codes({"a.b": "x"}, {"A": "x"})

    with pytest.raises(ValueError) as secret:
        merge_codes({"Secret-123": "x"})
    text = str(secret.value)
    # Пустой текст сделал бы проверку отсутствия значения бессодержательной.
    assert text.strip()
    assert "Secret-123" not in text
    assert "Secret-123" not in repr(secret.value)
