"""Журнал процесса ``Journal`` — реализация ``IJournal`` (design.md Д3, Д4, Д8).

Собирается фабрикой ``Services.journal.wiring.make_journal_sink``. Литералы — ``contract-v1.md``.

Замки (порядок взятия — сверху вниз, обратного нигде нет):

- ``_gate`` (``Condition``) — только счёт пишущих «в полёте» и флаг ``closed``; держится на
  пару строк, никогда вокруг хранилища. ``close`` ждёт на нём, пока пишущие выйдут.
- замок имени журнала (``_JournalState.lock``, ``RLock``) — вокруг ``write_batch`` у ``sync``.
  ``RLock``: хранилище, которое на своём потоке пишет обратно в тот же журнал, не вешает его.
  Он же замок серий схлопывания (1.1c, поправка 54; у ``queued`` служит только сериям): под ним
  решение «повтор», регистрация серии, запись первой и до 64 сводок. Разбор входа, ``verify`` и
  строки лога — вне его; запись без схлопывания в журнал без открытых серий его не берёт.
- ``_seq_lock`` — только инкремент ``seq``, никогда вокруг вызова хранилища (Д8).
- ``_stats_lock`` — только счётчики и множество целей отказа, о которых уже предупредили (1.3e), и набор
  непрочитанных маршрутов защищённого прибора (1.5a).
- Таблица маршрута отказов (``_routes``) читается без замка: объект неизменяем, ссылка заменяется целиком.
- Таблица групп (``_groups``, 1.8) — так же; её кэш итога правил — dict без замка (операции dict атомарны).

``queued``: на журнал свой ``BatchDrainWorker`` (``DROP_OLDEST``, ёмкость ``queue``); его сток —
обёртка с повтором (``retry`` повторов, паузы 0.05/0.2/0.8 с) на потоке слива.
"""

from __future__ import annotations

import contextlib
import copy
import enum
import json
import math
import numbers
import os
import threading
import time
import uuid
from typing import Any, get_origin

from multiprocess_framework.modules._fallback import FallbackLogger
from multiprocess_framework.modules.channel_routing_module.levels import severity_of
from multiprocess_framework.modules.channel_routing_module.observability.batch_drain import BatchDrainWorker
from multiprocess_framework.modules.channel_routing_module.observability.bounded_channel import DROP_OLDEST

from . import classify, command_events
from .storage_query import Notice, collecting_notices, say_notice
from .interfaces import (
    CLOCK_GAP_MAX_SEC,
    AUTHOR_CHECK_BAD_SIGNATURE,
    AUTHOR_CHECK_EXPIRED,
    AUTHOR_CHECK_NO_PASS,
    AUTHOR_CHECK_NO_VERIFIER,
    AUTHOR_CHECK_NONE,
    AUTHOR_CHECK_OK,
    AUTHOR_CHECK_VERIFIER_FAILED,
    COLLAPSE_MAX_SERIES,
    DATA_CAP_BYTES,
    DELIVERY_QUEUED,
    DELIVERY_SYNC,
    ENVELOPE_V1_FIELDS,
    FLOOR_FIELDS,
    ERROR_BAD_QUERY,
    ERROR_STORAGE,
    ERROR_UNSUPPORTED,
    LIMIT_DEFAULT,
    LIMIT_MAX,
    limit_rank,
    NEVER_COLLAPSED,
    PAGE_MAX_BYTES,
    QUERY_KEYS,
    RESERVED_PREFIX,
    EnvelopeV1,
    IAgeClock,
    IAuthorVerifier,
    IJournalStorage,
    ISweepStamp,
    ISyncWait,
    JournalPassport,
    JournalSinkConfig,
    StorageFailure,
    describe_failure,
)

# Вид наблюдаемости, а не голый logging: строки идут в лог процесса. У handle нет exception —
# отсюда _log.resolve().exception(...); на путях записи — только имя класса (поправка 23).
_log = FallbackLogger(__name__)


def _storage_sync_wait(storage: Any) -> float | None:
    """Срок ``W`` хранилища ``ISyncWait`` (1.5i) или ``None``: порта нет или число негодно.

    Решается один раз — при сборке журнала (хранилища не меняются до ``close``). ``isinstance`` протокола на
    3.12 читает атрибут через ``getattr_static``: свойство при проверке не зовётся.
    """
    try:
        if not isinstance(storage, ISyncWait):
            return None
        wait = storage.sync_busy_timeout_sec
    except Exception:  # noqa: BLE001 — хранилище без годного срока пишет по-старому
        return None
    return float(wait) if _is_number(wait) and wait >= 0 else None


def _has_sweep_stamp(storage: Any) -> bool:
    """Хранилище с отметкой прохода ``ISweepStamp`` (1.5i); решается один раз — при сборке журнала."""
    try:
        return isinstance(storage, ISweepStamp)
    except Exception:  # noqa: BLE001 — проверка не роняет сборку: без отметки — проход как сейчас
        return False


def _name_lock_timeout() -> StorageFailure:
    """Отказ «замок имени журнала не взят за срок ``W``» — причина как у замка экземпляра хранилища."""
    return StorageFailure(
        "замок имени журнала не взят за срок sync", action="write_batch", failure_cause="ProcessLockTimeout"
    )


_RETRY_PAUSES_SEC = (0.05, 0.2, 0.8)
_DATA_HEAD_CHARS = 1024
_DATA_MAX_DEPTH = 32  # уровни вложенности data (сама data — 1); константа, не предел рекурсии
_DROPPED_QUEUE = "dropped_queue"
# Шкала level_no — SeverityNumber OTel (channel_routing_module/levels.py): 0 — «уровня нет», 1…24.
_LEVEL_NO_MIN = 0
_LEVEL_NO_MAX = 24
# Целое поле писателя (``ref_seq``) вне int64 SQL-хранилище не принимает и теряет всю пачку.
_INT64_BOUND = 2**63
_TARGET_LOG_CHARS = 128  # сколько символов имени негодной цели идёт в строку WARNING
_UNDECLARED_NAME_CHARS = 128  # сколько символов отклонённого имени хранится и идёт в строку лога (1.5g)
_UNDECLARED_NAMES_MAX = 32  # скольким разным отклонённым именам достаётся строка лога (1.5g)
_FAILURE_REPEAT_SEC = 3600.0  # та же причина отказа повторяет строку лога не раньше (1.5e)
# op ошибки → слово строки лога и согласованный с ним глагол (поправки 74, 75).
_FAILURE_WORDS = {
    "write": ("запись", "не удалась"),
    "read": ("чтение", "не удалось"),
    "purge": ("уборка", "не удалась"),
    "policy": ("политика", "не удалась"),
    "open": ("открытие", "не удалось"),
}

# Строковые поля конверта: None → "", не str → str(value), суррогаты → "?" (``_field_str``).
_STRING_FIELDS = frozenset(
    {
        "event",
        "level",
        "summary",
        "origin",
        "author",
        "subject",
        "subject_kind",
        "op",
        "job_id",
        "outcome",
        "reason_code",
        "reason",
    }
)
# Ключи, которые писатель не может перекрыть и которые не уходят в data: поля библиотеки
# (v, process, boot, node — из конфига стока, repeats — схлопывание 1.1c, author_check/author_verified —
# их ставит проверка автора), уже разобранное имя журнала и ключи только входа (cursor; credential
# снимается отдельно — для проверяющего).
_SILENT_KEYS = frozenset(
    {"v", "process", "boot", "node", "repeats", "author_check", "author_verified", "journal", "kind", "cursor"}
)
_RECORD_CONSUMED = ("journal", "event", "kind")
_CREDENTIAL = "credential"
# Ответы проверяющего, которые журнал пишет как есть; прочее — verifier_failed (contract-v1).
_ACCEPTED_CHECKS = frozenset(
    {
        AUTHOR_CHECK_NONE,
        AUTHOR_CHECK_OK,
        AUTHOR_CHECK_NO_PASS,
        AUTHOR_CHECK_EXPIRED,
        AUTHOR_CHECK_BAD_SIGNATURE,
        AUTHOR_CHECK_NO_VERIFIER,
    }
)
# Схлопывание (1.1c, поправка 54). Ключ серии — значения конверта после разбора входа и проверки автора.
_SERIES_KEY = (
    "journal",
    "event",
    "subject",
    "op",
    "reason_code",
    "reason",
    "origin",
    "author",
    "outcome",
    "author_check",
    "group",  # 1.8: записи разных групп не склеиваются в одну серию
)
# Поля сводки с умолчанием конверта, а не значением первой записи.
_SUMMARY_DEFAULTS = ("job_id", "ref_seq", "dur_ms")
# Метка в отложенных строках лога: очередь вытеснила запись — голос воркера после замка (поправка 57).
_QUEUE_OVERFLOW = "\x00queue_overflow"
# Метка: поток очереди не поднялся на этой записи — голос воркера после замка (ревью 1.5j).
_QUEUE_THREAD_FAILED = "\x00queue_thread_failed"
# Отложенные строки: готовая строка, метка очереди или строка хранилища из сборщика (1.5g).
type _Deferred = list[str | Notice]

# ---------------------------------------------------------------------------
# Журнал процесса для current_journal() (Д5). Здесь, а не в wiring.py: bind_process
# живёт в этом модуле, а wiring импортирует этот модуль — обратный импорт замкнул бы цикл.
# ---------------------------------------------------------------------------

_current_lock = threading.Lock()
_current: Journal | None = None


def _register_current(journal: Journal) -> None:
    global _current
    with _current_lock:
        _current = journal


def _registered_current() -> Journal | None:
    with _current_lock:
        return _current


def _clear_current() -> None:
    global _current
    with _current_lock:
        _current = None


def _is_number(value: Any) -> bool:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # целое больше float (10**400): не число поля, а умолчание
        return False


def _journal_name(value: Any) -> Any:
    """Имя журнала из ``str``-Enum — его значение; прочее — как есть."""
    if isinstance(value, enum.Enum) and isinstance(value, str):
        return value.value
    return value


def _record_name(record: Any) -> str | None:
    """Имя журнала документа: непустой ``kind``, иначе ``journal``; негодный документ → ``None``."""
    if not isinstance(record, dict):
        return None
    try:
        kind = record.get("kind")
        name = _journal_name(kind if isinstance(kind, str) and kind else record.get("journal"))
    except Exception:  # noqa: BLE001 — get() подкласса писателя бросил: документ негоден
        return None
    return name if isinstance(name, str) and name else None


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _field_str(value: Any, default: str, lossy: list[int]) -> str:
    """Строковое поле конверта; ``str()`` писателя бросил → умолчание поля, ``lossy[0]`` +1 (поправка 19).

    Суррогаты → ``?``: SQL-хранилище не кодирует их в UTF-8 и теряет всю пачку, вместе с чужими записями.
    Каждое строковое значение писателя в колонке конверта проходит здесь.
    """
    try:
        return _clean_str(str.__str__(_as_str(value)))
    except Exception:  # noqa: BLE001 — любое исключение str(): запись не теряется
        lossy[0] += 1
        return default


def _scale_level_no(value: Any) -> int | None:
    """Явный ``level_no`` писателя: целое (не ``bool``) в 0…24 → оно; иначе ``None``."""
    if isinstance(value, int) and not isinstance(value, bool):
        number = int.__index__(value)  # подкласс int (IntEnum) → обычное целое, без его методов
        if _LEVEL_NO_MIN <= number <= _LEVEL_NO_MAX:
            return number
    return None


def _severity(level: Any) -> int:
    """``level_no`` из исходного объекта ``level`` (поправка 25): незнакомое имя, -1 или исключение → 0."""
    if level is None:
        return 0
    try:
        number = severity_of(level)
    except Exception:  # noqa: BLE001 — str()/value уровня писателя бросил
        return 0
    if isinstance(number, int) and not isinstance(number, bool) and _LEVEL_NO_MIN <= number <= _LEVEL_NO_MAX:
        return number
    return 0


def _envelope_catalog() -> tuple[dict[str, Any], ...]:
    """Описание колонок конверта из ``EnvelopeV1``: поле, заголовок, тип, порядок (поправка 19)."""
    meta = EnvelopeV1.get_all_fields_meta()
    out = []
    for name, field in EnvelopeV1.model_fields.items():
        kind = get_origin(field.annotation) or field.annotation
        out.append(
            {"field": name, "title": meta[name].description, "type": kind.__name__, "order": meta[name].ui_order}
        )
    return tuple(out)


# Схема неизменна: каталог строится один раз, каждый вызов journals() получает свои копии.
_ENVELOPE_CATALOG = _envelope_catalog()


