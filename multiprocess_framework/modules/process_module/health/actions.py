"""actions — схема действия условия ``{command, args, label}`` и её чистая проверка (F5).

Purpose:
    Одна форма действия для кнопки условия, шага остановки, пуска и паузы и одна проверка формы.
    Проверку зовёт хаб при публикации действий (N7) и потребители пуска и паузы; сама она ничего не
    публикует и не знает таблиц команд — набор имён приходит аргументом.

Public API:
    - ACTION_LABEL_MAX — предел длины подписи кнопки (40 символов)
    - check_action — список текстов ошибок формы действия; пустой список — годно

Stability: lite
"""

from __future__ import annotations

import math
from collections.abc import Collection

__all__ = ["ACTION_LABEL_MAX", "check_action"]

#: Предел длины подписи: подпись едет в состояние и на кнопку, длинная ломает раскладку.
ACTION_LABEL_MAX = 40

#: Предел длины имени ключа или значения в тексте ошибки (``repr`` усекается до него).
_NAME_MAX = 64

_ALLOWED_KEYS = frozenset({"command", "args", "label"})


def _short_repr(value: object) -> str:
    """``repr`` не длиннее ``_NAME_MAX``, без непечатных символов; запасной текст ``<ИмяТипа>``."""
    try:
        text = repr(value)
    except Exception:
        return f"<{type(value).__name__}>"
    if type(text) is not str:
        return f"<{type(value).__name__}>"
    text = text[:_NAME_MAX]
    if text.isprintable():
        return text
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def _key_text(key: object) -> str:
    """Имя ключа для текста: строка-идентификатор как есть (до ``_NAME_MAX``), иначе усечённый ``repr``."""
    if type(key) is str and key.isidentifier() and len(key) <= _NAME_MAX:
        return key
    return _short_repr(key)


def _check_command(command: object, commands: Collection[str] | None, errors: list[str]) -> None:
    if type(command) is not str or not command.strip() or not command.isprintable():
        errors.append("command: ожидалась непустая строка")
        return
    if commands is None:
        return
    if isinstance(commands, str):
        found = command == commands
    else:
        try:
            found = command in commands
        except Exception:
            errors.append("commands: ожидалась коллекция имён")
            return
    if not found:
        errors.append(f"command {_short_repr(command)} нет в таблице команд")


def _check_args(args: object, errors: list[str]) -> None:
    if type(args) is not dict:
        errors.append("args: ожидался словарь")
        return
    if any(type(key) is not str for key in args):
        errors.append("args: ключ не строка")
    for key, value in sorted(args.items(), key=lambda item: _short_repr(item[0])):
        kind = type(value)
        if kind is float:
            if not math.isfinite(value):
                errors.append(f"args.{_key_text(key)}: не конечное число")
        elif value is not None and kind not in (str, int, bool):
            errors.append(f"args.{_key_text(key)}: не скаляр")


def _check_label(label: object, errors: list[str]) -> None:
    if type(label) is not str:
        errors.append("label: ожидалась строка")
        return
    length = len(label)
    too_long = f"label: длина {length} вне 1..{ACTION_LABEL_MAX}"
    if length < 1:
        errors.append(too_long)
    elif not label.strip():
        errors.append("label: пустая подпись")
    elif length > ACTION_LABEL_MAX:
        errors.append(too_long)
    elif not label.isprintable():
        errors.append("label: непечатные символы")


def check_action(action: object, commands: Collection[str] | None = None, *, button: bool = False) -> list[str]:
    """Проверить форму действия ``{command, args, label}``; вернуть тексты ошибок (пусто — годно).

    Форма: ``dict`` с ключами ``command`` (непустая печатная строка) и ``args`` (``dict`` со строковыми
    ключами и скалярами ``str | int | float | bool | None``, ``float`` только конечный). Ключ ``label``
    обязателен только при ``button=True``; если он есть, то годен всегда по тем же правилам (1..40 печатных
    символов, не одни пробелы). Любой другой ключ — «лишний». Типы строгие: подклассы ``str``, ``int``,
    ``dict`` и ``Enum`` отказ.

    ``commands`` — набор имён для проверки членства ``command``: ``None`` — не проверять; пустая коллекция —
    любая команда отказ; ``str`` — одно имя. Для пустого или негодного ``command`` членство не проверяется.

    Порядок ошибок: не ``dict`` (одна ошибка, конец); «нет ключа» (``command``, ``args``, ``label``);
    «лишний ключ» (по ``repr`` ключа); ``command`` и членство; ``args``; ``label``. Имена в текстах — ``repr``
    не длиннее 64 символов, без перевода строки.

    Pre:
        любые ``action`` и ``commands``; ``button`` — только по имени.
    Post:
        возвращает новый ``list[str]``; ``action`` и ``commands`` не изменены; нет ввода-вывода;
        не бросает ни на каком входе (в том числе ключ с падающим ``__repr__`` и ``commands`` не коллекция).
    """
    if type(action) is not dict:
        return ["действие: ожидался словарь"]

    errors: list[str] = []
    required = ("command", "args", "label") if button else ("command", "args")
    for name in required:
        if name not in action:
            errors.append(f"нет ключа {name}")
    for key in sorted((k for k in action if k not in _ALLOWED_KEYS), key=_short_repr):
        errors.append(f"лишний ключ {_key_text(key)}")

    if "command" in action:
        _check_command(action["command"], commands, errors)
    if "args" in action:
        _check_args(action["args"], errors)
    if "label" in action:
        _check_label(action["label"], errors)
    return errors
