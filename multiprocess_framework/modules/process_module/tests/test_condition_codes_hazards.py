"""Тесты автора на риски F3: не-ASCII в коде, неизменяемость словаря, утечка непроверенного значения из ошибки."""

import pytest

from multiprocess_framework.modules.process_module.health import (
    FRAMEWORK_CODES,
    codes,
    is_valid_code,
    merge_codes,
)

_SECRET = "Secret-123"


class _SecretKey:
    """Ключ чужого типа, у которого значение видно в ``str`` и ``repr``."""

    def __repr__(self) -> str:
        return _SECRET

    __str__ = __repr__


@pytest.mark.parametrize(
    "code",
    [
        "aы",  # кириллица после первой латинской буквы
        "a١",  # арабско-индийская единица: цифра для \d и str.isdigit
        "a１",  # полноширинная единица
        "aａ",  # полноширинная «a»
        "servо.off",  # кириллическая «о», внешне неотличима от латинской
        "servo.off١",
        "servo․off",  # «однозначная точка», не ASCII-точка
        "servo.off\r",
        "servo.off\x00",
        " servo.off",
    ],
)
def test_non_ascii_and_control_characters_refused(code):
    assert is_valid_code("a1") is True  # якорь: ASCII-цифра на том же месте годна
    assert is_valid_code(code) is False


def test_dictionary_unchangeable_through_public_names():
    before = dict(FRAMEWORK_CODES)
    assert before  # якорь: пустой словарь «неизменяем» бессодержательно

    # Под публичным именем модуля нет обычного dict с теми же кодами (изменяемого «оригинала»).
    leaked = [
        name
        for name, value in vars(codes).items()
        if not name.startswith("_") and isinstance(value, dict) and set(value) & set(before)
    ]
    assert leaked == []

    for method in ("__setitem__", "__delitem__", "update", "pop", "popitem", "clear", "setdefault"):
        assert not hasattr(FRAMEWORK_CODES, method), method

    alias = FRAMEWORK_CODES
    with pytest.raises(TypeError):
        alias |= {"x": "y"}

    # Всё, что отдаёт изменяемый dict, отдаёт копию.
    for copy in (FRAMEWORK_CODES.copy(), merge_codes(FRAMEWORK_CODES), FRAMEWORK_CODES | {}):
        copy["x"] = "y"
        copy.pop("running")

    assert dict(codes.FRAMEWORK_CODES) == before


@pytest.mark.parametrize("bad", [_SECRET, _SECRET.encode(), _SecretKey()], ids=["str", "bytes", "object"])
@pytest.mark.parametrize("position", ["first", "after_valid"])
def test_bad_value_not_reachable_from_error(bad, position):
    tables = [{bad: "x"}] if position == "first" else [{"a.b": "x"}, {"c": "y", bad: "x"}]

    with pytest.raises(ValueError) as caught:
        merge_codes(*tables)

    error = caught.value
    assert error.__cause__ is None
    assert error.__context__ is None
    assert len(error.args) == 1
    assert _SECRET not in error.args[0]
    assert _SECRET not in repr(error)
    assert getattr(error, "__notes__", []) == []


def test_bad_value_error_points_at_table_and_key():
    with pytest.raises(ValueError) as caught:
        merge_codes({"a.b": "x"}, {"c": "y", 5: "z"})

    assert str(caught.value) == "негодный код: таблица 1, ключ 1, тип int"


def test_conflict_error_hides_descriptions():
    with pytest.raises(ValueError) as caught:
        merge_codes({"a.b": _SECRET}, {"a.b": "другое-описание"})

    text = str(caught.value)
    assert "a.b" in text
    assert _SECRET not in text
    assert "другое-описание" not in text
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


class _StrSubclass(str):
    """Подкласс str: описание непустое, но тип не ровно str."""


@pytest.mark.parametrize(
    "description",
    ["", "   ", None, 5, _SecretKey(), _StrSubclass(_SECRET)],
    ids=["empty", "blank", "none", "int", "object", "str_subclass"],
)
def test_bad_description_refused_without_value(description):
    with pytest.raises(ValueError) as caught:
        merge_codes({"c": "y"}, {"a.b": description})

    error = caught.value
    # Литерал целиком: код назван, а самого описания в тексте нет ни в каком виде.
    assert error.args == ("код a.b: описание пустое или не str",)
    assert _SECRET not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize("code", ["servO.off", "sErvo", "a.bC"])
def test_uppercase_inside_segment_refused(code):
    assert is_valid_code(code.lower()) is True  # якорь: то же в нижнем регистре годно
    assert is_valid_code(code) is False


@pytest.mark.parametrize(
    ("key", "description", "type_name"),
    [(_SECRET, "", "str"), (_SecretKey(), None, "_SecretKey")],
    ids=["str_key_empty_description", "object_key_none_description"],
)
def test_bad_code_checked_before_bad_description(key, description, type_name):
    with pytest.raises(ValueError) as caught:
        merge_codes({key: description})

    error = caught.value
    # Сообщение о коде, а не об описании: описательная ветка вставляет в текст непроверенный ключ.
    assert error.args == (f"негодный код: таблица 0, ключ 0, тип {type_name}",)
    assert _SECRET not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None