def _written_count(value: Any) -> int:
    """Возврат ``write_batch``: целое — как есть; иное (нарушение порта) — 0, то есть потеря."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class _Series:
    """Открытая серия схлопывания: первая запись и счёт её повторов (поправка 54)."""

    __slots__ = ("first", "first_seq", "first_ts", "opened", "repeats", "last_ts", "result")

    def __init__(self, envelope: dict) -> None:
        # Копия первой без data: сводке data первой не нужна, а хранилище вправе менять свою запись.
        self.first = {key: value for key, value in envelope.items() if key != "data"}
        self.first_seq = envelope["seq"]
        self.first_ts = envelope["ts"]
        self.opened = time.monotonic()  # срок — только часы процесса: ts писателя бывает 0.0
        self.repeats = 0
        self.last_ts = envelope["ts"]
        # Возврат повтора; до конца записи первой — её seq (повтор изнутри write_batch того же потока).
        self.result = envelope["seq"]


def _expired(state: _JournalState) -> list[tuple[tuple, _Series]]:
    """Серии с истёкшим сроком по порядку открытия; зовётся под ``state.lock``."""
    limit = state.passport.collapse_sec
    now = time.monotonic()
    out: list[tuple[tuple, _Series]] = []
    for key, series in state.series.items():
        if now - series.opened < limit:
            break  # порядок таблицы — порядок открытия: дальше только моложе
        out.append((key, series))
    return out


class _JournalState:
    """Состояние одного журнала: паспорт, хранилище, замок имени, счётчики, серии схлопывания."""

    __slots__ = (
        "name",
        "passport",
        "storage_name",
        "storage",
        "known",
        "delivery",
        "lock",
        "worker",
        "accepted",
        "written",
        "lost_sink",
        "retried",
        "disabled",
        "rejected_closed",
        "closed_drops",
        "last_error",
        "voiced",
        "purged",
        "verifier_warned",
        "unknown_keys",
        "series",
        "collapsed",
        "unclassified",
        "classify_warned",
    )

    def __init__(
        self,
        name: str,
        passport: JournalPassport,
        storage_name: str,
        storage: IJournalStorage | None,
        *,
        known: bool,
    ) -> None:
        self.name = name
        self.passport = passport
        self.storage_name = storage_name
        self.storage = storage  # None — фабрика хранилища отказала
        self.known = known
        self.delivery = passport.delivery if known else DELIVERY_SYNC
        self.lock = threading.RLock()
        self.worker: BatchDrainWorker | None = None
        self.accepted = 0
        self.written = 0  # только sync; у queued — счётчик воркера
        self.lost_sink = 0  # sync; у queued — сверх счётчиков воркера (хранилище не поднялось)
        self.retried = 0
        self.disabled = 0
        self.rejected_closed = 0
        self.closed_drops = 0  # отказы воркера «закрыт» — их воркер числит вытеснением
        self.last_error: dict | None = None  # последняя ошибка журнала (1.5e), под _stats_lock
        self.voiced: dict[str, tuple[tuple[str, str], float]] = {}  # op → (cause, code) и monotonic строки
        self.purged = 0  # сумма возвратов storage.purge
        self.verifier_warned = False  # строка лога об отказе проверяющего — раз на журнал
        self.unknown_keys: list[str] = []  # неизвестные ключи паспорта (для journals())
        # Открытые серии: ключ → серия, в порядке открытия (dict); меняется только под self.lock.
        self.series: dict[tuple, _Series] = {}
        self.collapsed = 0  # повторы, сведённые в серию (journals.<имя>.collapsed)
        self.unclassified = 0  # записи с итогом группы "" (1.8), под _stats_lock
        self.classify_warned = False  # строка лога о сбое сортировщика — раз на журнал (1.8), под _stats_lock


class Journal:
    """Журнал процесса: доставка ``sync`` / ``queued``, чтение, уборка, статистика.

    Контракт методов — ``Services.journal.interfaces.IJournal``. Конструктор внутренний:
    объект собирает ``make_journal_sink(config)``. ``storages`` — уже построенные хранилища;
    ``None`` у имени — его фабрика отказала (журналы этого хранилища отказывают).
    ``verifier`` — проверяющий автора или ``None``; ``no_verifier=True`` — его фабрика отказала
    (все записи несут ``author_check="no_verifier"``).
    """

    def __init__(
        self,
        config: JournalSinkConfig,
        storages: dict[str, IJournalStorage | None],
        verifier: IAuthorVerifier | None = None,
        *,
        no_verifier: bool = False,
        config_rev: str = "",
        storage_failures: dict[str, BaseException] | None = None,
    ) -> None:
        self._config_rev = config_rev if isinstance(config_rev, str) else ""
        self._factories: dict[str, str] = {
            name: spec.get("factory") if isinstance(spec.get("factory"), str) else ""
            for name, spec in config.storages.items()
        }
        self._verifier = verifier
        self._no_verifier = no_verifier and verifier is None
        self._verifying = threading.local()  # проверяющий на этом потоке уже внутри verify
        self._verifier_failed = 0
        self._default = config.default_storage
        self._storages: dict[str, IJournalStorage | None] = dict(storages)
        # 1.5i: порты хранилища решаются один раз при сборке, не на каждой записи (кэш ABC протокола).
        self._sync_waits: dict[str, float | None] = {name: _storage_sync_wait(st) for name, st in storages.items()}
        self._stamped: dict[str, bool] = {name: _has_sweep_stamp(st) for name, st in storages.items()}
        # stats()["storages"][имя]["path"]: путь файла на сборке (относительный — от cwd открытия); url — никогда.
        self._storage_paths: dict[str, str] = {name: _spec_path(spec) for name, spec in config.storages.items()}
        self._sweep_without_policy = 0  # такты уборки общего хранилища без политики (на хранилище за вызов, 1.5)
        self._policy_warned: set[str] = set()  # хранилища, о политике которых уже сказана строка лога
        self._boot = uuid.uuid4().hex
        self._process = ""
        node = getattr(config, "node", "")
        self._node = _clean_str(str.__str__(node)) if isinstance(node, str) else ""  # поле node каждой записи (1.1d)
        self._gate = threading.Condition()
        self._inflight = 0
        self._closed = False
        self._seq_lock = threading.Lock()
        self._seq: dict[tuple[str, str], int] = {}
        self._stats_lock = threading.Lock()
        self._states_lock = threading.Lock()
        self._states: dict[str, _JournalState] = {}
        self._unknown_writes = 0
        self._reserved_rejected = 0
        self._passport_unknown_keys = 0
        self._passport_bad_values = 0
        self._bad_records = 0
        self._command_untagged = 0
        self._routes = command_events.build_routes(config.commands)  # маршрут отказов команд (1.3e)
        self._command_route_off = 0
        self._command_route_bad = self._routes.bad
        # Каталог и правила групп (1.8): объект неизменяем (кроме своего кэша), ссылка заменяется целиком.
        self._groups = classify.build_table(config.groups, config.classify)
        self._group_hint_undeclared = 0
        self._classify_failed = 0
        self._warned_targets: set[str] = set()  # негодные цели: имя или имя типа, под _stats_lock
        # Защита (1.5a): пол, разрешение понижения и маршрут отказов — со сборки, не меняются. Строки отказа
        # пополняет только конструктор (сверка с полом); набор непрочитанных маршрутов — под _stats_lock.
        self._allow_lowering = getattr(config, "allow_protected_lowering", False) is True
        floor = getattr(config, "protected_floor", {})
        self._floor: dict[str, dict] = {
            str(name): dict(entry) if isinstance(entry, dict) else {}
            for name, entry in (floor.items() if isinstance(floor, dict) else ())
        }
        self._protected = frozenset(self._floor)
        commands_floor = getattr(config, "commands_floor", {})
        self._commands_floor: dict[Any, Any] = dict(commands_floor) if isinstance(commands_floor, dict) else {}
        rows = getattr(config, "rejected_overrides", [])
        self._rejected: list[dict] = [dict(r) for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
        self._ignored_routes: dict[str, str] = {}
        # Отказ необъявленному (1.5g): режим — со сборки; счётчик и имена со сказанной строкой — под _stats_lock.
        self._reject_undeclared = getattr(config, "undeclared", "default") == "reject"
        self._undeclared_rejected = 0
        self._undeclared_named: set[str] = set()  # не больше _UNDECLARED_NAMES_MAX обрезанных имён
        # Окно ts писателя (1.5g): None — граница выключена; значения разобраны фабрикой.
        self._ts_past: float | None = getattr(config, "ts_past_max_sec", None)
        self._ts_future: float | None = getattr(config, "ts_future_max_sec", None)
        self._bad_field_values = 0
        self._data_normalized = 0
        self._last_sweep_ts: float | None = None
        # 1.5i: хранилище → взял ли проход последний purge_periodic (только где спросил отметку); под _stats_lock.
        self._sweep_pass: dict[str, bool] = {}
        # Предохранитель уборки (1.5f, поправка 78). База часов процесса — для хранилищ без IAgeClock;
        # ставится при сборке и не меняется. Часы — только через атрибут модуля ``time``.
        self._wall0, self._mono0 = time.time(), time.monotonic()
        gap = getattr(config, "clock_gap_max_sec", CLOCK_GAP_MAX_SEC)
        self._clock_gap_max_sec = float(gap) if _is_number(gap) and gap >= 0 else CLOCK_GAP_MAX_SEC
        self._clock_uncounted = 0
        self._sweep_policy_mismatch = 0
        # Хранилище → (верх часов возраста, w − верх) последнего полного такта процесса; под _stats_lock.
        self._storage_age: dict[str, tuple[float, float]] = {}
        # Последняя ошибка и ключ прошлой строки лога по хранилищу (1.5e), под _stats_lock.
        self._storage_errors: dict[str, dict | None] = dict.fromkeys(self._storages)
        self._storage_voiced: dict[tuple[str, str], tuple[tuple[str, str], float]] = {}  # ключ — (имя, op)
        for name, failure in (storage_failures or {}).items():  # фабрика не-default хранилища отказала
            self._say_failure(self._note_failure(None, name, "open", failure))
        for name, raw in config.journals.items():
            if name.startswith(RESERVED_PREFIX):  # служебное имя: паспорт писателя не принимается
                _log.warning("журнал %r: имя на %r закрыто для записи — паспорт пропущен", name, RESERVED_PREFIX)
                continue
            self._states[name] = self._resolve(name, raw if isinstance(raw, dict) else {})
        for name, entry in self._floor.items():  # имя пола без паспорта: паспорт — сам пол (1.5a)
            if not name or name.startswith(RESERVED_PREFIX) or name in self._states:
                continue
            self._reject_row(name, "", "invalid")
            raw = {key: entry[key] for key in FLOOR_FIELDS if key in entry}  # списки копирует разбор паспорта
            self._states[name] = self._resolve(name, {**raw, "protected": True})
        self._warn_mixed_delivery()

    # -- разрешение паспортов ---------------------------------------------

    def _resolve(self, name: str, raw: dict[str, Any]) -> _JournalState:
        known_keys = JournalPassport.model_fields
        unknown = sorted(str(k) for k in raw if k not in known_keys)
        if unknown:
            self._passport_unknown_keys += len(unknown)
            _log.warning("журнал %r: неизвестные ключи паспорта %s — пропущены", name, unknown)
        accepted: dict[str, Any] = {}
        for key, value in raw.items():
            if key not in known_keys:
                continue
            try:  # поле по одному: негодное сбрасывается к умолчанию только само
                JournalPassport.model_validate({key: value})
            except Exception:  # noqa: BLE001 — значение в строку лога не идёт
                self._passport_bad_values += 1
                _log.warning("паспорт %s.%s негоден — умолчание поля", name, key)
                continue
            accepted[key] = value
        try:
            passport = JournalPassport(**accepted)
        except Exception:  # noqa: BLE001 — поля годны по одному; страховка
            _log.warning("паспорт %s не собран — умолчания", name)
            passport = JournalPassport()
        passport = self._drop_never_collapsed(name, passport)
        if name in self._floor:
            passport = self._clamp_to_floor(name, passport, self._floor[name])
        storage_name = passport.storage or self._default
        if storage_name not in self._storages:
            _log.warning("журнал %r: хранилища %r нет в storages — пишется в %r", name, storage_name, self._default)
            storage_name = self._default
        storage = self._storages.get(storage_name)
        if storage is None:
            _log.warning("журнал %r: хранилище %r не поднялось — запись отказывает", name, storage_name)
        state = _JournalState(name, passport, storage_name, storage, known=True)
        state.unknown_keys = unknown
        if passport.enabled and passport.delivery == DELIVERY_QUEUED and storage is not None:
            state.worker = BatchDrainWorker(
                self._drain_sink(state),
                max(1, int(passport.queue)),
                counter_name=_DROPPED_QUEUE,
                overflow=DROP_OLDEST,
                name=f"journal.{name}",
            )
        return state

    def _drop_never_collapsed(self, name: str, passport: JournalPassport) -> JournalPassport:
        """``admit`` и ``outcome`` из ``collapse_events`` — вон, +1 ``passport_bad_values`` на имя (поправка 54)."""
        events = passport.collapse_events
        kept = [event for event in events if event not in NEVER_COLLAPSED]
        if len(kept) == len(events):
            return passport
        self._passport_bad_values += len(events) - len(kept)
        _log.warning("паспорт %s.collapse_events: admit и outcome не схлопываются — выброшены", name)
        return passport.model_copy(update={"collapse_events": kept})

    def _clamp_to_floor(self, name: str, passport: JournalPassport, floor: dict) -> JournalPassport:
        """Сверка паспорта защищённого журнала с полом при сборке (1.5a, «Сборка журнала: сверка с полом»).

        Срок и потолок берутся из пола, только если в паспорте они НИЖЕ (``None`` — +∞) и нет
        ``allow_protected_lowering``; прочие поля пола и ``protected`` — при любом отличии. На отличие — строка
        слоя ``process``. Негодное поле пола не сверяется. Список пола паспорту не отдаётся: копия.
        """
        updates: dict[str, Any] = {}
        for key in FLOOR_FIELDS:
            if key not in floor:
                continue
            want = floor[key]
            try:
                JournalPassport.model_validate({key: want})
            except Exception:  # noqa: BLE001 — значение в строку лога не идёт
                _log.warning("пол %s.%s негоден — не сверяется", name, key)
                continue
            have = getattr(passport, key)
            if key == "storage":
                if self._storage_name(have) == self._storage_name(want):
                    continue
                kind = "invalid"
            elif key in ("retention_sec", "cap_rows"):
                if self._allow_lowering or not limit_rank(have) < limit_rank(want):
                    continue
                kind = "lower"
            else:
                if have == want:
                    continue
                kind = "disable" if key == "enabled" else "invalid"
            updates[key] = copy.deepcopy(want)  # model_copy не разбирает: без копии паспорт держал бы список пола
            self._reject_row(name, key, kind)
        if passport.protected is not True:
            updates["protected"] = True
            self._reject_row(name, "protected", "unprotect")
        return passport.model_copy(update=updates) if updates else passport

    def _storage_name(self, storage: str) -> str:
        """Имя хранилища, как его разрешит ``_resolve``: пусто или нет в ``storages`` — ``default_storage``."""
        name = storage or self._default
        return name if name in self._storages else self._default

    def _reject_row(self, name: str, field: str, kind: str) -> None:
        """Строка отказа сверки с полом (слой ``process``) и строка лога без значения; зовёт только конструктор."""
        self._rejected.append({"journal": name, "field": field, "layer": "process", "kind": kind})
        if field:
            _log.warning("журнал %r: поле %s паспорта не по полу защищённого (%s) — взято из пола", name, field, kind)
        else:
            _log.warning("журнал %r: защищён, паспорта нет — паспорт из пола", name)

    def _warn_mixed_delivery(self) -> None:
        by_storage: dict[str, set[str]] = {}
        for state in self._states.values():
            by_storage.setdefault(state.storage_name, set()).add(state.delivery)
        for storage_name, kinds in by_storage.items():
            if {DELIVERY_SYNC, DELIVERY_QUEUED} <= kinds:
                _log.warning("хранилище %r: queued-журналы рядом с sync-журналами", storage_name)

    def _state(self, name: str) -> _JournalState:
        state = self._states.get(name)
        if state is None:
            with self._states_lock:
                state = self._states.get(name)
                if state is None:
                    passport = JournalPassport(storage=self._default)
                    state = _JournalState(name, passport, self._default, self._storages.get(self._default), known=False)
                    self._states[name] = state
        return state

    # -- запись ------------------------------------------------------------

    @property
    def dropped(self) -> int:
        total = 0
        for state in list(self._states.values()):
            counters = self._counters(state)
            total += counters["dropped_queue"] + counters["lost_sink"] + counters["rejected_closed"]
        return int(total + self._bad_records)

    def append(self, record: dict) -> bool:
        name = _record_name(record)
        if name is None:
            self._count_bad_record()
            return False
        return self._submit(name, record, None, from_record=False) > 0

    def can_confirm(self, name: str) -> bool:
        state = self._states.get(name)
        if (
            self._closed
            or not state
            or not state.known
            or not state.passport.enabled
            or state.delivery != DELIVERY_SYNC
            or (state.passport.storage and state.passport.storage != state.storage_name)
        ):
            return False
        probe = getattr(state.storage, "can_confirm", None)
        if callable(probe):
            return probe() is True
        return getattr(state.storage, "durable_commit", False) is True

    def append_confirmed(self, record: dict) -> bool:
        """Require one committed record. Queue admission and collapsed repeats cannot confirm it."""
        name = _record_name(record)
        if name is None:
            self._count_bad_record()
            return False
        return self._submit(name, record, None, from_record=False, confirmed=True) > 0

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        journal = _journal_name(journal)
        if not isinstance(journal, str) or not journal:
            self._count_bad_record()
            return 0
        for key in _RECORD_CONSUMED:
            fields.pop(key, None)
        return self._submit(journal, fields, event, from_record=True)

    def append_records(self, records: list[dict]) -> int:
        """Пачка на потоке вызывающего: один ``write_batch`` на хранилище (contract-v1, 1.1a)."""
        if not isinstance(records, list):
            self._count_bad_record()
            return 0
        records = _elements(records)  # снимок: писатель вправе дописывать список во время обхода
        if not records:
            return 0
        start = time.monotonic()  # 1.5i: срок W sync-журналов — от входа в вызов
        if not self._enter():
            self._reject_closed_batch(records)
            return 0
        try:
            # сводки — раньше разбора пачки и замков групп (поправка 54); blocked — замок серий не взят за W
            blocked = self._close_batch_series(records, start)
            groups = self._accept_batch(records)
            if blocked:
                self._lose_blocked(groups, blocked)
            total = 0
            for items in groups.values():
                if not items:
                    continue  # все записи группы сняты _lose_blocked
                total += self._write_group(items, self._group_deadline(items, start))
            return total
        except Exception as exc:  # noqa: BLE001 — ни одна операция не бросает наружу (Д4)
            # только имя класса: текст и трассировка исключения могут нести значения записей (поправка 23)
            _log.error("пачка журнала не разобрана (%s)", type(exc).__name__)
            return 0
        finally:
            self._leave()

    def _reject_closed_batch(self, records: list) -> None:
        for record in records:
            name = _record_name(record)
            if name is None:
                self._count_bad_record()
            elif name.startswith(RESERVED_PREFIX):
                self._count_reserved()
            elif (name := self._admissible(name)) is not None:
                state = self._state(name)
                with self._stats_lock:
                    state.rejected_closed += 1

    def _accept_batch(self, records: list) -> dict[str, list[tuple[_JournalState, dict]]]:
        """Разобрать элементы пачки по порядку; принятые — по группам хранилищ."""
        groups: dict[str, list[tuple[_JournalState, dict]]] = {}
        for record in records:
            name = _record_name(record)
            if name is None:
                self._count_bad_record()
                continue
            if name.startswith(RESERVED_PREFIX):
                self._count_reserved()
                continue
            name = self._admissible(name)
            if name is None:
                continue
            try:
                state = self._state(name)
                if not state.passport.enabled:
                    with self._stats_lock:
                        state.disabled += 1
                    continue
                envelope = self._accept(state, record, None, from_record=False)
                self._admit(state, envelope)
            except Exception as exc:  # noqa: BLE001 — негодный элемент не роняет пачку
                _log.error("журнал %r: запись пачки не разобрана (%s)", name, type(exc).__name__)  # поправка 23
                self._count_bad_record()
                continue
            if state.storage is None:
                with self._stats_lock:
                    state.lost_sink += 1
                continue
            groups.setdefault(state.storage_name, []).append((state, envelope))
        return groups

    def _lose_blocked(self, groups: dict[str, list[tuple[_JournalState, dict]]], blocked: set[str]) -> None:
        """Записи пачки журналов, чей замок серий не взят за срок ``W``: не пишутся, ``lost_sink`` +1 (1.5i).

        Записи уже приняты (``_accept_batch``): ``accepted = written + lost_sink`` сохраняется. Строка лога —
        раз на журнал, после разбора.
        """
        lost: dict[str, _JournalState] = {}
        for storage_name, items in groups.items():
            kept: list[tuple[_JournalState, dict]] = []
            for state, envelope in items:
                if state.name in blocked:
                    lost.setdefault(state.name, state)
                    with self._stats_lock:
                        state.lost_sink += 1
                else:
                    kept.append((state, envelope))
            groups[storage_name] = kept
        for state in lost.values():
            self._say_failure(self._note_failure(state, state.storage_name, "write", _name_lock_timeout()))

    def _group_deadline(self, items: list[tuple[_JournalState, dict]], start: float) -> float | None:
        """Срок ``W`` пачки группы (1.5i): в группе есть ``sync``-журнал и хранилище ``ISyncWait`` — ``start + W``.

        Группа только из ``queued`` — ``None``: прежний ``write_batch`` и ``busy_timeout_sec`` хранилища.
        """
        if all(state.delivery == DELIVERY_QUEUED for state, _ in items):
            return None
        wait = self._sync_waits.get(items[0][0].storage_name)
        return None if wait is None else start + wait

    def _write_group(self, items: list[tuple[_JournalState, dict]], deadline: float | None = None) -> int:
        """Один ``write_batch`` группы под замками имён ``sync``-журналов по ``sorted(имя)``.

        1.5i: ``deadline`` (``_group_deadline``) — замки имён и ``write_batch_sync`` в остатке срока ``W``; замок
        не взят — хранилище не зовётся, вся группа — ``lost_sink`` с ``ProcessLockTimeout``. ``None`` — как до 1.5i.
        """
        storage = items[0][0].storage
        envelopes = [envelope for _, envelope in items]
        locked = {state.name: state for state, _ in items if state.delivery != DELIVERY_QUEUED}
        failure: Exception | None = None
        notices: list = []
        written = 0
        with contextlib.ExitStack() as stack:
            taken = True
            for name in sorted(locked):
                lock = locked[name].lock
                if not self._take(lock, deadline):
                    taken, failure = False, _name_lock_timeout()
                    break
                stack.callback(lock.release)
            if taken:
                with collecting_notices() as notices:
                    try:
                        if deadline is None:
                            written = _written_count(storage.write_batch(envelopes))
                        else:
                            rest = deadline - time.monotonic()
                            written = _written_count(storage.write_batch_sync(envelopes, rest))
                    except Exception as exc:  # noqa: BLE001 — отказ хранилища: lost_sink группе, без повтора
                        written = 0
                        failure = exc
        for notice in notices:  # строки хранилища — после замков имён
            say_notice(notice)
        written = min(max(written, 0), len(items))  # короткий возврат: первые n записаны
        losers: dict[str, _JournalState] = {}
        with self._stats_lock:
            for index, (state, _) in enumerate(items):
                if index < written:
                    state.written += 1
                else:
                    state.lost_sink += 1
                    losers[state.name] = state
        for state in losers.values():  # строки лога — вне замков имён
            self._say_failure(self._note_failure(state, state.storage_name, "write", failure))
        return written

    def _count_bad_record(self) -> None:
        with self._stats_lock:
            self._bad_records += 1

    def _count_command_untagged(self) -> None:
        """Отказ команды, для которой нет цели: писать некуда (зовёт ``command_events``)."""
        with self._stats_lock:
            self._command_untagged += 1

    def _note_ignored_route(self, command: str, target: str) -> None:
        """Маршрут ``command`` не читается: цель без маршрута защищённая (1.5a, решение Г; зовёт ``command_events``).

        ``command`` — ключ таблицы ``routes``, набор не длиннее её. Строка лога — раз на команду, вне замка;
        значение маршрута не печатается.
        """
        with self._stats_lock:
            first = command not in self._ignored_routes
            self._ignored_routes[command] = target
        if first:
            _log.warning("маршрут отказов команды %r не читается: цель защищённая, пишется в %r", command, target)

    def _count_command_route_off(self) -> None:
        """Отказ команды с маршрутом «не писать» (зовёт ``command_events``)."""
        with self._stats_lock:
            self._command_route_off += 1

    def _command_target(self, target: Any) -> str | None:
        """Имя журнала, куда писать отказ, или ``None`` (зовёт ``command_events`` на потоке команды).

        Годна объявленная паспортом ``queued``-цель: ``sync`` держала бы отказывающий поток на время записи
        (поправка 34). Негодная (не ``str``, имя на ``_``, не объявлена, не ``queued``) → ``command_route_bad``
        +1 и WARNING раз на цель; выключенная годная → ``None`` без счётчиков. Только чтение состояния:
        ``journals()`` и ``passport()`` не зовутся.
        """
        if isinstance(target, str):  # раньше обращения к dict: цель из tag бывает нехешируемой
            name = str.__str__(target)
            state = None if name.startswith(RESERVED_PREFIX) else self._states.get(name)
            if state is not None and state.known and state.delivery == DELIVERY_QUEUED:
                return name if state.passport.enabled else None
            key = name
        else:
            key = type(target).__name__  # значение чужого объекта в лог не идёт
        with self._stats_lock:
            self._command_route_bad += 1
            first = key not in self._warned_targets
            self._warned_targets.add(key)
        if first:  # вне замка: обработчик логов вправе писать в журнал и звать stats()
            # строка строится только здесь: имя бывает огромным, а отказов много
            if isinstance(target, str):
                shown = repr(key[:_TARGET_LOG_CHARS]) + ("…" if len(key) > _TARGET_LOG_CHARS else "")
            else:
                shown = f"типа {key[:_TARGET_LOG_CHARS]}"
            _log.warning(
                "отказы команд: цель %s негодна (нужен объявленный queued-журнал) — записи нет,"
                " дальше только счётчик command_route_bad",
                shown,
            )
        return None

    def _count_reserved(self) -> None:
        with self._stats_lock:
            self._reserved_rejected += 1

    def _admissible(self, name: str) -> str | None:
        """Имя, с которым журнал идёт дальше, или ``None`` — отказ необъявленному (1.5g), уже сосчитан.

        Зовётся до ``_state()``: отклонённое имя состояния не создаёт. В режиме ``reject`` состояния есть только
        у объявленных паспортом имён, поэтому «есть в ``_states``» и «объявлено» — одно и то же.
        """
        if not self._reject_undeclared:
            return name
        plain = str.__str__(name)  # подкласс str со своим __hash__ не обходит проверку
        if plain in self._states:
            return plain
        self._reject_undeclared_name(plain)
        return None

    def _reject_undeclared_name(self, name: str) -> None:
        """``undeclared_rejected`` +1; строка лога — раз на имя, первым 32 именам, вне ``_stats_lock``."""
        shown = _clean_str(name[:_UNDECLARED_NAME_CHARS])  # замена суррогатов длину не меняет
        with self._stats_lock:
            self._undeclared_rejected += 1
            first = shown not in self._undeclared_named and len(self._undeclared_named) < _UNDECLARED_NAMES_MAX
            if first:
                self._undeclared_named.add(shown)  # до строки лога: обработчик вправе писать то же имя
        if first:
            _log.warning("журнал %r не объявлен паспортом — запись отклонена (undeclared: reject)", shown)

    def _enter(self) -> bool:
        with self._gate:
            if self._closed:
                return False
            self._inflight += 1
            return True

    def _leave(self) -> None:
        with self._gate:
            self._inflight -= 1
            if self._inflight == 0:
                self._gate.notify_all()

    def _deadline(self, state: _JournalState, start: float) -> float | None:
        """Срок ``W`` записи ``sync`` (1.5i): ``start + W`` у хранилища ``ISyncWait``, иначе ``None`` (ждать)."""
        if state.delivery == DELIVERY_QUEUED or state.storage is None:
            return None
        wait = self._sync_waits.get(state.storage_name)
        return None if wait is None else start + wait

    @staticmethod
    def _take(lock: Any, deadline: float | None) -> bool:
        """Взять замок: ``deadline`` ``None`` — ждать; иначе с остатком срока, истёк — ``False``.

        Истёкший срок — ``False`` и при своём ``RLock``: сводки прохода, не успевшие в ``W``, не пишутся.
        """
        if deadline is None:
            return lock.acquire()
        rest = deadline - time.monotonic()
        if rest <= 0:
            return False
        return lock.acquire(timeout=min(rest, threading.TIMEOUT_MAX))

    def _submit(self, name: str, fields: dict, event: Any, *, from_record: bool, confirmed: bool = False) -> int:
        """Ядро ``append`` и ``record``: вернуть ``seq`` принятой записи или 0."""
        if name.startswith(RESERVED_PREFIX):  # раньше close и enabled (CTO §B п. 4)
            self._count_reserved()
            return 0
        name = self._admissible(name)  # после ``_``-имён и до close: отказ не создаёт состояния
        if name is None:
            return 0
        if not self._enter():
            state = self._state(name)
            with self._stats_lock:
                state.rejected_closed += 1
            return 0
        try:
            return self._submit_open(name, fields, event, from_record, confirmed=confirmed)
        except Exception as exc:  # noqa: BLE001 — ни одна операция не бросает наружу (Д4)
            _log.error("журнал %r: запись не разобрана (%s)", name, type(exc).__name__)  # поправка 23
            self._count_bad_record()
            return 0
        finally:
            self._leave()

    def _submit_open(self, name: str, fields: dict, event: Any, from_record: bool, *, confirmed: bool = False) -> int:
        start = time.monotonic()  # 1.5i: срок W sync-записи — от входа в вызов
        state = self._state(name)
        passport = state.passport
        if not passport.enabled:
            with self._stats_lock:
                state.disabled += 1
            return 0
        envelope = self._accept(state, fields, event, from_record)  # разбор и verify — вне замка серий
        collapsing = passport.collapse_sec > 0 and envelope["event"] in passport.collapse_events
        if confirmed and (not self.can_confirm(name) or collapsing or envelope["data"].get("_truncated")):
            self._count_bad_record()
            return 0
        deadline = self._deadline(state, start)
        deferred: _Deferred = []
        try:
            if not collapsing and not state.series:  # сегодняшний путь: замок серий не берётся
                self._admit(state, envelope)
                return self._send(state, envelope, deferred, deadline)
            if not self._take(state.lock, deadline):  # замок серий не взят за W: запись принята и потеряна
                self._admit(state, envelope)
                with self._stats_lock:
                    state.lost_sink += 1
                line = self._note_failure(state, state.storage_name, "write", _name_lock_timeout())
                if line is not None:
                    deferred.append(line)
                return 0
            try:
                return self._submit_series(state, envelope, collapsing, deferred, deadline)
            finally:
                state.lock.release()
        finally:
            self._warn_deferred(state, deferred)  # строки лога — после выхода из замка (поправка 54)

    def _submit_series(
        self,
        state: _JournalState,
        envelope: dict,
        collapsing: bool,
        deferred: _Deferred,
        deadline: float | None = None,
    ) -> int:
        """Шаги 2.1–2.4 «Запись в журнал со схлопыванием» (поправка 54); зовётся под ``state.lock``.

        ``deadline`` — срок ``W`` вызова (1.5i): сводки и сама запись пишутся в его остатке.
        """
        self._close_series(state, _expired(state), deferred, deadline)  # 2.1: срок — раньше сравнения ключа
        key = tuple(envelope[field] for field in _SERIES_KEY) if collapsing else None
        full = False
        if key is not None:
            series = state.series.get(key)
            if series is None and len(state.series) >= COLLAPSE_MAX_SERIES:  # 2.3: закрыть открытую раньше всех
                self._close_series(state, [next(iter(state.series.items()))], deferred, deadline)
                # Хранилище могло писать в журнал изнутри write_batch сводки: таблица читается заново
                # (ревью стадии 5, п. 2). Повтор не регистрируется поверх открытой серии; таблица, снова
                # полная, — запись идёт без серии (второго вытеснения нет: обход без границы).
                series = state.series.get(key)
                full = series is None and len(state.series) >= COLLAPSE_MAX_SERIES
            if series is not None:  # 2.2: повтор — ни seq, ни accepted, ни хранилища, ни очереди
                series.repeats += 1
                series.last_ts = envelope["ts"]
                with self._stats_lock:
                    state.collapsed += 1
                return series.result
        self._admit(state, envelope)  # 2.4: обычный путь
        if key is None or full:
            return self._send(state, envelope, deferred, deadline)
        series = _Series(envelope)
        state.series[key] = series  # до записи: хранилище, пишущее в журнал изнутри write_batch, видит серию
        series.result = self._send(state, envelope, deferred, deadline)
        return series.result

    def _close_series(
        self,
        state: _JournalState,
        items: list[tuple[tuple, _Series]],
        deferred: _Deferred,
        deadline: float | None = None,
    ) -> None:
        """Закрыть серии: снять из таблицы, затем сводка при ``repeats >= 1``; зовётся под ``state.lock``.

        ``deadline`` (1.5i) — общий срок ``W`` на проход: сводка после срока не пишется (``lost_sink``).
        """
        for key, series in items:
            if state.series.get(key) is not series:
                continue  # уже закрыта вложенным вызовом (хранилище писало в журнал изнутри write_batch)
            del state.series[key]
            if series.repeats >= 1:
                self._write_summary(state, series, deferred, deadline)

    def _write_summary(
        self, state: _JournalState, series: _Series, deferred: _Deferred, deadline: float | None = None
    ) -> None:
        """Сводка серии мимо ``_envelope`` и ``verify``: свой ``seq``, путь записи журнала (поправка 54)."""
        envelope = dict(series.first)
        for field in _SUMMARY_DEFAULTS:
            envelope[field] = ENVELOPE_V1_FIELDS[field]
        envelope["v"] = 1
        envelope["process"] = self._process
        envelope["boot"] = self._boot
        envelope["node"] = self._node
        envelope["ts"] = series.last_ts
        envelope["repeats"] = series.repeats
        envelope["data"] = {"collapse": {"first_ts": series.first_ts, "first_seq": series.first_seq}}
        self._admit(state, envelope)
        self._send(state, envelope, deferred, deadline)

    def _sweep_series(
        self,
        state: _JournalState,
        *,
        timeout: float | None,
        expired_only: bool = False,
        always: bool = False,
        deadline: float | None = None,
    ) -> bool:
        """Закрыть серии журнала под его замком: ``timeout`` ``None`` — ждать, иначе срок; ``False`` — не взят.

        Закрываются серии, открытые к моменту взятия замка: серия, которую хранилище открыло изнутри
        ``write_batch`` сводки, остаётся до следующего закрытия (иначе обход без конца). ``always`` — брать
        замок и при пустой таблице: пишущий под замком мог снять серию и ещё писать её сводку (``close``).
        Срок ожидания ограничен сверху ``threading.TIMEOUT_MAX`` (``math.inf`` и 1e7 — не ``OverflowError``).
        ``deadline`` (1.5i, только поток писателя) — срок ``W``: замок и все сводки прохода в его остатке;
        ``close``, ``flush`` и уборка его не дают.
        """
        if not state.series and not always:
            return True
        if deadline is not None:
            locked = self._take(state.lock, deadline)
        elif timeout is None:
            locked = state.lock.acquire()
        else:
            locked = state.lock.acquire(timeout=min(max(0.0, timeout), threading.TIMEOUT_MAX))
        if not locked:
            return False
        deferred: _Deferred = []
        try:
            items = _expired(state) if expired_only else list(state.series.items())
            self._close_series(state, items, deferred, deadline)
        finally:
            state.lock.release()
            self._warn_deferred(state, deferred)
        return True

    def _close_all_series(self, deadline: float, what: str) -> None:
        """``flush`` и ``close``: все открытые серии всех журналов, замок — с остатком срока (поправка 54)."""
        for state in list(self._states.values()):
            # close берёт замок и при пустой таблице у журнала со схлопыванием (ревью стадии 5, п. 3)
            always = what == "close" and bool(state.passport.collapse_events)
            try:
                if not self._sweep_series(state, timeout=deadline - time.monotonic(), always=always):
                    _log.warning(
                        "журнал %r: %s — замок серий не взят в срок, не сведено серий: %d",
                        state.name,
                        what,
                        len(state.series),
                    )
            except Exception as exc:  # noqa: BLE001 — сбой одного журнала не роняет соседей
                _log.warning("журнал %r: %s — сводки не записаны (%s)", state.name, what, type(exc).__name__)

    def _close_expired_series(self, journal: str | None) -> None:
        """``purge_expired``: истёкшие серии; замок не ждётся — занят, сводки до следующего такта."""
        for state in list(self._states.values()):
            if journal is not None and state.name != journal:
                continue
            try:
                self._sweep_series(state, timeout=0.0, expired_only=True)
            except Exception as exc:  # noqa: BLE001 — сбой одного журнала не роняет соседей
                _log.warning("журнал %r: сводки уборки не записаны (%s)", state.name, type(exc).__name__)

    def _close_batch_series(self, records: list, start: float | None = None) -> set[str]:
        """``append_records``: у журналов пачки — все серии, по одному замку за раз (поправка 54).

        1.5i: у ``sync``-журнала на хранилище ``ISyncWait`` замок и сводки — в сроке ``W`` от ``start``; замок не
        взят — имя в возврате (записи пачки этого журнала теряются, ``ProcessLockTimeout``).
        """
        blocked: set[str] = set()
        if not any(state.series for state in list(self._states.values())):
            return blocked  # серий нет ни у одного журнала: пачка не платит за разбор имён (ревью стадии 5, п. 6)
        names = dict.fromkeys(name for name in map(_record_name, records) if name is not None)
        for name in names:
            state = self._states.get(name)
            if state is None:
                continue
            deadline = self._deadline(state, start) if start is not None else None
            try:
                if not self._sweep_series(state, timeout=None, deadline=deadline):
                    blocked.add(name)
            except Exception as exc:  # noqa: BLE001 — сбой сводок не роняет пачку
                _log.warning("журнал %r: сводки перед пачкой не записаны (%s)", name, type(exc).__name__)
        return blocked

    def _warn_deferred(self, state: _JournalState, deferred: _Deferred) -> None:
        """Отложенные строки лога — после замка серий; метка вытеснения — голос очереди (поправка 57).

        Кортеж — строка хранилища, забранная сборщиком вокруг ``write_batch`` (1.5g).
        """
        for message in deferred:
            if isinstance(message, tuple):
                say_notice(message)
            elif message == _QUEUE_OVERFLOW:
                if state.worker is not None:
                    state.worker.voice_overflow()
            elif message == _QUEUE_THREAD_FAILED:
                if state.worker is not None:
                    state.worker.voice_thread_failure()
            else:
                self._say_failure(message)

    def _accept(self, state: _JournalState, fields: dict, event: Any, from_record: bool) -> dict:
        """Разбор входа и проверка автора (``append``, ``record``, пачка); ``seq`` и ``accepted`` — ``_admit``.

        Раздельно с 1.1c: повтор серии проходит разбор и ``verify``, но ``seq`` не расходует (поправка 54).
        Окно ``ts`` писателя (1.5g) — после проверки автора: ``verify`` получает ``ts`` до замены.
        """
        envelope, credential, writer_ts = self._envelope(state.name, fields, event, from_record, self._process)
        self._check_author(state, envelope, credential)
        if writer_ts:  # ts, поставленный самим журналом, окном не проверяется
            self._apply_ts_window(envelope)
        self._classify(state, envelope)  # после verify: проверяющий видел подсказку писателя, не итог (1.8)
        return envelope

    def _classify(self, state: _JournalState, envelope: dict) -> None:
        """Группа записи (1.8, поправки 86, 90): ``envelope["group"]`` — подсказка писателя, затем итог.

        Сбой сортировщика — ``""``, ``classify_failed`` +1, строка WARNING раз на журнал; ``unclassified`` — нет.
        """
        hint = envelope["group"]
        try:
            group, by = self._groups.assign(envelope)
        except Exception as exc:  # noqa: BLE001 — сбой сортировщика запись не теряет
            envelope["group"] = ""
            with self._stats_lock:
                self._classify_failed += 1
                first = not state.classify_warned
                state.classify_warned = True  # до строки лога: обработчик вправе писать в этот журнал
            if first:  # вне замка; бросивший обработчик или фильтр лога запись не теряет — сказать в stderr
                say_notice(
                    (_log, "журнал %r: группа не поставлена (%s) — classify_failed", (state.name, type(exc).__name__))
                )
            return
        envelope["group"] = group
        if group:
            return
        undeclared = bad = 0
        if by == classify.BY_NONE and hint:  # подсказка была и не дала группы (поправка 90, «Счётчики»)
            if classify.is_group_id(hint):
                undeclared = 1
            else:
                bad = 1
        with self._stats_lock:
            state.unclassified += 1
            self._group_hint_undeclared += undeclared
            self._bad_field_values += bad

    def _apply_ts_window(self, envelope: dict) -> None:
        """Число ``ts`` писателя вне ``[now - past, now + future]`` (границы входят) → ``now``, +1 счётчик."""
        past, future = self._ts_past, self._ts_future
        if past is None and future is None:
            return
        now = time.time()  # один отсчёт на обе границы и замену
        ts = envelope["ts"]
        if (past is not None and ts < now - past) or (future is not None and ts > now + future):
            envelope["ts"] = now
            with self._stats_lock:
                self._bad_field_values += 1

    def _admit(self, state: _JournalState, envelope: dict) -> None:
        """Запись принята журналом: ``seq`` на ``(process, journal)`` конверта и ``accepted`` +1."""
        envelope["seq"] = self._next_seq(envelope["process"], state.name)
        with self._stats_lock:
            state.accepted += 1
            if not state.known:
                self._unknown_writes += 1

    def _send(self, state: _JournalState, envelope: dict, deferred: _Deferred, deadline: float | None = None) -> int:
        """Доставка принятой записи: её ``seq`` или 0; строки лога — в ``deferred``, вывод после замка.

        ``deadline`` — срок ``W`` записи ``sync`` (1.5i) или ``None``; очереди ``queued`` не касается.
        """
        seq = envelope["seq"]
        if state.storage is None:
            with self._stats_lock:
                state.lost_sink += 1
            return 0
        if state.worker is not None:
            # Голос о вытеснении — не здесь: _send идёт и под замком серий, а обработчик логов вправе
            # писать в этот журнал и ждать замок (поправка 57). Метка → голос после замка (_warn_deferred).
            result = state.worker.write(envelope, voice=False)
            if result.get("overflowed"):
                deferred.append(_QUEUE_OVERFLOW)
            if result.get("thread_failed"):  # запись принята и ждёт в очереди; голос — после замка
                deferred.append(_QUEUE_THREAD_FAILED)
            if result.get("closed"):
                with self._stats_lock:
                    state.accepted -= 1
                    state.rejected_closed += 1
                    state.closed_drops += 1
                return 0
            return seq
        return seq if self._store(state, envelope, deferred, deadline) else 0

    def _check_author(self, state: _JournalState, envelope: dict, credential: Any) -> None:
        """``author_check`` / ``author_verified`` ставит только библиотека (contract-v1, 1.1a).

        Проверяющий зовётся на потоке писателя, вне замков библиотеки; исключение — запись, которую
        хранилище делает изнутри ``write_batch``: её ``verify`` идёт под замком имени внешней записи.
        Защита от повторного входа — своя у каждого потока (``threading.local``). Запись, которую проверяющий
        сам пишет в журнал изнутри ``verify``, проверяющего второй раз не зовёт (иначе рекурсия
        без дна) и несёт ``verifier_failed``.
        """
        verifier = self._verifier
        if verifier is None:
            envelope["author_check"] = AUTHOR_CHECK_NO_VERIFIER if self._no_verifier else AUTHOR_CHECK_NONE
            envelope["author_verified"] = False
            return
        reason = ""
        check = AUTHOR_CHECK_VERIFIER_FAILED
        if getattr(self._verifying, "active", False):
            reason = "проверяющий пишет в журнал изнутри verify"
        else:
            request = {
                "credential": credential,
                "author": envelope["author"],
                "origin": envelope["origin"],
                "journal": envelope["journal"],
                "event": envelope["event"],
                "op": envelope["op"],
                "subject": envelope["subject"],
                "ts": envelope["ts"],
                "group": envelope["group"],  # подсказка писателя, не итог сортировщика (1.8, поправка 90)
            }
            self._verifying.active = True
            try:
                answer = verifier.verify(request)
                value = answer.get("check") if isinstance(answer, dict) else None
                if isinstance(value, str) and value in _ACCEPTED_CHECKS:
                    check = str.__str__(value)
                else:
                    reason = f"ответ {type(answer).__name__} без check из набора"
            except Exception as exc:  # noqa: BLE001 — из-за проверки запись не отклоняется никогда
                reason = type(exc).__name__  # только имя класса: сообщение может нести секрет
            finally:
                self._verifying.active = False
        envelope["author_check"] = check
        envelope["author_verified"] = check == AUTHOR_CHECK_OK
        if check != AUTHOR_CHECK_VERIFIER_FAILED:
            return
        with self._stats_lock:
            self._verifier_failed += 1
        if not state.verifier_warned:
            state.verifier_warned = True  # до строки лога: обработчик вправе писать в этот журнал
            _log.warning("журнал %r: проверка автора не удалась (%s) — verifier_failed", state.name, reason)

    def _next_seq(self, process: str, name: str) -> int:
        key = (process, name)
        with self._seq_lock:
            value = self._seq.get(key, 0) + 1
            self._seq[key] = value
        return value

    def _store(self, state: _JournalState, envelope: dict, deferred: _Deferred, deadline: float | None = None) -> bool:
        """Запись под замком имени. ``deadline`` (1.5i): замок — с остатком срока ``W``, не взят — хранилище не
        зовётся (``ProcessLockTimeout``); взят — ``write_batch_sync`` с остатком. ``None`` — как до 1.5i."""
        storage = state.storage  # не None: проверено в _send
        failure: Exception | None = None
        notices: list = []
        written = 0
        if not self._take(state.lock, deadline):
            failure = _name_lock_timeout()
        else:
            try:
                with collecting_notices() as notices:
                    try:
                        if deadline is None:
                            written = _written_count(storage.write_batch([envelope]))
                        else:
                            rest = deadline - time.monotonic()
                            written = _written_count(storage.write_batch_sync([envelope], rest))
                    except Exception as exc:  # noqa: BLE001 — отказ хранилища: False и lost_sink
                        written = 0
                        failure = exc
            finally:
                state.lock.release()
        deferred.extend(notices)  # строки хранилища — тоже после замка имени (выводит зовущий)
        with self._stats_lock:
            if written >= 1:
                state.written += 1
            else:
                state.lost_sink += 1
        if written < 1:  # failure None — короткий возврат без исключения
            # строка лога — вне замка имени (её выводит зовущий): обработчик логов вправе писать в этот журнал
            line = self._note_failure(state, state.storage_name, "write", failure)
            if line is not None:
                deferred.append(line)
        return written >= 1

    def _drain_sink(self, state: _JournalState):
        """Сток воркера ``queued``-журнала: повтор пачки, исключение не выходит наружу."""

        def drain(chunk: list[dict]) -> int:
            storage = state.storage
            attempts = 1 + max(0, int(state.passport.retry))
            failure: BaseException | None = None
            for attempt in range(attempts):
                if attempt:
                    time.sleep(_RETRY_PAUSES_SEC[min(attempt, len(_RETRY_PAUSES_SEC)) - 1])
                    with self._stats_lock:
                        state.retried += 1
                try:
                    written = _written_count(storage.write_batch(chunk))
                except Exception as exc:  # noqa: BLE001 — повтор, потом потеря
                    failure = exc
                    continue
                if written < len(chunk):  # короткий возврат: без повтора
                    self._say_failure(self._note_failure(state, state.storage_name, "write", None))
                return written
            self._say_failure(self._note_failure(state, state.storage_name, "write", failure))
            return 0

        return drain

    # -- причина отказа (1.5e) ----------------------------------------------

    def _note_failure(
        self, state: _JournalState | None, storage_name: str, op: str, failure: BaseException | None
    ) -> str | None:
        """Запомнить отказ и вернуть строку лога, которую пора сказать, или ``None``. Не бросает.

        Ставит ``last_error`` журнала (``state``) и ``storage_errors`` хранилища. Слот повтора строки —
        на пару «журнал и операция», без ``state`` — «хранилище и операция» (поправка 84); ключ слота
        ``(cause, code)``: строка, если он отличен от прошлой строки слота или прошло
        ``_FAILURE_REPEAT_SEC``. ``failure`` ``None`` — короткий возврат ``write_batch``. Печатает зовущий
        (``_say_failure``) вне замков: обработчик логов вправе писать в журнал.
        """
        try:
            cause, code = ("ShortWrite", "") if failure is None else describe_failure(failure)
            key = (cause, code)
            with self._stats_lock:
                error = {"op": op, "cause": cause, "code": code, "ts": time.time()}
                self._storage_errors[storage_name] = error
                if state is not None:
                    state.last_error = dict(error)
                    slots, slot = state.voiced, op
                else:
                    slots, slot = self._storage_voiced, (storage_name, op)
                voiced = slots.get(slot)
                now = time.monotonic()
                if voiced is not None and voiced[0] == key and now - voiced[1] < _FAILURE_REPEAT_SEC:
                    return None
                slots[slot] = (key, now)
            subject = f"журнал {state.name!r}" if state is not None else f"хранилище журнала {storage_name!r}"
            word, verb = _FAILURE_WORDS[op]
            return f"{subject}: {word} {verb}: {cause} {code}".rstrip()
        except Exception:  # noqa: BLE001 — диагностика не роняет путь отказа
            return None

    def _say_failure(self, line: str | None) -> None:
        if line is not None:
            _log.warning("%s", line)

    def _envelope(self, name: str, fields: dict, event: Any, from_record: bool, process: str) -> tuple[dict, Any, bool]:
        """Конверт по разбору входа, ``credential`` писателя (только вход: в конверт не идёт) и признак
        «``ts`` конверта — число писателя»."""
        credential: Any = None
        envelope = dict(ENVELOPE_V1_FIELDS)
        envelope["v"] = 1
        lossy = [0]  # str() поля или ключа писателя бросил → data_normalized (поправка 19)
        envelope["journal"] = _field_str(str(name), "", lossy)
        envelope["process"] = process
        envelope["boot"] = self._boot
        envelope["node"] = self._node
        bad = 0
        ts: Any = None
        source: Any = None
        level: Any = None
        level_no: Any = None
        data_in: Any = None
        extras: dict[Any, Any] = {}
        for key, value in _pairs(fields):  # запись писателя — со снимка (поправка 6)
            if key in _STRING_FIELDS:
                envelope[key] = _field_str(value, ENVELOPE_V1_FIELDS[key], lossy)
                if key == "level":
                    level = value  # level_no считается по исходному объекту (поправка 25)
            elif key == "ts":
                ts = value
            elif key == "source":
                source = value
            elif key == "level_no":
                level_no = value
            elif key in ("ref_seq", "dur_ms"):
                if value is None:
                    envelope[key] = ENVELOPE_V1_FIELDS[key]
                elif _is_number(value) and (key != "ref_seq" or -_INT64_BOUND <= int(value) < _INT64_BOUND):
                    envelope[key] = int(value) if key == "ref_seq" else float(value)
                else:
                    envelope[key] = ENVELOPE_V1_FIELDS[key]
                    bad += 1
            elif key == "data":
                data_in = value
            elif key == "group":  # подсказка группы (1.8): не в data; None и "" — подсказки нет
                if isinstance(value, str):
                    envelope["group"] = _field_str(value, "", lossy)
                elif value is not None:
                    bad += 1
            elif key == _CREDENTIAL:
                credential = value  # объект писателя как есть — только проверяющему
            elif key in _SILENT_KEYS:
                continue
            else:
                extras[key] = value  # в том числе свой seq писателя
        if from_record:
            envelope["event"] = _field_str(event, "", lossy)
        # level_no (поправка 19): нет или None → из level без счётчика; целое в 0…24 — как есть;
        # прочее → из level и bad_field_values +1
        explicit = _scale_level_no(level_no)
        if explicit is None and level_no is not None:
            bad += 1
        envelope["level_no"] = explicit if explicit is not None else _severity(level)
        writer_ts = False
        if ts is None:
            envelope["ts"] = time.time()
        elif _is_number(ts):
            envelope["ts"] = float(ts)
            writer_ts = True
        else:
            envelope["ts"] = time.time()
            bad += 1
        envelope["source"] = process if source is None or source == "" else _field_str(source, process, lossy)
        data = {} if data_in is None else dict(_pairs(data_in)) if isinstance(data_in, dict) else {"value": data_in}
        for key, value in extras.items():
            # занятый ключ: имя через _norm_key — его str() бросил → "extra.None" и lossy +1 (поправка 19)
            data[f"extra.{_norm_key(key, lossy)}" if key in data else key] = value
        envelope["data"], normalized = _normalized(data)
        normalized += lossy[0]
        if bad or normalized:
            with self._stats_lock:
                self._bad_field_values += bad
                self._data_normalized += normalized
        return envelope, credential, writer_ts

    # -- чтение ------------------------------------------------------------

    def read(self, q: dict) -> dict:
        try:
            return self._read(q)
        except Exception as exc:  # noqa: BLE001 — ни одна операция не бросает наружу
            # только причина и код: текст исключения может нести значения записей (ревью 1.1b)
            detail = _failure_text(exc)
            _log.warning("чтение журнала не удалось (%s)", detail)
            return self._error_page(q, ERROR_STORAGE, detail)

    def _read(self, q: Any) -> dict:
        if not isinstance(q, dict):
            return self._error_page(q, ERROR_BAD_QUERY, "запрос не dict")
        unknown = sorted(str(k) for k in q if k not in QUERY_KEYS)
        if unknown:
            return self._error_page(q, ERROR_BAD_QUERY, f"неизвестные ключи запроса: {unknown}")
        journal = q.get("journal")
        if isinstance(journal, list):
            return self._error_page(q, ERROR_UNSUPPORTED, "список журналов — задача 2.5")
        if not isinstance(journal, str) or not journal:
            return self._error_page(q, ERROR_BAD_QUERY, "нет 'journal'")
        limit = q.get("limit", LIMIT_DEFAULT)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= LIMIT_MAX:
            return self._error_page(q, ERROR_BAD_QUERY, f"'limit' вне 1…{LIMIT_MAX}")
        after = q.get("after")
        if after is not None and not isinstance(after, str):
            return self._error_page(q, ERROR_BAD_QUERY, "'after' не строка")
        if "fields" in q:
            return self._error_page(q, ERROR_UNSUPPORTED, "'fields' не реализован")
        state = self._states.get(journal)
        storage_name = state.storage_name if state is not None else self._default
        storage = self._storage_of(journal)
        if storage is None:
            with self._stats_lock:
                error = self._storage_errors.get(storage_name)
            detail = f"{error['cause']} {error['code']}".strip() if error else "хранилище журнала не поднялось"
            return self._error_page(q, ERROR_STORAGE, detail)
        # Копия без пропуска (1.1f): хранилище ``credential`` не видит, запрос вызывающего цел. Права после 1.0
        # проверяются здесь, до хранилища.
        query = {key: value for key, value in q.items() if key != "credential"}
        try:
            page = storage.read(query)
        except Exception as exc:  # noqa: BLE001 — отказ хранилища → storage_error, detail — причина и код
            self._say_failure(self._note_failure(state, storage_name, "read", exc))
            return self._error_page(q, ERROR_STORAGE, _failure_text(exc))
        if not isinstance(page, dict):
            return self._error_page(q, ERROR_STORAGE, f"хранилище вернуло {type(page).__name__}")
        out = dict(page)
        out["v"] = 1
        out.setdefault("records", [])
        out.setdefault("has_more", False)
        out.setdefault("lost", False)
        out.setdefault("error", None)
        if not isinstance(out.get("next"), str):
            out["next"] = after if isinstance(after, str) else ""
        out["dropped"] = self._journal_dropped(journal)
        _cap_page(out)
        return out

    def _error_page(self, q: Any, code: str, detail: str) -> dict:
        after = q.get("after") if isinstance(q, dict) else None
        journal = q.get("journal") if isinstance(q, dict) else None
        return {
            "v": 1,
            "records": [],
            "next": after if isinstance(after, str) else "",
            "has_more": False,
            "lost": False,
            "dropped": self._journal_dropped(journal) if isinstance(journal, str) else 0,
            "error": {"code": code, "detail": detail},
        }

    def _storage_of(self, journal: str) -> IJournalStorage | None:
        state = self._states.get(journal)
        return state.storage if state is not None else self._storages.get(self._default)

    def _journal_dropped(self, journal: str) -> int:
        state = self._states.get(journal)
        if state is None:
            return 0
        counters = self._counters(state)
        return counters["dropped_queue"] + counters["lost_sink"]

    def capabilities(self, journal: str) -> dict:
        try:
            storage = self._storage_of(journal)
            caps = storage.capabilities() if storage is not None else {}
            return dict(caps) if isinstance(caps, dict) else {}
        except Exception as exc:  # noqa: BLE001
            _log.warning("capabilities(%r) не получены: %s", journal, type(exc).__name__)
            return {}

    def passport(self, journal: str) -> dict:
        try:
            state = self._states.get(journal)
            if state is None:
                return JournalPassport(storage=self._default).model_dump()
            out = state.passport.model_dump()
            out["storage"] = state.storage_name
            return out
        except Exception as exc:  # noqa: BLE001
            _log.warning("passport(%r) не получен: %s", journal, type(exc).__name__)
            return {}

    # -- уборка ------------------------------------------------------------

    def purge_expired(self, now: float | None = None, *, journal: str | None = None) -> int:
        """Такт уборки; ``journal`` сужает тот же такт до одного журнала (поправка 18).

        Суженный вызов — фильтр того же цикла, не вторая копия правила: удаляет ровно то, что такт
        удалил бы у этого журнала, соседей не трогает и ``last_sweep_ts`` не меняет (не полный такт).

        Срок и потолок (Д7, задача 1.5): хранилище в памяти — свой паспорт; общее — ``storage.policy()``
        ``["journals"][имя]``, журнала нет в политике — не удаляется; ``policy()`` дал ``{}`` или бросил — без
        удаления, ``sweep_without_policy`` +1 на хранилище за вызов, строка лога раз на хранилище;
        ``retention=False`` не убирается. П3 (1.5f): ревизия политики не своя — больший из (политика, свой паспорт).

        Часы (1.5f, поправка 78, В3): без ``now`` — отсчёт начала такта для хранилищ без ``IAgeClock`` и
        ``last_sweep_ts``; у хранилища с ``IAgeClock`` свой отсчёт после возврата ``age_clock()``; оно —
        ``purge_aged`` по шагу ``age_step``, полный такт затем ``advance_age_clock``; прочие — ``ts`` старше
        ``min(w, wall0 + (m − mono0)) − срок``. С ``now`` — ``ts`` старше ``now − срок``, часы возраста не трогаются.
        """
        try:
            # Отсчёт начала такта: хранилища без IAgeClock и last_sweep_ts (В3); явный now — часы вызывающего.
            if now is None:
                wall, mono, moment = time.time(), time.monotonic(), None
            else:
                wall = mono = None
                moment = float(now)
            # Сводки истёкших серий: любой журнал, вид хранилища и паспорт срока не важны; после close — нет.
            if self._enter():
                try:
                    self._close_expired_series(journal)
                finally:
                    self._leave()
            total = 0
            for storage_name, states in self._purge_groups(journal).items():
                total += self._sweep_storage(storage_name, states, moment, wall, mono, full=journal is None)
            if journal is None:
                self._last_sweep_ts = moment if moment is not None else wall
            return total
        except Exception:  # noqa: BLE001
            _log.resolve().exception("уборка журнала не удалась")
            return 0

    def _purge_groups(self, journal: str | None) -> dict[str, list[_JournalState]]:
        """Хранилище → его журналы в порядке паспортов; полный такт (``journal`` ``None``) — и хранилища без них."""
        groups: dict[str, list[_JournalState]] = {}
        for state in list(self._states.values()):
            if journal is not None and state.name != journal:
                continue
            if state.known and state.storage is not None:
                groups.setdefault(state.storage_name, []).append(state)
        if journal is None:  # полный такт двигает часы и тех общих хранилищ, где у процесса нет журналов
            for name, storage in self._storages.items():
                if storage is not None:
                    groups.setdefault(name, [])
        return groups

    def purge_periodic(self, interval_sec: float, /) -> int:
        """Такт потока уборки (1.5i): полный ``purge_expired()`` с отметкой прохода общего хранилища.

        Pre: ``interval_sec`` — конечное число ``> 0`` (не ``bool``), иначе ``ValueError`` до любого вызова
            хранилища.
        Post: хранилище ``ISweepStamp`` с политикой своей ревизии (П3) — ``claim_pass(ревизия, interval_sec −
            min(60, interval_sec / 10), time.monotonic)``: ``False`` или исключение — хранилище пропущено (ни
            удаления, ни ``advance_age_clock``; исключение — ``storage_errors.<имя>.op = "purge"``). Чужая или пустая
            ревизия, хранилище без ``ISweepStamp`` — проход как у ``purge_expired()``. Каждый шаг хранилища — внутри
            ``_enter``/``_leave``: закрытый журнал шаг не начинает, ``close`` ждёт идущий. ``stats()["sweep_pass"]``
            — хранилища, где этот вызов спросил отметку. ``last_sweep_ts`` — если цикл не прерван закрытием.
        """
        if not _is_number(interval_sec) or interval_sec <= 0:
            raise ValueError("purge_periodic: интервал — конечное число > 0")
        passes: dict[str, bool] = {}
        try:
            wall, mono = time.time(), time.monotonic()
            if self._enter():  # сводки истёкших серий — как у purge_expired; после close — нет
                try:
                    self._close_expired_series(None)
                finally:
                    self._leave()
            total = 0
            interrupted = False
            for storage_name, states in self._purge_groups(None).items():
                if not self._enter():
                    interrupted = True  # журнал закрыт: следующий шаг не начинается
                    break
                try:
                    total += self._sweep_storage(
                        storage_name, states, None, wall, mono, full=True, interval=interval_sec, passes=passes
                    )
                finally:
                    self._leave()
            if not interrupted:
                self._last_sweep_ts = wall
            return total
        except Exception:  # noqa: BLE001
            _log.resolve().exception("уборка журнала не удалась")
            return 0
        finally:
            with self._stats_lock:
                self._sweep_pass = passes

    def _sweep_storage(
        self,
        storage_name: str,
        states: list[_JournalState],
        moment: float | None,
        wall: float | None,
        mono: float | None,
        *,
        full: bool,
        interval: float | None = None,
        passes: dict[str, bool] | None = None,
    ) -> int:
        """Уборка одного хранилища за такт; отказ любого шага не роняет соседние хранилища.

        Явный ``moment`` — срез по ``ts`` у всех хранилищ, часы возраста не читаются. Иначе общее хранилище с
        ``IAgeClock`` — по точкам часов возраста (``purge_aged``), прочие — по ``min(w, wall0 + (m − mono0))``.
        ``interval`` (1.5i, только ``purge_periodic``): своя ревизия и ``ISweepStamp`` — сперва отметка прохода,
        итог в ``passes``; не взята — ``0`` без удаления и без ``advance_age_clock``.
        """
        storage = self._storages[storage_name]
        mode = _purge_mode(storage)
        if mode == _PURGE_NONE:
            return 0  # retention=False или способности не получены — не убирается
        aged = moment is None and mode == _PURGE_BY_POLICY and isinstance(storage, IAgeClock)
        age_now: float | None = None
        uncounted = 0.0
        clock: dict | None = None
        clock_ok = False
        if aged:
            try:
                clock = storage.age_clock()
                # В3 (вердикт CTO): отсчёт хранилища — после возврата age_clock(), один на хранилище за такт.
                # Отсчёт до чтения отстаёт от соседа, тикнувшего между ними: его точка даёт ложную перезагрузку
                # (m < mono точки) или удвоенный счёт после подмены wall/mono верхней.
                wall, mono = time.time(), time.monotonic()
                age_now, uncounted = age_step(clock, wall, mono, self._clock_gap_max_sec)
                clock_ok = True
            except Exception as exc:  # noqa: BLE001 — по сроку не удаляется, потолок действует
                self._say_failure(self._note_failure(None, storage_name, "purge", exc))
        elif moment is None:
            moment = min(wall, self._wall0 + (mono - self._mono0))
        policy = self._sweep_policy(storage_name, storage) if mode == _PURGE_BY_POLICY and states else None
        current = self._policy_is_own(policy)
        if policy is not None and not current:
            with self._stats_lock:
                self._sweep_policy_mismatch += 1  # П3: на хранилище за вызов
        # 1.5i: отметка — после age_clock() и policy(), до удаления; только своя ревизия и ISweepStamp.
        if interval is not None and current and self._stamped.get(storage_name, False):
            try:
                min_age = interval - min(60.0, interval / 10.0)
                won = bool(storage.claim_pass(self._config_rev, min_age, time.monotonic))
            except Exception as exc:  # noqa: BLE001 — отметка не взята: проход пропущен, соседи убираются
                won = False
                self._say_failure(self._note_failure(None, storage_name, "purge", exc))
            if passes is not None:
                passes[storage_name] = won
            if not won:
                return 0
        total = 0
        for state in states:
            if mode == _PURGE_BY_PASSPORT:
                retention, cap = state.passport.retention_sec, state.passport.cap_rows
            else:
                limits = _policy_limits(policy, state.name)
                if limits is None:
                    continue  # политики нет или журнала в ней нет — не удаляется
                retention, cap = limits if current else _stale_limits(limits, state.passport)
            if retention is None and cap is None:
                continue
            try:
                if aged:
                    before = age_now - retention if age_now is not None and retention is not None else None
                    removed = storage.purge_aged(state.name, before_age=before, keep_last=cap)
                else:
                    older = moment - retention if retention is not None else None
                    removed = storage.purge(state.name, older_than_ts=older, keep_last=cap)
            except Exception as exc:  # noqa: BLE001 — уборка одного журнала не роняет остальные
                # 1.5i: записанные куски до отказа (StorageFailure.removed) — в purged и в возврат
                removed = _written_count(getattr(exc, "removed", 0))
                if removed > 0:
                    with self._stats_lock:
                        state.purged += removed
                    total += removed
                self._say_failure(self._note_failure(state, storage_name, "purge", exc))
                continue
            count = _written_count(removed)
            with self._stats_lock:
                state.purged += count
            total += count
        if aged and clock_ok and full:
            self._advance_age(storage_name, storage, clock, age_now, uncounted, wall, mono)
        return total

    def _advance_age(
        self, storage_name: str, storage: IAgeClock, clock: dict | None, age_now: float, uncounted: float, wall, mono
    ) -> None:
        """Полный такт: поднять часы возраста; расхождение больше часа — строка лога и ``clock_uncounted`` +1."""
        if clock is not None and abs(uncounted) > _CLOCK_UNCOUNTED_LOG_SEC:
            with self._stats_lock:
                self._clock_uncounted += 1
            _log.warning(
                "хранилище журнала %r: часы ПК разошлись с часами возраста на %+.1f сут — не засчитано",
                storage_name,
                uncounted / _DAY_SEC,
            )
        try:
            top = float(storage.advance_age_clock(age_now, wall, mono))
        except Exception as exc:  # noqa: BLE001 — соседние хранилища убираются
            _log.warning(
                "хранилище журнала %r: часы возраста не подняты (%s)",
                storage_name,
                " ".join(describe_failure(exc)).strip(),
            )
            return
        with self._stats_lock:
            self._storage_age[storage_name] = (top, wall - top)

    def _policy_is_own(self, policy: dict | None) -> bool:
        """П3: ревизия политики — ревизия сборки; пустая (у сборки или у политики) своей не считается."""
        if policy is None or not self._config_rev:
            return False
        rev = policy.get("rev")
        return isinstance(rev, str) and str.__str__(rev) == self._config_rev

    def _sweep_policy(self, storage_name: str, storage: IJournalStorage) -> dict | None:
        """Политика общего хранилища для такта; нет её — ``None``, ``sweep_without_policy`` +1."""
        failure: Exception | None = None
        try:
            policy = storage.policy()
        except Exception as exc:  # noqa: BLE001 — сообщение может нести путь; уборка не бросает
            policy, failure = None, exc
        if isinstance(policy, dict) and isinstance(policy.get("journals"), dict):
            return policy
        with self._stats_lock:
            self._sweep_without_policy += 1
        if failure is None:
            self._warn_policy_once(storage_name, "политики нет — общее хранилище не убирается")
        else:
            self._say_failure(self._note_failure(None, storage_name, "policy", failure))
        return None

    def _policy_rev(self, storage_name: str, storage: IJournalStorage | None) -> str:
        """``policy()["rev"]`` хранилища или ``""`` (нет хранилища, политики, ревизии; ``policy()`` бросил)."""
        if storage is None:
            return ""
        try:
            policy = storage.policy()
        except Exception as exc:  # noqa: BLE001 — stats не бросает
            self._warn_policy_once(storage_name, f"{type(exc).__name__} — policy_rev пуст")
            return ""
        rev = policy.get("rev") if isinstance(policy, dict) else None
        return str.__str__(rev) if isinstance(rev, str) else ""

    def _warn_policy_once(self, storage_name: str, what: str) -> None:
        """Строка лога о политике — раз на хранилище за жизнь журнала; только имя и класс, без путей."""
        with self._stats_lock:
            first = storage_name not in self._policy_warned
            self._policy_warned.add(storage_name)
        if first:
            _log.warning("хранилище журнала %r: политика срока не прочитана (%s)", storage_name, what)

    # -- очереди и закрытие -------------------------------------------------

    def flush(self, timeout: float = 2.0) -> dict:
        try:
            deadline = time.monotonic() + max(0.0, float(timeout))
            if self._enter():  # сводки всех серий — до слива очередей; после close — нет (поправка 54)
                try:
                    self._close_all_series(deadline, "flush")
                finally:
                    self._leave()
            for state in list(self._states.values()):
                if state.worker is not None:
                    state.worker.flush(max(0.0, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001
            _log.resolve().exception("flush журнала не удался")
        return self._outcome()

    def close(self, timeout: float = 2.0) -> dict:
        try:
            deadline = time.monotonic() + max(0.0, float(timeout))
            with self._gate:
                if self._closed:
                    return self._outcome()
                self._closed = True
                while self._inflight:  # дождаться пишущих, прошедших проверку «открыт»
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._gate.wait(remaining)
            # сводки открытых серий — мимо проверки «открыт», до закрытия очередей и хранилищ (поправка 54)
            self._close_all_series(deadline, "close")
            for state in list(self._states.values()):
                if state.worker is not None:
                    state.worker.close(max(0.0, deadline - time.monotonic()))
            closed: set[int] = set()
            for storage in self._storages.values():
                if storage is None or id(storage) in closed:
                    continue
                closed.add(id(storage))
                try:
                    storage.close()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("хранилище не закрылось: %s", _failure_text(exc))
        except Exception:  # noqa: BLE001
            _log.resolve().exception("close журнала не удался")
        return self._outcome()

    def _outcome(self) -> dict:
        written = lost = accepted = 0
        for state in list(self._states.values()):
            if state.delivery != DELIVERY_QUEUED:
                continue
            counters = self._counters(state)
            accepted += counters["accepted"]
            written += counters["written"]
            lost += counters["dropped_queue"] + counters["lost_sink"]
        return {"written": written, "lost": lost, "pending": max(0, accepted - written - lost)}

    # -- процесс и статистика -----------------------------------------------

    def start_document_writers(self):
        """Create opt-in writers once in the parent and return a per-spawn channel factory."""
        factories = {}
        paths = set()
        for name, storage in self._storages.items():
            start = getattr(storage, "start_writer", None)
            if not callable(start):
                continue
            path = os.path.normcase(os.path.realpath(self._storage_paths[name]))
            if path in paths:
                raise ValueError("duplicate group commit path")
            paths.add(path)
            factories[name] = (path, start())
        if not factories:
            return None

        def connect():
            return {name: (path, create()) for name, (path, create) in factories.items()}

        return connect

    def bind_document_writers(self, channels):
        for name, (path, channel) in channels.items():
            storage = self._storages.get(name)
            if storage is None or os.path.normcase(os.path.realpath(self._storage_paths[name])) != path:
                raise ValueError("group commit storage mismatch")
            storage.bind_writer(channel)

    def bind_process(self, name: str) -> None:
        try:
            self._process = _field_str(_as_str(name), "", [0])  # колонка process каждой записи
            _register_current(self)
        except Exception:  # noqa: BLE001
            _log.resolve().exception("bind_process не удался")

    def _counters(self, state: _JournalState) -> dict:
        with self._stats_lock:
            accepted, retried = state.accepted, state.retried
            written, lost_sink = state.written, state.lost_sink
            disabled, rejected_closed, closed_drops = state.disabled, state.rejected_closed, state.closed_drops
            collapsed = state.collapsed
            unclassified = state.unclassified
            purged = state.purged
            last_error = dict(state.last_error) if state.last_error is not None else None
        dropped_queue = depth = inflight_on_close = 0  # у sync и без воркера «в полёте» нет (1.5j)
        if state.worker is not None:
            worker = state.worker.counters()
            written += worker["written"]  # state.written у queued — записи пачки мимо очереди
            lost_sink += worker["sink_failed"] + worker["lost_on_close"]  # отданное без ответа — не здесь
            dropped_queue = max(0, worker[_DROPPED_QUEUE] - closed_drops)
            inflight_on_close = worker["inflight_on_close"]
            depth = state.worker.depth
        return {
            "delivery": state.delivery,
            "accepted": accepted,
            "written": written,
            "dropped_queue": dropped_queue,
            "lost_sink": lost_sink,
            "inflight_on_close": inflight_on_close,
            "retried": retried,
            "queue_depth": depth,
            "disabled": disabled,
            "rejected_closed": rejected_closed,
            "collapsed": collapsed,
            "unclassified": unclassified,
            "purged": purged,
            "last_error": last_error,
        }

    def stats(self) -> dict:
        try:
            journals = {str(name): self._counters(state) for name, state in list(self._states.items())}
            groups = self._groups  # одно чтение ссылки: числа разбора неизменны
            with self._stats_lock:
                counters = {
                    "unknown_journal_writes": self._unknown_writes,
                    "reserved_rejected": self._reserved_rejected,
                    "passport_unknown_keys": self._passport_unknown_keys,
                    "passport_bad_values": self._passport_bad_values,
                    "bad_records": self._bad_records,
                    "bad_field_values": self._bad_field_values,
                    "data_normalized": self._data_normalized,
                    "verifier_failed": self._verifier_failed,
                    "command_untagged": self._command_untagged,
                    "command_route_off": self._command_route_off,
                    "command_route_bad": self._command_route_bad,
                    "sweep_without_policy": self._sweep_without_policy,
                    "storage_errors": {
                        name: dict(error) if error is not None else None for name, error in self._storage_errors.items()
                    },
                    "clock_uncounted": self._clock_uncounted,
                    "sweep_policy_mismatch": self._sweep_policy_mismatch,
                    "undeclared_rejected": self._undeclared_rejected,
                    "group_rule_bad": groups.bad,
                    "group_hint_undeclared": self._group_hint_undeclared,
                    "classify_failed": self._classify_failed,
                    "group_unknown_keys": groups.unknown_keys,
                    "sweep_pass": dict(self._sweep_pass),  # 1.5i
                }
                ages = dict(self._storage_age)
            counters["policy_rejected"] = len(self._rejected)  # строки пополняет только конструктор
            counters["rejected_overrides"] = [dict(row) for row in self._rejected]
            storages = {}  # policy() — вне _stats_lock: вызов хранилища
            for name, storage in list(self._storages.items()):
                rev = self._policy_rev(name, storage)
                age, lag = ages.get(name, (None, None))
                storages[name] = {
                    "path": self._storage_paths.get(name, ""),
                    "policy_rev": rev,
                    "policy_current": bool(rev) and rev == self._config_rev,
                    "age": age,
                    "age_lag_sec": lag,
                }
            return {
                "process": self._process,
                "boot": self._boot,
                "journals": journals,
                "storages": storages,
                **counters,
                "last_sweep_ts": self._last_sweep_ts,
                "config_rev": self._config_rev,
            }
        except Exception:  # noqa: BLE001
            _log.resolve().exception("stats журнала не собраны")
            return {}

    # -- каталог, настройка, наблюдатель команд (1.1b) -----------------------

    def journals(self, q: dict | None = None, /) -> dict:
        """Каталог (contract-v1, «Каталог»): снимок состояний под ``_states_lock``, хранилища — вне замка.

        ``q`` — место под права чтения (1.1f): принимается и не читается.

        ``capabilities()`` хранилища зовётся на каждый вызов заново (кэша между вызовами нет: он
        запомнил бы и отказ), в пределах одного вызова — один раз на хранилище.
        """
        routes = self._routes
        groups = self._groups
        with self._stats_lock:
            ignored = dict(self._ignored_routes)
        head = {
            "v": 1,
            "process": self._process,
            "boot": self._boot,
            "config_rev": self._config_rev,
            "default_storage": self._default,
            "envelope": [dict(item) for item in _ENVELOPE_CATALOG],  # заголовки колонок окна (1.1d)
            # действующая таблица отказов (1.3e): в head — есть и при сбое сборки; dict, не proxy (IPC)
            "commands": {"default": routes.default, "routes": dict(routes.routes), "unknown": routes.unknown},
            # каталог и правила групп (1.8, поправка 90): свежие копии на каждый вызов, есть и при сбое сборки
            "groups": groups.catalogue(),
            "classify": groups.rule_list(),
        }
        if ignored:  # непрочитанные маршруты защищённого прибора (1.5a, решение Г); пока их нет, ключа нет
            head["commands"]["ignored"] = ignored
        try:
            with self._states_lock:  # снимок: запись нового имени идёт параллельно
                states = list(self._states.values())
            caps_by_storage: dict[str, dict] = {}

            def caps_of(storage_name: str) -> dict:
                if storage_name not in caps_by_storage:
                    caps_by_storage[storage_name] = _storage_caps(self._storages.get(storage_name))
                return caps_by_storage[storage_name]

            entries: dict[str, dict] = {}
            for state in states:
                passport = state.passport.model_dump()
                passport["storage"] = state.storage_name
                entries[str(state.name)] = {
                    "declared": state.known,
                    "passport": passport,
                    "storage": state.storage_name,
                    "capabilities": dict(caps_of(state.storage_name)),
                    "unknown_keys": list(state.unknown_keys),
                }
            storages = {
                name: {
                    "factory": self._factories.get(name, ""),
                    "status": "ok" if storage is not None else "failed",
                    "shared": caps_of(name).get("shared") is True,
                }
                for name, storage in list(self._storages.items())
            }
            return {**head, "journals": entries, "storages": storages}
        except Exception as exc:  # noqa: BLE001 — каталог не бросает; трассировка могла бы нести значения
            _log.warning("каталог журналов не собран (%s)", type(exc).__name__)
            return {**head, "journals": {}, "storages": {}}

    def reconfigure(self, section: dict, /) -> dict:
        """Заглушка до 1.5d (после 1.0): ничего не меняет, отвечает текущей ревизией."""
        return {"applied": [], "needs_restart": [], "rejected": {}, "config_rev": self._config_rev}

    def command_observer(self, phase: str, ctx: dict, /) -> None:
        """Наблюдатель команд: тело — ``command_events.observe`` (1.3c); исключение наружу не выходит."""
        try:
            command_events.observe(self, phase, ctx)
        except Exception as exc:  # noqa: BLE001 — наблюдатель не роняет команду
            _log.warning("наблюдатель команд журнала не отработал (%s)", type(exc).__name__)
        return None


def _failure_text(exc: BaseException) -> str:
    """``"<cause> <code>"`` отказа без хвостового пробела (1.5e)."""
    return " ".join(describe_failure(exc)).strip()


def _storage_caps(storage: IJournalStorage | None) -> dict:
    """Способности хранилища или ``{}`` (не поднялось, бросило, вернуло не dict)."""
    if storage is None:
        return {}
    try:
        caps = storage.capabilities()
    except Exception as exc:  # noqa: BLE001 — каталог не бросает
        _log.warning("способности хранилища не получены (%s)", type(exc).__name__)
        return {}
    return dict(caps) if isinstance(caps, dict) else {}


def _cap_page(page: dict) -> None:
    """Обрезать страницу по ``PAGE_MAX_BYTES`` (contract-v1, поправка 14): жадно, минимум одна запись.

    Мера — ``len(json.dumps(records, ensure_ascii=False, default=str).encode("utf-8", "replace"))`` всего списка;
    считается накопительно: ``[`` и ``]`` (2 байта), каждая запись своим ``dumps`` и ``", "`` (2 байта)
    между записями — тот же текст, что у ``dumps`` списка, без повторного ``dumps`` на каждую запись.
    Отрезано → ``has_more=True``, ``next`` = ``cursor`` последней отданной.
    """
    records = page.get("records")
    if not isinstance(records, list) or len(records) < 2:
        return
    size = 2
    keep = 0
    for index, record in enumerate(records):
        size += _record_bytes(record) + (2 if index else 0)
        if size > PAGE_MAX_BYTES and index:
            break
        keep = index + 1
    if keep == len(records):
        return
    last = records[keep - 1]
    cursor = last.get("cursor") if isinstance(last, dict) else None
    if not isinstance(cursor, str):  # без курсора дочитать нельзя: страница отдаётся целиком
        _log.warning("страница журнала не обрезана: у записи нет строкового cursor")
        return
    page["records"] = records[:keep]
    page["has_more"] = True
    page["next"] = cursor


def _record_bytes(record: Any) -> int:
    """Мера одной записи страницы (поправка 22): ``encode("utf-8", "replace")`` — суррогат не роняет меру.

    Меру взять нельзя (``dumps`` бросил: целое длиннее предела цифр, цикл ссылок) → ``PAGE_MAX_BYTES``:
    запись уходит на странице одна; строка лога — только имя класса.
    """
    try:
        return len(json.dumps(record, ensure_ascii=False, default=str).encode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001 — сбой меры не выходит из _cap_page
        _log.warning("мера записи страницы не взята (%s) — запись идёт одна", type(exc).__name__)
        return PAGE_MAX_BYTES


_PURGE_BY_PASSPORT = "passport"
_PURGE_BY_POLICY = "policy"
_PURGE_NONE = "none"
# Порог строки лога о расхождении часов ПК с часами возраста — постоянная, не ключ (поправка 78).
_CLOCK_UNCOUNTED_LOG_SEC = 3600.0
_DAY_SEC = 86_400.0


def age_step(clock: dict | None, wall: float, mono: float, gap_max: float) -> tuple[float, float]:
    """Шаг часов возраста за такт (поправка 78, «Правило такта»). Чистая функция.

    Pre: ``clock`` — ``IAgeClock.age_clock()``: ``None`` или ``{"age", "wall", "mono"}`` (``mono`` — число или
        ``None``); ``wall``, ``mono`` — отсчёт такта; ``gap_max`` — ``clock_gap_max_sec``.
    Post: ``(age_now, e_w − delta)``. Точек нет → ``(wall, 0.0)``. Иначе ``e_w = wall − clock.wall``;
        ``x = e_w``, если ``clock.mono`` ``None`` или ``mono < clock.mono`` (ПК перезагружен), иначе
        ``min(mono − clock.mono, e_w)``; ``delta = x`` при ``0 ≤ x ≤ gap_max``, иначе 0;
        ``age_now = clock.age + delta``.
        Не число или не конечное в ``clock`` → ``ValueError`` (по сроку тогда не удаляется).
    """
    if clock is None:
        return float(wall), 0.0
    age, last_wall, last_mono = clock["age"], clock["wall"], clock["mono"]
    numbers_ = (age, last_wall) if last_mono is None else (age, last_wall, last_mono)
    if not all(_is_number(value) and math.isfinite(value) for value in numbers_):
        raise ValueError("часы возраста: в верхней точке не конечное число")
    elapsed = wall - last_wall
    if last_mono is None or mono < last_mono:
        step = elapsed
    else:
        step = min(mono - last_mono, elapsed)
    delta = step if 0 <= step <= gap_max else 0.0
    return float(age + delta), float(elapsed - delta)


def _stale_limits(limits: tuple[float | None, int | None], passport: JournalPassport) -> tuple:
    """П3 (поправки 73, 74): политика не своей ревизии — на журнал больший из (политика, свой паспорт сборки).

    ``None`` хоть у одного — ``None`` (без срока / без потолка): удаляется только то, что велят оба.
    """
    retention, cap = limits
    own_retention, own_cap = passport.retention_sec, passport.cap_rows
    retention = None if retention is None or own_retention is None else max(retention, float(own_retention))
    cap = None if cap is None or own_cap is None else max(cap, int(own_cap))
    return retention, cap


def _purge_mode(storage: IJournalStorage) -> str:
    """По чему убирать: память (``shared is False``) — свой паспорт; иное с уборкой — политика хранилища.

    ``retention`` ложно, способности не dict или бросили — не убирается (как до 1.5).
    """
    try:
        caps = storage.capabilities()
    except Exception:  # noqa: BLE001
        return _PURGE_NONE
    if not isinstance(caps, dict) or not caps.get("retention"):
        return _PURGE_NONE
    return _PURGE_BY_PASSPORT if caps.get("shared") is False else _PURGE_BY_POLICY


def _policy_limits(policy: dict | None, journal: str) -> tuple[float | None, int | None] | None:
    """Срок и потолок журнала из политики хранилища; нет политики или журнала в ней — ``None``.

    Негодное значение (не число, ``bool``, < 0, не конечное) — «без срока» / «без потолка»:
    в эту сторону ошибка удаляет меньше, а не больше.
    """
    if policy is None:
        return None
    entry = policy["journals"].get(journal)
    if not isinstance(entry, dict):
        return None
    retention = entry.get("retention_sec")
    cap = entry.get("cap_rows")
    retention = float(retention) if _is_number(retention) and retention >= 0 else None
    cap = int(cap) if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 0 else None
    return retention, cap


def _spec_path(spec: Any) -> str:
    """``os.path.abspath(config["db_path"])`` спецификации хранилища; нет ``db_path`` или не путь — ``""``."""
    config = spec.get("config") if isinstance(spec, dict) else None
    path = config.get("db_path") if isinstance(config, dict) else None
    if not isinstance(path, str | os.PathLike):
        return ""
    try:
        absolute = os.path.abspath(path)
    except Exception:  # noqa: BLE001 — stats не бросает
        return ""
    return absolute if isinstance(absolute, str) else ""


class _TooDeep(Exception):
    """Вложенность ``data`` глубже ``_DATA_MAX_DEPTH`` (в том числе цикл ссылок)."""


class _TooBig(_TooDeep):
    """Значение с целым ``size`` больше ``DATA_CAP_BYTES`` (массив, поправка 6): не разворачивается.

    Подкласс ``_TooDeep``: та же форма ``_TOO_DEEP`` у всего ``data`` и тот же путь мимо ловушек.
    """


_TOO_DEEP = {"_truncated": True, "_bytes": 0, "_head": ""}
# Целое до 2000 бит (до 603 цифр) сериализуется всегда: предел sys.set_int_max_str_digits не ниже 640 цифр.
_INT_SAFE_BITS = 2000


def _pairs(value: dict) -> list:
    """Снимок пар словаря писателя (поправка 6): обход идёт по снимку, писатель вправе менять словарь.

    ``list(value.items())`` у ``dict`` — один вызов C, GIL посреди него не отдаётся (CPython 3.12).
    Подкласс со своим ``items()`` бросил — пары самого ``dict`` в обход переопределения: запись пишется.
    """
    try:
        return list(value.items())
    except Exception:  # noqa: BLE001 — переопределённый items() писателя
        return list(dict.items(value))


def _elements(value: list | tuple) -> list:
    """Снимок списка или кортежа писателя; подкласс со своим ``__iter__`` бросил — элементы самого типа."""
    try:
        return list(value)
    except Exception:  # noqa: BLE001 — переопределённый __iter__ писателя
        return list(list.__iter__(value) if isinstance(value, list) else tuple.__iter__(value))


def _json_int(value: Any) -> int:
    """``int(value)``, который ``json.dumps`` запишет: длиннее предела цифр → ``ValueError`` здесь.

    Иначе ``json.dumps`` бросил бы после нормализации и стоил бы всей записи (10**5000).
    """
    number = int(value)
    if number.bit_length() > _INT_SAFE_BITS:
        int.__repr__(number)  # проверка предела sys.get_int_max_str_digits
    return number


def _clean_str(text: str) -> str:
    """Суррогаты → ``?``: строка обязана кодироваться в UTF-8."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-8", errors="replace").decode("utf-8")
    return text


