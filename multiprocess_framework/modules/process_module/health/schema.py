# -*- coding: utf-8 -*-
"""Контракт health-подсистемы: пути state-дерева и словарь значений.

Это **контракт** (Ф2 Task 2.1): волны C 2.4/2.5 напишут ~30 сайтов
``ctx.health.report_error(...)``, а вкладка «Процессы» / breaker 2.2 / QoS 2.7
будут ЧИТАТЬ здоровье по этим путям. Менять схему потом дорого — поэтому пути
и имена полей зафиксированы здесь как единственный источник истины, а контракт-
тест (``tests/test_health_schema.py``) стережёт их дословно.

Дерево (под корнем процесса ``processes.<name>``)::

    processes.<name>.health.status           # "ok" | "degraded" | "failed"
    processes.<name>.health.errors           # int — счётчик report_error с старта
    processes.<name>.health.last_error        # dict | None (см. LastErrorKey)
    processes.<name>.health.degraded_reason  # str | None — причина деградации
    processes.<name>.health.updated_at        # float — epoch последнего изменения
    processes.<name>.health.breaker          # "closed"|"open"|"half_open" (Task 2.2)

``last_error`` — вложенный dict (Dict at Boundary: pickle-safe, между процессами
идёт как обычное значение)::

    {"type": <класс исключения>, "message": <str(exc)>,
     "context": <сайт-тег>, "ts": <epoch>}
"""

from __future__ import annotations

from enum import Enum

from .codes import is_valid_code

#: Сегмент корня процесса в state-дереве (совпадает с телеметрией
#: ``processes.<name>.state.*`` из ProcessHeartbeat — health живёт рядом).
PROCESSES_ROOT = "processes"
#: Под-сегмент здоровья под корнем процесса.
HEALTH_SEGMENT = "health"


class HealthStatus(str, Enum):
    """Статус здоровья процесса (значение — то, что уходит в state-дерево)."""

    OK = "ok"  # процесс работает штатно
    DEGRADED = "degraded"  # частичная деградация (сосед выпал, breaker open, ...)
    FAILED = "failed"  # процесс нежизнеспособен (give-up супервизора и т.п.)


class HealthField:
    """Имена листьев под ``processes.<name>.health`` (контракт путей)."""

    STATUS = "status"
    ERRORS = "errors"
    LAST_ERROR = "last_error"
    DEGRADED_REASON = "degraded_reason"
    UPDATED_AT = "updated_at"
    BREAKER = "breaker"  # Task 2.2: состояние circuit breaker подряд-ошибок


class LastErrorKey:
    """Ключи вложенного словаря ``last_error`` (контракт значения)."""

    TYPE = "type"
    MESSAGE = "message"
    CONTEXT = "context"
    TS = "ts"


#: Полный, УПОРЯДОЧЕННЫЙ список полей здоровья — итерируется публикатором и
#: сверяется контракт-тестом. Порядок — часть контракта (стабильность дампов).
HEALTH_FIELDS: tuple[str, ...] = (
    HealthField.STATUS,
    HealthField.ERRORS,
    HealthField.LAST_ERROR,
    HealthField.DEGRADED_REASON,
    HealthField.UPDATED_AT,
    HealthField.BREAKER,  # Task 2.2 — аддитивно, в конце (порядок прежних полей неизменен)
)

#: Ключи ``last_error`` — тоже часть контракта.
LAST_ERROR_KEYS: tuple[str, ...] = (
    LastErrorKey.TYPE,
    LastErrorKey.MESSAGE,
    LastErrorKey.CONTEXT,
    LastErrorKey.TS,
)


#: Под-сегмент готовности под корнем процесса (Task 1.2 плана system-run-state):
#: ``processes.<name>.readiness`` — лист, который опубликует PM (Task 1.3) из
#: поля ``readiness`` heartbeat-сообщения. Здесь только контракт путей.
READINESS_SEGMENT = "readiness"


class ReadinessField:
    """Ключи снимка готовности (поле ``readiness`` heartbeat-сообщения и лист дерева)."""

    READY = "ready"  # bool — нет failure/check_function и процесс объявил готовность
    REASONS = "reasons"  # list[dict] — причины неготовности (см. ReadinessReasonKey)
    PAUSED = "paused"  # bool — цель «пауза» применена ко всем плагинам, к которым она применима
    AT = "at"  # float — epoch расчёта снимка (по нему PM судит «молчание»)


class ReadinessReasonKey:
    """Ключи одного элемента ``reasons`` (контракт значения)."""

    NODE = "node"  # "<процесс>.<плагин>"
    SEVERITY = "severity"  # failure | check_function | out_of_spec | maintenance
    REASON = "reason"  # короткий текст без значений входа
    SOURCE = "source"  # "readiness"
    CODE = "code"  # необязательный: код условия из словаря (grammar — ``codes.is_valid_code``)
    SUBJECT = "subject"  # необязательный: субъект причины (``str``, 1..``READINESS_REASON_SUBJECT_MAX_LEN`` символов)


#: Полный УПОРЯДОЧЕННЫЙ список ключей снимка (порядок — часть контракта, как у HEALTH_FIELDS).
READINESS_FIELDS: tuple[str, ...] = (
    ReadinessField.READY,
    ReadinessField.REASONS,
    ReadinessField.PAUSED,
    ReadinessField.AT,
)

