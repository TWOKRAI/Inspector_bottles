"""Публичный контракт журнала: протоколы, паспорт, конфиг стока, константы.

Одна точка импорта сервиса журнала (design.md Д4). Литералы — ``contract-v1.md``
плана ``plans/2026-11-27_journal-unified-service``.

- ``IJournal`` — журнал процесса; его сшивает фреймворк через шов
  ``observability.documents.factory`` (ADR-PM-028). Фреймворк зовёт ``append(dict)``,
  ``purge_expired()`` и ``close()`` **без аргументов** и глушит исключения — поэтому у
  ``purge_expired`` и ``close`` все параметры имеют умолчания, а ``dropped`` — целое.
- ``IJournalStorage`` — порт хранилища (память, SQL, адаптер наблюдаемости).
- ``JournalPassport``, ``JournalSinkConfig`` — данные конфига (``SchemaBase``).

Статического импорта ``Services.documents`` и ``Services.sql`` здесь нет и быть не должно.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import Field

from multiprocess_framework.modules.data_schema_module import FieldMeta, SchemaBase

# ---------------------------------------------------------------------------
# Конверт записи v1 (design.md Д3)
# ---------------------------------------------------------------------------


class EnvelopeV1(SchemaBase):
    """Конверт записи журнала v1 — единственное описание его полей (1.1d).

    У каждого поля тип, заголовок колонки окна (``FieldMeta.description``) и порядок
    (``FieldMeta.ui_order``). Из схемы выводятся ``ENVELOPE_V1_FIELDS`` и
    ``IJournal.journals()["envelope"]``; второго списка полей нет.

    Схема — описание, а не фильтр: журнал на записи её не зовёт, негодное значение запись
    не роняет (правила «Разбор входа» contract-v1). ``pos`` и ``cursor`` сюда не входят: их
    ставит хранилище на чтении. ``v``, ``process``, ``boot``, ``repeats``, ``node``
    ставит библиотека; писатель их не перекрывает.
    """

    v: Annotated[int, FieldMeta("Версия конверта", ui_order=1)] = 0
    journal: Annotated[str, FieldMeta("Журнал", ui_order=2)] = ""
    ts: Annotated[float, FieldMeta("Время, epoch-с", ui_order=3)] = 0.0
    process: Annotated[str, FieldMeta("Процесс", ui_order=4)] = ""
    source: Annotated[str, FieldMeta("Источник", ui_order=5)] = ""
    boot: Annotated[str, FieldMeta("Запуск процесса", ui_order=6)] = ""
    seq: Annotated[int, FieldMeta("Номер записи", ui_order=7)] = 0
    event: Annotated[str, FieldMeta("Событие", ui_order=8)] = ""
    level: Annotated[str, FieldMeta("Уровень", ui_order=9)] = ""
    level_no: Annotated[int, FieldMeta("Важность (шкала 0…24)", ui_order=10)] = 0
    repeats: Annotated[int, FieldMeta("Повторов", ui_order=11)] = 1
    node: Annotated[str, FieldMeta("Линия или узел", ui_order=12)] = ""
    summary: Annotated[str, FieldMeta("Сводка", ui_order=13)] = ""
    origin: Annotated[str, FieldMeta("Откуда пришло", ui_order=14)] = ""
    author: Annotated[str, FieldMeta("Автор", ui_order=15)] = ""
    author_check: Annotated[str, FieldMeta("Проверка автора", ui_order=16)] = ""
    author_verified: Annotated[bool, FieldMeta("Автор подтверждён", ui_order=17)] = False
    subject: Annotated[str, FieldMeta("Объект", ui_order=18)] = ""
    subject_kind: Annotated[str, FieldMeta("Вид объекта", ui_order=19)] = ""
    op: Annotated[str, FieldMeta("Операция", ui_order=20)] = ""
    job_id: Annotated[str, FieldMeta("Задание", ui_order=21)] = ""
    ref_seq: Annotated[int, FieldMeta("Ссылка на запись", ui_order=22)] = 0
    outcome: Annotated[str, FieldMeta("Исход", ui_order=23)] = ""
    reason_code: Annotated[str, FieldMeta("Код причины", ui_order=24)] = ""
    reason: Annotated[str, FieldMeta("Причина", ui_order=25)] = ""
    dur_ms: Annotated[float, FieldMeta("Длительность, мс", ui_order=26)] = 0.0
    data: Annotated[dict[str, Any], Field(default_factory=dict), FieldMeta("Данные", ui_order=27)]
    # Группа записи (1.8, поправка 86): ставит библиотека; писатель даёт только подсказку. "" — «Без группы».
    group: Annotated[str, FieldMeta("Группа", ui_order=28)] = ""


# Поля конверта, которые может назвать условие правила группы (1.8, поправка 86). ``data`` и ``group`` — нет.
CLASSIFY_FIELDS: tuple[str, ...] = (
    "journal",
    "process",
    "source",
    "event",
    "level",
    "subject",
    "subject_kind",
    "op",
    "outcome",
    "reason_code",
    "origin",
    "node",
)


class JournalGroup(SchemaBase):
    """Элемент каталога групп ``groups`` (1.8, поправка 89): описание, а не фильтр.

    Разбор каталога — ``Services.journal.classify.build_table``; схема на нём не зовётся.
    """

    title: Annotated[str, FieldMeta("Заголовок группы в окне")] = ""
    title_i18n: Annotated[
        dict[str, str], Field(default_factory=dict), FieldMeta("Заголовки на других языках: язык → текст")
    ]


class ClassifyRule(SchemaBase):
    """Правило ``classify`` (1.8, поправка 89): условия ``when`` по полям ``CLASSIFY_FIELDS`` и группа.

    Описание, а не фильтр: разбор и сравнение — ``Services.journal.classify``.
    """

    when: Annotated[dict[str, Any], Field(default_factory=dict), FieldMeta("Условия (все сразу)")]
    group: Annotated[str, FieldMeta("Группа записи, к которой подошли условия")] = ""


# Поле конверта → умолчание, выведено из ``EnvelopeV1`` (второго списка нет). Изменяемые
# умолчания (``data``) журнал заменяет своей копией на каждой записи. Библиотека пишет ``v`` = 1.
ENVELOPE_V1_FIELDS: dict[str, object] = {
    name: field.get_default(call_default_factory=True) for name, field in EnvelopeV1.model_fields.items()
}

# ---------------------------------------------------------------------------
# Запрос, страница, способности (design.md Д4)
# ---------------------------------------------------------------------------

QUERY_KEYS: tuple[str, ...] = (
    "journal",
    "where",
    "since",
    "until",
    "text",
    "after",
    "order",
    "fields",
    "limit",
    "credential",  # пропуск вызывающего (1.1f): место под права чтения, в 1.0 не читается
)
PAGE_KEYS: tuple[str, ...] = ("v", "records", "next", "has_more", "lost", "dropped", "error")
CAPABILITY_KEYS: tuple[str, ...] = (
    "shared",
    "durable",
    "filter",
    "filter_ops",
    "sort",
    "text",
    "data_filter",
    "count",
    "cap",
    "retention",
)
FILTER_OPS: tuple[str, ...] = ("gte", "lte", "gt", "lt", "prefix")

# ---------------------------------------------------------------------------
# Доставка, исходы, проверка автора
# ---------------------------------------------------------------------------

DELIVERY_SYNC = "sync"
DELIVERY_QUEUED = "queued"

OUTCOME_DONE = "done"
OUTCOME_FAILED = "failed"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_UNKNOWN = "unknown"

# Итог проверки автора (шаг 3, задача 1.1a). До шага 3 журнал ставит ``""``.
AUTHOR_CHECK_NONE = ""
AUTHOR_CHECK_OK = "ok"
AUTHOR_CHECK_NO_PASS = "no_pass"  # nosec B105 — код причины «пропуска нет», не пароль
AUTHOR_CHECK_EXPIRED = "expired"
AUTHOR_CHECK_BAD_SIGNATURE = "bad_signature"
AUTHOR_CHECK_NO_VERIFIER = "no_verifier"
# Проверяющий бросил, вернул не dict или ``check`` вне набора (1.1a); +1 в ``verifier_failed``.
AUTHOR_CHECK_VERIFIER_FAILED = "verifier_failed"

# ---------------------------------------------------------------------------
# Коды ``error.code`` страницы; ``error`` = {"code": str, "detail": str} или None
# ---------------------------------------------------------------------------

ERROR_UNSUPPORTED = "unsupported"
ERROR_BAD_QUERY = "bad_query"
ERROR_STORAGE = "storage_error"
ERROR_NOT_WIRED = "not_wired"
# Отказ по правам чтения (1.1f): место занято под проверку после 1.0, в 1.0 этот код никто не отдаёт.
ERROR_DENIED = "denied"

# ---------------------------------------------------------------------------
# Пределы и служебные имена
# ---------------------------------------------------------------------------

LIMIT_DEFAULT = 100
LIMIT_MAX = 1000
DATA_CAP_BYTES = 8192
# Предел страницы ``read`` в байтах UTF-8 JSON списка записей (1.1b); минимум одна запись.
PAGE_MAX_BYTES = 1048576
POLICY_JOURNAL = "_policy"
RESERVED_PREFIX = "_"
# Открытых серий схлопывания на журнал (1.1c, поправка 54): полна — самая старая закрывается.
COLLAPSE_MAX_SERIES = 64
# На эти события ссылается ref_seq: не схлопываются никогда, имя выбрасывается из collapse_events (1.1c).
NEVER_COLLAPSED = frozenset({"admit", "outcome"})
# Поля пола защищённого журнала (1.5a, ``contract/protection.md``, «Пол»); ``protected`` сверяется отдельно.
FLOOR_FIELDS: tuple[str, ...] = (
    "retention_sec",
    "cap_rows",
    "storage",
    "delivery",
    "queue",
    "retry",
    "enabled",
    "collapse_events",
    "collapse_sec",
    "exclude_ops",
)


def limit_rank(value: Any) -> float | int:
    """Срок или потолок для сравнения «ниже» (1.5a): ``None`` и не конечное ``float`` — +∞, прочее — как есть.

    ``int`` с ``float`` Python сравнивает точно, без перевода во ``float``: огромное целое (``10**400``) не бросает
    ``OverflowError`` (его бросил бы ``math.isfinite``).
    """
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return math.inf
    return value


# Ключи верхнего уровня ``IJournal.stats()``. Ключи ``journals.<имя>``: ``delivery``,
# ``accepted``, ``written``, ``dropped_queue``, ``lost_sink``, ``retried``,
# ``queue_depth``, ``disabled``, ``rejected_closed``, ``collapsed`` (contract-v1.md; ``collapsed`` —
# повторы, сведённые схлопыванием 1.1c); 1.5e: ``purged`` (сумма возвратов ``storage.purge``) и
# ``last_error`` — ``None`` или ``{"op": "write"|"read"|"purge"|"policy"|"open", "cause", "code", "ts"}``
# (последняя ошибка, не состояние: успех её не сбрасывает); 1.8: ``unclassified`` (записи с итогом группы ``""``,
# повтор серии тоже; при сбое сортировщика — нет); 1.5j: ``inflight_on_close`` (отдано хранилищу без ответа к
# сроку ``close``; у ``sync`` и без очереди — 0; в ``lost_sink`` не входит, поздний ответ переносит в ``written``).
STATS_KEYS: tuple[str, ...] = (
    "process",
    "boot",
    "journals",
    "storages",
    "unknown_journal_writes",
    "reserved_rejected",
    "passport_unknown_keys",
    "bad_records",
    "bad_field_values",
    "last_sweep_ts",
    "data_normalized",  # поправка 5: приведения data с потерей (совпавший ключ, не-конечное, str(v)/None)
    "verifier_failed",  # 1.1a: записи с author_check == "verifier_failed"
    "config_rev",  # 1.1b: ревизия действующего конфига (12 hex sha256)
    "passport_bad_values",  # 1.1b: негодные значения полей паспорта (поле — к умолчанию)
    "command_untagged",  # 1.3c/1.3e: отказы команд, для которых нет цели (записи нет)
    "command_route_off",  # 1.3e: отказы с маршрутом «не писать»
    "command_route_bad",  # 1.3e: выброшенные строки секции commands и отказы с негодной целью
    "sweep_without_policy",  # 1.5: такты уборки общего хранилища без политики (на хранилище за вызов)
    "storage_errors",  # 1.5e: {имя хранилища конфига: last_error | None}
    "clock_uncounted",  # 1.5f: такты, где время ПК разошлось с часами возраста больше чем на час (на хранилище)
    "sweep_policy_mismatch",  # 1.5f: вызовы уборки с политикой не своей ревизии (П3; на хранилище за вызов)
    "undeclared_rejected",  # 1.5g: отказы имени без паспорта при ``undeclared: reject`` (в ``dropped`` не входят)
    "group_rule_bad",  # 1.8: выброшенные элементы каталога groups и правила classify (и негодный title_i18n)
    "group_hint_undeclared",  # 1.8: подсказка годной формы без объявленного предка
    "classify_failed",  # 1.8: сбой сортировщика — запись с group ""
    "group_unknown_keys",  # 1.8: лишние ключи элементов каталога (отброшены)
    "policy_rejected",  # 1.5a: отказы слоя выше L1 и сверки с полом при сборке (длина rejected_overrides)
    "rejected_overrides",  # 1.5a: копия строк отказа {journal, field, layer, kind}, всегда список
    "sweep_pass",  # 1.5i: {хранилище: bool} — где последний purge_periodic спросил отметку прохода; до первого {}
)

# Предохранитель уборки (1.5f, поправка 78). ``stats()["storages"][имя]`` — ровно эти ключи.
STORAGE_STATS_KEYS: tuple[str, ...] = ("path", "policy_rev", "policy_current", "age", "age_lag_sec")
#: Умолчание ключа ``clock_gap_max_sec`` (только L1): наибольший разрыв часов за шаг, который засчитывается (60 сут).
CLOCK_GAP_MAX_SEC = 5_184_000.0

# ---------------------------------------------------------------------------
# Причина отказа хранилища (1.5e)
# ---------------------------------------------------------------------------

_FAILURE_CAUSE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_FAILURE_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


class StorageFailure(RuntimeError):
    """Отказ хранилища журнала с причиной, пригодной для лога и ``stats()``.

    Pre: ``message`` — готовый текст без SQL и значений записей.
    Post: ``str(e) == message``; ``action``, ``failure_cause``, ``failure_code`` — как переданы
    (``describe_failure`` отдаёт наружу только значения по образцам). ``removed`` (1.5i) — сколько строк
    уборка успела удалить до отказа (записанные куски); у прочих отказов — 0.
    """

    def __init__(
        self, message: str, *, action: str, failure_cause: str, failure_code: str = "", removed: int = 0
    ) -> None:
        super().__init__(message)
        self.action = action
        self.failure_cause = failure_cause
        self.failure_code = failure_code
        self.removed = removed


def _attribute(obj: object, name: str) -> object:
    """Атрибут чужого объекта или ``None``: свойство вправе бросить."""
    try:
        return getattr(obj, name, None)
    except Exception:  # noqa: BLE001
        return None


def _matched(value: object, pattern: re.Pattern[str]) -> str:
    """``value``, если это строка по образцу; иначе ``""``. Не бросает."""
    try:
        if not isinstance(value, str):
            return ""
        text = str.__str__(value)  # подкласс str — без его методов
    except Exception:  # noqa: BLE001 — свойство __class__ чужого объекта
        return ""
    return text if pattern.fullmatch(text) else ""


def _class_name(obj: object) -> str:
    try:
        return str.__str__(type(obj).__name__)
    except Exception:  # noqa: BLE001 — метакласс со своим __name__
        return "Exception"


def describe_failure(exc: BaseException) -> tuple[str, str]:
    """``(причина, код)`` отказа. Чистая функция, не бросает; текст исключения не читает никогда.

    По порядку: (1) строковые ``failure_cause``/``failure_code`` самого ``exc`` по образцам;
    (2) первый из ``[exc, exc.orig, exc.__cause__, exc.__context__]`` с ``sqlite_errorname`` по образцу —
    имя его класса и этот код; (3) ``(имя класса exc, "")``.

    Pre: ``exc`` — любой объект исключения; его атрибуты могут отсутствовать, быть не строкой или бросать.
    Post: возврат — пара строк, ``exc`` не изменён; причина и код из ``failure_*`` и ``sqlite_errorname`` берутся
    только по образцам, иначе код ``""``; имя класса по образцу не проверяется.
    """
    cause = _matched(_attribute(exc, "failure_cause"), _FAILURE_CAUSE)
    if cause:
        return cause, _matched(_attribute(exc, "failure_code"), _FAILURE_CODE)
    for candidate in (exc, *(_attribute(exc, name) for name in ("orig", "__cause__", "__context__"))):
        code = _matched(_attribute(candidate, "sqlite_errorname"), _FAILURE_CODE)
        if code:
            return _class_name(candidate), code
    return _class_name(exc), ""


# ---------------------------------------------------------------------------
# Карта «член IJournal → команда» (1.1b — константы и сторож; команды — 1.3a)
# ---------------------------------------------------------------------------

JOURNAL_COMMAND_MAP: dict[str, str] = {
    "read": "journal.read",
    "journals": "journal.journals",
    "passport": "journal.journals",
    "capabilities": "journal.journals",
    "stats": "introspect.observability",
    "dropped": "introspect.observability",
    "flush": "journal.flush",
    "purge_expired": "journal.purge",
    "reconfigure": "config.reload",
    "record": "journal.record",
    "append": "journal.record",
}
# Член → причина, по которой команды у него нет.
JOURNAL_COMMAND_EXCLUSIONS: dict[str, str] = {
    "append_records": "пачка для кода со своим потоком",
    "close": "зовёт только фреймворк",
    "bind_process": "зовёт только фреймворк",
    "command_observer": "наблюдатель команд: зовёт только фреймворк",
}
# Команда → область: ``storage`` — общее хранилище, отвечает любой один процесс; ``by_storage`` —
# ``storage`` при ``capabilities.shared``, иначе ``process``; ``process`` — каждый процесс.
JOURNAL_COMMAND_SCOPES: dict[str, str] = {
    "journal.purge": "storage",
    "journal.read": "by_storage",
    "journal.journals": "process",
    "journal.flush": "process",
    "journal.record": "process",
    "introspect.observability": "process",
    "config.reload": "process",
}

# Режим правки полей паспорта (``FieldMeta.apply``): каждое поле — ровно в одном списке.
PASSPORT_LIVE_FIELDS: tuple[str, ...] = (
    "title",
    "columns",
    "events",
    "enabled",
    "exclude_ops",
    "collapse_events",
    "collapse_sec",
)
PASSPORT_POLICY_FIELDS: tuple[str, ...] = ("retention_sec", "cap_rows")
PASSPORT_RESTART_FIELDS: tuple[str, ...] = ("storage", "delivery", "queue", "retry", "protected")


# ---------------------------------------------------------------------------
# Паспорт журнала и конфиг стока (design.md Д6)
# ---------------------------------------------------------------------------


class JournalPassport(SchemaBase):
    """Паспорт одного журнала: где лежит, как доставляется, сколько хранится.

    ``storage`` = ``""`` значит ``JournalSinkConfig.default_storage``. ``queue`` —
    ёмкость очереди ``queued``-журнала; ``retry`` — число повторов пачки (всего
    ``1 + retry`` попыток). ``retention_sec`` / ``cap_rows`` = ``None`` — без срока /
    без потолка. ``exclude_ops`` журнал не применяет: это фильтр писателя.

    Числа ``queue``, ``retry``, ``retention_sec``, ``cap_rows`` строгие (1.1b): ``bool``, строка и
    (кроме ``retention_sec``) дробное негодны. Метка ``FieldMeta.apply`` говорит, когда правка поля
    вступает в силу (списки ``PASSPORT_*_FIELDS``); сама метка поведения не меняет.
    """

    title: Annotated[str, FieldMeta("Заголовок журнала в окне", apply="live")] = ""
    storage: Annotated[str, FieldMeta("Имя хранилища; пусто — default_storage", apply="restart")] = ""
    delivery: Annotated[
        Literal["sync", "queued"], FieldMeta("Доставка: sync — на потоке писателя, queued — очередь", apply="restart")
    ] = "sync"
    # Верхние границы (1.5a): ``deque`` ёмкости больше ``2**63 - 1`` не строится; ``retry`` больше 10 держал бы воркер.
    queue: Annotated[
        int, Field(ge=1, le=2**63 - 1, strict=True), FieldMeta("Ёмкость очереди queued-журнала", apply="restart")
    ] = 1024
    retry: Annotated[
        int,
        Field(ge=0, le=10, strict=True),
        FieldMeta("Число повторов пачки (всего 1 + retry попыток)", apply="restart"),
    ] = 3
    # Отрицательные негодны; 0 сохраняет смысл (удалить всё старше now / не оставить ни одной).
    retention_sec: Annotated[
        float | None, Field(ge=0, strict=True), FieldMeta("Срок хранения, с; пусто — без срока", apply="config")
    ] = None
    cap_rows: Annotated[
        int | None, Field(ge=0, strict=True), FieldMeta("Потолок числа записей; пусто — без потолка", apply="config")
    ] = None
    columns: Annotated[list[str], Field(default_factory=list), FieldMeta("Колонки окна журнала", apply="live")]
    events: Annotated[list[str], Field(default_factory=list), FieldMeta("Известные события журнала", apply="live")]
    protected: Annotated[bool, FieldMeta("Защищённый журнал: правка и уборка извне закрыты", apply="restart")] = False
    enabled: Annotated[bool, FieldMeta("Журнал включён", apply="live")] = True
    exclude_ops: Annotated[
        list[str], Field(default_factory=list), FieldMeta("Операции, которые писатель не пишет", apply="live")
    ]
    # Схлопывание повторов (1.1c, поправка 54). ``admit`` и ``outcome`` журнал выбрасывает из списка сам
    # (+1 ``passport_bad_values`` на имя): на них ссылается ``ref_seq``. ``collapse_sec`` = 0 — выключено.
    collapse_events: Annotated[
        list[str], Field(default_factory=list), FieldMeta("События, повторы которых сводятся", apply="live")
    ]
    collapse_sec: Annotated[
        float,
        Field(ge=0, strict=True, allow_inf_nan=False),
        FieldMeta("Срок серии схлопывания, с; 0 — схлопывание выключено", apply="live"),
    ] = 60.0


class JournalSinkConfig(SchemaBase):
    """Конфиг стока: ``observability.documents.config`` (форма Д6).

    ``storages`` = ``{имя: {"factory": "модуль:атрибут", "config": {...}}}``.
    ``journals`` = ``{имя: dict паспорта}``: паспорта разбираются по одному
    (``JournalPassport``), чтобы битый паспорт одного журнала не ронял остальные и
    неизвестный ключ паспорта можно было сосчитать (``passport_unknown_keys``).
    ``author_verifier`` = ``{"factory": "модуль:атрибут", "config": {...}}`` — проверяющий автора
    (``IAuthorVerifier``); ``{}`` — проверяющего нет (1.1a).
    ``node`` — линия или узел; журнал ставит его в поле ``node`` каждой записи (1.1d).
    ``commands`` — маршрут отказов команд (1.3e): ``{"default": str, "unknown": str,
    "routes": {команда: журнал | "" | False}}``; ``unknown`` (1.3f) — журнал неизвестных команд, пусто или нет ключа —
    как ``default``. Разбирает журнал по строке (``command_events.build_routes``), битая строка выбрасывается одна.
    ``clock_gap_max_sec`` (1.5f, только L1) — наибольший разрыв стенных часов за шаг часов возраста, который
    засчитывается; негодное значение фабрика заменяет умолчанием ``CLOCK_GAP_MAX_SEC`` со строкой лога.
    ``undeclared`` (1.5g) — имя без паспорта: ``"default"`` — пишется с паспортом по умолчанию, ``"reject"`` —
    не принимается (``undeclared_rejected``). Нет ключа — ``"default"``; иное значение, в том числе ``None``, фабрика
    заменяет на ``"reject"`` со строкой лога.
    ``ts_past_max_sec``, ``ts_future_max_sec`` (1.5g) — окно числа ``ts`` писателя вокруг часов процесса; вне окна —
    ``ts`` записи заменяется временем процесса, ``bad_field_values`` +1. ``None`` — граница выключена; негодное
    значение фабрика заменяет на ``None`` со строкой лога.
    Защита (1.5a, ``contract/protection.md``; все четыре — только из L1, кладёт ``resolve_journal_config``):
    ``allow_protected_lowering`` — понижение срока и потолка защищённого разрешено; ``protected_floor`` —
    ``{имя: пол}`` защищённых журналов, журнал сверяет с ним паспорт при сборке; ``commands_floor`` —
    ``commands.routes`` из L1 для отказов с защищённой целью без маршрута; ``rejected_overrides`` — строки
    отказа ``{journal, field, layer, kind}`` разрешения. Ключ ``l1_fallback`` (конфиг одного L1) сюда не входит:
    его снимает ``make_journal_sink``.
    """

    default_storage: str = ""
    storages: dict[str, dict[str, Any]] = Field(default_factory=dict)
    journals: dict[str, dict[str, Any]] = Field(default_factory=dict)
    author_verifier: dict[str, Any] = Field(default_factory=dict)
    node: str = ""
    commands: dict[Any, Any] = Field(default_factory=dict)  # ключи любые: брак считает журнал
    clock_gap_max_sec: float = CLOCK_GAP_MAX_SEC
    undeclared: str = "default"
    ts_past_max_sec: float | None = None
    ts_future_max_sec: float | None = None
    # Группы записей (1.8, поправки 86, 89): каталог ``{идентификатор: {"title": str, "title_i18n": dict}}`` и правила
    # ``[{"when": {поле: условие}, "group": str}]`` по порядку. Ключи любые: брак считает журнал
    # (``classify.build_table``); форма элемента — ``JournalGroup``, ``ClassifyRule``. В 1.0 смена — перезапуском.
    groups: Annotated[dict[Any, Any], Field(default_factory=dict), FieldMeta("Каталог групп записей", apply="live")]
    classify: Annotated[
        list[Any], Field(default_factory=list), FieldMeta("Правила группы записи по порядку", apply="live")
    ]
    allow_protected_lowering: bool = False
    protected_floor: dict[str, Any] = Field(default_factory=dict)
    commands_floor: dict[Any, Any] = Field(default_factory=dict)
    rejected_overrides: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Протоколы
# ---------------------------------------------------------------------------


@runtime_checkable
class IJournalStorage(Protocol):
    """Порт хранилища журнала.

    Реализации: ``Services.journal.memory_storage.MemoryStorage`` (фабрика
    ``make(config)``), SQL — ``Services.documents.wiring:make_journal_storage`` (1.4),
    адаптер наблюдаемости (5.1). Хранилище ставит ``pos`` при записи и ``cursor`` на
    каждой записи при чтении.
    """

    def write_batch(self, records: list[dict]) -> int:
        """Записать пачку записей конверта — всё или ничего.

        Pre: ``records`` — список dict-конвертов v1, уже разобранных журналом. Хранилище
            не пишет синхронно (изнутри ``write_batch``) в ``sync``-журналы, имён которых нет
            в полученной пачке: пачка держит замки своих имён, и встречная запись другого
            потока даёт взаимную блокировку. Строку лога изнутри ``write_batch`` хранилище отдаёт
            через ``storage_query.say_or_collect``: журнал выведет её после своих замков.
        Post: записано всё и возвращено ``len(records)``; иначе бросает исключение и
            не записано ничего. Короткий возврат журнал считает потерей без повтора.
            Поля, которого в записи нет, на чтении берётся умолчание ``ENVELOPE_V1_FIELDS``;
            ключ вне конверта (кроме ``pos``, ``cursor``) уходит в ``data[ключ]``, занят —
            в ``data["extra.<ключ>"]`` (приставка повторяется, пока имя не свободно).
            Поле конверта не своего типа (число — конечное ``int``/``float``, представимое ``float``, не
            ``bool``; строка — ``str``; ``bool`` — ``bool``) → исключение, пачка не записана (поправка 42).
        """
        ...

    def read(self, q: dict) -> dict:
        """Прочитать страницу по запросу v1.

        Pre: ``q`` — dict запроса v1 (ключи из ``QUERY_KEYS``). Ключ ``credential`` журнал снимает до хранилища
            (1.1f): хранилище его не получает и прав не проверяет.
        Post: dict страницы v1 (ключи ``PAGE_KEYS``); у каждой записи — все поля
            ``ENVELOPE_V1_FIELDS`` + ``pos`` + ``cursor`` (строка); ``next`` — всегда
            строка. Ключ вне ``capabilities()`` → ``error.code = "unsupported"``,
            ``records = []``. Отбор (``where``, ``since``, ``until``) идёт до ``limit``; равные
            значения ``order`` идут по ``pos`` в направлении первого поля; страница с ошибкой
            несёт ``lost = False``. Не бросает на негодном запросе.
            Поправка 42: в ``error.detail`` нет значений запроса, а имена полей и ключей обрезаны до 64
            символов; ключ курсора восстанавливает значение записи точно (строка с суррогатами тоже);
            записи страницы — копии, хранилище с читателем объектов не делит.
        """
        ...

    def capabilities(self) -> dict:
        """Что умеет хранилище.

        Pre: нет.
        Post: dict с ключами ``CAPABILITY_KEYS``.
        """
        ...

    def purge(
        self,
        journal: str,
        *,
        older_than_ts: float | None = None,
        keep_last: int | None = None,
    ) -> int:
        """Удалить старые записи одного журнала.

        Pre: ``journal`` — имя журнала.
        Post: удалены записи ``ts < older_than_ts``, затем сверх ``keep_last`` самые
            старые по ``pos``; возвращено число удалённых. Оба ``None`` → 0, ничего
            не удалено. ``pos`` уборкой не сбрасывается.
        """
        ...

    def policy(self) -> dict:
        """Политика срока и потолка, записанная ``set_policy`` (поправки 13, 35, 39).

        Pre: нет; работает и после ``close``.
        Post: глубокая копия последней политики; без политики — ``{}``. Форма:
            ``{"rev": str, "journals": {имя: {"retention_sec": float | None, "cap_rows": int | None}}}``.
        """
        ...

    def set_policy(self, policy: dict, /) -> None:
        """Заменить политику целиком.

        Pre: ``policy`` — dict, сериализуемый в JSON без ``NaN``.
        Post: ``policy()`` отдаёт то, что дал бы ``json.loads(json.dumps(policy, allow_nan=False))``:
            ключи — строки, кортежи — списки. Отказ (не JSON, ``NaN``, хранилище закрыто) →
            исключение, прежняя политика остаётся.
        """
        ...

    def close(self) -> None:
        """Закрыть хранилище.

        Pre: нет; повторный вызов допустим.
        Post: ресурсы освобождены; данные хранилища в памяти не стираются. Дальше
            ``write_batch`` и ``set_policy`` бросают; ``read`` и ``policy`` работают.
        """
        ...


@runtime_checkable
class IAgeClock(Protocol):
    """Часы возраста общего хранилища (1.5f, поправка 78; реализация — ``DocumentStore``).

    Состояние — в файле хранилища (таблица ``journal_age``), базы процесса нет. Точка ``(age, pos)``
    значит «все записи с ``pos`` ≤ этого уже были в файле, когда часы возраста показывали ``age``»;
    удаление по сроку идёт по точкам, ``ts`` записи не читается.
    """

    def age_clock(self) -> dict | None:
        """Верхняя точка часов возраста.

        Pre: нет.
        Post: ``{"age": float, "wall": float, "mono": float | None}`` точки с наибольшим ``age``; точек нет — ``None``.
            Отказ хранилища → исключение.
        """
        ...

    def advance_age_clock(self, age: float, wall: float, mono: float, /) -> float:
        """Поднять часы возраста одной транзакцией (первый оператор — изменяющий).

        Pre: ``age``, ``wall``, ``mono`` — конечные числа.
        Post: ``age`` меньше верхнего — ничего не пишется (ни точки, ни ``pos``, ``wall``, ``mono`` верхней), возврат —
            верхний ``age``. ``age`` равен верхнему — у верхней точки заменяются ``pos``, ``wall``, ``mono``. Больше —
            новая точка ``(age, счётчик pos, wall, mono)``. Точки с ``age < top − 604 800`` прорежены до одной на
            сутки ``CAST(age / 86400 AS INTEGER)`` (остаётся наибольшая). Возврат — ``top``. Верх не убывает.
        """
        ...

    def purge_aged(self, journal: str, *, before_age: float | None, keep_last: int | None) -> int:
        """Удалить записи журнала по точкам часов возраста, затем сверх потолка.

        Pre: ``journal`` — имя журнала.
        Post: ``upto = MAX(pos)`` точек с ``age ≤ before_age``; удалены записи журнала с ``pos ≤ upto`` (точек нет
            или ``before_age is None`` — по сроку ничего), затем сверх ``keep_last`` самые старые по ``pos``;
            отметка ``purged:<журнал>`` — как у ``purge``. Возврат — число удалённых.
        """
        ...


@runtime_checkable
class ISweepStamp(Protocol):
    """Отметка прохода уборки общего хранилища (1.5i; реализация — ``DocumentStore``).

    Один полный проход за интервал среди процессов своей ревизии: отметку берёт тот, кто первым пришёл
    после срока. Держателя, продления и освобождения нет.
    """

    def claim_pass(self, rev: str, min_age_sec: float, now: Callable[[], float], /) -> bool:
        """Взять проход: одна транзакция под замком экземпляра.

        Pre: ``rev`` — непустая строка; ``min_age_sec`` — конечное число ``≥ 0``, иначе ``ValueError``.
        Post: посев ключа ``sweep_stamp`` в ``journal_meta`` — первый оператор, изменяющий; затем ``m = now()``;
            затем чтение отметки. Отметки нет или она не читается (не JSON, нет ключа, не конечное число), её
            ``rev`` иной, ``m <`` её ``mono`` или ``m −`` её ``mono ≥ min_age_sec`` → записать
            ``{"rev", "mono": m, "wall": time.time()}``, ``True``; иначе ничего не писать, ``False``.
            Закрытое хранилище → ``StorageFailure``; отказ БД → ``StorageFailure``.
        """
        ...


@runtime_checkable
class ISyncWait(Protocol):
    """Свой срок ожидания записи ``sync`` (1.5i; реализация — ``DocumentStore``)."""

    #: Действующий срок, с: ``min(sync_busy_timeout_sec конфига, busy_timeout_sec)``.
    sync_busy_timeout_sec: float

    def write_batch_sync(self, records: list[dict], wait_sec: float, /) -> int:
        """Как ``write_batch``, но со сроком ``wait_sec`` на весь вызов.

        Pre: ``wait_sec`` — конечное число (``≤ 0`` — одна попытка без ожидания).
        Post: замок экземпляра берётся со сроком ``wait_sec``; не взят → ``StorageFailure``
            ``failure_cause="ProcessLockTimeout"``, пачка не записана. Первый оператор соединения вызова —
            ``PRAGMA busy_timeout = <остаток, мс, не меньше 1>``; дальше — как ``write_batch``.
        """
        ...


@runtime_checkable
class IAuthorVerifier(Protocol):
    """Порт проверки автора записи (1.1a; подпись и ключи — задачи 3.1, 3.2).

    Журнал зовёт ``verify`` на каждой принятой записи **на потоке писателя**. Проверяющий
    обязан быть быстрым и не ждать сеть: его время — время записи. ``verify`` зовётся
    одновременно из многих потоков: проверяющий обязан быть потокобезопасным. Строится
    фабрикой ``JournalSinkConfig.author_verifier``.

    Запись, которую проверяющий сам делает в журнал изнутри ``verify`` (тот же поток), второй
    раз не проверяется и несёт ``author_check="verifier_failed"`` (иначе рекурсия без дна).
    """

    def verify(self, request: dict, /) -> dict:
        """Проверить автора одной записи.

        Pre: ``request`` = ``{"credential", "author", "origin", "journal", "event", "op",
            "subject", "ts", "group"}``: значения конверта после разбора входа; ``credential`` —
            объект писателя как есть или ``None``; ``group`` — подсказка писателя, не итог сортировщика (1.8).
        Post: ``{"check": str}``, ``check`` из ``""``, ``ok``, ``no_pass``, ``expired``,
            ``bad_signature``, ``no_verifier``. Исключение, не dict или иной ``check`` журнал
            пишет как ``verifier_failed``; запись не отклоняется.
        """
        ...


@runtime_checkable
class IJournal(Protocol):
    """Журнал процесса: запись конверта v1, чтение, уборка, статистика.

    Один на процесс; объект сшивает фреймворк (``wire_document_sink``). Ни одна
    операция не бросает исключение наружу.
    """

    @property
    def dropped(self) -> int:
        """Счётчик потерь для ``document_plane_report`` (читается как ``int``).

        Pre: нет.
        Post: сумма по журналам ``dropped_queue + lost_sink + rejected_closed`` плюс
            ``bad_records``; тип — ``int``.
        """
        ...

    def append(self, record: dict) -> bool:
        """Шов ``IDocumentSink``: записать один документ.

        Pre: ``record`` — dict; журнал берётся из непустого ``kind``, иначе из
            ``journal``.
        Post: ``sync``-журнал — ``True`` = записан; ``queued`` — ``True`` = принят в
            очередь. Не принят (выключен, закрыт, плохая запись, отказ хранилища у
            ``sync``) → ``False``; исключение наружу не выходит.
        """
        ...

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        """Записать событие и вернуть его ``seq``.

        Pre: ``journal`` — непустая строка; ``event`` — имя события; ``fields`` —
            поля конверта и прочие ключи (лишние уходят в ``data``).
        Post: ``seq`` принятой записи (с 1 без пропусков на
            ``(process, boot, journal)``); 0 — не принята или (``sync``) не записана.
            Позиционные ``journal`` и ``event`` сильнее одноимённых ключей ``fields``.
            Схлопывание (1.1c): событие из ``collapse_events`` при ``collapse_sec > 0`` с ключом открытой серии —
            повтор: не пишется, ``seq`` не расходует, ``collapsed`` +1, возврат — тот же, что у первой серии.
            Запись в журнал закрывает серии с истёкшим сроком и при полной таблице самую старую: их сводки
            (``repeats``, ``data.collapse``) пишутся на этой записи, раньше неё.
        """
        ...

    def append_records(self, records: list[dict]) -> int:
        """Записать пачку документов синхронно, на потоке вызывающего.

        Для кода, у которого уже есть свой поток: пачка идёт мимо очереди и у
        ``queued``-журнала, повторов нет.

        Pre: ``records`` — список dict, как у ``append``.
        Post: возвращено число записанных; один ``write_batch`` на хранилище; замки
            имён ``sync``-журналов берутся в порядке сортировки имён и только вокруг
            ``write_batch``. Негодный элемент, имя на ``_``, выключенный журнал
            пропускаются со своим счётчиком; не ``list`` → 0.
            Схлопывание (1.1c): раньше пачки у каждого её журнала закрываются все открытые серии, сводки
            пишутся отдельно и в возврат не входят (их ``seq`` меньше ``seq`` пачки). Пачка не схлопывается
            и серий не открывает.
        """
        ...

    def read(self, q: dict) -> dict:
        """Прочитать страницу журнала по запросу v1.

        Pre: ``q`` — dict запроса v1 (ключи из ``QUERY_KEYS``). ``credential`` — пропуск вызывающего, объект
            как есть.
        Post: dict страницы v1 (ключи ``PAGE_KEYS``); ``next`` — всегда строка;
            ошибка запроса или хранилища — в ``error``, не исключением.
            ``credential`` (1.1f) снимается с копии запроса: ``q`` вызывающего не меняется, в хранилище, страницу
            и лог пропуск не попадает; в 1.0 значение не читается и ответ тот же, что без него. Код
            ``ERROR_DENIED`` зарезервирован: в 1.0 его не отдаёт никто.
        """
        ...

    def capabilities(self, journal: str) -> dict:
        """Способности хранилища, где лежит журнал.

        Pre: ``journal`` — имя журнала (неизвестный — хранилище по умолчанию).
        Post: dict с ключами ``CAPABILITY_KEYS`` от хранилища этого журнала.
        """
        ...

    def passport(self, journal: str) -> dict:
        """Паспорт журнала после разрешения (для окна).

        Pre: ``journal`` — имя журнала.
        Post: dict всех полей ``JournalPassport``; неизвестный журнал → умолчания.
        """
        ...

    def purge_expired(self, now: float | None = None, *, journal: str | None = None) -> int:
        """Единственная операция уборки: срок и потолок всех журналов.

        Pre: ``now`` — epoch-с или ``None`` (тогда ``time.time()``). Фреймворк зовёт
            без аргументов. ``journal`` — имя одного журнала (команда ``journal.purge``) или ``None``.
        Post: удалено ``ts < now - retention_sec``, затем сверх ``cap_rows`` старые по
            ``pos``; возвращено число удалённых. Неизвестный журнал не тронут. С ``journal`` —
            тот же такт, суженный до одного журнала: соседние не тронуты, ``last_sweep_ts`` не
            меняется; неизвестное имя, ``""``, журнал без срока и потолка → 0.
            Схлопывание (1.1c): до уборки закрываются серии с истёкшим сроком (по ``time.monotonic()``, ``now`` в
            сроке не участвует) у каждого журнала, в том числе без срока и потолка и в общем хранилище. Замок
            серий занят — сводки журнала до следующего такта. Сводки в возврат не входят; после ``close`` их нет.
            Предохранитель (1.5f, поправка 78): без ``now`` общее хранилище с ``IAgeClock`` удаляет по сроку
            только по точкам часов возраста (``purge_aged``), ``ts`` записи не читается; полный такт поднимает
            часы (``advance_age_clock``), суженный — нет. Хранилище без ``IAgeClock`` — ``ts <
            min(w, wall0 + (m − mono0)) − retention``. С ``now`` — ``ts < now − retention`` у всех, часы возраста
            не читаются. П3: политика не своей ревизии — на журнал больший из (политика, свой паспорт сборки).
        """
        ...

    def flush(self, timeout: float = 2.0) -> dict:
        """Дожать очереди ``queued``-журналов.

        Pre: ``timeout`` — секунды ожидания (> 0).
        Post: ``{"written", "lost", "pending"}`` накопительно по ``queued``-журналам:
            ``lost = dropped_queue + lost_sink``, ``pending = accepted - written - lost``.
            Схлопывание (1.1c): до слива очередей закрываются все открытые серии всех журналов, сводки пишутся
            (после ``close`` — нет). ``timeout`` ограничивает ожидание замка серий и слив очередей, а не саму
            запись сводки: сводка под взятым замком пишется до конца. Замок не взят в срок — сводок журнала
            нет, строка лога с числом серий.
        """
        ...

    def close(self, timeout: float = 2.0) -> dict:
        """Дожать очереди и закрыть журнал и его хранилища.

        Pre: ``timeout`` — секунды ожидания (> 0). Фреймворк (``unwire_document_sink``, 1.5i) передаёт
            ``timeout`` = остаток общего срока остановки плоскости документов (2,0 с от входа минус ожидание
            потока уборки, до 0,5 с), если ``close`` принимает аргумент ``timeout``; иначе зовёт без аргументов.
        Post: ``{"written", "lost", "pending"}`` как у ``flush``. По сроку (1.5j): отданное хранилищу
            без ответа — ``inflight_on_close`` журнала, входит в ``pending``, не в ``lost``; поздний ответ
            переносит его в ``written`` или ``lost_sink``. Взятое очередью, но не отданное, — в
            ``lost_sink``. Дальше ``append`` → ``False``,
            ``record`` → 0, ``rejected_closed`` +1; ``read`` из памяти работает.
            Схлопывание (1.1c): после ожидания пишущих — сводки всех открытых серий, затем закрытие очередей и
            хранилищ. ``timeout`` ограничивает ожидание пишущих, замка серий и очередей, а не саму запись
            сводки. Замок не взят в срок (у журнала с ``collapse_events`` — и при пустой таблице) — сводок
            журнала нет, строка лога с числом серий. Запись после ``close`` серий не открывает.
        """
        ...

    def bind_process(self, name: str) -> None:
        """Привязать журнал к процессу.

        Pre: ``name`` — имя процесса фреймворка.
        Post: ``process`` новых записей = ``name``; журнал стал ``current_journal()``
            (второй ``bind_process`` другого журнала побеждает).
        """
        ...

    def stats(self) -> dict:
        """Статистика журнала.

        Pre: нет.
        Post: dict с ключами ``STATS_KEYS``; журналы паспорта есть в ``journals`` с
            начала, прочие — с первого обращения на запись. ``storages[имя]`` — ключи ``STORAGE_STATS_KEYS``
            (1.5f): ``policy_current`` — ревизия политики непуста и равна ``config_rev``; ``age`` — верх часов
            возраста после последнего полного такта процесса, ``age_lag_sec`` — ``w − age`` того такта (до такта
            и у хранилищ без ``IAgeClock`` — ``None``).
        """
        ...

    def journals(self, q: dict | None = None, /) -> dict:
        """Каталог журналов и хранилищ процесса (1.1b); не бросает.

        Pre: ``q`` — ``None`` или dict; значим в нём только ``credential`` (1.1f), в 1.0 ``q`` не читается
            вовсе: прочие ключи и не-``dict`` ответа не меняют.
        Post: ``{"v": 1, "process", "boot", "config_rev", "default_storage", "envelope", "journals": {имя:
            {"declared", "passport", "storage", "capabilities", "unknown_keys"}}, "storages": {имя:
            {"factory", "status", "shared"}}}``. ``journals`` — объявленные паспортом и увиденные на
            записи; ``""`` и ни разу не виденное имя не входят. ``envelope`` — по элементу
            ``{"field", "title", "type", "order"}`` на каждое поле ``EnvelopeV1`` в порядке схемы (1.1d).
            ``"commands"`` (1.3e) — есть всегда, и при сбое сборки каталога: ``{"default": str, "routes":
            {команда: журнал | ""}}`` — таблица после разбора, ``""`` — «не писать»; свежие обычные ``dict``.
            Цели показаны как разобраны, в том числе негодные. ``"ignored"`` (1.5a) — ``{команда: действующая
            цель}`` маршрутов, которые не читаются (цель без маршрута защищённая, ``""`` — «не писать»); пока их
            нет, ключа нет.
        """
        ...

    def reconfigure(self, section: dict, /) -> dict:
        """Применить новую секцию конфига журнала: заглушка до 1.5d (после 1.0); не бросает.

        Pre: ``section`` — dict формы ``observability.documents.config``.
        Post: ``{"applied": [], "needs_restart": [], "rejected": {}, "config_rev": <текущая>}``:
            ничего не меняется.
        """
        ...

    def command_observer(self, phase: str, ctx: dict, /) -> None:
        """Наблюдатель ``CommandManager`` (зовёт только фреймворк); не бросает.

        Pre: ``phase`` — фаза команды; ``ctx`` — dict наблюдателя (contract-v1, «Наблюдатель команд»).
        Post: вызван ``Services.journal.command_events.observe(self, phase, ctx)``; его исключение
            наружу не выходит. Маршрут отказа (1.3e): ``commands.routes[command]`` → непустой ``observe_tag``
            → ``commands.default`` → нет. У ``refused_by == "unknown_command"`` (1.3f) после ``routes`` идёт непустой
            ``commands.unknown``, дальше тот же путь. Запись — только в объявленный паспортом ``queued``-журнал.
            Защищённый прибор (1.5a): цель без маршрута (``unknown`` для неизвестной команды, иначе непустой ``tag``,
            иначе ``default``) — ``str`` из ``protected_floor`` → действует ``commands_floor[command]``, иначе она;
            ``commands.routes`` для такой команды не читается (строка лога раз на команду, ``journals()["ignored"]``).
        """
        ...