def _has_len(value: Any) -> bool:
    try:
        len(value)
    except Exception:  # noqa: BLE001 — «без длины» (скаляр numpy, 0-мерный массив)
        return False
    return True


def _norm_key(key: Any, counter: list[int]) -> str:
    try:
        if isinstance(key, str):
            return _clean_str(str.__str__(key))
        return _clean_str(str(key))
    except Exception:  # noqa: BLE001 — str(key) бросил → ключ "None" (поправка 6)
        counter[0] += 1
        return "None"


def _norm_value(value: Any, level: int, counter: list[int], hooks: bool = True) -> Any:
    """Одно значение ``data`` по правилу «Копия data» (contract-v1, поправки 5 и 6).

    ``level`` — уровень контейнера, в котором лежит значение (``data`` — 1). ``counter[0]`` —
    сколько приведений с потерей (``data_normalized``). Любое исключение преобразования (поиск
    атрибута, ``int``, ``float``, ``.item()``, ``.tolist()``, ``len``) → ``str(v)``, бросил и он →
    ``None``: одно значение запись не теряет.
    """
    try:
        return _converted(value, level, counter, hooks)
    except _TooDeep:
        raise
    except Exception:  # noqa: BLE001 — преобразование бросило: дальше по правилу str(v)
        return _as_text(value, counter)