#: Ключи элемента причины — тоже часть контракта (обязательные).
READINESS_REASON_KEYS: tuple[str, ...] = (
    ReadinessReasonKey.NODE,
    ReadinessReasonKey.SEVERITY,
    ReadinessReasonKey.REASON,
    ReadinessReasonKey.SOURCE,
)

#: Необязательные ключи причины (F4): причина из четырёх обязательных ключей остаётся годной и неизменной.
READINESS_REASON_OPTIONAL_KEYS: tuple[str, ...] = (
    ReadinessReasonKey.CODE,
    ReadinessReasonKey.SUBJECT,
)
#: Потолок длины ``subject``, символов (пустой и длиннее — негоден).
READINESS_REASON_SUBJECT_MAX_LEN = 128

#: Шкала ``severity`` причины готовности (NE 107; порядок — по убыванию тяжести).
READINESS_SEVERITIES: tuple[str, ...] = ("failure", "check_function", "out_of_spec", "maintenance")
#: Уровни ``severity``, блокирующие готовность (``out_of_spec`` / ``maintenance`` — нет).
READINESS_BLOCKING_SEVERITIES: tuple[str, ...] = ("failure", "check_function")
#: Потолок текста причины, символов (отправитель обрезает, получатель длиннее не принимает).
READINESS_REASON_MAX_LEN = 200
#: Потолок числа причин одного листа, включая маркер «причин больше N».
READINESS_REASONS_MAX = 32


def readiness_reason_is_valid(reason: object) -> bool:
    """Форма одной причины ``reasons``: единый источник правды для отправителя (ребёнок) и получателя (монитор PM).

    Годна: dict, где ``node`` / ``severity`` / ``reason`` / ``source`` — ровно ``str`` (подклассы и контейнеры не
    проходят: поля хешируются и пиклятся дальше), ``severity`` из ``READINESS_SEVERITIES``, текст не длиннее
    ``READINESS_REASON_MAX_LEN``. Лишние ключи не запрещены (контракт — не меньше четырёх).
    """
    if not isinstance(reason, dict):
        return False
    for key in READINESS_REASON_KEYS:
        if type(reason.get(key)) is not str:
            return False
    return (
        reason[ReadinessReasonKey.SEVERITY] in READINESS_SEVERITIES
        and len(reason[ReadinessReasonKey.REASON]) <= READINESS_REASON_MAX_LEN
    )


def _optional_is_valid(key: str, value: object) -> bool:
    """Годен ли необязательный ключ причины: ``code`` — по грамматике F3, ``subject`` — ``str`` 1..128 символов."""
    if key == ReadinessReasonKey.CODE:
        return is_valid_code(value)
    return type(value) is str and 1 <= len(value) <= READINESS_REASON_SUBJECT_MAX_LEN


def known_reason(reason: dict) -> tuple[dict, tuple[str, ...]]:
    """Копия причины только с известными ключами и имена срезанных ключей.

    Pre:
      - ``reason`` — ``dict`` (проверка формы — ``readiness_reason_is_valid``, не здесь).
    Post:
      - первый элемент — НОВЫЙ ``dict``: четыре обязательных ключа (если есть) и годные необязательные ``code`` /
        ``subject``, порядок ключей входа сохранён; вход не изменён;
      - второй — имена срезанных ключей по алфавиту: лишние и негодные необязательные; нестроковый ключ назван
        ``type(k).__name__``; значения в список не попадают;
      - причина из четырёх обязательных ключей -> копия, равная входу, и ``()``.
    """
    kept: dict = {}
    cut: list[str] = []
    for key, value in reason.items():
        if key in READINESS_REASON_KEYS:
            kept[key] = value
        elif key in READINESS_REASON_OPTIONAL_KEYS and _optional_is_valid(key, value):
            kept[key] = value
        else:
            # Имя — встроенный ``str``: подкласс плагина (враждебные ``__lt__`` / ``__getitem__``) дальше не доходит.
            cut.append(str.__str__(key) if isinstance(key, str) else type(key).__name__)
    return kept, tuple(sorted(cut))


def readiness_reasons_are_valid(reasons: object) -> bool:
    """Список причин годен: ``list`` не длиннее ``READINESS_REASONS_MAX``, каждая причина годна."""
    return (
        isinstance(reasons, list)
        and len(reasons) <= READINESS_REASONS_MAX
        and all(readiness_reason_is_valid(r) for r in reasons)
    )


def health_root(process: str) -> str:
    """Корень поддерева здоровья процесса: ``processes.<process>.health``."""
    return f"{PROCESSES_ROOT}.{process}.{HEALTH_SEGMENT}"


def health_path(process: str, field: str) -> str:
    """Полный путь листа здоровья: ``processes.<process>.health.<field>``."""
    return f"{health_root(process)}.{field}"


def readiness_root(process: str) -> str:
    """Корень листа готовности процесса: ``processes.<process>.readiness``."""
    return f"{PROCESSES_ROOT}.{process}.{READINESS_SEGMENT}"


def readiness_path(process: str, field: str) -> str:
    """Полный путь поля готовности: ``processes.<process>.readiness.<field>``."""
    return f"{readiness_root(process)}.{field}"
