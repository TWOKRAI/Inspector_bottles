"""codes — словарь кодов условий и отказов: грамматика, общие коды, проверка уникальности (F3).

Purpose:
    Один набор кодов для ``reasons[].code`` (готовность), ``refused_by`` (отказ команды) и ``reason_code``
    (журнал). Фреймворк держит здесь только свои коды; коды приборов объявляет драйвер и сводит их с общими
    через ``merge_codes``. Код не переименовывается: новый смысл — новый код.

Public API:
    - FRAMEWORK_CODES — неизменяемое отображение «код -> русское описание»
    - is_valid_code — проверка кода по грамматике
    - merge_codes — объединение таблиц кодов с проверкой грамматики, описаний и уникальности

Stability: lite
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

__all__ = ["FRAMEWORK_CODES", "is_valid_code", "merge_codes"]

#: Предел длины всего кода (вместе с точками): код едет по проводу и в журнал.
CODE_MAX_LEN = 64

#: 1–4 сегмента через точку, сегмент начинается со строчной латинской буквы. Только ``fullmatch``
#: (``^…$`` с ``match`` пропускает хвостовой ``\n``); потребители зовут ``is_valid_code``, не это выражение.
CODE_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){0,3}")

#: Коды самого фреймворка. Плоские (без точки) — отказы, которые журнал уже хранит как есть.
#: Исходный ``dict`` ни под каким именем не сохраняется: изменить таблицу через модуль нечем.
FRAMEWORK_CODES: Mapping[str, str] = MappingProxyType(
    {
        # Отказы CommandManager / исполнителя.
        "key_missing": "в команде нет годного ключа очереди, обработчик не вызван",
        "executor_busy": "достигнут потолок ждущих команд (общий или на ключ), команда не принята",
        "system_stopping": "приём команд закрыт или система останавливается",
        "unknown_command": "команда не зарегистрирована",
        "unknown": "исполнитель отказал без кода",
        "preempted": "ждущая команда снята остановкой или паузой, обработчик не вызван",
        # Запертая команда.
        "running": "команда заперта, пока система в работе",
        # Связь с прибором. Возраст последнего показания проверяется отдельно.
        "link.down": "прибор отключён",
        "link.error": "связь с прибором не подтверждена",
        "link.failed": "попытки подключения исчерпаны, требуется ручное подключение",
        "link.stale": "нет свежего показания связи с прибором",
        # Оркестратор плагинов и политика готовности.
        "readiness.hook_failed": "хук readiness() упал",
        "readiness.malformed": "readiness() вернул неверную форму",
        "readiness.truncated": "причин готовности больше предела, список обрезан",
        "config.invalid": "негодная конфигурация",
        "plugin.not_up": "плагин не поднят",
        "plugin.requires_missing": "не удовлетворены REQUIRES плагина, он пропущен",
        "plugin.pause_resume_failed": "пауза или возобновление плагина не удались",
        # Процесс-менеджер.
        "readiness.leaf_invalid": "лист готовности процесса негоден",
        "process.not_alive": "процесс не жив",
        "process.no_report": "нет свежего отчёта о готовности процесса",
        "process.not_ready": "процесс не готов",
        "process.restarting": "процесс перезапускается",
        "process.restart_timeout": "перезапуск процесса не завершён в срок",
        "process.restart_given_up": "супервизор отказался от перезапуска процесса",
        "process.restart_pending": "идёт окно автоперезапуска процесса",
        "process.stop_unconfirmed": "процесс не подтвердил остановку в срок",
        "run.auto_restart_config": "run_auto_restart задан без enabled: true",
    }
)


def is_valid_code(code: object) -> bool:
    """Годен ли ``code`` как код условия или отказа.

    Pre:
      - нет: принимается любой объект (вход непроверенный).
    Post:
      - ``True`` только для объекта типа ровно ``str`` (подкласс не годится), не длиннее ``CODE_MAX_LEN``
        символов и целиком совпадающего с ``CODE_RE``; иначе ``False``.
    """
    return type(code) is str and len(code) <= CODE_MAX_LEN and CODE_RE.fullmatch(code) is not None


def merge_codes(*tables: Mapping[str, str]) -> dict[str, str]:
    """Объединить таблицы «код -> описание» в одну.

    Pre:
      - каждый аргумент — ``Mapping``; ключи и значения могут быть непроверенными.
    Post:
      - возвращён новый ``dict`` со всеми парами всех таблиц; входы не изменены; без аргументов — ``{}``;
      - одинаковая пара в нескольких таблицах — не ошибка;
      - негодный код -> ``ValueError``: в тексте номер таблицы и номер ключа (оба с нуля) и имя типа, самого
        значения нет;
      - описание не типа ровно ``str`` или пустое (одни пробелы) -> ``ValueError`` с кодом, без самого описания;
      - один код с разными описаниями -> ``ValueError`` с этим кодом, без описаний.
    """
    merged: dict[str, str] = {}
    for table_index, table in enumerate(tables):
        for key_index, (code, description) in enumerate(table.items()):
            if not is_valid_code(code):
                raise ValueError(f"негодный код: таблица {table_index}, ключ {key_index}, тип {type(code).__name__}")
            if type(description) is not str or not description.strip():
                raise ValueError(f"код {code}: описание пустое или не str")
            if code in merged and merged[code] != description:
                raise ValueError(f"код {code} объявлен с разными описаниями")
            merged[code] = description
    return merged