def _converted(value: Any, level: int, counter: list[int], hooks: bool) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _clean_str(str.__str__(value))
    if isinstance(value, int):
        return _json_int(value)
    if isinstance(value, float):
        return _finite_or_none(float(value), counter)
    if isinstance(value, dict):
        return _norm_dict(value, level + 1, counter)
    if isinstance(value, list | tuple):
        return _norm_list(value, level + 1, counter)
    if isinstance(value, numbers.Integral):
        return _json_int(value)
    if isinstance(value, numbers.Real):
        return _finite_or_none(float(value), counter)
    if hooks:
        size = getattr(value, "size", None)
        if isinstance(size, int) and size > DATA_CAP_BYTES:
            raise _TooBig  # массив не разворачивается никогда (поправка 6)
        item = getattr(value, "item", None)
        if callable(item) and not _has_len(value):
            try:
                return _norm_value(item(), level, counter, hooks=False)
            except _TooDeep:
                raise
            except Exception:  # noqa: BLE001 — .item() бросил: дальше по правилу
                pass
        tolist = getattr(value, "tolist", None)
        if callable(tolist):
            try:
                return _norm_value(tolist(), level, counter, hooks=False)
            except _TooDeep:
                raise
            except Exception:  # noqa: BLE001
                pass
    return _as_text(value, counter)


