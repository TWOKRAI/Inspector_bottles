# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты F5: схема действия условия ``{command, args, label}``.

Контракт: ``plans/2026-11-30_device-signal-foundation/tasks/F5.md`` (Д1-Д4, ACCEPTANCE).
Проверяется чистая ``check_action`` из ``process_module/health/actions.py``.

Интерфейс импортируется внутри каждого теста: файл собирается и до реализации,
а каждый тест краснеет сам по себе (нет модуля -> ``ModuleNotFoundError``).
Ожидаемые значения - литералы из ACCEPTANCE, не выводятся из кода.
"""

from __future__ import annotations

import copy
import enum

import pytest

_MODULE = "multiprocess_framework.modules.process_module.health.actions"
_PACKAGE = "multiprocess_framework.modules.process_module.health"


def _api():
    """(check_action, ACTION_LABEL_MAX) - импорт внутри теста."""
    from multiprocess_framework.modules.process_module.health.actions import (
        ACTION_LABEL_MAX,
        check_action,
    )

    return check_action, ACTION_LABEL_MAX


def _check(action, commands=None, *, button=False):
    check_action, _ = _api()
    return check_action(action, commands, button=button)


def _a() -> dict:
    """Эталонное действие A из ACCEPTANCE (свежее на каждый вызов)."""
    return {"command": "robot_servo", "args": {"device_id": "r1", "on": True}, "label": "Серво ВКЛ"}


def _base(**over) -> dict:
    """Годное действие без подписи; ``over`` перекрывает/добавляет ключи."""
    d = {"command": "x", "args": {}}
    d.update(over)
    return d


class _BadRepr:
    """Хэшируемый объект с падающим ``__repr__`` (и, как следствие, ``__str__``)."""

    def __repr__(self):
        raise RuntimeError("boom")


class _StrSub(str):
    pass


class _IntSub(int):
    pass


class _FloatSub(float):
    pass


class _DictSub(dict):
    pass


class _IntE(enum.IntEnum):
    ONE = 1


class _StrE(enum.StrEnum):
    S = "s"


def _assert_texts_bounded(errors: list[str], limit: int = 100) -> None:
    for text in errors:
        assert isinstance(text, str)
        assert "\n" not in text, text
        assert len(text) <= limit, (len(text), text[:120])


# ---------------------------------------------------------------- Д1 / Д2: константа, проводка


def test_label_max_constant():
    _, label_max = _api()
    assert label_max == 40
    assert type(label_max) is int


def test_wiring_exports_and_docstrings():
    """Д2: импорт из модуля и из пакета ``health`` - один и тот же объект; docstring по lite-контракту."""
    import importlib

    actions = importlib.import_module(_MODULE)
    package = importlib.import_module(_PACKAGE)

    assert package.check_action is actions.check_action
    assert package.ACTION_LABEL_MAX is actions.ACTION_LABEL_MAX
    assert "check_action" in package.__all__
    assert "ACTION_LABEL_MAX" in package.__all__
    assert sorted(actions.__all__) == ["ACTION_LABEL_MAX", "check_action"]
    # строка про `.actions` - в докстринг пакета (Д2)
    assert ".actions" in (package.__doc__ or "")
    # модуль lite: Purpose / Public API / Stability: lite (Д1)
    doc = actions.__doc__ or ""
    for marker in ("Purpose:", "Public API:", "Stability: lite"):
        assert marker in doc, marker
    # Pre/Post у функции (Д1)
    fdoc = actions.check_action.__doc__ or ""
    assert "Pre:" in fdoc
    assert "Post:" in fdoc


def test_button_is_keyword_only():
    """Сигнатура Д1: ``button`` только по имени; ``commands`` по умолчанию без проверки членства."""
    check_action, _ = _api()
    with pytest.raises(TypeError):
        check_action(_a(), None, True)  # type: ignore[misc]
    assert check_action({"command": "x", "args": {}}) == []


# ---------------------------------------------------------------- годные формы


def test_valid_action_empty_list():
    check_action, _ = _api()
    assert check_action(_a(), {"robot_servo"}, button=True) == []
    # годны и без кнопки, и без проверки членства
    assert check_action(_a(), None, button=True) == []
    assert check_action(_a()) == []
    # args: все допустимые скаляры; пустой args; финитные float
    scalars = {"s": "txt", "i": 7, "f": 1.5, "b": True, "n": None, "z": 0.0, "big": 1e308, "huge": 10**400}
    assert check_action({"command": "x", "args": scalars}) == []
    assert check_action({"command": "x", "args": {}}) == []
    # результат - именно list
    assert type(check_action(_a())) is list


def test_unknown_command_refused():
    check_action, _ = _api()
    assert check_action(_a(), {"x"}, button=True) == ["command 'robot_servo' нет в таблице команд"]
    # имя - repr: кавычки на месте
    assert check_action({"command": "zz", "args": {}}, {"x"}) == ["command 'zz' нет в таблице команд"]
    # другие коллекции имён
    for coll in (["robot_servo"], ("robot_servo",), frozenset({"robot_servo"}), {"robot_servo": 1}):
        assert check_action(_a(), coll, button=True) == []
    for coll in (["x"], ("x",), frozenset({"x"}), {"x": 1}):
        assert check_action(_a(), coll, button=True) == ["command 'robot_servo' нет в таблице команд"]


def test_commands_edges():
    """Д1в: None - без членства; пустая коллекция - любая команда отказ; ``str`` - ОДНО имя."""
    check_action, _ = _api()
    x = {"command": "x", "args": {}}
    assert check_action(x, None) == []
    assert check_action(x, set()) == ["command 'x' нет в таблице команд"]
    assert check_action(x, []) == ["command 'x' нет в таблице команд"]
    assert check_action(x, ()) == ["command 'x' нет в таблице команд"]
    # str как commands - одно имя, не набор букв и не подстрока
    assert check_action({"command": "robot", "args": {}}, "robot_servo") == ["command 'robot' нет в таблице команд"]
    assert check_action({"command": "robot_servo", "args": {}}, "robot_servo") == []
    assert check_action({"command": "r", "args": {}}, "robot_servo") == ["command 'r' нет в таблице команд"]
    assert check_action({"command": "servo", "args": {}}, "robot_servo") == ["command 'servo' нет в таблице команд"]
    assert check_action(x, "") == ["command 'x' нет в таблице команд"]
    # не коллекция -> одна ошибка commands, исключения нет
    assert check_action(x, 5) == ["commands: ожидалась коллекция имён"]
    assert check_action(_a(), 5, button=True) == ["commands: ожидалась коллекция имён"]
    assert check_action(x, object()) == ["commands: ожидалась коллекция имён"]


def test_commands_not_collection_other_checks_continue():
    """Д3: при ``commands`` не коллекции остальные проверки идут (порядок ``commands:`` в списке не оговорён)."""
    check_action, _ = _api()
    errs = check_action({"command": "x", "args": [], "zz": 1}, 5)
    assert "commands: ожидалась коллекция имён" in errs
    assert "args: ожидался словарь" in errs
    assert "лишний ключ zz" in errs
    assert len(errs) == 3


# ---------------------------------------------------------------- Д1б: строгие типы


@pytest.mark.parametrize(
    ("make_action", "button", "expected"),
    [
        pytest.param(lambda: _DictSub(_base()), False, ["действие: ожидался словарь"], id="action-dict-subclass"),
        pytest.param(
            lambda: _base(command=_StrSub("x")),
            False,
            ["command: ожидалась непустая строка"],
            id="command-str-subclass",
        ),
        pytest.param(
            lambda: _base(command=_StrE.S), False, ["command: ожидалась непустая строка"], id="command-StrEnum"
        ),
        pytest.param(lambda: _base(command=5), False, ["command: ожидалась непустая строка"], id="command-int"),
        pytest.param(lambda: _base(command=None), False, ["command: ожидалась непустая строка"], id="command-None"),
        pytest.param(lambda: _base(command=b"x"), False, ["command: ожидалась непустая строка"], id="command-bytes"),
        pytest.param(
            lambda: {"command": "x", "args": _DictSub()}, False, ["args: ожидался словарь"], id="args-dict-subclass"
        ),
        pytest.param(lambda: _base(label=_StrSub("ok")), True, ["label: ожидалась строка"], id="label-str-subclass"),
        pytest.param(lambda: _base(label=_StrE.S), True, ["label: ожидалась строка"], id="label-StrEnum"),
        pytest.param(
            lambda: {"command": "x", "args": {"p": _IntE.ONE}}, False, ["args.p: не скаляр"], id="arg-IntEnum"
        ),
        pytest.param(
            lambda: {"command": "x", "args": {"p": _IntSub(1)}}, False, ["args.p: не скаляр"], id="arg-int-subclass"
        ),
        pytest.param(
            lambda: {"command": "x", "args": {"p": _FloatSub(1.0)}},
            False,
            ["args.p: не скаляр"],
            id="arg-float-subclass",
        ),
        pytest.param(
            lambda: {"command": "x", "args": {"p": _StrSub("s")}}, False, ["args.p: не скаляр"], id="arg-str-subclass"
        ),
        pytest.param(lambda: {"command": "x", "args": {"p": _StrE.S}}, False, ["args.p: не скаляр"], id="arg-StrEnum"),
    ],
)
def test_strict_types_refused(make_action, button, expected):
    check_action, _ = _api()
    assert check_action(make_action(), None, button=button) == expected


def test_strict_types_plain_accepted():
    """Обратная сторона строгости: точные ``str/int/float/bool`` проходят."""
    check_action, _ = _api()
    assert check_action({"command": "x", "args": {"a": "s", "b": 1, "c": 1.0, "d": False}}) == []


# ---------------------------------------------------------------- формы и тексты


@pytest.mark.parametrize(
    ("action", "button", "expected"),
    [
        pytest.param({}, True, ["нет ключа command", "нет ключа args", "нет ключа label"], id="empty-button"),
        pytest.param({}, False, ["нет ключа command", "нет ключа args"], id="empty-plain"),
        pytest.param({"command": "x"}, False, ["нет ключа args"], id="no-args"),
        pytest.param({"args": {}}, False, ["нет ключа command"], id="no-command"),
        pytest.param({"command": "x", "args": {}}, True, ["нет ключа label"], id="no-label-button"),
        pytest.param({"command": "", "args": {}}, False, ["command: ожидалась непустая строка"], id="command-empty"),
        pytest.param({"command": "x", "args": []}, False, ["args: ожидался словарь"], id="args-list"),
        pytest.param({"command": "x", "args": None}, False, ["args: ожидался словарь"], id="args-None"),
        pytest.param({"command": "x", "args": {1: 2}}, False, ["args: ключ не строка"], id="args-int-key"),
        pytest.param(
            {"command": "x", "args": {1: 2, 3: 4}}, False, ["args: ключ не строка"], id="args-two-int-keys-one-error"
        ),
        pytest.param(
            {"command": "x", "args": {1: {}}},
            False,
            ["args: ключ не строка", "args.1: не скаляр"],
            id="args-int-key-bad-value",
        ),
        pytest.param({"command": "x", "args": {"p": {"a": 1}}}, False, ["args.p: не скаляр"], id="arg-dict"),
        pytest.param({"command": "x", "args": {"p": [1]}}, False, ["args.p: не скаляр"], id="arg-list"),
        pytest.param({"command": "x", "args": {"p": float("nan")}}, False, ["args.p: не конечное число"], id="arg-nan"),
        pytest.param(_base(label=5), True, ["label: ожидалась строка"], id="label-int"),
        pytest.param(_base(label=None), False, ["label: ожидалась строка"], id="label-None-nonbutton"),
        pytest.param(_base(process="robot"), False, ["лишний ключ process"], id="extra-process"),
        pytest.param(_base(**{"my key": 1}), False, ["лишний ключ 'my key'"], id="extra-nonidentifier-repr"),
        pytest.param(_base(**{"a\nb": 1}), False, ["лишний ключ 'a\\nb'"], id="extra-newline-escaped"),
    ],
)
def test_bad_shape_texts(action, button, expected):
    check_action, _ = _api()
    assert check_action(action, None, button=button) == expected


@pytest.mark.parametrize(
    "bad",
    [None, 5, 1.5, True, "text", b"x", [], [{"command": "x", "args": {}}], (), {1, 2}, object(), _DictSub(_base())],
    ids=[
        "None",
        "int",
        "float",
        "bool",
        "str",
        "bytes",
        "list-empty",
        "list-of-action",
        "tuple",
        "set",
        "object",
        "dict-subclass",
    ],
)
@pytest.mark.parametrize("button", [False, True])
@pytest.mark.parametrize("commands", [None, set(), {"x"}, 5])
def test_non_dict_one_error(bad, button, commands):
    check_action, _ = _api()
    assert check_action(bad, commands, button=button) == ["действие: ожидался словарь"]


# ---------------------------------------------------------------- args


@pytest.mark.parametrize(
    "value",
    [{"a": 1}, {}, [1], [], (1,), {1}, frozenset({1}), b"x", bytearray(b"x"), 1j, object()],
    ids=[
        "dict",
        "dict-empty",
        "list",
        "list-empty",
        "tuple",
        "set",
        "frozenset",
        "bytes",
        "bytearray",
        "complex",
        "object",
    ],
)
def test_nested_arg_refused(value):
    check_action, _ = _api()
    assert check_action({"command": "x", "args": {"p": value}}) == ["args.p: не скаляр"]


def test_nested_arg_self_reference_refused():
    check_action, _ = _api()
    loop: dict = {}
    loop["p"] = loop
    assert check_action({"command": "x", "args": loop}) == ["args.p: не скаляр"]
    lst: list = []
    lst.append(lst)
    assert check_action({"command": "x", "args": {"p": lst}}) == ["args.p: не скаляр"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")], ids=["nan", "inf", "-inf"])
def test_nonfinite_refused(value):
    check_action, _ = _api()
    assert check_action({"command": "x", "args": {"p": value}}) == ["args.p: не конечное число"]


def test_finite_floats_accepted():
    """Граница: ``float`` конечный годен (в т.ч. нули, максимум, минимум нормального)."""
    check_action, _ = _api()
    for v in (0.0, -0.0, 1.7976931348623157e308, -1.7976931348623157e308, 2.2250738585072014e-308, 5e-324):
        assert check_action({"command": "x", "args": {"p": v}}) == [], v


def test_bool_scalar_accepted():
    check_action, _ = _api()
    assert check_action({"command": "x", "args": {"p": True}}) == []
    assert check_action({"command": "x", "args": {"p": False}}) == []


# ---------------------------------------------------------------- command: пустота, пробелы, непечатные


@pytest.mark.parametrize("name", ["", " ", "   ", "\t", "\n", "a\nb", "a\x00b", " ", "a b"])
def test_command_blank_or_unprintable_refused(name):
    """Д3: пусто, одни пробелы, ``not isprintable()`` -> одна ошибка (без ``commands``)."""
    check_action, _ = _api()
    assert check_action({"command": name, "args": {}}) == ["command: ожидалась непустая строка"]


def test_command_empty_membership_not_checked():
    """Д3: для пустого ``command`` членство в ``commands`` не проверяется - одна ошибка."""
    check_action, _ = _api()
    assert check_action({"command": "", "args": {}}, {"x"}) == ["command: ожидалась непустая строка"]
    assert check_action({"command": "", "args": {}}, set()) == ["command: ожидалась непустая строка"]
    assert check_action({"command": "", "args": {}}, "x") == ["command: ожидалась непустая строка"]


def test_command_printable_with_space_accepted():
    check_action, _ = _api()
    assert check_action({"command": "robot servo", "args": {}}) == []
    assert check_action({"command": "сервo", "args": {}}) == []


# ---------------------------------------------------------------- label


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        pytest.param("a", [], id="len-1-ok"),
        pytest.param("a" * 40, [], id="len-40-ok"),
        pytest.param("я" * 40, [], id="len-40-cyrillic-ok"),
        pytest.param("Серво ВКЛ", [], id="spec-example-ok"),
        pytest.param("a b", [], id="inner-space-ok"),
        pytest.param("a" * 41, ["label: длина 41 вне 1..40"], id="len-41"),
        pytest.param("я" * 41, ["label: длина 41 вне 1..40"], id="len-41-cyrillic"),
        pytest.param("a" * 1000, ["label: длина 1000 вне 1..40"], id="len-1000"),
        pytest.param("", ["label: длина 0 вне 1..40"], id="len-0"),
        pytest.param(" ", ["label: пустая подпись"], id="one-space"),
        pytest.param("   ", ["label: пустая подпись"], id="three-spaces"),
        pytest.param(" " * 40, ["label: пустая подпись"], id="40-spaces"),
        pytest.param(" " * 41, ["label: пустая подпись"], id="41-spaces"),
        pytest.param("\n", ["label: пустая подпись"], id="newline"),
        pytest.param("\t", ["label: пустая подпись"], id="tab"),
        pytest.param("a\nb", ["label: непечатные символы"], id="inner-newline"),
        pytest.param("a b", ["label: непечатные символы"], id="inner-nbsp"),
        pytest.param("a\x00b", ["label: непечатные символы"], id="inner-nul"),
        pytest.param("a\tb", ["label: непечатные символы"], id="inner-tab"),
        pytest.param(5, ["label: ожидалась строка"], id="int"),
        pytest.param(None, ["label: ожидалась строка"], id="None"),
        pytest.param(["a"], ["label: ожидалась строка"], id="list"),
        pytest.param(b"ab", ["label: ожидалась строка"], id="bytes"),
    ],
)
@pytest.mark.parametrize("button", [True, False], ids=["button", "plain"])
def test_label_bounds(label, expected, button):
    """Границы label 0/1/40/41, пробельные, ``\\n``; правила те же и без ``button``, если ключ есть."""
    check_action, _ = _api()
    assert check_action(_base(label=label), None, button=button) == expected


def test_label_limit_follows_constant():
    """Граница берётся из ``ACTION_LABEL_MAX`` (40), а не из «магического» числа в двух местах."""
    check_action, label_max = _api()
    assert check_action(_base(label="a" * label_max), None, button=True) == []
    assert check_action(_base(label="a" * (label_max + 1)), None, button=True) == ["label: длина 41 вне 1..40"]


# ---------------------------------------------------------------- лишние ключи, обёртка pre_stop


def test_extra_key_refused():
    check_action, _ = _api()
    assert check_action(_base(process="robot")) == ["лишний ключ process"]
    assert check_action(_base(process="robot"), None, button=False) == ["лишний ключ process"]
    # лишний ключ отказ и при кнопке с валидной подписью
    assert check_action(_a() | {"origin": "x"}, {"robot_servo"}, button=True) == ["лишний ключ origin"]
    # несколько лишних - по repr ключа: 'a' < 'b'
    assert check_action(_base(b=1, a=2)) == ["лишний ключ a", "лишний ключ b"]


def test_pre_stop_wrapper_keys_refused():
    """Д1: ключи обёртки шага ``pre_stop`` (``process``, ``timeout_s``) попадают как «лишний ключ» (защита).

    Шаг строится литералом, без импорта ``process_manager_module``.
    """
    check_action, _ = _api()
    step = {"process": "robot", "timeout_s": 5, "command": "robot_servo", "args": {"on": False}}
    assert check_action(step, {"robot_servo"}) == ["лишний ключ process", "лишний ключ timeout_s"]
    # с кнопкой подписи нет -> «нет ключа label» идёт раньше лишних (Д1г: 2 перед 3)
    assert check_action(step, {"robot_servo"}, button=True) == [
        "нет ключа label",
        "лишний ключ process",
        "лишний ключ timeout_s",
    ]
    # только обёртка без команды
    assert check_action({"process": "robot", "timeout_s": 5}) == [
        "нет ключа command",
        "нет ключа args",
        "лишний ключ process",
        "лишний ключ timeout_s",
    ]


# ---------------------------------------------------------------- button


def test_button_requires_label():
    check_action, _ = _api()
    x = {"command": "x", "args": {}}
    assert check_action(x, None, button=True) == ["нет ключа label"]
    assert check_action(dict(x, label="Ок"), None, button=True) == []
    assert check_action({}, None, button=True) == ["нет ключа command", "нет ключа args", "нет ключа label"]


def test_non_button_label_optional():
    check_action, _ = _api()
    x = {"command": "x", "args": {}}
    assert check_action(x) == []
    assert check_action(x, None, button=False) == []
    assert check_action(dict(x, label="Ок")) == []
    # если ключ есть - те же правила
    assert check_action(dict(x, label="")) == ["label: длина 0 вне 1..40"]
    assert check_action(dict(x, label=5)) == ["label: ожидалась строка"]


# ---------------------------------------------------------------- Д1г: порядок ошибок


@pytest.mark.parametrize(
    ("action", "commands", "expected"),
    [
        pytest.param(
            {"zzz": 1, "command": "", "args": {"p": [1]}, "label": ""},
            None,
            [
                "лишний ключ zzz",
                "command: ожидалась непустая строка",
                "args.p: не скаляр",
                "label: длина 0 вне 1..40",
            ],
            id="extra-command-args-label",
        ),
        pytest.param(
            {"zzz": 1, "command": "c", "args": [], "label": 5},
            {"x"},
            [
                "лишний ключ zzz",
                "command 'c' нет в таблице команд",
                "args: ожидался словарь",
                "label: ожидалась строка",
            ],
            id="extra-membership-argsnotdict-label",
        ),
        pytest.param(
            {"args": [], "label": 5},
            None,
            ["нет ключа command", "args: ожидался словарь", "label: ожидалась строка"],
            id="missing-command-then-others",
        ),
        pytest.param(
            {"command": "c", "x": 1},
            None,
            ["нет ключа args", "лишний ключ x"],
            id="missing-before-extra",
        ),
        pytest.param(
            {"command": "x", "args": {1: {}, "a": {}}},
            None,
            ["args: ключ не строка", "args.a: не скаляр", "args.1: не скаляр"],
            id="args-key-error-once-then-values-by-repr",
        ),
        pytest.param(
            {"command": "x", "args": {"b": [], "a": {}, "c": 1}},
            None,
            ["args.a: не скаляр", "args.b: не скаляр"],
            id="args-values-sorted-by-key",
        ),
        pytest.param(
            {"command": "x", "args": {"b": float("inf"), "a": []}},
            None,
            ["args.a: не скаляр", "args.b: не конечное число"],
            id="args-values-mixed-errors-by-key",
        ),
        pytest.param(
            {1: 0, "z": 0},
            None,
            # repr("z") = "'z'" < repr(1) = '1' (символ ' = 0x27 меньше '1' = 0x31)
            ["нет ключа command", "нет ключа args", "лишний ключ z", "лишний ключ 1"],
            id="mixed-type-extra-keys-sorted-by-repr",
        ),
    ],
)
def test_error_order(action, commands, expected):
    check_action, _ = _api()
    assert check_action(action, commands, button=False) == expected


def test_error_order_button_label_missing_after_args():
    """«Нет ключа» идёт в порядке command, args, label, и все они - раньше лишних."""
    check_action, _ = _api()
    assert check_action({"q": 1}, None, button=True) == [
        "нет ключа command",
        "нет ключа args",
        "нет ключа label",
        "лишний ключ q",
    ]


# ---------------------------------------------------------------- не бросает, не течёт, чистота


def _hostile_inputs():
    """Враждебные входы из ACCEPTANCE (фабрики: каждый вызов - свежие объекты)."""
    loop: dict = {}
    loop["p"] = loop
    return [
        ("object", lambda: object()),
        ("None", lambda: None),
        ("str", lambda: "command"),
        ("mixed-key-types", lambda: {1: 0, "z": 0}),
        ("command-object", lambda: {"command": object()}),
        ("command-object-args-label", lambda: {"command": object(), "args": object(), "label": object()}),
        ("command-list-unhashable", lambda: {"command": [], "args": {}}),
        ("command-dict-unhashable", lambda: {"command": {}, "args": {}}),
        ("args-mixed-keys", lambda: {"command": "x", "args": {1: 2, "a": 3}}),
        ("args-tuple-key", lambda: {"command": "x", "args": {(1, 2): {}, None: [], 2.5: 1}}),
        ("extra-badrepr-key", lambda: {"command": "x", "args": {}, _BadRepr(): 1}),
        ("args-badrepr-key", lambda: {"command": "x", "args": {_BadRepr(): 1}}),
        ("args-badrepr-key-bad-value", lambda: {"command": "x", "args": {_BadRepr(): []}}),
        ("badrepr-value-everywhere", lambda: {"command": _BadRepr(), "args": {"p": _BadRepr()}, "label": _BadRepr()}),
        ("badrepr-command-ok-str-key", lambda: {"command": "x", "args": {"p": _BadRepr()}}),
        ("self-ref-args", lambda: {"command": "x", "args": loop}),
        ("huge-key", lambda: {"command": "x", "args": {"a" * 5000: []}, "b" * 5000: 1}),
        ("newline-key", lambda: {"command": "x", "args": {"a\nb": []}, "c\nd": 1}),
    ]


@pytest.mark.parametrize(
    "commands_factory",
    [lambda: None, lambda: {"x"}, lambda: set(), lambda: "x", lambda: 5, lambda: object()],
    ids=["none", "set", "empty", "str", "int", "object"],
)
@pytest.mark.parametrize("button", [False, True])
@pytest.mark.parametrize("name_factory", _hostile_inputs(), ids=[n for n, _ in _hostile_inputs()])
def test_never_raises(name_factory, button, commands_factory):
    check_action, _ = _api()
    _name, factory = name_factory
    result = check_action(factory(), commands_factory(), button=button)
    assert type(result) is list
    assert all(type(t) is str for t in result)
    assert all(t for t in result)


def test_never_raises_commands_with_failing_contains():
    """``commands`` не коллекция (``in`` бросает TypeError) - не исключение, а одна ошибка commands."""
    check_action, _ = _api()
    assert check_action(_base(), 3.5) == ["commands: ожидалась коллекция имён"]
    assert check_action(_base(), None) == []


def test_never_raises_commands_unhashable_names():
    """Нехэшируемое имя команды при ``commands``-множестве не роняет проверку."""
    check_action, _ = _api()
    result = check_action({"command": [], "args": {}}, {"x"})
    assert type(result) is list
    assert "command: ожидалась непустая строка" in result


@pytest.mark.parametrize("as_extra", [True, False], ids=["extra-key", "args-key"])
def test_text_no_input_leak(as_extra):
    """Д3: ни перевода строки, ни мегабайтной строки в тексте; имена усечены (repr до 64)."""
    check_action, _ = _api()
    big = "a" * 5000
    action = _base(**{big: 1}) if as_extra else {"command": "x", "args": {big: []}}
    errs = check_action(action)
    assert errs
    _assert_texts_bounded(errs)
    assert all(big not in t for t in errs)


def test_text_truncation_literals():
    """Д3: ключ-строка как есть, только если идентификатор длиной <= 64; иначе ``repr`` до 64 символов."""
    check_action, _ = _api()
    # 64 - как есть
    assert check_action(_base(**{"a" * 64: 1})) == ["лишний ключ " + "a" * 64]
    # 65 - repr, усечённый до 64: кавычка + 63 буквы
    assert check_action(_base(**{"a" * 65: 1})) == ["лишний ключ '" + "a" * 63]
    # 5000 букв (идентификатор) - то же
    assert check_action(_base(**{"a" * 5000: 1})) == ["лишний ключ '" + "a" * 63]
    # в args
    assert check_action({"command": "x", "args": {"a" * 5000: []}}) == ["args.'" + "a" * 63 + ": не скаляр"]
    # имя команды: repr усечён
    assert check_action({"command": "a" * 500, "args": {}}, {"x"}) == ["command '" + "a" * 63 + " нет в таблице команд"]
    # ключ с переводом строки - repr с экранированием, не сырой \n
    assert check_action({"command": "x", "args": {"a\nb": []}}) == ["args.'a\\nb': не скаляр"]
    # длинные значения label не попадают в текст, только длина
    assert check_action(_base(label="я" * 1_000_000)) == ["label: длина 1000000 вне 1..40"]
    # мегабайтное имя команды не течёт в текст
    errs = check_action({"command": "q" * 1_000_000, "args": {}}, {"x"})
    assert len(errs) == 1
    _assert_texts_bounded(errs)


@pytest.mark.parametrize("where", ["extra", "args-key", "args-key-value"])
def test_text_failing_repr_key_bounded(where):
    """Ключ с падающим ``__repr__``: текст есть, ограничен, без перевода строки, не бросает."""
    check_action, _ = _api()
    if where == "extra":
        action = {"command": "x", "args": {}, _BadRepr(): 1}
        prefix = "лишний ключ "
    elif where == "args-key":
        action = {"command": "x", "args": {_BadRepr(): 1}}
        prefix = None
    else:
        action = {"command": "x", "args": {_BadRepr(): []}}
        prefix = None
    errs = check_action(action)
    assert errs
    _assert_texts_bounded(errs)
    if prefix:
        assert errs[0].startswith(prefix)
        assert errs[0] != prefix  # запасное имя (<тип>) не пустое
    else:
        assert errs[0] == "args: ключ не строка"
        if where == "args-key-value":
            assert len(errs) == 2
            assert errs[1].startswith("args.")
            assert errs[1].endswith(": не скаляр")


def test_is_pure():
    """Д1: чистая - вход не меняется (сверка с глубокой копией до/после), повтор даёт тот же результат."""
    check_action, _ = _api()
    scenarios = [
        (_a, {"robot_servo"}, True),
        (_a, {"x"}, True),
        (lambda: {"command": "x", "args": {1: {"n": [1, 2]}, "a": float("inf")}, "label": "", "zz": [1]}, {"x"}, True),
        (lambda: {"command": "x", "args": {"p": {"a": 1}}, "process": "r", "timeout_s": 5}, None, False),
        (lambda: {1: 0, "z": 0}, None, False),
        (lambda: [1, 2], None, False),
    ]
    for factory, commands, button in scenarios:
        action = factory()
        commands_before = copy.deepcopy(commands)
        action_before = copy.deepcopy(action)
        first = check_action(action, commands, button=button)
        # NaN/inf в args: равенство ненадёжно, сверяем и равенство, и репрезентацию
        assert repr(action) == repr(action_before)
        assert type(action) is type(action_before)
        assert commands == commands_before
        second = check_action(action, commands, button=button)
        assert first == second
        # результат - свежий список: его правка не влияет на следующий вызов
        first.append("мусор")
        assert check_action(action, commands, button=button) == second


def test_is_pure_no_hidden_state_between_calls():
    """Результат не зависит от предыдущих вызовов (нет кэша/накопления между вызовами)."""
    check_action, _ = _api()
    good = check_action(_a(), {"robot_servo"}, button=True)
    bad = check_action({}, {"robot_servo"}, button=True)
    good_again = check_action(_a(), {"robot_servo"}, button=True)
    bad_again = check_action({}, {"robot_servo"}, button=True)
    assert good == good_again == []
    assert bad == bad_again == ["нет ключа command", "нет ключа args", "нет ключа label"]
