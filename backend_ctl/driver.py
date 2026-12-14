# -*- coding: utf-8 -*-
"""
BackendDriver — socket-клиент к SocketChannel хоста (request-id matching).

Зеркало P0.5 над сокетом: пишет dict+"\n", читающий поток складывает ответы по
request_id в pending-слоты, request() блокирует до ответа/таймаута. Высокоуровневые
обёртки строят сообщения общими билдерами протокола (один источник правды с GUI).

Помимо reply-пути есть **событийный канал** (Ф1 Task 1.1 → B.1): push-сообщения без
request_id (или не матчащие ни один pending) — например `state.changed` — не
дропаются, а уходят в :class:`~backend_ctl.events.EventHub`: курсорные плоскости
(state/logs/errors/stats/telemetry/ui) с недеструктивным чтением `events_page()`
и видимой потерей + синхронные подписчики. Так `state.subscribe` через driver
работает end-to-end. Разделение потоков: reader-поток пишет события, клиентские
потоки читают их курсорами events_page()/subscribe() (legacy-дренаж `events()`
удалён в F.1).

Без бизнес-логики: driver только транспортирует router-сообщения. Вся интроспекция/
команды исполняются процессами системы, ответы едут обратно чистым RouterManager.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import socket
import sqlite3
import threading
import time
from collections import deque  # noqa: F401 — используется в аннотации back-compat property _rollback_journal
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from multiprocess_framework.modules.process_module.managers.observability_wiring import forward_tap_names
from multiprocess_framework.modules.state_store_module.core.freshness import FRESH_KEY, read_value, split_fresh_path
from multiprocess_framework.modules.state_store_module.core.subscription_manager import pattern_covers
from multiprocess_framework.modules.telemetry_readmodel_module import (
    DEFAULT_TRACKED_SUFFIXES,
    TelemetryReadModel,
)
from multiprocess_framework.modules.message_module import (
    build_command_message,
    build_system_command_message,
)

# Task 3.5: history_query читает БД истории СВОИМ read-only соединением (К3),
# не через ObservabilityStore (тот открывает файл на запись — WAL/synchronous —
# чужой контракт). fts_query/ObservabilitySearchError — переиспользуемая часть
# разбора текстового запроса (те же правила «обычный текст — точная фраза»,
# что и у живой панели); импорт из подмодуля, а не из фасада пакета — эти два
# имени не входят в его публичный __all__, но не приватны (без ведущего "_").
from multiprocess_framework.modules.channel_routing_module.observability.observability_store import (
    ObservabilitySearchError,
    fts_query,
)

from .endpoint_config import resolve_endpoint
from .mcp_errors import BackendUnavailable

# Форма ответа + типизированные результаты интроспекции вынесены в protocol.py (C.1).
# Реэкспорт здесь сохраняет обратную совместимость: `from backend_ctl.driver import
# Capabilities/_find_payload/…` продолжает работать у существующих потребителей.
from .protocol import (  # noqa: F401 — re-export для back-compat шима
    Capabilities,
    MemoryStats,
    ObservabilityCounters,
    ProcessCapabilities,
    QueueDepths,
    RouterStats,
    WorkerStatus,
    _find_payload,
    _is_ok,
    _leaf_result,
    delivery_window,
    unwrap,
)
from .conditions import DEFAULT_AWAIT_TIMEOUT, await_condition as _await_condition
from .journal_feed import JournalFeed
from .overview import system_overview as _system_overview
from .subscriptions import _SubscriptionRegistry
from .events import (  # noqa: F401 — EventCallback/OBSERVABILITY_RECORD_COMMAND re-export
    _EventChannelMixin,
    EventCallback,
    EventHub,
    MISSING_MARKER,
    OBSERVABILITY_RECORD_COMMAND,
    extract_observability_records,
    iter_state_deltas,
    page_with_reset_retry,
    state_changed_revisions,
)
from ._node_read import _assemble
from .transport import TokenFileMissing, _TransportMixin, _Pending  # noqa: F401 — _Pending re-export для тестов
from .watch import WatchController, GUI_DEFAULT_PATTERNS  # noqa: F401 — GUI_DEFAULT_PATTERNS re-export
from .registers import RegisterOps, _PendingCommit  # noqa: F401 — _PendingCommit re-export для back-compat
from .verdict import is_refusal

# Логгер клиента: reader-поток — daemon, его необработанное исключение уходит только
# в stderr-трейсбек; обрыв соединения логируем явно (A.3), чтобы причина «reader молча
# умер» была видима, а не терялась.
_log = logging.getLogger(__name__)

# Сентинел «под-секция не передана»: отличает отсутствие аргумента от явного None
# (для телеметрии ``publish=None`` — валидная команда «выключить gate», PC 3.2).
_UNSET: Any = object()

# Ранги лог-severity для клиентского фильтра observability_records(level=...) (F5).
# Только лог-плоскость: stats-метрики (gauge/counter) сюда НЕ попадают и не режутся.
_LOG_SEVERITY_RANK: Dict[str, int] = {
    "debug": 10,
    "info": 20,
    "warning": 30,
    "warn": 30,
    "error": 40,
    "critical": 50,
    "fatal": 50,
}

#: Метасимволы, при которых адрес процесса читается как узор (Task 5.4).
_PROCESS_GLOB_METACHARS = "*?["

#: Таймаут ОТПРАВКИ `process.restart` в `process_restart_verified` (Task 0.2, M4).
#: Сама команда не судится по ответу (graceful-stop штатно дольше) — это не бюджет
#: ожидания эффекта, а верхняя граница на то, сколько мы готовы стоять на строке
#: `system_command()`, прежде чем перейти к поллингу подтверждения. 5 секунд — с
#: запасом на «команда доставлена, ProcessManager принял её в обработку» при любой
#: разумной нагрузке очереди; дальше решает окно `wait`, а не эта константа.
_RESTART_REQUEST_TIMEOUT_S = 5.0


def _is_process_batch(process: Any) -> bool:
    """Просил ли оператор БАТЧ — или адресовал один процесс (Task 5.4).

    Вопрос решается формой аргумента, который пишет сам оператор: список, ``"all"``
    или узор — батч; всё остальное — прежний адресный путь. Отсюда и разные формы
    ответа: она выбирается жестом, а не догадкой о намерении. Одно точное имя не
    платит за существование батча ни round-trip'ом за топологией, ни изменением
    ответа — гарантия «бит-в-бит прежнее» стоит на этом одном вопросе.
    """
    if process is None or isinstance(process, (list, tuple, set)):
        return True
    text = str(process).strip()
    return text == "all" or any(ch in text for ch in _PROCESS_GLOB_METACHARS)


# ---------------------------------------------------------------------------
# Task 3.5 (T6/CTL-F6): history_query — свободные функции над read-only sqlite3-
# соединением. Вынесены из класса, потому что не трогают состояние driver'а —
# вся связь с ним ограничена одним send_command в самом методе (readback пути к БД).
# ---------------------------------------------------------------------------

#: К8: не заданный limit → 100 (не «вся БД»). full снимает БАЙТОВЫЙ потолок MCP-ответа
#: (dispatch._cap_heavy) — это другой рубеж, число строк он не трогает.
_HISTORY_DEFAULT_LIMIT = 100

#: Колонки строки стора в порядке, дословно совпадающем с К4.
_HISTORY_COLUMNS: tuple = ("id", "kind", "process", "module", "ts", "severity", "severity_number", "message", "extra")

#: Колонка Task 3.1 (К8) — читается ОТДЕЛЬНО от :data:`_HISTORY_COLUMNS`, потому
#: что её может не быть В ЭТОМ ФАЙЛЕ. Стор доливает её ALTER'ом при открытии на
#: запись, а history_query открывает файл ТОЛЬКО НА ЧТЕНИЕ (К3) и мигрировать не
#: вправе: файл, который с версии Task 3.1 не открывал ни один процесс-писатель,
#: колонки не имеет. Впиши мы её в общий список — весь инструмент отказывал бы на
#: таком файле («no such column: metric»), хотя лента, поиск и фильтры к метрике
#: отношения не имеют.
_HISTORY_METRIC_COLUMN = "metric"

#: Имя теневой FTS5-таблицы — деталь СХЕМЫ БД (её заводит ``ObservabilityStore._init_fts``),
#: не приватный символ Python. history_query читает файл собственным SQL-соединением
#: (К3: read-only, чужое для стора), а не через API стора, поэтому имя продублировано
#: здесь литералом, а не импортировано как приватная константа соседнего модуля.
_HISTORY_FTS_TABLE = "records_fts"

#: Классы sqlite3, означающие ошибку ДРАЙВЕРА, а не состояние файла (Q1 ревью, итерация 2).
#: `except sqlite3.Error` шире узкого `OperationalError` на семь классов, и один из них значим:
#: `ProgrammingError` («Incorrect number of bindings supplied») приходит от рассогласования
#: SQL и списка параметров — то есть от нашей будущей правки, а не от входа и не от файла.
#: Под общей шапкой он читался бы как «чтение истории по <путь> провалилось», то есть
#: обвинял бы ФАЙЛ в баге драйвера, и починку искали бы не там. `InterfaceError` — та же
#: природа (неверный тип параметра из нашего кода). Обе пробрасываются наружу как есть.
_HISTORY_OUR_OWN_BUG = (sqlite3.ProgrammingError, sqlite3.InterfaceError)


def _history_fail(error: str) -> Dict[str, Any]:
    """Названный отказ history_query — единая форма (К2/К3/К6/К7)."""
    return {"success": False, "error": error}


def _history_resolve_ts(value: Optional[float]) -> Optional[float]:
    """К5: отрицательное значение — окно последних ``|value|`` секунд ОТ СЕЙЧАС;
    ноль и положительное — абсолютный unix-ts (ноль — эпоха, а не «сейчас»).

    **Часы читателя, не часы писателя.** «Сейчас» здесь — это `time.time()` МАШИНЫ
    ДРАЙВЕРА в момент вызова history_query, а строки в БД несут `ts` часов
    ПРОЦЕССА-ЭМИТЕНТА (могло быть записано другим хостом/контейнером). На одной
    машине (все живые стенды проекта) расхождение — обычные сотые доли секунды NTP-
    дрейфа и внутри любого разумного окна `since=-N`; распределённый стенд с разъехавшимися
    часами узнать по одному этому вызову НЕЛЬЗЯ — history_query не сверяет часы писателя
    и читателя и не может заявить, что окно точное. Названо как открытый вопрос в отчёте
    задачи, а не молчаливо предположено.
    """
    if value is None:
        return None
    numeric = float(value)
    return time.time() + numeric if numeric < 0 else numeric


def _history_readonly_uri(db_path: str) -> str:
    """URI read-only соединения (К3): ``file:<путь>?mode=ro``.

    Обратные слэши Windows-путей заменяются на прямые ДО сборки URI: sqlite3
    разбирает ``file:``-имя как URI-компонент, а голый backslash в нём — это
    просто байт, не разделитель, и путь с ним не резолвится (проверено на этом
    стенде — без замены `sqlite3.connect` кидал `unable to open database file`
    на реальном Windows-пути с обратными слэшами). Пробел/`%`/`?` внутри имени
    файла НЕ percent-кодируются — вне периметра задачи: `ObservabilityStore`
    сама таких путей не порождает (см. `resolve_default_db_path`).
    """
    return f"file:{db_path.replace(chr(92), '/')}?mode=ro"


def _history_where_clauses(
    *,
    kind: Optional[str],
    module: Optional[str],
    process: Optional[str],
    severity_in: Optional[List[str]],
    min_severity: Optional[int],
    since: Optional[float],
    until: Optional[float],
    metric: Optional[str] = None,
    prefix: str = "",
) -> "tuple[List[str], List[Any]]":
    """WHERE-условия history_query — тот же набор фильтров (К4), что у
    ``ObservabilityStore._filter_clauses``, но СВОЯ реализация: history_query не
    инстанцирует стор (тот открывает файл на запись — WAL/synchronous — и это его,
    не наш, контракт read-only соединения К3). Все значения — через ``?``-плейсхолдеры
    (страховка от SQL-инъекции через имена фильтров, hazard-тест автора); в SQL
    склеиваются только ЛИТЕРАЛЬНЫЕ имена колонок отсюда.

    ``severity_in`` — членство (К4): **пустой список — «не фильтровать», а не
    «ничего не показывать»** (тот же выбор, что у стора: `if severity_in:` —
    пустой список фальшив в Python, и решение здесь то же самое, не случайное
    совпадение). Хазард-тест автора закрепляет это явно.
    """
    clauses: List[str] = []
    params: List[Any] = []
    if kind is not None:
        clauses.append(f"{prefix}kind = ?")
        params.append(kind)
    if module is not None:
        clauses.append(f"{prefix}module = ?")
        params.append(module)
    if process is not None:
        clauses.append(f"{prefix}process = ?")
        params.append(process)
    if metric is not None:
        # Task 3.1 (К8): срез по имени метрики — точное равенство, как в сторе
        # (``ObservabilityStore._filter_clauses``). Строки без имени (агрегат
        # окна, лог, ошибка) несут NULL и в срез не попадают: ``metric = ?``
        # NULL не равен, и это не потеря — у них имени и нет.
        clauses.append(f"{prefix}metric = ?")
        params.append(metric)
    if severity_in:
        placeholders = ",".join("?" for _ in severity_in)
        clauses.append(f"{prefix}severity IN ({placeholders})")
        params.extend(str(s).lower() for s in severity_in)
    if min_severity is not None:
        clauses.append(f"{prefix}severity_number >= ?")
        params.append(int(min_severity))
    if since is not None:
        clauses.append(f"{prefix}ts >= ?")
        params.append(float(since))
    if until is not None:
        clauses.append(f"{prefix}ts <= ?")
        params.append(float(until))
    return clauses, params


def _history_has_metric_column(conn: "sqlite3.Connection") -> bool:
    """Есть ли в ЭТОМ файле колонка ``metric`` (Task 3.1, К8).

    Спрашивается у файла, а не предполагается по версии кода: read-only
    соединение мигрировать не может (К3), и файл, к которому с версии Task 3.1
    не прикасался ни один процесс-писатель, колонки не имеет. Ответ здесь
    решает ДВА разных вопроса, и оба отвечать «молча да» нельзя: какие колонки
    просить у ``SELECT`` и что сказать на ``metric=`` — срез или названный отказ.
    """
    try:
        return any(row[1] == _HISTORY_METRIC_COLUMN for row in conn.execute("PRAGMA table_info(records)"))
    except sqlite3.Error:
        # Таблицы нет вовсе / файл не sqlite: пусть об этом скажет сам запрос
        # ниже — своим текстом ошибки, а не нашей догадкой про колонку.
        return False


def _history_series(rows: List[Dict[str, Any]]) -> "tuple[List[List[float]], int]":
    """Временной ряд ``[[ts, value], …]`` из страницы записей (Task 3.1, К8).

    **Старые первыми — ОБРАТНЫЙ порядок относительно ``rows``.** Лента читается
    как хвост («что случилось последним»), поэтому ``rows`` остаются
    ``ORDER BY id DESC`` (К4 задачи 3.5); ряд читается как ВРЕМЕННОЙ — слева
    направо, — и любой график/глаз ждёт его по возрастанию. Порядок берётся по
    ``ts``, а не разворотом списка: ``id`` — порядок ПРИХОДА в стор, и при
    доливке батчем он с ``ts`` расходится, а ряд по времени обязан идти по
    времени.

    **Строка без числового ``extra.value`` в ряд не попадает, но остаётся в
    ``rows``** — и расхождение длин НАЗЫВАЕТСЯ числом (второе значение), а не
    подразумевается: «пропусков не было» и «пропуски не считали» обязаны
    различаться, иначе короткий ряд читается как «данных мало», а не как «часть
    строк не дала точки».

    ``bool`` числом здесь НЕ считается, хотя в Python он подкласс ``int``.
    Уровень, опубликованный флагом (``connected=True``), превратился бы в
    ``1.0`` и нарисовал бы тренд там, где его нет; такая строка честнее
    попадает в счётчик пропусков.
    """
    points: List[List[float]] = []
    skipped = 0
    for row in rows:
        extra = row.get("extra")
        value = extra.get("value") if isinstance(extra, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            skipped += 1
            continue
        try:
            points.append([float(row.get("ts") or 0.0), float(value)])
        except (TypeError, ValueError):
            skipped += 1
    points.sort(key=lambda pair: pair[0])
    return points, skipped


def _history_row_to_dict(row: "sqlite3.Row") -> Dict[str, Any]:
    """Строка sqlite → dict К4 (``extra`` распакован, не JSON-строка).

    **Хазард автора:** ``extra`` в БД — TEXT с JSON. Битая строка (ручная правка
    файла, обрыв записи вживую) НЕ должна ронять весь ответ ради одной строки —
    но и тихий ``{}`` вместо неё выглядел бы как «extra не было», хотя данные
    БЫЛИ и потерялись при разборе (тот же класс, что «ноль наблюдений — тоже
    результат наблюдения»). Помеченный ``_corrupted_extra`` с сырым текстом —
    видимый, а не молчаливый компромисс.
    """
    raw_extra = row["extra"]
    if raw_extra:
        try:
            extra: Any = json.loads(raw_extra)
        except (ValueError, TypeError):
            extra = {"_corrupted_extra": raw_extra}
    else:
        extra = {}
    return {
        "id": row["id"],
        "kind": row["kind"],
        # process=NULL в дореформенных строках (миграция 5.21 стора) → падаем на module,
        # тем же правилом, что ObservabilityStore._row_to_dict.
        "process": row["process"] if row["process"] else row["module"],
        "module": row["module"],
        "ts": row["ts"],
        "severity": row["severity"],
        "severity_number": row["severity_number"] if row["severity_number"] is not None else 0,
        # Task 3.1 (К8). Ключ есть ВСЕГДА, значением ``None`` в том числе: «у
        # строки нет имени метрики» (лог, ошибка, агрегат окна) и «колонки нет в
        # этом файле» отвечают одним и тем же ``None`` в строке — но второе
        # названо отдельно, отказом на ``metric=``, а не оставлено на догадку по
        # пустому полю.
        "metric": row["metric"] if _HISTORY_METRIC_COLUMN in row.keys() else None,
        "message": row["message"],
        "extra": extra,
    }


def _history_columns(with_metric: bool, prefix: str = "") -> str:
    """Список колонок ``SELECT`` — с ``metric`` или без него (Task 3.1, К8).

    Одна сборка на оба чтения (лента и поиск): две копии разошлись бы молча, и
    «в ленте имя метрики есть, а в поиске нет» читалось бы как дефект поиска.
    """
    columns = list(_HISTORY_COLUMNS) + ([_HISTORY_METRIC_COLUMN] if with_metric else [])
    return ", ".join(f"{prefix}{col}" for col in columns)


def _history_list_rows(
    conn: "sqlite3.Connection", *, where_clauses: List[str], params: List[Any], limit: int, with_metric: bool = False
) -> List[Dict[str, Any]]:
    """К4: страница записей, свежие первыми (``ORDER BY id DESC`` — id, не ts, см. докстрок history_query)."""
    where = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    sql = f"SELECT {_history_columns(with_metric)} FROM records{where} ORDER BY id DESC LIMIT ?"  # nosec B608
    cur = conn.execute(sql, [*params, int(limit)])
    return [_history_row_to_dict(r) for r in cur.fetchall()]


def _history_search_rows(
    conn: "sqlite3.Connection",
    text: str,
    *,
    where_clauses: List[str],
    params: List[Any],
    limit: int,
    with_metric: bool = False,
) -> List[Dict[str, Any]]:
    """К6: полнотекстовый поиск (FTS5), не подстрока.

    Raises:
        ObservabilitySearchError: запрос без единого слова (:func:`fts_query`) ИЛИ
            поиск недоступен (индекс/модуль FTS5 отсутствует в сборке sqlite3) —
            оба случая всплывают как ``sqlite3.OperationalError`` на самом запросе
            (нет своей таблицы `records_fts`) и здесь получают одно имя.
    """
    fts_expr = fts_query(text.strip())
    qualified = _history_columns(with_metric, prefix="r.")
    where = " AND ".join([f"{_HISTORY_FTS_TABLE} MATCH ?", *where_clauses])
    sql = (
        f"SELECT {qualified} FROM {_HISTORY_FTS_TABLE} "  # nosec B608
        f"JOIN records r ON r.id = {_HISTORY_FTS_TABLE}.rowid "
        f"WHERE {where} ORDER BY r.id DESC LIMIT ?"
    )
    try:
        rows = conn.execute(sql, [fts_expr, *params, int(limit)]).fetchall()
    except _HISTORY_OUR_OWN_BUG:
        # Q1 (ревью, итерация 2): наши собственные ошибки НЕ переодеваются в отказ о файле.
        raise
    except sqlite3.Error as exc:
        # Н-4 (ревью): ловить именно OperationalError было мало — «db_path указывает на
        # существующий не-sqlite файл» приходит sqlite3.DatabaseError, а он РОДИТЕЛЬ
        # OperationalError в иерархии исключений sqlite3, не потомок, и уже прежним
        # except'ом не ловился (пробивал историю наружу необработанным исключением).
        # Q1 (ревью, итерация 2): прежняя редакция называла ДВЕ причины («поиск недоступен или
        # запрос не понят») и обе мимо, когда файл вообще не sqlite: «file is not a database»
        # приезжало под шапкой про запрос. Формулировка нейтральна, причину называет сам sqlite.
        raise ObservabilitySearchError(f"поиск по истории не выполнен: {exc}") from exc
    return [_history_row_to_dict(r) for r in rows]


class BackendDriver(_TransportMixin, _EventChannelMixin):
    """Тонкий driver: TCP-клиент + request-id matching + обёртки команд.

    Args:
        host: адрес SocketChannel хоста; ``None`` → env ``BACKEND_CTL_HOST`` → localhost.
        port: TCP-порт; ``None`` → env ``BACKEND_CTL_PORT`` → ``DEFAULT_PORT`` (8765).
            Резолв через ``resolve_endpoint`` — клиент читает те же env, что сервер.
        sender: имя отправителя в router-сообщениях.
        reply_to: адрес ответа. Driver не в queue_registry, ответ физически приходит
            в очередь ProcessManager (где живёт сокет) → reply_to="ProcessManager".
        default_timeout: таймаут request() по умолчанию.
        event_queue_maxlen: ёмкость КАЖДОГО кольца событий (arrival + плоскости
            EventHub). При переполнении вытесняются самые старые — память не
            течёт, даже если события никто не вычитывает; курсорный читатель
            видит потерю в поле ``dropped`` (B.1).
    """

    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        *,
        sender: str = "backend_ctl",
        reply_to: str = "ProcessManager",
        default_timeout: float = 5.0,
        event_queue_maxlen: int = 1000,
        clock: Callable[[], float] = time.time,
    ) -> None:
        # Шов часов (Task 0.10b): возраст метрик и ``last_gap_at`` считаются по ним. Имя не ``_clock``: у
        # тестовых наследников (test_system_shutdown_driver_*) это поле занято фейковыми часами. Тест и
        # offline-реплей подставляют свои; по умолчанию — ``time.time`` (сравним с ``src_ts`` писателя).
        self._telemetry_clock = clock
        self._host, self._port = resolve_endpoint(host, port)
        self._sender = sender
        self._reply_to = reply_to
        self._default_timeout = default_timeout

        # session-identity (D.1): назначается в connect() (per-connection). До connect
        # _subscriber падает на плоский _sender (back-compat: не-connected unit-тесты и
        # broadcast-режим сервера). После connect — dotted "<sender>.<session>":
        # дефолт получателя push'ей, изолирующий driver'ы на push-плоскости.
        self._session: Optional[str] = None
        self._subscriber: str = sender

        self._sock: Optional[socket.socket] = None
        self._reader: Optional[threading.Thread] = None
        self._running = False
        self._pending: Dict[str, _Pending] = {}
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()

        # Task 2.3: приватные курсоры инструментов (_events_tool_cursor, _obs_records_cursor)
        # читаются, продвигаются и записываются НЕ атомарно, а tools/call идут в параллельных
        # потоках SDK. Без лока два вызова читают один курсор и оба получают одну страницу —
        # события дублируются, а часть теряется (курсор перезаписывается младшим значением).
        self._tool_cursor_lock = threading.Lock()

        # Task 1.1: неожиданная смерть соединения (сервер закрыл сокет / OSError в reader'е)
        # в отличие от намеренного close(). Ставит ТОЛЬКО reader-поток; request() по нему
        # поднимает BackendUnavailable → срабатывает reconnect-аппарат D.1.
        self._conn_lost: bool = False
        self._conn_lost_reason: str = ""

        # Карантин таймаутнутых request_id (Task 0.2): request() при таймауте кладёт
        # сюда cid → срок годности; поздний ответ, пришедший ПОСЛЕ таймаута, dispatcher
        # опознаёт по этому множеству и дропает (иначе всплыл бы псевдо-событием).
        # TTL-purge ленивый — множество не растёт бесконечно. Под _pending_lock.
        self._timed_out: Dict[str, float] = {}
        self._late_replies = 0  # счётчик дропнутых поздних ответов (диагностика)

        # Durable-намерения подписки (Task 0.3): чтобы реконнект MCP-сервера мог
        # повторить подписки, а не потерять их молча. Заполняется subscribe-обёртками.
        self._subscriptions = _SubscriptionRegistry()

        # Событийный канал (B.1): EventHub — курсорные плоскости + подписчики.
        # reader-поток пишет (emit), клиентские потоки читают курсорами (events_page,
        # недеструктивно — единственный публичный способ с F.1, legacy-дренаж events()
        # удалён). Предикат alive — часть контракта hub'а для будущих блокирующих
        # читателей поверх ``_cv``.
        self._hub = EventHub(
            maxlen=event_queue_maxlen,
            alive=lambda: self._running or self._reader is not None,
            observation=self._observation_reason,
        )

        # Питатель плоскости ``journal`` (опрос journal.read): создаётся первым
        # events_page("journal") на живой связи, после close() не создаётся.
        self._journal_feed: JournalFeed | None = None
        self._journal_feed_lock = threading.Lock()
        self._journal_feed_closed = False

        # F.1: приватный курсор для наблюдательного дефолта observability_records(events=None) —
        # «новое с прошлого вызова» поверх events_page(all), НЕ конкурирует с курсорами
        # других читателей (свой, привязанный к этому driver'у).
        self._obs_records_cursor: Optional[str] = None

        # GUI-эквивалентный watch (Task 2.2): авто-переподписка observability-хвоста
        # после авто-рестарта. Стейт-машина ВЫНЕСЕНА в WatchController (C.1) — она
        # владеет своими ~15 полями и держит back-ref на driver для команд; driver-
        # обёртки (watch_like_gui/unwatch/…) лишь делегируют. close() гасит applier
        # через self._watch.stop().
        self._watch = WatchController(self)

        # Локальный read-model телеметрии (Task 2.3): «запись — всегда, чтение —
        # локально, история — по запросу» (ADR-136). Пассивно накапливает проекцию
        # state.changed-дельт (0 IPC на чтение), питая telemetry_snapshot/
        # telemetry_history. Generic Qt-free ядро (то же, что у GUI TelemetryViewModel).
        # Ингест лёгкий (dict + deque, без request()) — исполняется в reader-потоке;
        # читатели (snapshot/history) зовутся из другого потока, поэтому доступ к
        # модели сериализуется _telemetry_lock (dict/deque не потокобезопасны на
        # одновременную запись+итерацию).
        self._telemetry_model = TelemetryReadModel()
        self._telemetry_lock = threading.Lock()
        # Провенанс нуля: count=0 у snapshot/history сам по себе не отличает «дельт не
        # было» от «подписки не было». Счётчик — под тем же локом, что и ingest.
        self._telemetry_ingested_total = 0
        # Дыры ревизий (Task 0.10b, remediation 1.3): состояние на ДРАЙВЕРЕ, под тем же локом,
        # а не в модели (реплей подменяет ``_telemetry_model`` на лету). ``None`` — базы нет:
        # первый пакет после (пере)подписки становится базой, а не дырой.
        self._revision_last: int | None = None
        self._gap_count = 0
        self._last_gap_at: float | None = None
        self.subscribe(self._ingest_state_changed)

        # Регистровый аппарат (live field-write / snapshot-restore / commit-confirmed)
        # ВЫНЕСЕН в RegisterOps: он владеет своими полями (_pending_commits, счётчик
        # commit_id, журнал откатов) и держит back-ref на driver для команд; driver-
        # обёртки (set_register/register_snapshot/…) лишь делегируют. close() гасит
        # армированные таймеры отката через self._registers.stop().
        self._registers = RegisterOps(self)

    # ---- Соединение ----

    @property
    def host(self) -> str:
        """Адрес endpoint'а, к которому подключён driver (публичный аксессор, Task 0.4)."""
        return self._host

    @property
    def port(self) -> int:
        """TCP-порт endpoint'а (публичный аксессор вместо приватного _port, Task 0.4)."""
        return self._port

    # ---- Durable-подписки (Task 0.3): переживают реконнект MCP-сервера ----

    @staticmethod
    def _looks_failed(res: Any) -> bool:
        """Ответ явно провальный? (для решения «регистрировать ли намерение»)."""
        return isinstance(res, dict) and res.get("success") is False

    @staticmethod
    def _host_error_text(reply: Any) -> str:
        """Текст ошибки из ответа хоста для причины отказа: ``error``, иначе ``reason`` (Task 0.11)."""
        if isinstance(reply, dict):
            text = reply.get("error") or reply.get("reason")
            if text:
                return str(text)
        return "ответ хоста без текста ошибки"

    def _observation_reason(self, plane: str) -> str:
        """Пустая строка только при подтверждённой подписке на текущем соединении."""
        if not self._running or self._conn_lost or not self._session:
            return "disconnected"
        if plane == "all":
            return "partial_coverage"
        return "" if self._subscriptions.observing(self._session, plane) else "unconfirmed"

    def _confirmed_planes(self, command, args, reply):
        if not isinstance(reply, dict) or reply.get("success") is False:
            return ()
        result = _leaf_result(reply)
        if (
            result.get("success") is False
            or result.get("error")
            or args.get("subscriber") != self._subscriber
            or result.get("subscriber", self._subscriber) != self._subscriber
        ):
            return ()
        if command == "state.subscribe":
            key = result.get("sub_id")
            if result.get("status") == "ok" and isinstance(key, str) and key:
                return ("state", "telemetry")
            return ()
        if result.get("success") is not True:
            return ()
        if command == "observability.tail.subscribe_all":
            # reached сообщает только о постановке запроса дочерним процессам.
            result = result.get("orchestrator")
            if not isinstance(result, dict) or result.get("success") is not True:
                return ()
        if command.startswith("observability.tail."):
            taps = result.get("taps")
            if result.get("subscriber") != self._subscriber or not isinstance(taps, list) or not taps:
                return ()
            _, errors, logs = forward_tap_names(self._subscriber)
            return tuple(plane for tap, plane in ((errors, "errors"), (logs, "logs")) if tap in taps)
        if result.get("subscriber") != self._subscriber:
            return ()
        if command == "log.tail.subscribe" and result.get("tap") and result.get("managers"):
            return ("logs",)
        if command == "ui.tap.subscribe" and result.get("command") == "ui.event" and result.get("sources"):
            return ("ui",)
        return ()

    def _subscribe_request(self, command, target, args, *, replay=False, _profile=None, **kwargs):
        """Старый ответ не подтверждает новый сеанс или уже снятую подписку."""
        session = self._session
        request = self._watch.begin_subscription(_profile, command, target, args)
        if request is None:
            return dict(success=False, reason="watch_interrupted")
        remember = False
        planes = ()
        try:
            reply = self.send_command(target, command, args, **kwargs)
            if session == self._session and not self._conn_lost:
                remember = not replay and not self._looks_failed(reply) and not self._looks_failed(_leaf_result(reply))
                if self._running:
                    planes = self._confirmed_planes(command, args, reply)
            return reply
        finally:
            self._subscriptions.finish(request, args, session, planes, remember=remember)

    def _on_conn_lost(self):
        self._subscriptions.invalidate()
        super()._on_conn_lost()

    def export_subscriptions(self) -> List[Dict[str, Any]]:
        """Снимок durable-намерений (MCP-сервер передаёт их новому driver'у)."""
        return self._subscriptions.export()

    def import_subscriptions(self, intents: List[Dict[str, Any]]) -> None:
        """Загрузить намерения в этот driver (после реконнекта).

        subscriber durable-намерения ПЕРЕ-НАЦЕЛИВАЕТСЯ на текущую сессию ЗДЕСЬ, при
        загрузке (D.1): реконнект создаёт driver с новым session, и намерение старой
        сессии (``<sender>.<old_sid>``) иначе осело бы в реестре с ключом по старому
        subscriber (``_SubscriptionRegistry._key`` идентифицирует log/ui/obs-намерение
        ПО subscriber). Тогда последующий ``*_untail`` (снимает по ТЕКУЩЕМУ subscriber)
        не нашёл бы намерение → снятая подписка воскресала бы на следующем реконнекте.
        Ретаргет на import держит ключ реестра согласованным с текущим subscriber.
        """
        retargeted = [{**it, "args": self._retarget_subscriber(it.get("args") or {})} for it in (intents or [])]
        self._subscriptions.load(retargeted)

    def _retarget_subscriber(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Пере-нацелить subscriber durable-намерения на ТЕКУЩУЮ сессию (D.1).

        Реконнект создаёт driver с новым session → dotted-subscriber старой сессии
        (``<sender>.<old_sid>``) при session_isolation ON адресовал бы push мёртвому
        соединению (канал → «session not connected»). Переписываем СВОЙ subscriber
        (плоский ``<sender>`` или dotted той же семьи) на актуальный ``self._subscriber``;
        чужой/явный subscriber (напр. "watcher") не трогаем. При OFF безвредно.
        """
        sub = args.get("subscriber")
        if isinstance(sub, str) and (sub == self._sender or sub.startswith(self._sender + ".")):
            if sub != self._subscriber:
                return {**args, "subscriber": self._subscriber}
        return args

    def replay_subscriptions(self) -> List[Dict[str, Any]]:
        """Повторить все записанные подписки на текущем соединении.

        Зовётся после реконнекта: восстанавливает поток событий, который иначе
        молча оборвался бы. Идёт напрямую через send_command (не через обёртки),
        поэтому не пере-регистрирует намерения. subscriber уже пере-нацелен на
        текущую сессию при :meth:`import_subscriptions`, поэтому реестр и отправка
        согласованы. Возвращает список ``{command, target, success}`` для отчёта агенту.
        """
        results: List[Dict[str, Any]] = []
        for it in self._subscriptions.export():
            res = self._subscribe_request(it["command"], it["target"], it["args"], replay=True)
            if it["command"] == "state.subscribe":
                self._reset_revision_base()  # идёт мимо state_subscribe: новое соединение — новая база ревизии
            results.append(
                {
                    "command": it["command"],
                    "target": it["target"],
                    "success": bool(isinstance(res, dict) and res.get("success")),
                }
            )
        return results

    def unsubscribe_all(self, *, timeout: Optional[float] = None) -> List[Dict[str, Any]]:
        """Снять ВСЕ durable-подписки на бэкенде, пока сокет ещё жив (D.2 §5.2, долг D.1 §12).

        Обход снимка реестра намерений (:meth:`_SubscriptionRegistry.export`) → снимающая
        команда на каждое, через существующие обёртки (та же адресная семантика, что и
        ручное снятие: ui.tap → пустой payload, log/obs → по subscriber). ``state.subscribe``
        освобождается закрытием сокета (сервер-команды снятия по subscriber нет) → снимаем
        только локальное намерение. Best-effort: бэкенд мог умереть — исключения глушатся
        (сокет всё равно закрывается следом). Итерируем СНИМОК, обёртки мутируют реестр —
        безопасно. Возвращает отчёт ``{command, target, success}`` (для лога/пина).
        """
        results: List[Dict[str, Any]] = []
        for it in self._subscriptions.export():
            command = it.get("command")
            target = it.get("target") or ""
            args = it.get("args") or {}
            subscriber = args.get("subscriber")
            ok = True
            try:
                if command == "log.tail.subscribe":
                    self.log_untail(target, subscriber=subscriber, timeout=timeout)
                elif command == "observability.tail.subscribe":
                    self.observability_untail(target, subscriber=subscriber, timeout=timeout)
                elif command == "observability.tail.subscribe_all":
                    self.observability_untail_all(subscriber=subscriber, pm_name=target, timeout=timeout)
                elif command == "ui.tap.subscribe":
                    self.ui_untap(target, timeout=timeout)
                elif command == "state.subscribe":
                    self.state_unsubscribe(args.get("pattern", ""), subscriber=subscriber, timeout=timeout)
                else:
                    continue  # неизвестное намерение — не трогаем
            except Exception:  # noqa: BLE001 — best-effort перед закрытием сокета
                ok = False
            results.append({"command": command, "target": target, "success": ok})
        return results

    # ---- Высокоуровневые обёртки (общие билдеры протокола) ----

    def send_command(
        self,
        target: str,
        command: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Прямая команда процессу (форма CommandSender.send_command) + request-response."""
        msg = build_command_message(target, command, args, sender=self._sender, reply_to=self._reply_to)
        return self.request(msg, timeout=timeout)

    def system_command(
        self,
        command: Dict[str, Any],
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """System-команда в ProcessManager (форма CommandSender.send_system_command)."""
        msg = build_system_command_message(command, sender=self._sender, reply_to=self._reply_to)
        return self.request(msg, timeout=timeout)

    def run_start(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``system.run.start``: запустить линию (из ``ready``). Конверт ответа — как есть."""
        return self.system_command({"cmd": "system.run.start"}, timeout=timeout)

    def run_stop(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``system.run.stop``: остановить линию (возврат в ``ready``). Конверт ответа — как есть."""
        return self.system_command({"cmd": "system.run.stop"}, timeout=timeout)

    def run_ack(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``system.run.ack``: квитировать аварию (``fault`` -> ``ready``). Конверт ответа — как есть."""
        return self.system_command({"cmd": "system.run.ack"}, timeout=timeout)

    def run_status(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``system.run.status``: состояние линии. Конверт ответа — как есть.

        ``result`` = ``{state, since, run_gate, start_allowed, stop_allowed, ack_allowed, reasons, last_fault}``;
        развернуть — на вызывающем (``backend_ctl.protocol._leaf_result``).
        """
        return self.system_command({"cmd": "system.run.status"}, timeout=timeout)

    def system_shutdown(
        self,
        mode: str = "graceful",
        deadline_s: float = 1.0,
        wait: bool = True,
        wait_timeout: float | None = None,
        pm_name: str = "ProcessManager",
    ) -> dict[str, Any]:
        """Остановить систему командой ``system.shutdown`` и вернуть честные итоги по процессам.

        ADR-PMM-038 (Task 0.2) и ADR-PMM-042/044 (Task 1.4 gui-graceful-close). ``mode="force"`` — PM
        обрезает срок стопа детей до ``deadline_s`` от команды (0.1..5.0 с), не уложившихся добивает
        фаза 3 области стопа; ``graceful`` — обычный стоп, ``deadline_s`` не передаётся. Срок запроса
        6.0 с: команда может ждать в очереди PM до 5 с (предел (а)).

        При ``wait`` после принятой команды драйвер опрашивает ``supervision.status`` каждые 50 мс.
        Опрос кончается первым из: у каждого ребёнка (строки ``pm_name`` в счёт нет) есть
        ``stop_outcome`` из ``exited`` / ``terminated`` / ``killed``; ``system_stop.phase == "done"``;
        разрыв соединения; ``wait_timeout``. После конца по итогам или по ``done`` драйвер ждёт закрытия
        сокета ещё не дольше ``min(остаток, 3.0 с)``.

        ``accepted is False`` с ``reason == "already_stopping"`` — стоп идёт, опрашиваем. Прочий
        ``accepted is False`` (ошибка аргументов) — возврат сразу: без опроса, ``outcomes=None``.
        Сокет закрылся раньше ответа (``BackendUnavailable`` из запроса) — PM ушёл: ``accepted=None``,
        ``pm_gone=True``, без опроса.

        ``wait_timeout=None`` — срок по умолчанию: 20.0 с до первого снимка с ``system_stop``, затем
        ``max(20.0, deadline_at - сейчас + 12.0)`` от момента этого снимка (12.0 = ``pm_total_s`` с
        волной ``last`` + запас).

        Возврат ``{"accepted", "mode", "elapsed_s", "pm_gone", "outcomes", "unconfirmed", "timed_out"}``:
          * ``accepted`` — ``accepted`` ответа (иначе ``success``); ``None``, если ответ — timeout
            (команда могла дойти) или ответа нет, потому что сокет закрылся раньше;
          * ``pm_gone`` — PM закрыл сокет backend_ctl. Сам процесс PM в этот момент может быть ещё
            жив: транспорт закрывается раньше остальных частей PM;
          * ``elapsed_s`` — от отправки команды до конца ожидания;
          * ``outcomes`` — ``{имя: итог}`` по детям: последнее не-``null`` ``stop_outcome`` за все
            снимки; без итога — ``None``. ``None`` целиком, если опроса не было;
          * ``unconfirmed`` — имена без итога, по алфавиту (``None``, если опроса не было);
          * ``timed_out`` — опрос кончился по ``wait_timeout``.

        Предел: PM после ``done`` ещё до 0.5 с отвечает на статус, если его опрашивают прямо
        сейчас (C-88, ADR-PMM-045), и последний итог обычно доезжает. Но опрос реже 0.25 с или
        ответ, не успевший уйти через транспорт, оставляют имя без итога: оно попадает в
        ``unconfirmed`` — «PM не подтвердил», а не «ребёнок жив».
        """
        command: dict[str, Any] = {"cmd": "system.shutdown", "mode": mode}
        if mode == "force":
            command["deadline_s"] = deadline_s
        started = time.monotonic()
        try:
            reply = self.system_command(command, timeout=6.0)
        except TokenFileMissing:  # команда до PM не дошла — это не «PM ушёл» (0.12a)
            raise
        except BackendUnavailable:
            # PM закрыл сокет раньше, чем ответил: команда дошла и стоп идёт — это и есть «PM ушёл».
            return {
                "accepted": None,
                "mode": mode,
                "elapsed_s": round(time.monotonic() - started, 3),
                "pm_gone": True,
                "outcomes": None,
                "unconfirmed": None,
                "timed_out": False,
            }
        reply_dict = reply if isinstance(reply, dict) else {}
        # Живой ответ — конверт process.command.response: ответ ``system.shutdown`` лежит в ``result``,
        # а ``success`` конверта True и на отказе already_stopping. Читаем лист; timeout — по плоскому ответу.
        payload = _leaf_result(reply_dict)
        accepted: bool | None
        if reply_dict.get("error") == "timeout":
            accepted = None
        else:
            raw_accepted = payload.get("accepted", payload.get("success"))
            accepted = bool(raw_accepted)
        reply_mode = payload.get("mode", mode)
        # accepted False при already_stopping — стоп идёт, итоги честные; прочий отказ — стоп не начат.
        stop_running = accepted is not False or payload.get("reason") == "already_stopping"
        if not wait or not stop_running:
            # PM отверг команду (ошибка аргументов) — сокет не закроется: не ждём.
            pm_gone = False if accepted is False else bool(self.connection_lost)
            return {
                "accepted": accepted,
                "mode": reply_mode,
                "elapsed_s": round(time.monotonic() - started, 3),
                "pm_gone": pm_gone,
                "outcomes": None,
                "unconfirmed": None,
                "timed_out": False,
            }
        outcomes, pm_gone, timed_out = self._poll_shutdown_outcomes(started, wait_timeout, pm_name)
        return {
            "accepted": accepted,
            "mode": reply_mode,
            "elapsed_s": round(time.monotonic() - started, 3),
            "pm_gone": pm_gone,
            "outcomes": outcomes,
            "unconfirmed": sorted(name for name, outcome in outcomes.items() if outcome is None),
            "timed_out": timed_out,
        }

    def _poll_shutdown_outcomes(
        self, started: float, wait_timeout: float | None, pm_name: str
    ) -> tuple[dict[str, str | None], bool, bool]:
        """Опрос ``supervision.status`` после ``system.shutdown``: ``(outcomes, pm_gone, timed_out)``.

        Порядок такта: снимок -> конец «у всех итог» / ``done`` -> только потом ``connection_lost``.
        Часы — только через модуль ``time`` (тесты подменяют ``backend_ctl.driver.time``).
        """
        poll_interval_s = 0.05
        socket_wait_s = 3.0
        default_wait_s = 20.0
        done_outcomes = ("exited", "terminated", "killed")
        outcomes: dict[str, str | None] = {}
        budget_s = default_wait_s if wait_timeout is None else float(wait_timeout)
        wait_until = started + budget_s
        budget_fixed = wait_timeout is not None
        pm_gone = False
        timed_out = False
        finished_by_outcomes = False

        while True:
            now = time.monotonic()
            if now >= wait_until:
                timed_out = True
                break
            try:
                reply = self.supervision_status(pm_name=pm_name, timeout=min(2.0, max(0.05, wait_until - now)))
            except TokenFileMissing:  # опрос не дошёл до PM — это не «PM ушёл» (0.12a)
                raise
            except BackendUnavailable:
                pm_gone = True
                break
            snapshot = _leaf_result(reply)
            processes = snapshot.get("processes") if isinstance(snapshot, dict) else None
            if isinstance(processes, dict) and snapshot.get("success") is not False:
                system_stop = snapshot.get("system_stop")
                if not budget_fixed and isinstance(system_stop, dict):
                    deadline_at = system_stop.get("deadline_at")
                    if isinstance(deadline_at, (int, float)):
                        budget_fixed = True
                        extended_s = max(default_wait_s, float(deadline_at) - time.time() + 12.0)
                        wait_until = time.monotonic() + extended_s
                names = [name for name, entry in processes.items() if name != pm_name and isinstance(entry, dict)]
                for name in names:
                    outcome = processes[name].get("stop_outcome")
                    outcomes.setdefault(name, None)
                    if outcome is not None:
                        outcomes[name] = outcome
                # ``outcomes`` — все дети, виденные в любом снимке; пустой набор не есть «все подтверждены».
                all_done = bool(outcomes) and all(outcome in done_outcomes for outcome in outcomes.values())
                phase_done = isinstance(system_stop, dict) and system_stop.get("phase") == "done"
                if all_done or phase_done:
                    finished_by_outcomes = True
                    break
            if self.connection_lost:
                pm_gone = True
                break
            time.sleep(min(poll_interval_s, max(0.0, wait_until - time.monotonic())))

        if finished_by_outcomes:
            socket_until = min(wait_until, time.monotonic() + socket_wait_s)
            while not pm_gone and time.monotonic() < socket_until:
                if self.connection_lost:
                    pm_gone = True
                    break
                time.sleep(min(0.1, max(0.0, socket_until - time.monotonic())))
            if not pm_gone:
                pm_gone = bool(self.connection_lost)
        return outcomes, pm_gone, timed_out

    # ---- Интроспекция (P1 команды) ----

    def introspect_handlers(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Хендлеры процесса: ключи message_dispatcher + команды CommandManager."""
        return self.send_command(process, "introspect.handlers", **kw)

    def introspect_registers(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Регистры процесса (имена + поля; пусто = нет worker-side приёмника)."""
        return self.send_command(process, "introspect.registers", **kw)

    def introspect_status(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Статус процесса: имя, воркеры, состояние."""
        return self.send_command(process, "introspect.status", **kw)

    def get_status(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Алиас introspect_status (симметрия с MCP-инструментами P3)."""
        return self.introspect_status(process, **kw)

    def introspect_router_stats(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Счётчики router'а процесса (сырой dict): sent_ok/received/dropped/errors.

        Среди ключей ``queue_*``: ``queue_retired`` — брошенные очереди, отпущенные этим процессом после
        рестарта или снятия получателя; ``queue_buffered_dropped_at_retire`` — сообщения, лежавшие в их
        буферах (C-36, ADR-PMM-054). Оба накопительные, на процесс.
        """
        return self.send_command(process, "introspect.router_stats", **kw)

    def introspect_queues(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Глубины очередей процесса (сырой dict): backpressure-диагностика."""
        return self.send_command(process, "introspect.queues", **kw)

    def introspect_plugins(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Каталог плагинов процесса + failed_imports (Ф2.3: опечатка в плагине видна)."""
        return self.send_command(process, "introspect.plugins", **kw)

    def introspect_telemetry(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Readback телеметрийного gate процесса (Ф4 Task 4.1): что публикуется и как часто.

        Сырой dict команды ``introspect.telemetry`` (симметрия с ``introspect_queues``/
        ``introspect_router_stats``): ``gate_active``, эффективная ``publish``-секция,
        развёрнутое ``resolved`` (per-метрика enabled/interval_sec), ``unknown_metrics``
        (опечатки) и ``throttle_rules`` центральной плоскости. Только чтение — состояние
        gate перестаёт быть видимым лишь по эффекту в дереве.

        **Task 3.2 (ADR-PM-035): здесь же живёт ОПРОС УРОВНЕЙ** — секции ``levels``
        (пакетный снимок: все метрики и все воркеры одним ответом) и ``snapshot_ts``.
        Отдельной команды опроса нет и заводить её не нужно: расширена эта. Ответ
        проходит сырым dict'ом, поэтому новые секции приезжают сюда без правок драйвера.

        Две оговорки, без которых секции читаются неверно:

        - ``levels`` — то, что собирает ТЕЛЕМЕТРИЙНЫЙ ТИК, а не весь
          ``processes.<name>.state``: ``uptime``/``error``/``paused``/``frozen``/
          ``pid``/``status`` пишут другие публикаторы и опросом не приходят.
          **``frame_count`` и ``drops`` из этого списка ИСКЛЮЧЕНЫ** — они приходят,
          и с Ф1 «порта наблюдений» приходят ВЛОЖЕННО:
          ``levels.state.plugins.<писатель>.{frame_count,drops,capture_fps}``.
          Искать их на плоском уровне ``levels.state.*`` — получить «поля нет» при
          живом числе этажом ниже. Прежняя редакция этой строки утверждала
          обратное и спорила с описанием того же ответа в ``mcp_tools.py``;
        - ``snapshot_ts`` — возраст ОТВЕТА, не возраст чисел. У остановленного воркера
          штамп идёт, а числа стоят. Свежесть уровней читать по per-worker ``cycles``
          внутри ``levels``, в паре со штампом.

        Не путать с :meth:`telemetry_snapshot` / :meth:`telemetry_history` — это ДРУГОЙ
        механизм и другая цена: они читают локальную read-model (ADR-136), наполняемую
        push-дельтами ``state.changed`` под активной подпиской, и делают **0 IPC**;
        уровни там появляются, только если публикация включена и подписка объявлена.
        ``levels`` — поход в процесс (1 IPC), и работает при закрытом publisher-гейте,
        когда read-model пуста по устройству.
        """
        return self.send_command(process, "introspect.telemetry", **kw)

    def introspect_memory(self, process: str, *, timeout: Optional[float] = None) -> MemoryStats:
        """Инвентарь памяти процесса (SHM / пул займов / очереди) как :class:`MemoryStats`.

        Только статистика (Dict at Boundary) — кадры/содержимое SHM по сокету не
        гоняем. Секции best-effort: недоступная подсистема → ``None`` (не ошибка).
        Возвращает типизированный результат с сырым ответом в ``.raw`` (симметрия
        с :meth:`queues`/:meth:`router_stats`, но команда — новая ``introspect.memory``).
        """
        res = self.send_command(process, "introspect.memory", timeout=timeout)
        return MemoryStats.from_response(res)

    # ---- Типизированные обёртки (dataclass-результаты, Ф1 Task 1.2) ----
    #
    # Никакой бизнес-логики — только форма: сырой introspect-ответ → dataclass с
    # явными полями (+ сырой dict в .raw). Реальные команды берутся из
    # BuiltinCommands._register_introspect_commands (router_stats/queues/status).
    # Отдельной introspect.wire-команды в системе НЕТ (есть только wire.configure/
    # deconfigure — это действия, не интроспекция), поэтому wire_status() не вводим:
    # обёртывать нечего (сверено с builtin_commands.py). Появится introspect.wire —
    # добавим симметрично.

    def router_stats(self, process: str, **kw: Any) -> RouterStats:
        """Счётчики router'а процесса как :class:`RouterStats` (форма, не логика)."""
        return RouterStats.from_response(self.introspect_router_stats(process, **kw))

    def queues(self, process: str, **kw: Any) -> QueueDepths:
        """Глубины очередей процесса как :class:`QueueDepths` (форма, не логика)."""
        return QueueDepths.from_response(self.introspect_queues(process, **kw))

    def worker_status(self, process: str, **kw: Any) -> WorkerStatus:
        """Статус процесса и воркеров как :class:`WorkerStatus` (форма, не логика)."""
        return WorkerStatus.from_response(self.introspect_status(process, **kw))

    def observability_counters(
        self,
        process: str,
        *,
        flush: bool = False,
        timeout: Optional[float] = None,
    ) -> ObservabilityCounters:
        """Потери трёх плоскостей наблюдаемости как :class:`ObservabilityCounters` (2.V2).

        Спрашивает у живого процесса ``introspect.observability`` и оставляет из
        ответа то, что отвечает на один вопрос: **что уже потеряно**. Счётчики
        логгера до этой обёртки наружу не выходили — их читал только тест, то есть
        сигнал существовал и был недоступен там, где его спрашивают.

        ``flush`` — попросить КОГЕРЕНТНЫЙ снимок (Task 5.7): счётчик «записано»
        включит всё уже эмитированное, а не только доехавшее до такта батчинга.
        Нужен тому, кто судит по дельте двух снимков; для разового «что потеряно»
        не нужен и по умолчанию выключен, чтобы не менять политику батчинга
        наблюдаемой системы.
        """
        args = {"flush": True} if flush else None
        res = self.send_command(process, "introspect.observability", args, timeout=timeout)
        return ObservabilityCounters.from_response(res)

    def history_query(
        self,
        *,
        kind: Optional[str] = None,
        metric: Optional[str] = None,
        process: Optional[str] = None,
        module: Optional[str] = None,
        severity: Optional[List[str]] = None,
        min_severity: Optional[int] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
        text: Optional[str] = None,
        limit: Optional[int] = None,
        pm_name: str = "ProcessManager",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """История наблюдаемости из sqlite-стора БЕЗ отдельного драйвера/файла (Ф3 Task 3.5, T6/CTL-F6).

        Закрывает разрыв, названный ревью Ф1 (2026-09-01): все прочие обёртки этого
        файла отвечают на «что происходит СЕЙЧАС» (``log_tail``/``observability_tail`` —
        живой хвост, push-подписка); «что БЫЛО» до этой задачи читалось только руками
        через sqlite-файл — агент открывал БД сам, драйвером тут было нечего звать.

        **Путь к БД — ТОЛЬКО из readback (К2), никакого запасного резолвера.**
        ``resolve_default_db_path()`` (тот же, что использует сам стор при дефолтной
        конфигурации) сюда осознанно не подмешан: он угадывает путь по env, а не
        спрашивает ЭТОТ процесс, где реально лежит ЕГО файл (свой ``db_path`` на
        процесс — не общий на систему). Опрашивается ``introspect.observability``
        адресата ``pm_name`` → секция ``history``; ``history.enabled is False`` или
        отсутствующий ``history.db_path`` — названный отказ, sqlite при этом НЕ
        открывается вовсе (тест шпионит monkeypatch на ``sqlite3.connect`` именно
        на этих путях).

        **Соединение — read-only (К3):** ``sqlite3.connect(f"file:{db_path}?mode=ro",
        uri=True)``, вызвано как атрибут МОДУЛЯ ``sqlite3`` (не
        ``from sqlite3 import connect``) — так открытие видно шпиону снаружи, и
        реальная попытка INSERT через это же соединение отказывает по факту, а не
        по обещанию (испытано тестом, не только описано). Несуществующий путь —
        именованная ошибка, файл при этом на диске НЕ создаётся.

        **Записи видны с ЗАДЕРЖКОЙ: наблюдено 94–112 мс, расчётный потолок ≈125 мс
        (Windows, Task 3.3).**
        Граница НАБЛЮДЁННАЯ, а не расчётная: замер на живой проводке, 10
        повторов — 109 94 109 110 109 110 109 109 110 109 мс, медиана 109, то
        есть девять из десяти больше «такта дренажа». Складывается из такта
        (``flush_interval_sec``, 100 мс), разрешения системного таймера Windows
        (15.6 мс) и самой транзакции. Писать «до 100 мс» было бы вредно ровно
        для того читателя, ради которого строка и написана: он подождал бы
        такт, перезапросил, снова не увидел записи и пошёл искать дефект.
        Store-tap процесса больше не пишет в БД синхронно: запись уходит в
        очередь, а в стор её уносит фоновый поток пачкой. Драйвер живёт в ДРУГОМ
        процессе и дожать чужую очередь не может (``ObservabilityStore.
        flush_writers`` работает только внутри процесса-владельца), поэтому
        сразу после события ряд может быть КОРОЧЕ ожидаемого — и это норма, а не
        дефект наблюдаемости. Ждать нечего: повторить запрос через такт.
        Ёмкость очереди — ручка ``observability.history.queue_capacity``.

        **WAL-хазард (испытан живьём, не только описан).** ``ObservabilityStore``
        держит файл в режиме WAL: активный писатель может в этот самый момент
        иметь незакоммиченные страницы в ``-wal``/``-shm``. Read-only соединение
        читает ПОСЛЕДНИЙ ЗАКОММИЧЕННЫЙ снимок (WAL-режим это позволяет без блокировки
        писателя) — новые, ещё не закоммиченные пишущим потоком строки в ответе не
        появятся ДО коммита, но соединение не подвисает и не роняет ошибку из-за
        параллельной записи. Если рядом с файлом БД нет ``-shm``/``-wal`` (писатель
        никогда не открывал файл в этом процессе) — sqlite и в read-only режиме сам
        заводит недостающий `-shm`, если каталог доступен на запись; на каталоге,
        доступном ТОЛЬКО на чтение, это уже провал открытия — именованная ошибка тем
        же путём, что «несуществующий файл» (не отдельный код).

        **Фильтры сужают (К4), не расширяют.** ``severity`` — СПИСОК (членство, не
        порог) — пустой список читается как «не фильтровать» (см. хазард-тест автора:
        решение явное, не случайность truthy-проверки). ``min_severity`` — порог по
        ``severity_number``. ``since``/``until`` — К5: отрицательное — окно последних
        ``|N|`` секунд ОТ ЧАСОВ ДРАЙВЕРА (не писателя — см. :func:`_history_resolve_ts`),
        ноль и положительное — абсолютный unix-ts (ноль — эпоха, не «сейчас»).
        Порядок ответа — ``ORDER BY id DESC`` (свежие первыми): при доливке старых
        записей батчем ``ts`` и ``id`` расходятся, и сортировка держится на ``id``,
        как у самого стора (``ObservabilityStore.list_records``/``search``).

        ``text`` (К6) ищет ПОЛНОТЕКСТОВО (FTS5 — токен целиком), не подстрокой:
        ``text="ash"`` не находит «crash». Запрос без единого слова (``"!!!"``) и
        отсутствие индекса в сборке sqlite3 — оба именованный отказ, а не пустой
        список: «ничего не нашлось» и «искать было нечем» — разные факты.

        ``metric`` (Task 3.1, К8) — срез по ПОЛНОМУ имени метрики
        (``capture.drops``, с писателем: без него имена столкнулись бы между
        процессами) плюс два ключа сверх обычного конверта:

          * ``series`` — ``[[ts, value], …]``, **СТАРЫЕ ПЕРВЫМИ**: обратный
            порядок относительно ``rows``, потому что ряд читают как временной, а
            ленту — как хвост;
          * ``series_skipped`` — сколько строк среза НЕ дали точки (нет числового
            ``extra.value``). Строка при этом остаётся в ``rows``: она не мусор,
            она просто не число.

        Оба ключа есть всегда, когда задан ``metric`` — в том числе нулём.
        Отказ по ``metric`` остался, но у него теперь ДРУГОЕ основание: не «задача
        не сделана», а «в ЭТОМ файле нет колонки ``metric``» (стор доливает её при
        открытии на запись, а history_query читает файл read-only и мигрировать не
        вправе). Довод тот же, что и прежде: отдать весь стор вместо среза значило
        бы «фильтр не сузил» вместо «фильтровать нечем».

        ``limit`` (К8) — не задан → 100 (не «вся БД»). Байтовый потолок MCP-ответа
        (``full=true`` его снимает) — другой рубеж, применяется в ``dispatch.py``
        поверх ЛЮБОГО инструмента и к числу строк отношения не имеет; здесь не
        реализуется намеренно (иначе тот же факт судился бы в двух местах и мог
        разойтись — как уже случилось однажды со схемами `full`, M2 Task 0.4).

        Returns:
            Успех: ``{"success": True, "rows": [...], "db_path": <из readback>,
            "count": len(rows)}`` плюс ``series``/``series_skipped`` при заданном
            ``metric``. Строка — ``id/kind/process/module/ts/severity/
            severity_number/metric/message/extra`` (``extra`` — dict, не JSON-строка;
            ``metric`` — ``None`` у лога, ошибки и агрегата окна).
            Отказ: ``{"success": False, "error": <причина с адресом>}``, в проверяемых
            К2/К3/К6/К7 случаях — до открытия БД либо без единой доехавшей строки.
        """
        # К2: путь к БД — только из readback; resolve_default_db_path() НЕ зовётся.
        readback = _leaf_result(self.send_command(pm_name, "introspect.observability", timeout=timeout))
        history = readback.get("history") if isinstance(readback, dict) else None
        if not isinstance(history, dict):
            return _history_fail(f"introspect.observability({pm_name!r}) не вернул секцию history вовсе: {readback!r}")
        if not history.get("enabled"):
            reason = history.get("reason") or "history.enabled=False (причина не названа процессом)"
            return _history_fail(f"история недоступна на процессе {pm_name!r}: {reason}")
        db_path = history.get("db_path")
        if not isinstance(db_path, str) or not db_path:
            # Н-4 (ревью): раньше сюда проходил ЛЮБОЙ truthy db_path (число/список/dict),
            # и падал уже позже, необработанным AttributeError, внутри
            # _history_readonly_uri (".replace" у не-строки нет). Тип проверяется здесь,
            # у границы readback'а — там, где и положено ловить форму чужого ответа.
            return _history_fail(
                f"история недоступна на процессе {pm_name!r}: introspect.observability отдал "
                f"history.db_path={db_path!r} ({type(db_path).__name__}) — ожидалась непустая "
                "строка пути, читать нечего"
            )

        # Н-3 (ревью): limit уходит в SQL как есть, а SQLite читает LIMIT -1 как «без
        # предела» — на сторе у потолка ретенции (200 000 строк) это ~145 МБ одним ответом.
        # Схема объявляет limit integer без нижней границы, поэтому клэмп — здесь, а не
        # только описанием в схеме (описание не исполняется).
        effective_limit = max(1, int(limit)) if limit is not None else _HISTORY_DEFAULT_LIMIT
        resolved_since = _history_resolve_ts(since)
        resolved_until = _history_resolve_ts(until)

        # К3: sqlite3.connect как атрибут МОДУЛЯ (не from-import) — открытие видно
        # шпиону теста снаружи; read-only URI — до этой строки БД не открывается вовсе.
        try:
            conn = sqlite3.connect(_history_readonly_uri(db_path), uri=True)
        except sqlite3.Error as exc:
            return _history_fail(f"не удалось открыть историю read-only по пути {db_path!r}: {exc}")

        try:
            conn.row_factory = sqlite3.Row
            # К8: колонку спрашиваем у ФАЙЛА. Отказ по ``metric=`` на файле без
            # колонки — названный, и это тот же довод, которым отказ стоял до
            # Task 3.1: молчаливый пропуск фильтра отдал бы ВЕСЬ стор вместо
            # среза по метрике, то есть «фильтр не сузил» вместо «фильтровать
            # нечем». Изменилось только основание: не «задача не сделана», а
            # состояние конкретного файла, и оно проверяемо.
            with_metric = _history_has_metric_column(conn)
            if metric is not None and not with_metric:
                return _history_fail(
                    f"срез по метрике невозможен: в файле истории {db_path!r} нет колонки "
                    f"{_HISTORY_METRIC_COLUMN!r} (её доливает ObservabilityStore при открытии НА ЗАПИСЬ, "
                    "с версии Task 3.1). history_query открывает файл только на чтение и мигрировать "
                    "его не вправе — запустите процесс-владелец этого файла на текущей версии. "
                    "Отдать весь стор вместо среза значило бы «фильтр не сузил», а не «фильтровать нечем»."
                )
            if text is not None:
                where_clauses, params = _history_where_clauses(
                    kind=kind,
                    module=module,
                    process=process,
                    metric=metric,
                    severity_in=severity,
                    min_severity=min_severity,
                    since=resolved_since,
                    until=resolved_until,
                    prefix="r.",
                )
                try:
                    rows = _history_search_rows(
                        conn,
                        text,
                        where_clauses=where_clauses,
                        params=params,
                        limit=effective_limit,
                        with_metric=with_metric,
                    )
                except ObservabilitySearchError as exc:
                    return _history_fail(str(exc))
            else:
                where_clauses, params = _history_where_clauses(
                    kind=kind,
                    module=module,
                    process=process,
                    metric=metric,
                    severity_in=severity,
                    min_severity=min_severity,
                    since=resolved_since,
                    until=resolved_until,
                )
                try:
                    rows = _history_list_rows(
                        conn,
                        where_clauses=where_clauses,
                        params=params,
                        limit=effective_limit,
                        with_metric=with_metric,
                    )
                except _HISTORY_OUR_OWN_BUG:
                    # Q1 (ревью, итерация 2): баг драйвера не переодевается в отказ о файле —
                    # «чтение истории по <путь> провалилось» отправило бы искать причину в файл.
                    raise
                except sqlite3.Error as exc:
                    # Н-4 (ревью): sqlite3.DatabaseError («file is not a database») —
                    # РОДИТЕЛЬ OperationalError, не потомок; узкий except его пропускал.
                    return _history_fail(f"чтение истории по {db_path!r} провалилось: {exc}")
        finally:
            # Хазард автора: соединение обязано закрыться и на пути с исключением —
            # иначе неудачный вызов агента копит открытые read-only хэндлы на файл.
            conn.close()

        answer = {"success": True, "rows": rows, "db_path": db_path, "count": len(rows)}
        if metric is not None:
            # К8: ``series`` и ``series_skipped`` появляются вместе и только при
            # заданной метрике — ряд без имени метрики был бы смесью разных
            # величин на одной оси. Оба ключа присутствуют ВСЕГДА, когда метрика
            # задана, в том числе нулями: появляющийся-по-случаю ключ читается
            # как «пропусков не считали», а не как «их не было».
            answer["series"], answer["series_skipped"] = _history_series(rows)
        return answer

    def introspect_capabilities(self, process: str, **kw: Any) -> Dict[str, Any]:
        """Карточка процесса (сырой dict): команды+descriptions, регистры, handlers."""
        return self.send_command(process, "introspect.capabilities", **kw)

    def supervision_status(
        self,
        process: Optional[str] = None,
        *,
        pm_name: str = "ProcessManager",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Supervision-снимок (D.1b): epoch топологии + per-process incarnation,
        restart_count, last_exit, status, pid, started_at, instance_restarts.
        ``process`` фильтрует один процесс.

        Сырой dict (Dict at Boundary). Маркер «до/после рестарта» — пара
        ``pid`` + ``instance_restarts`` (видит замену инстанса всегда, в обоих режимах
        ``restart_reuse_queues``). ``instance_restarts`` считает ЛЮБУЮ замену
        через ``process.restart`` — и ручную, и авто-рестарт supervision (монитор
        перезапускает упавшего той же командой). ``incarnation`` растёт при смене
        identity очередей (по умолчанию — на каждом рестарте) — это fencing-token и
        курсорная плоскость B.1, а не ответ на вопрос «был ли рестарт».
        ``orphaned_read_locks`` — накопленные находки замка чтения, занятого без
        читателя (C-36, ADR-PMM-054). ``restart_count`` —
        краш-рестарты в окне истории монитора.
        """
        args = {"process": process} if process else {}
        return self.send_command(pm_name, "supervision.status", args, timeout=timeout)

    def process_restart_verified(
        self,
        process: str,
        *,
        wait: float = 60.0,
        pm_name: str = "ProcessManager",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Рестарт процесса с PID-ДОКАЗАТЕЛЬСТВОМ за один вызов (Ф4 Task 4.4).

        Закрывает дыру «медленная команда выглядит отказом»: `process.restart` штатно
        занимает больше таймаута ответа (graceful-stop), поэтому сырой ``system_command``
        отдаёт ``{"error": "timeout"}`` при РЕАЛЬНО доставленной команде — сигнал не
        связан с реальностью. Здесь вердикт выносит **факт**, а не ответ:

        1. ``pid_before``/``instance_restarts`` — из ``supervision.status`` (Task 2.1);
        2. ``process.restart`` в PM; таймаут ОТВЕТА терпим (он ничего не доказывает);
        3. поллинг ``supervision.status`` до ``wait`` секунд, пока не появится ЖИВОЙ
           процесс, чья ЗАМЕНА подтверждена маркером Task 2.1 — **pid + instance_restarts**.

        **Почему маркер парный (ревью Фазы 4, находка 2).** Один pid недостаточен в
        обе стороны: ОС (особенно Windows) переиспользует pid'ы — совпадение pid у нового
        инстанса дало бы ложное «рестарта не было», хотя `instance_restarts` вырос;
        а смена pid без ``alive`` — это «новый инстанс поднялся и умер», что не «успех».
        Поэтому: ``restarted = (pid сменился ИЛИ instance_restarts вырос) И новый инстанс жив``.
        Полуудача (замена произошла, инстанс мёртв) отдаётся как ``restarted=False`` с
        ``reason`` и ``replaced=True`` — она не должна читаться ни как успех, ни как
        «ничего не произошло».

        **``timeout`` vs ``wait`` (Task 0.2, M4) — это два РАЗНЫХ бюджета, не один.**
        ``timeout`` ограничивает только ОТПРАВКУ команды `process.restart` (сколько мы
        готовы стоять на сокете, ожидая ответа, который всё равно не судим) — на неё
        и не завязан дальше ничего. Она ходит с потолком ``min(timeout, 5.0)``
        (:data:`_RESTART_REQUEST_TIMEOUT_S`), а не с полным ``timeout`` вызывающего —
        иначе дедлайн окна подтверждения, отсчитанный ДО отправки, оказывался бы
        частично или полностью съеден медленным запросом ещё до первого опроса.
        ``wait`` — это окно ПОДТВЕРЖДЕНИЯ, и его дедлайн стартует ПОСЛЕ того, как запрос
        вернулся (неважно, ответом или таймаутом). Пример на буквальных значениях из
        acceptance criteria: ``wait=60.0, timeout=90.0`` — запрос честно тянется 70с
        (graceful-stop, уложился в ``timeout`` вызывающего, но дольше ``wait``); при
        отсчёте дедлайна ДО отправки (0.0+60.0=60.0) окно оказалось бы уже пройдено
        к моменту возврата запроса (t=70.0) — ни одного опроса, живой заново поднявшийся
        процесс отдавался бы как ``restarted: false``. При отсчёте ПОСЛЕ возврата
        (70.0+60.0=130.0) окно доступно целиком, и `restarted: true` — то, что реально
        произошло.

        Returns:
            ``{restarted, replaced, alive, pid_before, pid_after,
            instance_restarts_before/after, elapsed, polls, process}``
            (+ ``reason`` при неуспехе). ``polls`` — сколько снимков ``supervision.status``
            сделано в окне подтверждения; ноль не может случиться молча (поле есть
            всегда, даже когда ``wait<=0`` и оно честно равно 0). Опрос, вернувший
            ``__error__`` («PM моргнул на рестарте»), тоже считается в ``polls`` —
            это была реальная попытка и реальная секунда из бюджета ``wait``, просто
            без результата, а не «опроса не было».
        """
        import time

        # Начало ВСЕГО вызова — до первого обращения к PM. Из него считается `elapsed`
        # (ревью Ф0.5, находка 3): прежде отметка бралась ПОСЛЕ до-снимка, а тот ходит
        # к PM и может тянуться до `timeout`. Воспроизведение ревьюера: до-снимок 40.0с,
        # окно 0.5с → реально 40.5с от входа в метод, а `elapsed` показывал 0.5.
        began = time.monotonic()
        #: Дедлайн окна подтверждения. До входа в цикл его нет — до тех пор опросов и не
        #: бывает; `_poll_timeout` это учитывает и отдаёт `timeout` как есть.
        deadline: Optional[float] = None

        def _poll_timeout() -> Optional[float]:
            """Таймаут ОДНОГО опроса — не больше остатка окна `wait` (ревью Ф0.5, находка 2).

            Прежде каждый опрос уходил с ПОЛНЫМ `timeout` вызывающего, и при
            `timeout > wait` один молчащий `supervision.status` съедал окно и вылезал за
            бюджет оператора. Воспроизведение ревьюера на виртуальных часах:
            `wait=60, timeout=90`, PM молчит → `polls=1`, `elapsed=90.5`,
            `restarted=False` при РЕАЛЬНО перезапущенном процессе (pid 100→200,
            `instance_restarts` 0→1, `alive`). То есть ровно тот класс M4, который задача
            и закрывала, — просто с другой ноги.

            Опросов при этом НЕ становится больше: молчащий PM законно расходует окно
            одним долгим опросом, и лишние обращения к молчащему собеседнику ничего не
            добавляют. Чинится перерасход бюджета, а не число попыток — это разные вещи,
            и первая редакция сторожа (`polls >= 2`) требовала второго, а не первого.
            """
            if deadline is None:
                return timeout
            остаток = max(0.0, deadline - time.monotonic())
            return остаток if timeout is None else min(timeout, остаток)

        def _snapshot() -> Dict[str, Any]:
            """Запись процесса из supervision-снимка + провенанс неудачи чтения.

            Пустой dict — это ДВА разных факта: «PM не ответил» и «такого процесса нет».
            Схлопывать их нельзя (ревью Фазы 4, находка 8): при лежащем PM подсказка
            «проверь имя» уводит разбор в сторону.
            """
            res = _leaf_result(self.supervision_status(process, pm_name=pm_name, timeout=_poll_timeout()))
            if not isinstance(res, dict) or res.get("success") is False or "processes" not in res:
                return {"__error__": res}
            procs = res.get("processes")
            entry = procs.get(process) if isinstance(procs, dict) else None
            return entry if isinstance(entry, dict) else {}

        before = _snapshot()
        if "__error__" in before:
            return {
                "restarted": False,
                "process": process,
                "reason": f"supervision.status недоступен (PM не ответил): {before['__error__']}",
            }
        if not before:
            return {
                "restarted": False,
                "process": process,
                "reason": f"процесс {process!r} не найден в supervision-снимке (проверь имя)",
            }
        pid_before = before.get("pid")
        restarts_before = before.get("instance_restarts")

        # Две отметки времени, а не одна, и это не педантизм (Task 0.2, M4).
        # `began` (взят в начале метода, ДО до-снимка) — начало ВСЕГО вызова, из него
        # считается `elapsed`: оператору нужна полная цена «проверенного рестарта».
        # `started` — начало окна ПОДТВЕРЖДЕНИЯ, из него считается дедлайн `wait`.
        # Пока обе роли исполняла одна отметка, взятая ДО отправки, медленный запрос
        # съедал окно опроса целиком: цикл не делал ни одной итерации, и живой заново
        # поднявшийся процесс отдавался как `restarted: false`.
        request_timeout = _RESTART_REQUEST_TIMEOUT_S if timeout is None else min(timeout, _RESTART_REQUEST_TIMEOUT_S)
        restart_reply = self.system_command(
            {"cmd": "process.restart", "process_name": process}, timeout=request_timeout
        )
        started = time.monotonic()

        def _replaced(snap: Dict[str, Any]) -> bool:
            """Инстанс заменён: сменился pid ЛИБО вырос счётчик замен (маркер Task 2.1)."""
            pid_now = snap.get("pid")
            restarts_now = snap.get("instance_restarts")
            if pid_now and pid_before and pid_now != pid_before:
                return True
            return isinstance(restarts_now, int) and isinstance(restarts_before, int) and restarts_now > restarts_before

        after: Dict[str, Any] = before
        # С этого момента `_poll_timeout()` режет таймаут опроса остатком окна.
        deadline = started + max(0.0, wait)
        polls = 0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            snap = _snapshot()
            # Опрос — реальная попытка и реальная секунда бюджета `wait`, считаем его в
            # `polls` даже когда PM моргнул на рестарте (см. докстроку метода): молчаливого
            # нуля не будет ни в успешном, ни в целиком неудачном окне подтверждения.
            polls += 1
            if "__error__" in snap:
                continue  # PM моргнул на рестарте — это не вердикт, продолжаем ждать
            after = snap
            if _replaced(after) and after.get("alive"):
                break

        replaced = _replaced(after)
        alive = after.get("alive")
        restarted = bool(replaced and alive)
        result: Dict[str, Any] = {
            "restarted": restarted,
            # Разведено сознательно: «замена произошла» и «новый инстанс жив» — разные
            # факты, и полуудача не должна прятаться ни в успехе, ни в «ничего не было».
            "replaced": replaced,
            "process": process,
            "pid_before": pid_before,
            "pid_after": after.get("pid"),
            "instance_restarts_before": restarts_before,
            "instance_restarts_after": after.get("instance_restarts"),
            "alive": alive,
            # От `began`, а не от `started`: это цена ВСЕГО вызова для оператора
            # (отправка + подтверждение), а не длина одного лишь окна опроса.
            "elapsed": round(time.monotonic() - began, 2),
            # Сколько снимков supervision.status сделано в окне ПОДТВЕРЖДЕНИЯ (после
            # возврата запроса). Не включает ДО-снимок — тот не часть ожидания.
            "polls": polls,
            # Ответ команды сохранён как СПРАВКА, а не как вердикт: он мог быть timeout'ом
            # при успешном рестарте (и наоборот — success при неудавшемся старте нового).
            "restart_reply": restart_reply if isinstance(restart_reply, dict) else None,
        }
        if not restarted:
            if replaced:
                result["reason"] = (
                    f"инстанс заменён (pid {pid_before} → {after.get('pid')}, "
                    f"instance_restarts {restarts_before} → {after.get('instance_restarts')}), "
                    "но НОВЫЙ инстанс не жив — рестарт выполнен и провалился на старте"
                )
            else:
                result["reason"] = (
                    f"замена инстанса не подтверждена за {wait}s (pid {pid_before} → "
                    f"{after.get('pid')}, instance_restarts {restarts_before} → "
                    f"{after.get('instance_restarts')}) — процесс мог не остановиться "
                    "(graceful-stop) либо рестарт не был выполнен"
                )
        return result

    def capabilities(
        self,
        *,
        pm_name: str = "ProcessManager",
        timeout: float = 8.0,
    ) -> Capabilities:
        """Свод «контактной книжки» по всей системе (Ф1 Task 1.9).

        Fan-out на стороне driver'а (НЕ внутри PM-хендлера — там блокирующий сбор
        ответов детей дедлочит message_processor): сперва карточка PM (в ней
        ``processes``-топология и ``channels`` из ``capabilities_extra``), затем
        ``introspect.capabilities`` каждому управляемому процессу. Карточка,
        не ответившая за timeout, попадает в свод с ``ok=False`` (диагностично).
        """
        pm_res = self.introspect_capabilities(pm_name, timeout=timeout)
        pm_card = ProcessCapabilities.from_response(pm_res)
        pm_payload = _find_payload(pm_res, "processes", "commands")
        topology = pm_payload.get("processes") if isinstance(pm_payload, dict) else None
        topology = topology if isinstance(topology, dict) else {}
        channels = pm_payload.get("channels") if isinstance(pm_payload, dict) else None
        channels = channels if isinstance(channels, list) else []

        cards: Dict[str, ProcessCapabilities] = {pm_name: pm_card}
        for name in sorted(topology):
            cards[name] = ProcessCapabilities.from_response(self.introspect_capabilities(name, timeout=timeout))

        return Capabilities(
            ok=pm_card.ok and all(c.ok for c in cards.values()),
            processes=cards,
            topology={k: dict(v) if isinstance(v, dict) else {} for k, v in topology.items()},
            channels=[dict(c) for c in channels if isinstance(c, dict)],
            raw=pm_res if isinstance(pm_res, dict) else {},
        )

    # ---- Регистры: делегаты в RegisterOps (self._registers) ----
    # Аппарат живой записи регистров (verify-probe / snapshot-restore / commit-confirmed)
    # вынесен в RegisterOps; обёртки ниже сохраняют публичные сигнатуры (их зовут
    # mcp_tools и тесты) и лишь делегируют.

    def set_register(
        self,
        process: str,
        register: str,
        field: str,
        value: Any,
        *,
        confirm_within: Optional[float] = None,
        **kw: Any,
    ) -> Dict[str, Any]:
        """Записать значение регистра в живой процесс (делегат :class:`RegisterOps`)."""
        return self._registers.set_register(process, register, field, value, confirm_within=confirm_within, **kw)

    def set_register_verified(
        self,
        process: str,
        register: str,
        field: str,
        value: Any,
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Verify-probe write -> readback -> diff (делегат :class:`RegisterOps`)."""
        return self._registers.set_register_verified(process, register, field, value, timeout=timeout)

    def register_snapshot(
        self,
        process: Optional[str] = None,
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Снимок регистров для register_restore (делегат :class:`RegisterOps`)."""
        return self._registers.register_snapshot(process, timeout=timeout)

    def register_restore(
        self,
        snapshot: Dict[str, Any],
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Восстановить регистры из снимка (делегат :class:`RegisterOps`)."""
        return self._registers.register_restore(snapshot, timeout=timeout)

    def register_confirm(self, commit_id: str) -> Dict[str, Any]:
        """Подтвердить commit-confirmed запись (делегат :class:`RegisterOps`)."""
        return self._registers.register_confirm(commit_id)

    def register_rollback_log(self, *, limit: Optional[int] = None) -> Dict[str, Any]:
        """Журнал исходов авто-откатов (делегат :class:`RegisterOps`)."""
        return self._registers.register_rollback_log(limit=limit)

    @property
    def _rollback_journal(self) -> "deque[Dict[str, Any]]":
        """Back-compat: журнал откатов живёт в RegisterOps; читатели дёргают его здесь."""
        return self._registers._rollback_journal

    @property
    def _pending_commits(self) -> "Dict[str, _PendingCommit]":
        """Back-compat: армированные commit-confirmed записи живут в RegisterOps."""
        return self._registers._pending_commits

    def close(self) -> None:
        """Закрыть driver: сперва снять таймеры commit-confirmed, затем транспорт.

        Driver уходит — откатывать по закрывающемуся сокету нечем (и не нужно: авто-
        откат это клиентский предохранитель на время жизни сессии). Неподтверждённые
        записи остаются применёнными; таймеры снимаются, чтобы не бить по мёртвому сокету.

        Раньше всего останавливается питатель плоскости ``journal``: он сам шлёт
        команды по расписанию.
        """
        with self._journal_feed_lock:
            self._journal_feed_closed = True
            feed = self._journal_feed
        if feed is not None:
            feed.stop()  # вне лока: ждёт поток до STOP_JOIN_SEC
        self._registers.stop()
        super().close()

    def events_page(
        self,
        plane: str | None = None,
        *,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Курсорная страница событий; первое чтение ``journal`` на живой связи запускает опрос.

        Первая такая страница обычно пуста: история журналов не проигрывается.
        Неподключённый драйвер (replay) опрос не запускает.
        """
        if plane == "journal" and self._running:
            with self._journal_feed_lock:
                if self._journal_feed is None and not self._journal_feed_closed:
                    feed = JournalFeed(self, self._hub)
                    feed.start()
                    self._journal_feed = feed
        return super().events_page(plane, cursor=cursor, limit=limit)

    # ---- Observability control plane (Ф1 Task 1.4: config.reload / logger.sink.*) ----

    def config_reload(
        self,
        process: str,
        *,
        observability: Optional[Dict[str, Any]] = None,
        path: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Перечитать/применить observability-секцию процесса на лету.

        ``observability`` — inline-override (dict), например ``{"log_level": "DEBUG"}``
        (сменить уровень логгера на лету). Без него процесс читает свой файл конфига
        (``path`` или ``observability_config_path`` — тот же путь, что hot-reload watcher).
        Ответ содержит ``applied.log_level`` — применённый уровень (диагностика).

        Task 5.4: ``process`` принимает батч-адрес (``"all"``/``"*"``, узор ``camera_*``,
        список имён) — тогда ответ приходит в форме :meth:`send_command_many`
        (``batch: True``, секция на каждый процесс). Одно точное имя идёт прежним путём
        и отвечает прежней формой: форму выбирает жест оператора, а не догадка.
        """
        args: Dict[str, Any] = {}
        if observability is not None:
            args["observability"] = observability
        if path is not None:
            args["path"] = path
        if _is_process_batch(process):
            return self.send_command_many(process, "config.reload", args, timeout=timeout)
        return _leaf_result(self.send_command(process, "config.reload", args, timeout=timeout))

    def config_reload_verified(
        self,
        process: str,
        *,
        observability: Optional[Dict[str, Any]] = None,
        path: Optional[str] = None,
        settle: float = 1.0,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Смена наблюдаемости с доказательством: значение ДЕЙСТВУЕТ и записи ИДУТ (Task 5.7).

        Два утверждения намеренно РАЗНЫЕ, и ни одно не выводится из другого:

        1. ``verdict`` — **значение действует**. Судит сам процесс (``config.reload``
           сравнивает запрошенное с действующим в один момент) и отдаёт трёхзначно:
           ``confirmed`` / ``failed`` / ``unverifiable``. Булева здесь нет
           намеренно: первая редакция отвечала «подтверждено» при нуле
           проверенных путей.
        2. ``delivering`` / ``losing`` / ``silent_source`` — **записи идут**. Это
           разница во времени, и знать её может только тот, кто делает два
           замера. База отсчёта приезжает в ответе ``config.reload`` (снимок
           снят ПОСЛЕ применения — окно начинается в момент смены), второй замер
           берётся здесь через ``introspect.observability``.

        Почему мало одного утверждения: ``verdict == "confirmed"`` означает
        «уровень выставлен», а не «в файл что-то попало» — приёмник мог быть снят
        соседней командой, и оператор ушёл бы с уверенностью, что включил
        диагностику. Обратное тоже верно: записи могут идти при провалившемся
        вердикте (идут по ПРЕЖНЕЙ раскладке).

        ``settle`` — выдержка между замерами (сек). Ноль означает «замерь сразу»
        и годится только тестам: живому процессу нужно время, чтобы хоть что-то
        написать.

        **Третий замер снимается всегда**, сразу за вторым и без паузы: его
        прирост — цена самого опроса. Читающая команда идёт через диспетчер и
        пишет записи о себе; замерено живьём (2026-07-30) — **~5.1 записи на один
        опрос** на DEBUG. Без вычета ``delivering`` был бы истинным всегда,
        включая молчащий источник, то есть сигнал, не связанный с реальностью.
        Цена не предполагается нулевой, а измеряется.

        Оба замера просят КОГЕРЕНТНЫЙ снимок (``flush=True``). Это не украшение:
        счётчик считает записи в момент записи, а батчинг сдвигает его на такт
        flush'а — без ``flush`` контрольный снимок отдавал ровно ноль при реальных
        пяти записях, и вычет был бы фикцией.

        **Вычет верен в ЭКСКЛЮЗИВНОМ окне** (BCTL-ADR-009): зазор между вторым и
        третьим замером приписывается своему опросу целиком, поэтому второй клиент
        или GUI-панель, пишущие в тот же зазор, вычитаются как своя цена. Когда
        вычет съедает больше, чем показало всё окно, арифметика недостоверна —
        ``cost_exceeds_window``, и тишина тогда НЕ утверждается.

        Returns:
            ``{success, process, verdict, verified, delivering, silent_source,
            losing, written_delta, self_cost, written_net, loss_delta,
            counters_reset, reset_planes, cost_exceeds_window, window_sec,
            written_by_channel, losses, reload}``.
        """
        import time

        reload_reply = self.config_reload(process, observability=observability, path=path, timeout=timeout)
        reply = reload_reply if isinstance(reload_reply, dict) else {}
        verified = reply.get("verified")
        if isinstance(verified, dict) and verified.get("verdict"):
            verdict = str(verified.get("verdict"))
            verdict_reason: Optional[str] = None
        elif observability is not None and (reply.get("success") is False or is_refusal(reply)):
            # Inline-секция передана, а хост не принял команду. Отказ роутера приходит как
            # `{"status": "error", "reason": ...}`, и после `_leaf_result` в листе нет ключа
            # `success`, поэтому смотрим и на `is_refusal`. Суждения нет не из-за «без
            # inline-секции» (это была бы ложная причина), а из-за ответа хоста.
            # `success` ниже остаётся False, вердикт — unverifiable; `judge` сюда не
            # применяется (BCTL-ADR-008: `success` — про применение, не вердикт).
            verdict = "unverifiable"
            text = self._host_error_text(reply)
            verdict_reason = (
                f"хост отверг config.reload: {text}"
                if is_refusal(reply)
                else f"config.reload без ответа хоста: {text}"  # таймаут — не отказ (0.3)
            )
        else:
            # Файловый reload не несёт inline-секции, и сравнивать запрошенное не с
            # чем: «запрос» тут — весь файл целиком. Отсутствие суждения называется
            # вслух, а не выдаётся за подтверждение.
            verdict = "unverifiable"
            verdict_reason = "процесс не вынес суждения: config.reload без inline-секции observability"

        baseline = reply.get("counters")
        if settle > 0:
            time.sleep(settle)
        # `flush=True` у ОБОИХ замеров, иначе вычет цены опроса не работает:
        # счётчик считает в момент записи, а батчинг сдвигает его на такт flush'а,
        # и прирост, который контрольный снимок обязан увидеть, приезжает уже
        # после него. Замерено живьём: без flush цена отдавала ноль при реальных
        # ~5 записях на опрос.
        after = self.observability_counters(process, flush=True, timeout=timeout).planes
        control = self.observability_counters(process, flush=True, timeout=timeout).planes
        window = delivery_window(baseline, after, control=control)
        out: Dict[str, Any] = {
            # `success` — про применение («команда не упала»), и он НЕ вердикт:
            # слипнись они, различие «команда сломалась» / «команда ничего не
            # изменила» исчезло бы вместе с возможностью его увидеть.
            "success": bool(reply.get("success")),
            "process": process,
            "verdict": verdict,
            "verified": verified if isinstance(verified, dict) else None,
            "reload": reload_reply,
        }
        if verdict_reason:
            out["verdict_reason"] = verdict_reason
        if baseline is None:
            out["baseline_missing"] = "в ответе config.reload нет секции counters — окно доставки не построено"
        out.update(window.as_dict())
        return out

    def logger_sink_enable(self, process: Any, sink: str, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Включить sink логгера процесса по имени (register_channel).

        Task 5.4 — обе оси адресации разом: ``process`` принимает батч-адрес
        (``"all"``/узор/список), ``sink`` — узор имён приёмников (``module_*``),
        который раскрывает уже сам процесс по своему каталогу.
        """
        return self._sink_command(process, "logger.sink.enable", sink, timeout=timeout)

    def logger_sink_disable(self, process: Any, sink: str, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Выключить sink логгера процесса по имени (unregister_channel). См. :meth:`logger_sink_enable`."""
        return self._sink_command(process, "logger.sink.disable", sink, timeout=timeout)

    def _sink_command(
        self,
        process: Any,
        command: str,
        sink: str,
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Общий путь sink-команд: батч по процессам либо прежний адресный вызов."""
        if _is_process_batch(process):
            return self.send_command_many(process, command, {"sink": sink}, timeout=timeout)
        return _leaf_result(self.send_command(process, command, {"sink": sink}, timeout=timeout))

    # ---- Telemetry publish control plane (PC 3.2/3.3: адресно + fan-out на всех) ----

    def telemetry_reconfigure(
        self,
        process: str = "all",
        *,
        publish: Any = _UNSET,
        throttle: Any = _UNSET,
        mode: str = "replace",
        pm_name: str = "ProcessManager",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Рантайм-переконфигурация телеметрии: адресно ИЛИ fan-out на всех детей.

        Две плоскости управления (план telemetry-publish-control), обе опциональны, но
        хотя бы одна обязательна (иначе — error-dict, ничего не шлётся):

          - ``publish`` → publisher-gate (что процесс СЧИТАЕТ/публикует и как часто).
            ``publish=None`` — валидная команда «выключить gate» (все метрики каждый тик).
          - ``throttle`` → центральный store-троттл оркестратора (rate-limit записи в дерево/IPC).

        ``mode`` (Task 1.1) — режим применения ОБЕИХ плоскостей:
          - ``"replace"`` (дефолт) — секция применяется ЦЕЛИКОМ. **ОСТОРОЖНО (wipe):**
            publisher-gate пересобирается из ``publish`` (не указанные метрики → дефолты);
            ``throttle`` идёт через ``set_rules`` — ПОЛНАЯ замена набора правил (сносит все
            прочие правила, включая дефолтную IPC-страховку). Для «точечной» правки без
            сноса соседей — ``mode="merge"`` или :meth:`telemetry_set` (он и есть merge).
          - ``"merge"`` — дельта поверх ЖИВОГО состояния: publisher-override сохраняются,
            throttle правится по-правилу (``update_rule``/``remove_rule``; значение ``None``
            у throttle-паттерна → удалить правило). На проводе режим присутствует только при
            ``merge`` (``replace`` — прежний конверт бит-в-бит).

        Адресация по ``process`` (Task 1.4 — ОБА пути через PM, cap-aware):
          - имя процесса → адресно ОДНОМУ ребёнку транзитом через PM
            (``telemetry.broadcast`` с ``target=process``): PM форвардит ``publish`` этому
            ребёнку, ``throttle`` применяет к ЦЕНТРАЛЬНОМУ троттлу (троттл оркестратор-
            глобален). Транзит через PM — чтобы он детектил ``capped_by_throttle`` и на
            per-process пути (прямой driver→child путь этого не мог: central-правила живут
            лишь на оркестраторе, ADR-PM-017 Task 1.4). Возвращает ОХВАТ (``reached``/
            ``target_count`` = 0/1) + ``capped_by_throttle`` при срезе. Fire-and-forward:
            per-child ``applied`` больше не возвращается (сбор ответа ребёнка в PM дедлочил
            бы message_processor) — факт применения смотреть по ``effective_hz`` в дереве.
          - ``"all"`` / ``"*"`` / ``None`` → fan-out: ``telemetry.broadcast`` на PM →
            ``publish`` рассылается ВСЕМ живым детям, ``throttle`` применяется к
            ЦЕНТРАЛЬНОМУ троттлу оркестратора. Возвращает агрегированный ОХВАТ
            (``publish.reached`` / ``target_count`` — «no silent caps»).
        """
        args: Dict[str, Any] = {}
        if publish is not _UNSET:
            args["publish"] = publish
        if throttle is not _UNSET:
            args["throttle"] = throttle
        if not args:
            return {"success": False, "error": "нужна хотя бы одна под-секция: publish и/или throttle"}
        # На проводе telemetry_mode присутствует ТОЛЬКО при merge: replace — дефолт
        # хендлеров, прежний конверт бит-в-бит (backward-compat старых сообщений).
        if mode != "replace":
            args["telemetry_mode"] = mode

        # Task 1.4: и адресный, и fan-out путь идут через PM (единственный держатель
        # central-троттла → детектит capped_by_throttle на ОБОИХ путях). Адресный кейс
        # помечается data["target"] — PM форвардит publish ОДНОМУ ребёнку (не broadcast),
        # throttle применяет центрально. Прямой driver→child путь ретрополнен: cap на нём
        # был принципиально не детектируем (central-правила живут лишь на оркестраторе).
        if process not in (None, "", "all", "*"):
            args["target"] = process
        return _leaf_result(self.send_command(pm_name, "telemetry.broadcast", args, timeout=timeout))

    def telemetry_set(
        self,
        process: str,
        metric: str,
        *,
        enabled: Any = _UNSET,
        interval_sec: Any = _UNSET,
        plane: str = "publisher",
        verify: bool = False,
        verify_within: float = 3.0,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Точечно поменять ОДНУ метрику/правило (узкая обёртка над :meth:`telemetry_reconfigure`).

        **Точечность (Task 1.1):** обёртка шлёт ``mode="merge"`` — дельта применяется поверх
        ЖИВОГО состояния, поэтому меняется РОВНО одно правило/метрика, а остальные override'ы
        и правила сохраняются (раньше был full-apply, сносивший соседей).

        ``plane="publisher"`` (дефолт, главный рычаг) — строит
        ``publish={"metrics": {metric: {enabled?, interval_sec?}}}`` и мержит его в живой gate:
        прочие метрики-override сохраняются.

        ``plane="throttle"`` — ``metric`` трактуется как glob-путь правила, ``interval_sec`` —
        min-интервал; строит ``throttle={metric: interval_sec}`` и мержит в центральный троттл
        оркестратора через ``update_rule`` (остальные правила, включая дефолтную IPC-страховку
        на ``latency_ms``/``effective_hz``/…, не тронуты). Чтобы СНЯТЬ правило точечно — передай
        ``interval_sec=None`` в :meth:`telemetry_reconfigure` ``throttle={metric: None}, mode="merge"``.

        **Троттл = IPC-предохранитель, НЕ потолок (Task 1.3, ADR-PM-017):** central-троттл
        (``throttle``) — независимая ступень rate-limit'а в оркестраторе НАД publisher-gate,
        но её роль — страховка от СБОЙНОГО публикатора, а не второй авторитет частоты.
        Дефолтные central-правила заведомо мягче любого осмысленного publisher-интервала
        (``0.05с`` ≈ 20 Гц) — поднятие частоты через publisher (например ``interval_sec=0.1``)
        в дефолтном сценарии доходит до дерева БЕЗ среза.

        Если оператор вручную задал строгое central-правило (``plane="throttle"``) и затем
        поднял publisher-частоту НИЖЕ него — троттл его НЕ ослабляет автоматически («no
        silent caps»): результат несёт явный флаг ``capped_by_throttle: {metric:
        {publisher_interval_sec, throttle_interval_sec}}`` — увидев его, ослабь central-
        правило тем же вызовом с ``plane="throttle"``. Task 1.4: флаг детектится на ОБОИХ
        путях — и fan-out (``process="all"``), и адресном (конкретный процесс), т.к. оба
        идут транзитом через PM (держатель central-троттла). Throttle-плоскость
        по-прежнему full-apply в ``mode="replace"`` и точечная (per-правило) в ``mode="merge"``
        (Task 1.1).

        ``process`` — имя процесса ИЛИ ``"all"`` (fan-out через PM). Требуется ``enabled``
        и/или ``interval_sec`` (для throttle — обязателен ``interval_sec``), иначе error-dict.

        **Имя сверяемо (BCTL-ADR-007):** если сервер отчитался, что publish-
        часть команды не дошла ни до одного адресата (``publish.reached == 0`` либо
        ``publish.target_count == 0``), ответ дополняется клиентским ``hint`` — вероятная
        причина: опечатка в имени процесса/метрики, либо процесс не жив. Консервативно:
        только маркировка, ``success`` и остальная форма ответа не трогаются (см.
        :meth:`_flag_unreached_metric`).

        **``verify=True`` — доставка ≠ применение (Ф4 Task 4.2, plans/truth-holes-closure.md).**
        Серверный охват (``publish.reached``, ``semantics="delivered"``) говорит лишь, что
        сообщение положено в очередь адресата: путь fire-and-forget, gate перестраивается
        уже в ребёнке. С ``verify=True`` обёртка делает READBACK через ``introspect.telemetry``
        (Task 4.1) и добавляет в ответ ``verified_effect`` (``True`` — новое правило видно в
        живом gate; ``False`` — не видно) + ``verification`` с наблюдённым значением. Как и
        ``_flag_unreached_metric``, это КОНСЕРВАТИВНО: только маркировка, ``success`` и форма
        ответа не трогаются (E.2). Поллинг до ``verify_within`` секунд — применение
        асинхронно, мгновенный readback гонялся бы с доставкой. Плоскость ``publisher`` и
        адресный ``process`` (не ``"all"``): у fan-out нет одного адресата для readback'а —
        причина возвращается в ``verification.reason``, эффект не выдумывается.
        """
        if plane == "throttle":
            if interval_sec is _UNSET:
                return {"success": False, "error": "throttle-плоскость требует interval_sec (min-интервал правила)"}
            res = self.telemetry_reconfigure(process, throttle={metric: interval_sec}, mode="merge", timeout=timeout)
            res = self._flag_unreached_metric(res, process, metric)
            if verify:
                res = self._verify_telemetry_effect(
                    res, process, metric, {"interval_sec": interval_sec}, plane, verify_within, timeout
                )
            return res
        if plane != "publisher":
            return {"success": False, "error": f"неизвестная plane '{plane}' (publisher|throttle)"}

        rule: Dict[str, Any] = {}
        if enabled is not _UNSET:
            rule["enabled"] = bool(enabled)
        if interval_sec is not _UNSET:
            rule["interval_sec"] = interval_sec
        if not rule:
            return {"success": False, "error": "нужен enabled и/или interval_sec"}
        res = self.telemetry_reconfigure(process, publish={"metrics": {metric: rule}}, mode="merge", timeout=timeout)
        res = self._flag_unreached_metric(res, process, metric)
        if verify:
            res = self._verify_telemetry_effect(res, process, metric, rule, plane, verify_within, timeout)
        return res

    def _verify_telemetry_effect(
        self,
        res: Dict[str, Any],
        process: str,
        metric: str,
        rule: Dict[str, Any],
        plane: str,
        verify_within: float,
        timeout: Optional[float],
        pm_name: str = "ProcessManager",
    ) -> Dict[str, Any]:
        """Readback после записи телеметрии → ``verified_effect`` (Ф4 Task 4.2).

        Мутирует и возвращает тот же ``res`` (паттерн :meth:`_flag_unreached_metric`):
        добавляет ``verified_effect: bool`` и ``verification`` с деталями. ``success``
        и остальная форма ответа НЕ трогаются — verify только маркирует, а не вводит
        новый отказ (консервативность E.2).

        Отказ от вердикта тоже честный: если проверить нечем (fan-out ``process="all"``,
        throttle-плоскость, недоступный readback), ``verified_effect`` = ``False`` c
        ``verification.reason`` — «не проверено» не выдаётся за «не применилось наоборот»,
        но и за «применилось» тоже.

        **Отказ хоста (Task 0.11).** Если хост ОТВЕРГ запись (``verdict.is_refusal(res)``:
        ``success False`` не-таймаут либо ``status == "error"``), ``verified_effect`` =
        ``False``, ``verification.reason`` называет отказ и его ``error``, поллинг НЕ
        запускается: правило, уже равное запрошенному, не доказывает, что запись дошла.
        Таймаут — не отказ, решает readback. ``success`` ответа по-прежнему не трогается.

        **Против вакуумного True (ревью Фазы 4, находка 4).** ``resolved`` разворачивает
        ДЕФОЛТЫ: метрика без правила читается как ``(enabled=True, default_interval_sec)``.
        Поэтому одного совпадения с ``resolved`` мало — запрос ``enabled=True`` совпал бы
        с дефолтом даже при полностью потерянной дельте. Дополнительно требуем НАЛИЧИЯ
        ключа метрики в сырой эффективной секции (``publish.metrics``): правило должно
        реально существовать в живом gate, а не совпадать с наследованием. Совпадение
        ``resolved`` при отсутствующем ключе → ``verified_effect=False`` с явной причиной
        «readback неразличим», а не тихое «да».
        """
        import time

        if not isinstance(res, dict):
            return res

        def _mark(ok: bool, **extra: Any) -> Dict[str, Any]:
            res["verified_effect"] = bool(ok)
            res["verification"] = {"process": process, "metric": metric, "plane": plane, **extra}
            return res

        if is_refusal(res):
            # Хост ОТВЕРГ запись (Task 0.11): readback, совпавший с уже действующим
            # правилом, был бы ложным подтверждением. Поллинг не запускаем — читать
            # нечего. Таймаут — не отказ (is_refusal его не берёт): решает readback.
            return _mark(False, reason=f"хост отверг запись телеметрии: {self._host_error_text(res)}")

        if plane == "throttle":
            # Central-троттл оркестратор-глобален: адресат readback'а всегда PM, поэтому
            # проверка возможна и при process="all" (в отличие от publisher-fan-out ниже).
            deadline = time.monotonic() + max(0.0, verify_within)
            observed: Any = None
            while True:
                back = _leaf_result(self.introspect_telemetry(pm_name, timeout=timeout))
                rules = back.get("throttle_rules") if isinstance(back, dict) else None
                observed = rules.get(metric) if isinstance(rules, dict) else None
                if observed == rule.get("interval_sec"):
                    return _mark(True, observed={"interval_sec": observed})
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
            return _mark(
                False,
                observed={"interval_sec": observed},
                expected=rule,
                reason="правило троттла не видно в readback (проверь имя паттерна)",
            )

        if process in (None, "", "all", "*"):
            return _mark(False, reason="fan-out (process='all') — нет одного адресата для readback")

        deadline = time.monotonic() + max(0.0, verify_within)
        observed_rule: Any = None
        unknown: List[str] = []
        while True:
            back = _leaf_result(self.introspect_telemetry(process, timeout=timeout))
            if not isinstance(back, dict) or back.get("success") is False:
                return _mark(False, reason=f"readback introspect.telemetry недоступен: {back}")
            unknown = back.get("unknown_metrics") or []
            resolved = back.get("resolved")
            if not back.get("gate_active"):
                # Gate выключен — правило метрики физически негде наблюдать.
                if time.monotonic() >= deadline:
                    return _mark(False, reason="gate выключен — правило метрики не применяется (publish=None)")
            elif isinstance(resolved, dict):
                observed_rule = resolved.get(metric)
                if isinstance(observed_rule, dict) and self._rule_matches(rule, observed_rule):
                    # Правило ДОЛЖНО присутствовать в сырой секции, а не только совпадать
                    # с развёрнутым дефолтом (см. «Против вакуумного True» в докстринге).
                    publish = back.get("publish")
                    metrics = publish.get("metrics") if isinstance(publish, dict) else None
                    if isinstance(metrics, dict) and metric in metrics:
                        return _mark(True, observed=observed_rule)
                    if time.monotonic() >= deadline:
                        return _mark(
                            False,
                            observed=observed_rule,
                            expected=rule,
                            reason=(
                                f"значение совпало с ДЕФОЛТОМ gate, но правила метрики "
                                f"{metric!r} в эффективной секции нет — readback неразличим "
                                "(дельта могла не дойти); запроси отличающееся от дефолта значение"
                            ),
                        )
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)

        extra: Dict[str, Any] = {"expected": rule, "observed": observed_rule}
        if metric in unknown:
            extra["reason"] = (
                f"метрика {metric!r} не входит в каталог метрик — вероятна опечатка "
                f"(правило записано, но ничего не гейтит); известные имена — "
                f"introspect_telemetry(process).gated_metrics"
            )
        elif observed_rule is None:
            extra["reason"] = "метрики нет в readback — проверь имя метрики/процесса"
        else:
            extra["reason"] = "правило в gate отличается от запрошенного (кто-то перезаписал или дельта не дошла)"
        return _mark(False, **extra)

    @staticmethod
    def _rule_matches(expected: Dict[str, Any], observed: Dict[str, Any]) -> bool:
        """Совпало ли запрошенное правило с наблюдённым (сверяются ТОЛЬКО заданные поля).

        ``telemetry_set`` шлёт дельту (может нести только ``enabled`` ИЛИ только
        ``interval_sec``) — сверять незаданное поле было бы ложным несовпадением.

        ``interval_sec=None`` (легитимная дельта «наследуй ``default_interval_sec``»)
        сверять НЕЧЕМ — значение по определению совпадёт с любым. Такой запрос
        доказывается не значением, а НАЛИЧИЕМ ключа метрики в эффективной секции
        (проверка в вызывающем: «Против вакуумного True»).
        """
        if "enabled" in expected and bool(observed.get("enabled")) is not bool(expected["enabled"]):
            return False
        if "interval_sec" in expected and expected["interval_sec"] is not None:
            if float(observed.get("interval_sec", -1)) != float(expected["interval_sec"]):
                return False
        return True

    @staticmethod
    def _flag_unreached_metric(res: Dict[str, Any], process: str, metric: str) -> Dict[str, Any]:
        """Клиентская подсказка при ``publish.reached == 0`` / ``target_count == 0`` (BCTL-ADR-007).

        Консервативно — только МАРКИРУЕТ (мутирует и возвращает тот же ``res``): ``success``
        и остальная форма ответа не меняются, никакого нового отказа не вводится. Сервер
        уже даёт честный охват доставки (``reached``/``target_count`` — ADR-PM-017), здесь
        только клиентский перевод «0 из N» в подсказку «проверь имя».

        Throttle-плоскость не несёт ``publish`` (только ``throttle.applied``) — для неё
        функция no-op: серверного реестра метрик нет, чтобы объявить конкретное
        throttle-правило «недостигнутым».
        """
        publish = res.get("publish") if isinstance(res, dict) else None
        if not isinstance(publish, dict):
            return res
        reached, target_count = publish.get("reached"), publish.get("target_count")
        if reached == 0 or target_count == 0:
            res["hint"] = (
                f"telemetry_set(process={process!r}, metric={metric!r}): publish не достиг "
                f"ни одного адресата (reached={reached}, target_count={target_count}) — "
                "проверь имя процесса/метрики (возможна опечатка) либо жив ли процесс."
            )
        return res

    # ---- Telemetry read-model (Task 2.3: GUI-эквивалент чтения телеметрии, 0 IPC) ----

    # Зеркало Delta.to_dict(): new_value==MISSING_MARKER → удаление узла. Литерал живёт
    # в events.py как единственный источник для driver и плоскостной классификации;
    # приватный маркер state_store отдельно не импортируем. Дрейф ловит контракт-тест
    # test_missing_marker_matches_state_store.
    _MISSING_MARKER = MISSING_MARKER

    def _ingest_state_changed(self, msg: Dict[str, Any]) -> None:
        """Слушатель событийного канала: питает локальный telemetry read-model.

        Исполняется в reader-потоке (колбэк :meth:`subscribe`) — только лёгкий
        ingest в память, без ``request()`` (как и :meth:`_on_watch_event`). Разбирает
        push ``state.changed`` (конверт ``{"command":"state.changed","data":{"deltas":
        [Delta.to_dict(), ...]}}``): каждую дельту вносит в read-model. Удаление узла
        распознаётся по ``new_value == "__MISSING__"`` (сериализация MISSING).

        Ингест под ``_telemetry_lock`` — читатели snapshot/history зовутся из другого
        потока и итерируют те же dict/deque. Заодно растёт ``_telemetry_ingested_total``
        (тот же лок) — провенанс нуля snapshot/history: «дельт не было» и «подписки не
        было» перестают быть одним и тем же нулём.
        """
        deltas = iter_state_deltas(msg)
        if not deltas:
            return
        # Дыры ревизий (0.10b): диапазон пакета; нет валидного — пакет пропускается (ни база, ни дыра).
        # Часы зовём ДО лока: чужой ``clock`` не должен исполняться под ``_telemetry_lock``.
        revisions = state_changed_revisions(msg)
        try:
            gap_at = self._telemetry_clock() if revisions is not None else None
        except Exception:  # noqa: BLE001 — сломанные часы не должны стоить дельт пакета
            _log.warning("часы драйвера бросили исключение: last_gap_at этого пакета останется None", exc_info=True)
            gap_at = None
        # ПОЗДНЕЕ СВЯЗЫВАНИЕ (grep-маркер): recorder.ReplayPlayer монки-патчит
        # self._telemetry_model на clock-aware инстанс ЗАДНИМ числом (offline-реплей D.4).
        # Этот колбэк ОБЯЗАН читать модель по атрибуту self._telemetry_model в момент
        # вызова — НЕ кэшировать её в локальной переменной подписчика, иначе реплей
        # писал бы историю в старую модель с ложными ts.
        with self._telemetry_lock:
            for delta in deltas:
                new_value = delta.get("new_value")
                if new_value == self._MISSING_MARKER:
                    self._telemetry_model.ingest(delta["path"], None, deleted=True)
                else:
                    self._telemetry_model.ingest(delta["path"], new_value)
                self._telemetry_ingested_total += 1
            # Ревизии — ПОСЛЕ дельт: сбой учёта дыр не может стоить дельт пакета.
            if revisions is not None:
                self._track_revision(revisions[0], revisions[1], gap_at)

    def _track_revision(self, first_revision: int, revision: int, now: float | None) -> None:
        """Учесть диапазон ``[first_revision, revision]`` пакета; звать ПОД ``_telemetry_lock``.

        Зеркало ``gui_state_proxy._advance_revision_and_maybe_resync`` (только счёт, без ресинка —
        он в 2.8b): нет базы → пакет становится базой; ``first_revision > last + 1`` → дыра
        (``gap_count`` +1, ``last_gap_at = now``); ``last = revision`` ВСЕГДА (не ``max``): скачок
        назад (рестарт хаба) — не дыра, а новая база. Устаревший пакет (``revision <= last``)
        не отбрасывается: драйвер только считает. ``revision`` — счётчик ВСЕГО дерева, подписка
        узкая (ADR-SS-015), поэтому ``gap_count`` — «кандидаты в дыры», пока нет сверки с деревом.
        """
        last = self._revision_last
        if last is not None and first_revision > last + 1:
            self._gap_count += 1
            self._last_gap_at = now
        self._revision_last = revision

    def _reset_revision_base(self) -> None:
        """Забыть базу ревизии: первый пакет новой подписки станет базой, а не дырой.

        Счётчики ``gap_count``/``last_gap_at`` не трогаем — это история драйвера, не состояние подписки.
        """
        with self._telemetry_lock:
            self._revision_last = None

    @staticmethod
    def _telemetry_key(path: str) -> Dict[str, Optional[str]]:
        """Корреляционный ключ ``(process, worker)`` из пути телеметрии.

        Форма пути — ``processes.<process>[...workers.<worker>...].<metric>``
        (см. ``build_worker_telemetry``). ts у истории отдельно (в точках буфера) —
        вместе это ключ ``(process, worker, ts)`` (OTel: сигналы раздельно, ключ общий).
        Не-``processes.*`` путь → process/worker = None.
        """
        parts = path.split(".")
        process = parts[1] if len(parts) >= 2 and parts[0] == "processes" else None
        worker = None
        if "workers" in parts:
            wi = parts.index("workers")
            if wi + 1 < len(parts):
                worker = parts[wi + 1]
        return {"process": process, "worker": worker}

    def _telemetry_matches_metric(self, path: str, metric: str) -> bool:
        """Путь соответствует метрике: точное совпадение или суффикс ``.<metric>``.

        ``metric="fps"`` матчит ``processes.cam.state.fps``; ``metric="state.fps"``
        тоже. Граница — точка-разделитель (не подстрока), чтобы ``fps`` не цеплял
        ``max_fps`` и т.п.
        """
        return path == metric or path.endswith("." + metric)

    def _telemetry_ingest_active(self) -> bool:
        """Есть ли живое durable-намерение ``state.subscribe`` (см. :meth:`export_subscriptions`).

        Реестр подписок уже ведёт учёт durable-намерений — здесь только проверка «есть
        ли среди них ``state.subscribe``», без нового механизма учёта. Не гарантирует,
        что паттерн покрывает ``processes.**`` (а значит и то, что read-model реально
        наполняется) — это факт «подписка идёт», а не факт «поток ненулевой»; за сам
        поток отвечает ``_telemetry_ingested_total``.
        """
        return any(intent.get("command") == "state.subscribe" for intent in self.export_subscriptions())

    def _telemetry_ingest_patterns(self) -> List[str]:
        """Паттерны живых state.subscribe-намерений (провенанс покрытия ingest).

        Агент сам судит, покрывает ли паттерн источник телеметрии (processes.**);
        второй glob-матчер рядом со state_store НЕ строим — источник расхождений.
        """
        return [
            intent.get("args", {}).get("pattern", "")
            for intent in self.export_subscriptions()
            if intent.get("command") == "state.subscribe"
        ]

    @staticmethod
    def _telemetry_is_tracked(path: str) -> bool:
        """Путь входит в трекаемые суффиксы read-model (``DEFAULT_TRACKED_SUFFIXES``).

        Зеркалит критерий отбора истории ``TelemetryReadModel`` (суффиксное совпадение),
        не залезая внутрь самого read-model (наружу он суффиксы не отдаёт). Путь вне
        набора не имеет истории по устройству — пустой результат для него норма, а не
        поломка, и агенту нужно это отличать от «подписки нет»/«данных нет».
        """
        return any(path.endswith(suffix) for suffix in DEFAULT_TRACKED_SUFFIXES)

    def telemetry_snapshot(
        self,
        process: Optional[str] = None,
        metric: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Локальный снимок телеметрии из read-model — 0 IPC (ADR-136).

        Читает накопленную проекцию ``state.changed``-дельт (наполняется, пока
        активна state-подписка на ``processes.**`` — напр. после
        :meth:`watch_like_gui`). Похода на сервер НЕ делает.

        Args:
            process: фильтр по процессу — снимок поддерева ``processes.<process>``.
                None → весь накопленный снимок.
            metric: фильтр по метрике (суффикс ``.<metric>`` или точное совпадение),
                напр. ``"fps"`` / ``"state.fps"`` / ``"effective_hz"``. None → все пути.

        Returns:
            ``{"success": True, "process": ..., "metric": ..., "count": N,
            "metrics": {path: {"value": v, "class": c, "age_s": a, "process": p, "worker": w}},
            "ingest_active": bool, "ingested_total": N, "ingest_patterns": [...],
            "gap_count": N, "last_gap_at": ts | None}``.

            ``value`` — сырой лист read-model. ``class`` (``fresh``/``stale``/``no_data``) и ``age_s`` —
            свежесть по метке процесса либо devices.state.<id> при покрытии подпиской всего прибора.
            Лист без метки, лист ``None`` и путь вне этих веток дают ``no_data`` /
            ``age_s=None``; ``writer_gone`` здесь не бывает (у драйвера нет входа «воплощение живо»).
            Листья ``_fresh.*`` служебные: в ``metrics`` и ``count`` не входят.
            ``gap_count``/``last_gap_at`` — дыры в ревизиях ``state.changed``, увиденные драйвером
            (``first_revision > last + 1``); ревизия — счётчик ВСЕГО дерева, подписка узкая, поэтому это
            «кандидаты в дыры», пока нет сверки с ``state_get_subtree`` (ADR-SS-015).
            Пустой read-model (``count=0``) сам по себе не говорит, ПОЧЕМУ пусто —
            ``ingest_active`` и ``ingested_total`` разводят «нет данных» / «нет
            подписки»: без подписки ``ingest_active=False``; под активной подпиской,
            но пока без дельт — ``ingest_active=True, ingested_total=0``.

            **Третья причина, с 2026-08-18 ШТАТНАЯ и этими двумя полями НЕ различимая:
            publisher-gate закрыт в ИСТОЧНИКЕ.** Боевой конфиг прототипа несёт
            ``telemetry.publish.default_enabled: false`` (флип РТ-2), поэтому процесс
            уровни не публикует вовсе — подписка жива, дельты по другим путям идут,
            ``ingest_active=True`` и ``ingested_total`` растёт, а по метрикам гейта
            пусто. Хуже того, значение может быть не пустым, а ЗАМЁРЗШИМ на последнем
            доснятом (read-model хранит последнее, а не «свежее»), и тогда ноль или
            старое число выглядит как показание. Различать — не здесь, а опросом:
            ``introspect.telemetry`` → ``gate_active`` и ``resolved.<метрика>.enabled``;
            он ходит к процессу (1 IPC) и от гейта не зависит.

            **Осторожно с толкованием ``ingest_active``.** Он значит только «durable-
            подписка ``state.subscribe`` ОБЪЯВЛЕНА» — НЕ «поток телеметрии идёт»: если
            паттерн подписки не покрывает ``processes.**`` (источник телеметрии),
            ``ingest_active`` всё равно будет ``True`` при пустом read-model.
            Покрывает ли объявленная подписка источник телеметрии — смотри
            ``ingest_patterns`` (список паттернов активных ``state.subscribe``-намерений)
            и суди сам: второй glob-матчер здесь сознательно не строится.
        """
        prefix = f"processes.{process}" if process else ""
        # Часы — ДО лока (чужой ``clock`` не исполняется под ``_telemetry_lock``). Метку и значения
        # берём из ОДНОЙ копии ``snap``: вторая копия дала бы пару из разных записей писателя.
        now = self._telemetry_clock()
        with self._telemetry_lock:
            snap = self._telemetry_model.snapshot(prefix)
            ingested_total = self._telemetry_ingested_total
            gap_count = self._gap_count
            last_gap_at = self._last_gap_at
        # Дальше лок не нужен. ``read_node`` НЕ звать: он берёт тот же (нереентрантный) лок.
        # Поддерево процесса строим из ``snap`` и ДО фильтра ``metric``: метка ``_fresh`` лежит на
        # корне записи, а фильтр оставил бы в ответе только запрошенные листья.
        leaves_by_root: dict[str, dict[tuple, Any]] = {}
        for path, value in snap.items():
            split = split_fresh_path(path)
            if split is not None and split[1] is not None:
                leaves_by_root.setdefault(split[0], {})[tuple(split[1].split("."))] = value
        subtrees: dict[str, dict[str, Any]] = {}
        metrics: Dict[str, Any] = {}
        patterns = self._telemetry_ingest_patterns()
        coverage = {}
        for path, value in snap.items():
            split = split_fresh_path(path)
            if (
                split is not None
                and split[1] is not None
                and (split[1] == FRESH_KEY or split[1].startswith(FRESH_KEY + "."))
            ):
                continue  # листья метки — служебные: не метрики и не входят в count
            if metric is not None and not self._telemetry_matches_metric(path, metric):
                continue
            fresh: dict[str, Any] = {"class": "no_data", "age_s": None}  # без метки нет возраста
            if split is not None and split[1] is not None:
                name, key = split
                if name not in coverage:
                    coverage[name] = not name.startswith("devices.state.") or any(
                        pattern_covers(pattern, name + ".**") for pattern in patterns
                    )
                if name not in subtrees:
                    subtrees[name] = _assemble(leaves_by_root[name])
                # ``value`` ответа — СЫРОЙ лист (``read_value`` отдаёт None на листе без метки); у него берём
                # только класс и возраст, при ``alive_incarnation=None`` (у драйвера нет входа «воплощение живо»).
                if coverage[name]:
                    fresh = read_value(subtrees[name], key, now, None)
            metrics[path] = {
                "value": value,
                "class": fresh["class"],
                "age_s": fresh["age_s"],
                **self._telemetry_key(path),
            }
        return {
            "success": True,
            "process": process,
            "metric": metric,
            "count": len(metrics),
            "metrics": metrics,
            "ingest_active": self._telemetry_ingest_active(),
            "ingested_total": ingested_total,
            "ingest_patterns": patterns,
            "gap_count": gap_count,
            "last_gap_at": last_gap_at,
        }

    def telemetry_history(
        self,
        path: str,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Локальный кольцевой буфер истории метрики — 0 IPC (спарклайн без БД).

        История копится только для отслеживаемых суффиксов read-model
        (``DEFAULT_TRACKED_SUFFIXES``: fps/latency_ms/uptime/effective_hz/
        cycle_duration_ms). Глубже (час/день) — из БД-стока (вне контракта Task 2.3).

        Args:
            path: полный путь метрики (``processes.cam.state.fps``).
            limit: вернуть последние N точек (None → весь буфер, ≤ окна ~600).

        Returns:
            ``{"success": True, "path": ..., "process": ..., "worker": ...,
            "count": N, "points": [[ts, value], ...], "tracked": bool,
            "ingest_active": bool, "ingest_patterns": [...]}`` в хронологическом
            порядке. ``count=0`` сам по себе не говорит, ПОЧЕМУ пусто: ``tracked=False``
            — путь вне ``DEFAULT_TRACKED_SUFFIXES``, истории для него не бывает по
            устройству (норма, не поломка); ``tracked=True`` при пустом буфере — путь
            трекается, но точек ещё/уже нет (смотри ``ingest_active`` — была ли вообще
            подписка).

            **``ingest_active`` = подписка ОБЪЯВЛЕНА, не «покрывает источник телеметрии».**
            Как и у :meth:`telemetry_snapshot` — покрытие смотри в ``ingest_patterns``,
            вердикт «покрывает ли паттерн ``processes.**``» оставлен агенту.
        """
        with self._telemetry_lock:
            points = self._telemetry_model.history(path)
        if limit is not None:
            # limit>0 → последние N; limit==0 → пусто («последние 0 точек»);
            # limit<0 (бессмыслица) → пусто. Нельзя points[-limit:]: при limit==0
            # это points[0:] = ВЕСЬ буфер.
            points = points[-limit:] if limit > 0 else []
        return {
            "success": True,
            "path": path,
            **self._telemetry_key(path),
            "count": len(points),
            "points": [[ts, val] for ts, val in points],
            "tracked": self._telemetry_is_tracked(path),
            "ingest_active": self._telemetry_ingest_active(),
            "ingest_patterns": self._telemetry_ingest_patterns(),
        }

    # ---- system_overview (B.3): «один вызов = вся картина» ----

    def system_overview(self, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Компактная сводка системы + anomalies-подсказки (делегат :mod:`.overview`).

        Fan-out существующими introspect-ручками по процессам топологии + локальные
        источники (telemetry read-model, счётчики driver'а/hub'а) — ноль новых
        IPC-команд. Первая команда сессии: вердикты, не археология.
        """
        return _system_overview(self, timeout=timeout)

    # ---- await_condition (B.2): серверное ожидание вместо поллинга ----

    def await_condition(
        self,
        kind: str,
        spec: Optional[Dict[str, Any]] = None,
        *,
        timeout: float = DEFAULT_AWAIT_TIMEOUT,
    ) -> Dict[str, Any]:
        """Дождаться условия на живом потоке событий (делегат :mod:`.conditions`).

        Один вызов «сделал → дождался → проверил» вместо серии поллингов:
        ``state_path`` (значение пути в read-model), ``event_matches`` (событие
        плоскости B.1 по glob'у), ``metric_threshold`` (метрика пересекла порог).
        Блокирует вызывающий поток не дольше timeout; таймаут возвращает диагноз
        (что ждали / что видели последним), не пустоту.
        """
        return _await_condition(self, kind, spec, timeout=timeout)

    # ---- Tail логов (Ф1 Task 1.5: подписка level≥X → событийный канал driver'а) ----

    def log_tail(
        self,
        process: str,
        *,
        level: str = "ERROR",
        subscriber: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Подписаться на LogRecord'ы процесса с level ≥ ``level``.

        Процесс ставит router-push sink: записи ≥ level едут пушем на ``subscriber``
        (по умолчанию self.sender = адрес driver'а) через мост 1.1b и приходят в
        событийный канал — читаются через :meth:`events_page` / :meth:`subscribe` как
        сообщения с ``command == "log.record"`` (``data.record`` — сам LogRecord-dict).
        """
        args = {"subscriber": subscriber or self._subscriber, "level": level}
        return _leaf_result(self._subscribe_request("log.tail.subscribe", process, args, timeout=timeout))

    def log_untail(
        self,
        process: str,
        *,
        subscriber: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Снять подписку на tail логов процесса (по адресу подписчика)."""
        args = {"subscriber": subscriber or self._subscriber}
        self._subscriptions.remove("log.tail.subscribe", process, args)
        res = _leaf_result(self.send_command(process, "log.tail.unsubscribe", args, timeout=timeout))
        return res

    # ---- Observability-tail (Task 2.1: live ЛОГИ+ОШИБКИ+СТАТИСТИКА одним хвостом) ----
    #
    # Богаче log_tail: тот несёт только LogRecord'ы (одна плоскость), а
    # observability.tail форвардит ВСЕ три плоскости наблюдаемости процесса
    # (drain log/stats из hub'а + write-through error/critical) адресным пушем
    # command="observability.record". Это тот же хвост, что активирует GUI
    # (ObservabilityTailActivator). Записи приходят в событийный канал driver'а —
    # классифицировать по kind помогает :meth:`observability_records`.

    def observability_tail(
        self,
        process: str,
        *,
        subscriber: Optional[str] = None,
        level: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Подписаться на live-хвост наблюдаемости процесса (логи+ошибки+статистика).

        Ставит на процессе форвардер (drain log/stats) + error-tap'ы (write-through):
        каждая запись пушится ``targets=[subscriber]`` + ``queue_type="system"`` →
        мост 1.1b → событийный канал driver'а. Записи читаются через :meth:`events_page` /
        :meth:`subscribe` как сообщения с ``command == "observability.record"``:
        ``data.records`` (пачка из drain log/stats) ИЛИ ``data.record`` (одна запись
        error/critical). Каждая запись несёт ``kind`` ∈ {``log``, ``error``, ``stats``}
        — разложить по плоскостям помогает :meth:`observability_records`.

        Зеркало :meth:`log_tail`: ``subscriber`` по умолчанию = self.sender (адрес
        driver'а); намерение регистрируется в durable-реестре (переживает реконнект).
        Подписка идемпотентна по подписчику на стороне процесса.

        Args:
            process: имя процесса-источника (должен поддерживать observability-hub;
                процесс без него вернёт ``success=False`` — честно, не бросок).
            subscriber: адрес получателя пушей (по умолчанию адрес driver'а).
            level: порог tap'ов (Ф6.х.5; по умолчанию ERROR — прежнее поведение).
                На здоровом стенде ERROR-записей нет: живой хвост открывает
                ``level="INFO"``. stats-плоскость хвоста ЖИВА с задачи 2.1 —
                снапшот окна агрегации приезжает записью ``kind="stats"``.
            timeout: таймаут ожидания подтверждения подписки.

        Returns:
            dict результата подписки (``success`` + ``taps``/``managers``/``min_level``).
        """
        args: Dict[str, Any] = {"subscriber": subscriber or self._subscriber}
        if level:
            args["level"] = str(level).upper()
        return _leaf_result(self._subscribe_request("observability.tail.subscribe", process, args, timeout=timeout))

    def observability_untail(
        self,
        process: str,
        *,
        subscriber: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Снять подписку на live-хвост наблюдаемости процесса (зеркало :meth:`log_untail`).

        F1: форвардер наблюдаемости на процессе — per-subscriber (несколько
        подписчиков сосуществуют). Поэтому ``observability.tail.unsubscribe`` ОБЯЗАН
        нести ``subscriber`` на проводе — снять форвардер ТОЛЬКО driver'а, не задев
        GUI-хвост (раньше слался пустой payload → без per-subscriber-контракта это
        снесло бы хвост GUI). Тот же ``subscriber`` снимает durable-намерение.
        """
        identity = {"subscriber": subscriber or self._subscriber}
        self._subscriptions.remove("observability.tail.subscribe", process, identity)
        res = _leaf_result(self.send_command(process, "observability.tail.unsubscribe", identity, timeout=timeout))
        return res

    def observability_tail_all(
        self,
        *,
        subscriber: Optional[str] = None,
        level: Optional[str] = None,
        pm_name: str = "ProcessManager",
        timeout: Optional[float] = None,
        _profile=None,
    ) -> Dict[str, Any]:
        """Подписаться на хвост наблюдаемости ВСЕХ процессов ОДНИМ вызовом (Task 5.11).

        Намерение «хочу всё» записывается у оркестратора; он же разворачивает его в
        ``observability.tail.subscribe`` на процессах и **сам переподписывает** свежие
        инкарнации — у него единственного есть сигнал «поднялась новая». Записи при
        этом идут адресным пушем НАПРЯМУЮ сюда: PM брокер, а не транзит.

        Заменяет цикл ``_discover_processes`` → N × :meth:`observability_tail`, у
        которого было два врождённых изъяна: N последовательных round-trip'ов на
        старте и собственный контур переподписки, промахивавшийся мимо ручного
        рестарта и switch (его триггером было supervisor-событие ``recovered``).

        Durable-намерение регистрируется ОДНО (на PM), поэтому реконнект восстанавливает
        подписку одним replay'ем вместо списка имён, который к тому моменту устаревал.

        Args:
            subscriber: адрес получателя пушей (по умолчанию — свой).
            level: порог хвоста (``INFO``/``WARNING``/…). ``None`` — «не назван»,
                дефолт применяет процесс. A1 (Б-1б): до этого параметра не было
                вовсе, и «хочу всё с INFO» превращалось в ERROR-only ещё здесь —
                на первом же звене после вызывающего.

        Returns:
            Ответ брокера: ``success``, ``subscriber``, ``level``, охват разворачивания.
        """
        args: Dict[str, Any] = {"subscriber": subscriber or self._subscriber}
        # Ключ едет только когда уровень назван: durable-намерение драйвера
        # реплеится как есть, и `level: None` в нём означал бы «просили дефолт»
        # там, где просили «как настроено».
        if level:
            args["level"] = str(level).upper()
        return _leaf_result(
            self._subscribe_request(
                "observability.tail.subscribe_all", pm_name, args, timeout=timeout, _profile=_profile
            )
        )

    def observability_untail_all(
        self,
        *,
        subscriber: Optional[str] = None,
        pm_name: str = "ProcessManager",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Снять намерение «хочу всё» и все развёрнутые из него хвосты (зеркало :meth:`observability_tail_all`).

        Снимает намерение у брокера — тот сам рассылает ``unsubscribe`` процессам.
        Durable-намерение вычищается здесь же, иначе реконнект воскресил бы снятую
        подписку (ровно тот «полу-durable» класс, который ловили в F2).
        """
        identity = {"subscriber": subscriber or self._subscriber}
        self._subscriptions.remove("observability.tail.subscribe_all", pm_name, identity)
        res = _leaf_result(self.send_command(pm_name, "observability.tail.unsubscribe_all", identity, timeout=timeout))
        return res

    def observability_records(
        self,
        events: Optional[List[Dict[str, Any]]] = None,
        *,
        kind: Optional[str] = None,
        level: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Выбрать записи наблюдаемости из событий и (опц.) отфильтровать по плоскости/severity.

        Классификатор поверх :meth:`events_page`: отбирает сообщения
        ``command == "observability.record"``, разворачивает их полезную нагрузку
        (``data.records`` — пачка и/или ``data.record`` — одиночная запись) в ПЛОСКИЙ
        список записей и фильтрует по ``kind`` (плоскость) и ``level`` (severity).

        Классификация — ПО ФАКТУ доступного поля ``kind`` записи (нормализатор
        ``record_display`` проставляет ``kind`` ∈ {``log``, ``error``, ``stats``} каждой
        записи). Запись без ``kind`` при ``kind=None`` отдаётся как есть; при заданном
        фильтре — отбрасывается (сопоставить не с чем).

        F5/A1: ``level`` — КЛИЕНТСКИЙ severity-фильтр, ВТОРОЙ после серверного.
        Прежняя редакция этого абзаца утверждала «observability.tail форвардит все
        severity без фильтра на проводе» — то же неверное объяснение, что стояло в
        ``watch.py`` (снято вместе с корнем Б-1). После A1 порог применяется НА
        СЕРВЕРЕ: ``tail_level`` едет в намерение брокера и задаёт порог tap'ов на
        каждом процессе. Клиентский фильтр остаётся как удобство поверх — он может
        срезать ещё, но уже не является единственным.

        Практическое следствие для тестов и проб: чтобы судить, что отфильтровал
        СЕРВЕР, читай с явным ``level="DEBUG"``. Иначе два предохранителя стоят
        последовательно, и по результату не видно, который из них сработал.
        При активном watch ``level=None`` берёт объявленный ``tail_level`` дефолтом.
        Фильтр применяется ТОЛЬКО к записям с распознаваемым лог-severity
        (debug/info/warning/error/critical); записи с чужим severity (stats-метрики:
        gauge/counter) НЕ режутся log-порогом — плоскости независимы. Передай
        ``level="DEBUG"``, чтобы явно вернуть все severity даже при активном watch.

        Args:
            events: список событий для разбора. ``None`` → читает НЕдеструктивно
                через :meth:`events_page` (плоскость ``all``) курсором ЭТОГО метода
                (F.1: свой приватный курсор, не делится с другими читателями
                events_page/MCP `events` — конкуренции за события нет).
            kind: плоскость-фильтр (``"log"`` | ``"error"`` | ``"stats"``); ``None`` —
                вернуть все плоскости.
            level: severity-порог (``"WARNING"`` и т.п.); ``None`` — дефолт watch
                (``tail_level``, если watch активен) либо без severity-фильтра.

        Returns:
            Плоский список record-dict'ов (display-вид: kind/process/module/ts/
            severity/message/extra) в порядке поступления.
        """
        # F5: дефолт severity-фильтра — объявленный tail_level активного watch.
        effective_level = level if level is not None else self._watch.default_tail_level()
        threshold = _LOG_SEVERITY_RANK.get(str(effective_level).lower()) if effective_level else None

        if events is None:
            # Триплет «прочитал курсор → взял страницу → записал курсор» под локом
            # (Task 2.3): иначе параллельный вызов отдаёт ту же страницу второй раз.
            with self._tool_cursor_lock:
                cursor = self._obs_records_cursor
                page = page_with_reset_retry(lambda c: self.events_page(cursor=c), cursor)
                # Провал обеих попыток (двойная ротация gen между ними) — СОХРАНИТЬ старый
                # курсор, а не обнулить: page.get("next_cursor") дал бы None, и следующий
                # вызов перечитал бы весь ринг логов заново. Семантика едина с мостом
                # MCP-инструмента events (ревью Task 2.3).
                self._obs_records_cursor = page.get("next_cursor", cursor)
            source: List[Dict[str, Any]] = [it["event"] for it in page.get("items", [])]
        else:
            source = events
        out: List[Dict[str, Any]] = []
        for msg in source:
            if not isinstance(msg, dict) or msg.get("command") != OBSERVABILITY_RECORD_COMMAND:
                continue
            for rec in extract_observability_records(msg.get("data")):
                if kind is not None and rec.get("kind") != kind:
                    continue
                if threshold is not None:
                    rank = _LOG_SEVERITY_RANK.get(str(rec.get("severity", "")).lower())
                    # Режем ТОЛЬКО распознанный лог-severity ниже порога; чужой severity
                    # (stats-метрики) и записи без severity — плоскость независима, пропускаем.
                    if rank is not None and rank < threshold:
                        continue
                out.append(rec)
        return out

    # ---- UI-tap (отладка фронтенда): кнопки/табы GUI → события ui.event ----

    def ui_tap(
        self,
        process: str = "gui",
        *,
        subscriber: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Подписаться на UI-события gui-процесса (нажатия кнопок, переключения табов).

        GUI ставит UiEventTap-пуш: события едут тем же маршрутом, что log-tail
        (мост 1.1b / relay 1.7), и приходят в событийный канал driver'а как
        сообщения с ``command == "ui.event"`` (``data.record`` — событие:
        kind=button|tab|ping, text, path, ts). Смоук цепочки — :meth:`ui_tap_ping`.
        """
        args = {"subscriber": subscriber or self._subscriber}
        return _leaf_result(self._subscribe_request("ui.tap.subscribe", process, args, timeout=timeout))

    def ui_untap(
        self,
        process: str = "gui",
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Снять подписку на UI-события gui-процесса."""
        self._subscriptions.remove("ui.tap.subscribe", process)
        res = _leaf_result(self.send_command(process, "ui.tap.unsubscribe", {}, timeout=timeout))
        return res

    def ui_tap_ping(
        self,
        process: str = "gui",
        *,
        note: str = "ping",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Синтетическое ui.event тем же путём доставки — проверка цепочки без клика."""
        return _leaf_result(self.send_command(process, "ui.tap.ping", {"note": note}, timeout=timeout))

    def _state_topology(self, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Поддерево ``processes`` из state-топологии ЦЕЛИКОМ (не только имена).

        Ф1 Task 1.5: ``system_overview`` читает отсюда и имена процессов, и ветку
        ``health`` (``processes.<p>.health.*`` — контракт ``health/schema.py``),
        которую heartbeat самопубликует. Тот же самый вызов, что раньше делал
        ``_discover_processes``, — данные уже приезжали и выбрасывались.
        """
        st = self.send_command("ProcessManager", "state.get_subtree", {"path": "processes"}, timeout=timeout)
        tree = unwrap(st, leaf=True)
        node = tree.get("subtree") or tree.get("value") or {}
        return node if isinstance(node, dict) else {}

    def _discover_processes(self, *, timeout: Optional[float] = None) -> List[str]:
        """Список процессов из state-топологии (общий источник для ``watch_like_gui`` и ``system_overview``)."""
        return sorted(self._state_topology(timeout=timeout))

    def _expand_processes(
        self,
        spec: Any,
        *,
        timeout: Optional[float] = None,
    ) -> tuple[List[str], List[str], List[str]]:
        """Раскрыть адрес батча в имена по ЖИВОЙ топологии (Task 5.4).

        Топология — каталог этой оси, и знает её драйвер; поэтому раскрытие живёт
        здесь, а не в процессе (узор приёмников — наоборот, см. команду
        ``observability.sink.*``: каждая ось раскрывается там, где лежит её каталог).

        Returns:
            ``(кого адресуем, имена вне топологии, вся топология)``. Второй элемент
            не пустеет молча: имя из явного списка, которого в системе нет, —
            названный промах, а не тихо выпавший элемент.
        """
        topology = self._discover_processes(timeout=timeout)
        if isinstance(spec, (list, tuple, set)):
            asked = [str(item).strip() for item in spec if str(item).strip()]
            return ([n for n in asked if n in topology], [n for n in asked if n not in topology], topology)
        text = str(spec if spec is not None else "all").strip()
        if text in ("all", "*"):
            return list(topology), [], topology
        return [n for n in topology if fnmatch.fnmatchcase(n, text)], [], topology

    def send_command_many(
        self,
        process: Any,
        command: str,
        data: Optional[Dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
        max_workers: int = 8,
    ) -> Dict[str, Any]:
        """Одна команда — M процессов, ответ **per-process** (Task 5.4).

        Раздача живёт в драйвере, а не в оркестраторе, и это решено не вкусом.
        Соседняя плоскость этот путь уже прошла: ``telemetry.broadcast`` раздаёт с PM
        и per-child ответа не возвращает — *«сбор ответа ребёнка в PM дедлочил бы
        message_processor»* (см. :meth:`telemetry_reconfigure`); брокер подписки 5.11
        называет fire-and-forget **структурным** свойством своей раздачи. Приёмка 5.4
        требует именно ответа от каждого — значит дом у неё здесь, где параллельный
        сбор уже работает (:func:`overview.system_overview`) и где ничего не нужно
        заводить заново.

        ``process`` — ``"all"``/``"*"``, узор (``camera_*``), список имён или одно имя.
        Одно точное имя батчем не становится: у него свой прямой путь.

        Сбой одного процесса не роняет раздачу: исключение возвращается **значением**
        (форма ``system_overview``) и попадает в ``failed``. Пустое раскрытие — отказ
        с перечислением живой топологии: «раздал в никуда» не имеет права выглядеть
        как «раздал».

        Returns:
            ``{success, batch, command, targets, processes: {имя: ответ}, failed,
            not_ok, unknown, topology}``. ``failed`` — от кого ответа нет вовсе;
            ``not_ok`` — кто ответил отказом. Это разные диагнозы, и слитые в один
            список они лечились бы одинаково, а лечатся по-разному.
        """
        targets, unknown, topology = self._expand_processes(process, timeout=timeout)
        out: Dict[str, Any] = {
            "batch": True,
            "command": command,
            "targets": targets,
            "unknown": unknown,
            "topology": topology,
        }
        if not targets:
            out.update(
                success=False,
                processes={},
                failed=[],
                not_ok=[],
                error=(
                    f"адрес {process!r} не поймал ни одного процесса; живая топология: {topology or '—'}"
                    + (f"; вне топологии: {unknown}" if unknown else "")
                ),
            )
            return out

        def _one(name: str) -> Any:
            """``(конверт, лист)`` либо исключение ЗНАЧЕНИЕМ (форма ``system_overview``)."""
            try:
                raw = self.send_command(name, command, data, timeout=timeout)
                return raw, _leaf_result(raw)
            except Exception as exc:  # noqa: BLE001 — больной процесс не роняет батч
                return exc

        with ThreadPoolExecutor(max_workers=min(max_workers, len(targets)), thread_name_prefix="bctl-batch") as pool:
            collected = dict(zip(targets, pool.map(_one, targets)))

        processes: Dict[str, Any] = {}
        failed: List[str] = []
        not_ok: List[str] = []
        for name in targets:
            res = collected[name]
            if isinstance(res, BaseException):
                failed.append(name)
                processes[name] = {"success": False, "error": f"{type(res).__name__}: {res}", "process": name}
                continue
            raw, leaf = res
            processes[name] = leaf
            # Успех читается тем же примитивом, что и у адресных обёрток: `success`
            # живёт то в листе, то в конверте, и второе прочтение этого различия
            # разошлось бы с первым (проверено тестом: лист без `success` при
            # успешном конверте считался отказом).
            if not _is_ok(raw, leaf):
                not_ok.append(name)
        out.update(
            success=not failed and not unknown,
            processes=processes,
            failed=failed,
            not_ok=not_ok,
        )
        return out

    # ---- Подписка на состояние (state.subscribe → событийный канал) ----

    def state_subscribe(
        self,
        pattern: str,
        *,
        subscriber: Optional[str] = None,
        exclude_sources: Optional[List[str]] = None,
        timeout: Optional[float] = None,
        _profile=None,
    ) -> Dict[str, Any]:
        """Подписаться на изменения state-дерева по glob-паттерну.

        Отправляет `state.subscribe` в ProcessManager (форма StateProxy.subscribe).
        После подтверждения сервер шлёт адресные push `state.changed` (targets=
        [subscriber], без request_id) — они приходят в событийный канал driver'а:
        читаются через events_page()/subscribe(). subscriber по умолчанию = self.sender
        (адрес, на который сервер направляет пуши). Возвращает result подписки
        (status + sub_id).
        """
        args = {
            "pattern": pattern,
            "subscriber": subscriber or self._subscriber,
            "exclude_sources": exclude_sources or [],
        }
        res = self._subscribe_request("state.subscribe", "ProcessManager", args, timeout=timeout, _profile=_profile)
        # Новая подписка — новая последовательность ревизий: база прошлой не годится (ложная дыра).
        # Сброс ПОСЛЕ ответа: пакеты прежнего потока, пришедшие до него, базу не успеют вернуть.
        self._reset_revision_base()
        return res

    def state_unsubscribe(
        self,
        pattern: str,
        *,
        subscriber: Optional[str] = None,
        timeout: Optional[float] = None,  # noqa: ARG002 — симметрия сигнатур wrapper'ов
    ) -> Dict[str, Any]:
        """Явно снять подписку на state-паттерн (F2: обёртка, которой не было).

        ``timeout`` принимается ради симметрии сигнатур обёрток и СОЗНАТЕЛЬНО
        игнорируется: метод правит только локальный реестр намерений, сетевого вызова
        здесь нет — ждать нечего. Названо явно, чтобы вызывающий не считал, будто
        задаёт таймаут какой-то отправке (Task 5.4).

        Снимает durable-намерение ``state.subscribe`` этого паттерна из реестра — чтобы
        реконнект НЕ воскресил его через replay (главная и единственная задача: вернуть
        управляемость watch-профилем). Серверную подписку поштучно НЕ снимаем: сервер
        отписывает по ``sub_id`` (у нас его нет) либо ``state.unsubscribe_all`` по
        подписчику (снёс бы и НЕ-watch подписки того же driver'а — слишком широко).
        Серверная state-подписка освобождается закрытием соединения driver'а;
        durable-намерение — это то, что переживало бы реконнект.
        """
        sub = subscriber or self._subscriber
        self._subscriptions.remove("state.subscribe", "ProcessManager", {"pattern": pattern})
        return {"success": True, "pattern": pattern, "subscriber": sub}

    # ---- GUI-эквивалентный приёмный профиль (Task 2.2) — делегаты в WatchController ----

    def watch_like_gui(
        self,
        *,
        patterns: tuple[str, ...] = GUI_DEFAULT_PATTERNS,
        tail_level: str = "WARNING",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Включить весь приёмный профиль GUI одной командой (делегат :meth:`WatchController.start`)."""
        return self._watch.start(patterns=patterns, tail_level=tail_level, timeout=timeout)

    def unwatch(self, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Выключить GUI-профиль (делегат :meth:`WatchController.stop_profile`)."""
        return self._watch.stop_profile(timeout=timeout)

    def watch_manifest(self) -> Dict[str, Any]:
        """Снимок активного watch-профиля для переживания реконнекта (делегат)."""
        return self._watch.manifest()

    def resume_watch(self, manifest: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Восстановить watch-контур из манифеста после реконнекта (делегат)."""
        return self._watch.resume(manifest)