def _as_text(value: Any, counter: list[int]) -> str | None:
    counter[0] += 1
    try:
        return _clean_str(str(value))
    except Exception:  # noqa: BLE001 — str(v) бросил → None
        return None


def _finite_or_none(number: float, counter: list[int]) -> float | None:
    if math.isfinite(number):
        return number
    counter[0] += 1
    return None


def _norm_dict(value: dict, level: int, counter: list[int]) -> dict:
    if level > _DATA_MAX_DEPTH:
        raise _TooDeep
    out: dict[str, Any] = {}
    collided: list[str] = []
    for key, item in _pairs(value):
        name = _norm_key(key, counter)
        if name in out:
            counter[0] += 1
            if name not in collided:
                collided.append(name)
        out[name] = _norm_value(item, level, counter)
    if collided:
        out["_collisions"] = collided
    return out


def _norm_list(value: list | tuple, level: int, counter: list[int]) -> list:
    if level > _DATA_MAX_DEPTH:
        raise _TooDeep
    return [_norm_value(item, level, counter) for item in _elements(value)]


def _normalized(data: dict) -> tuple[dict, int]:
    """Единственная нормализация ``data`` до любого хранилища, затем потолок.

    Вернуть ``(data для записи, число приведений с потерей)``. Глубже ``_DATA_MAX_DEPTH`` или цикл
    ссылок → ``_TOO_DEEP``; JSON больше ``DATA_CAP_BYTES`` байт → форма ``_truncated``.
    """
    counter = [0]
    try:
        clean = _norm_dict(data, 1, counter)
    except _TooDeep:
        return dict(_TOO_DEEP), counter[0]
    text = json.dumps(clean, ensure_ascii=False, allow_nan=False)
    size = len(text.encode("utf-8"))
    if size > DATA_CAP_BYTES:
        return {"_truncated": True, "_bytes": size, "_head": text[:_DATA_HEAD_CHARS]}, counter[0]
    return clean, counter[0]
