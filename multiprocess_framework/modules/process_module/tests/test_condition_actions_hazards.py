# -*- coding: utf-8 -*-
"""Тесты-ловушки автора F5: чужие ``__eq__`` / ``__hash__`` ключей, ``commands``-итераторы, ``str``-ключи.

Дополняют слепой ``test_condition_actions.py`` (его не правят). Ожидаемые списки — литералы.
"""

from __future__ import annotations

import enum

from multiprocess_framework.modules.process_module.health.actions import check_action

_NOT_COLLECTION = "commands: ожидалась коллекция имён"


class _CollidesCommand:
    """Хэш как у ``"command"``, ``__eq__`` бросает: ``in`` / ``[]`` по такому ключу падали бы."""

    def __hash__(self):
        return hash("command")

    def __eq__(self, other):
        raise ValueError("eq boom")

    def __repr__(self):
        return "CollidesCommand"


class _CollidesLabel:
    def __hash__(self):
        return hash("label")

    def __eq__(self, other):
        raise ValueError("eq boom")

    def __repr__(self):
        return "CollidesLabel"


class _HashLater:
    """``__hash__`` начинает бросать после вставки в словарь."""

    armed = False

    def __hash__(self):
        if _HashLater.armed:
            raise RuntimeError("hash boom")
        return 7

    def __eq__(self, other):
        return self is other

    def __repr__(self):
        return "HashLater"


class _StrKeyEnum(enum.StrEnum):
    command = "command"
    args = "args"
    label = "label"


class _StrSubKey(str):
    pass


class _StrSubRaisingEq(str):
    def __eq__(self, other):
        raise ValueError("eq boom")

    __hash__ = str.__hash__


class _BoolBoom:
    def __bool__(self):
        raise ValueError("bool boom")


class _StrSubEqBoolBoom(str):
    def __eq__(self, other):
        return _BoolBoom()

    __hash__ = str.__hash__


class _ContainsBoolBoom:
    def __contains__(self, item):
        return _BoolBoom()


BASE = {"command": "a", "args": {}}


def test_key_hash_of_command_with_raising_eq():
    """Чужой ключ с хэшем ``"command"``: не бросает, он «лишний», настоящего ``command`` нет."""
    action = {_CollidesCommand(): 1, "args": {}}
    assert check_action(action) == ["нет ключа command", "лишний ключ CollidesCommand"]
    # с командой: «command» без ключа, а не пропущенный по хэшу чужой ключ
    assert check_action(action, {"a"}, button=True) == [
        "нет ключа command",
        "нет ключа label",
        "лишний ключ CollidesCommand",
    ]


def test_key_hash_of_label_with_raising_eq():
    action = {"command": "a", "args": {}, _CollidesLabel(): 1}
    assert check_action(action) == ["лишний ключ CollidesLabel"]
    assert check_action(action, button=True) == ["нет ключа label", "лишний ключ CollidesLabel"]


def test_key_hash_raising_after_insertion():
    key = _HashLater()
    action = {"command": "a", "args": {}, key: 1}
    _HashLater.armed = True
    try:
        assert check_action(action) == ["лишний ключ HashLater"]
        assert check_action(action, button=True) == ["нет ключа label", "лишний ключ HashLater"]
    finally:
        _HashLater.armed = False


def test_args_key_hash_raising_after_insertion():
    key = _HashLater()
    action = {"command": "a", "args": {key: []}}
    _HashLater.armed = True
    try:
        assert check_action(action) == ["args: ключ не строка", "args.HashLater: не скаляр"]
    finally:
        _HashLater.armed = False


def test_strenum_top_level_keys_are_not_keys():
    """Строгие типы и для ключей верхнего уровня: ``StrEnum`` — не ``"command"``; он «лишний»."""
    action = {_StrKeyEnum.command: "a", _StrKeyEnum.args: {}}
    assert check_action(action) == [
        "нет ключа command",
        "нет ключа args",
        "лишний ключ <_StrKeyEnum.args: 'args'>",
        "лишний ключ <_StrKeyEnum.command: 'command'>",
    ]


def test_str_subclass_top_level_key_not_a_label():
    action = {"command": "a", "args": {}, _StrSubKey("label"): "Ок"}
    assert check_action(action, button=True) == ["нет ключа label", "лишний ключ 'label'"]


def test_commands_str_subclass_with_raising_eq():
    assert check_action(BASE, _StrSubRaisingEq("a")) == [_NOT_COLLECTION]


def test_commands_str_subclass_eq_returns_raising_bool():
    assert check_action(BASE, _StrSubEqBoolBoom("a")) == [_NOT_COLLECTION]


def test_commands_contains_returns_raising_bool():
    assert check_action(BASE, _ContainsBoolBoom()) == [_NOT_COLLECTION]


def test_commands_generator_not_consumed():
    gen = (name for name in ["a", "b"])
    assert check_action(BASE, gen) == [_NOT_COLLECTION]
    assert list(gen) == ["a", "b"]


def test_commands_iter_of_list_not_consumed():
    it = iter(["a", "b"])
    assert check_action(BASE, it) == [_NOT_COLLECTION]
    assert list(it) == ["a", "b"]
    # повторный вызов даёт тот же результат (итератор не истощается проверкой)
    it = iter(["a"])
    assert check_action(BASE, it) == check_action(BASE, it) == [_NOT_COLLECTION]


def test_commands_map_not_consumed():
    mapped = map(str, ["a", "b"])
    assert check_action(BASE, mapped) == [_NOT_COLLECTION]
    assert list(mapped) == ["a", "b"]


def test_commands_iterator_with_bad_command_gives_only_command_error():
    """Для негодного ``command`` членство не проверяется, итератор тоже не нужен."""
    assert check_action({"command": "", "args": {}}, iter(["a"])) == ["command: ожидалась непустая строка"]


def test_metaclass_eq_does_not_make_value_scalar():
    """Тип значения сравнивается через ``is``, не ``==``: метакласс с ``__eq__ -> True`` не маскируется под ``str``."""

    class Meta(type):
        def __eq__(cls, other):
            return True

        def __hash__(cls):
            return 1

    class Weird(metaclass=Meta):
        pass

    assert check_action({"command": "a", "args": {"p": Weird()}}) == ["args.p: не скаляр"]


def test_commands_with_raising_class_attribute():
    """``isinstance`` читает ``__class__`` чужого объекта: бросающее свойство даёт ошибку commands, не исключение."""

    class Hostile:
        @property
        def __class__(self):
            raise ValueError("boom")

        def __contains__(self, item):
            return True

    assert check_action({"command": "a", "args": {}}, Hostile()) == ["commands: ожидалась коллекция имён"]
