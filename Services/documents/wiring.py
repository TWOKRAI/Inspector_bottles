# -*- coding: utf-8 -*-
"""Фабрика стока документов — точка, которую композиционный корень называет СТРОКОЙ.

Фреймворк не имеет права импортировать ``Services`` (правило слоёв 9), а живой сток ему
нужен: аудит смен наблюдаемости рождается внутри процесса фреймворка. Развилку закрыл
вердикт ревью Ф8 (вариант B): фреймворк читает из конфига **import-path фабрики**,
резолвит его importlib'ом и зовёт с dict'ом. Канон не новый — так же грузятся класс
процесса (``class_loader``), оркестратор (``orchestrator_class_path``) и приёмники
логгера (``register_sink_factory``). Статического импорта ``Services`` во фреймворке не
появляется, и знание о том, ЧЕМ реализована плоскость, остаётся у корня.

Отвергнутые альтернативы (полностью — в ``plans/observability-unified-routing.md``,
врезка Task 8.5): generic пер-процессный хук старта (слой ради одного клиента),
``ServiceRegistry`` (хранит классы, а не экземпляры — живой сток из него не достать),
переезд плоскости во фреймворк (втащил бы SQL-стек против правила слоёв).
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Annotated, Any, Dict, Optional

from pydantic import Field

from multiprocess_framework.modules._fallback import FallbackLogger
from multiprocess_framework.modules.data_schema_module import SchemaBase, read_config_key
from Services.sql.core.adapter_factory import create_sync_adapter

from .store import DEFAULT_SYNC_BUSY_TIMEOUT_SEC, DocumentStore, _is_locked

__all__ = ["make_document_sink", "make_journal_storage", "DEFAULT_DB_PATH", "DEFAULT_BUSY_TIMEOUT_SEC"]

# Task 4.11: адресат этих строк — оператор/интегратор, читающий журнал (цена
# миграции, отказ, тихий ноль), а не самоотчёт сломавшегося маршрута
# наблюдаемости — поэтому вид (`FallbackLogger`), а не аварийный выход
# (`emergency_log`). Имя стока — `__name__`, как у остальных видов дерева.
_logger = FallbackLogger(__name__)

#: Файл БД по умолчанию. Не в каталоге логов намеренно: у логов свой ретеншен
#: (7 дней / 200 МБ, Ф6.9), и документ, положенный рядом, однажды уедет вместе с ними.
DEFAULT_DB_PATH = "data/documents.db"

#: Сколько ждать освобождения файла, прежде чем считать запись отказавшей.
#: Замер конкуренции (6 процессов × 50 записей): медиана 3.6 мс, max 928 мс —
#: то есть 5 с покрывают наблюдённый хвост с запасом, а не «на глаз».
DEFAULT_BUSY_TIMEOUT_SEC = 5.0

#: Версия схемы файла `documents.db` — гейт разовой миграции `auto_vacuum` (задача 3.1).
#: Отдельная от `user_version` стора наблюдаемости: файлы разные, счётчик у каждого свой.
SCHEMA_VERSION = 1

#: Пауза между повторами ``PRAGMA journal_mode=WAL`` при «database is locked» (поправка 51).
_WAL_RETRY_PAUSE_SEC = 0.05

#: Ключи конфига хранилища журнала; прочие ``make_journal_storage`` не читает (поправка 48).
#: ``config_check`` — режим проверки числовых ключей (``warn``/``off``, JIW): без него в списке режим ``off``
#: до ``_sync_wait`` не доходит.
_JOURNAL_KEYS = ("db_path", "url", "dialect", "busy_timeout_sec", "sync_busy_timeout_sec", "config_check")

#: Потолок ``sync_busy_timeout_sec``, с (1.5i): больше — брак ключа, а не долгий срок.
_SYNC_WAIT_MAX_SEC = 60.0


class _SyncWaitSchema(SchemaBase):
    """Поле ключа ``sync_busy_timeout_sec`` (JIW v4): границы и умолчание объявлены здесь один раз.

    ``0 < v <= _SYNC_WAIT_MAX_SEC``, иначе умолчание и строка WARNING. Приватное имя: схема —
    деталь этого модуля. Класс ниже ``_SYNC_WAIT_MAX_SEC`` и после импорта
    ``DEFAULT_SYNC_BUSY_TIMEOUT_SEC``: умолчание и граница читаются в теле класса.
    """

    sync_busy_timeout_sec: Annotated[float, Field(gt=0, le=_SYNC_WAIT_MAX_SEC, strict=True, allow_inf_nan=False)] = (
        DEFAULT_SYNC_BUSY_TIMEOUT_SEC
    )


def make_document_sink(config: Optional[Dict[str, Any]] = None) -> DocumentStore:
    """Собрать сток документов по dict'у конфига (``observability.documents.config``).

    Args:
        config: ``db_path`` — файл БД (дефолт :data:`DEFAULT_DB_PATH`);
            ``retention_sec`` — ``{род: секунды}``, род без срока не удаляется никогда;
            ``busy_timeout_sec`` — ожидание блокировки (дефолт
            :data:`DEFAULT_BUSY_TIMEOUT_SEC`);
            ``dialect``/``url`` — для не-SQLite движка (тогда WAL не трогается).
            ``purge_interval_sec`` читает вызывающий (такт уборки — его дело), здесь
            игнорируется.

    Returns:
        :class:`DocumentStore`. Атрибуты ``journal_mode`` и ``auto_vacuum`` — режимы,
        которые БД **фактически** приняла (не те, которые мы попросили). Оба читаются
        обратно с файла именно поэтому: PRAGMA умеет молча ничего не сделать.

    Raises:
        Наружу выходит всё, чем откажет открытие БД: каталог не создать, файл занят,
        диалект неизвестен. Глушить нельзя — молчаливый ``None`` здесь неотличим от
        «плоскость не настроена», а это ровно тот класс «проглоченный сбой», которым
        занимается фаза. Громкость обеспечивает вызывающий (WARNING с адресом ключа).

    **Почему WAL и busy_timeout ставятся ЗДЕСЬ, а не остаются дефолтом драйвера**
    (Р-8.5-Б). Замер «300/300, dropped=0» держался на дефолте ``sqlite3`` (``timeout=5``),
    то есть свойство было случайным: смена драйвера или адаптера сняла бы его молча.
    ``ObservabilityStore`` фреймворка WAL включает явно — два стора одного репозитория
    не должны расходиться в дисциплине конкурентной записи.

    **Почему у двух настроек разные механизмы.** ``journal_mode=WAL`` липнет к ФАЙЛУ БД,
    поэтому достаточно одного PRAGMA при создании. ``busy_timeout`` живёт в СОЕДИНЕНИИ,
    а адаптер берёт новое соединение на каждый вызов (NullPool) — PRAGMA не пережил бы
    и одного вызова, и его место в ``connect_args``, куда он доезжает до
    ``sqlite3.connect`` на каждом открытии.
    """
    cfg = dict(config or {})
    retention = {str(k): float(v) for k, v in (cfg.get("retention_sec") or {}).items() if v is not None}
    return _open_store(cfg, retention)


def make_journal_storage(config: Optional[Dict[str, Any]] = None) -> DocumentStore:
    """Хранилище журнала (порт ``IJournalStorage``) на файле документов — задача 1.4.

    Строка фабрики: ``Services.documents.wiring:make_journal_storage``. Ключи ``config``:
    ``db_path`` (дефолт :data:`DEFAULT_DB_PATH`), ``url``, ``dialect`` (дефолт ``sqlite``),
    ``busy_timeout_sec`` (дефолт :data:`DEFAULT_BUSY_TIMEOUT_SEC`), ``sync_busy_timeout_sec`` и
    ``config_check`` (режим проверки числовых ключей: ``warn`` по умолчанию, ``off`` — без строки лога);
    прочие ключи (``retention_sec`` и др.) не читаются: срок журнала — политика порта, не конфиг стора.

    Открытие — тот же помощник, что у :func:`make_document_sink`: у файла одна дисциплина
    (WAL, ``busy_timeout``, ``auto_vacuum``, миграция таблицы журнала).

    Raises:
        ValueError: диалект не ``sqlite`` и нет ``url``.
        Любой отказ открытия и миграции, кроме гонки ``ADD COLUMN``, — исключением.
    """
    cfg = dict(config or {})
    return _open_store({key: cfg[key] for key in _JOURNAL_KEYS if key in cfg}, {})


def make_postgres_storage(config: Optional[Dict[str, Any]] = None) -> DocumentStore:
    """Durable journal using an environment variable or an external DSN file."""
    from .store import PostgresJournalStore

    cfg = dict(config or {})
    if set(cfg).difference({"dsn_env", "dsn_file", "schema", "sync_busy_timeout_sec", "config_check"}):
        raise ValueError("unknown postgres journal option")
    schema = cfg.get("schema", "inspector_journal")
    if not isinstance(schema, str) or not re.fullmatch("inspector_[a-z0-9_]{1,48}", schema):
        raise ValueError("invalid postgres journal schema")
    if ("dsn_env" in cfg) == ("dsn_file" in cfg):
        raise ValueError("postgres journal requires exactly one DSN source")
    if "dsn_file" in cfg:
        path = cfg["dsn_file"]
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError("postgres journal requires an absolute DSN file path")
        try:
            with Path(path).open(encoding="utf-8-sig") as source:
                dsn = source.read(8193).strip()
        except (OSError, UnicodeError, ValueError):
            raise ValueError("cannot read postgres journal DSN file") from None
        if not dsn or len(dsn) > 8192:
            raise ValueError("invalid postgres journal DSN file")
    else:
        key = cfg["dsn_env"]
        if not isinstance(key, str) or not key.isidentifier() or not os.environ.get(key):
            raise ValueError("postgres journal requires an explicit dsn_env")
        dsn = os.environ[key]
    from psycopg.conninfo import conninfo_to_dict

    try:
        params = conninfo_to_dict(dsn)
    except Exception:
        raise ValueError("invalid postgres journal DSN") from None
    if not params.get("dbname") or not params.get("host"):
        raise ValueError("postgres journal DSN requires dbname and host")
    wait = _sync_wait(cfg)
    params.update(
        connect_timeout=max(2, int(wait)),
        options=f"-csearch_path={schema},pg_temp -csynchronous_commit=on -cstatement_timeout=10000",
    )
    adapter = create_sync_adapter(
        {
            "url": "postgresql+psycopg://",
            "dialect": "postgresql",
            "connect_args": params,
            "pool_size": 2,
            "max_overflow": 1,
        }
    )
    try:
        adapter.setup()
        return PostgresJournalStore(adapter, dialect="postgresql", sync_busy_timeout_sec=wait, schema=schema)
    except Exception as exc:
        adapter.dispose()
        raise RuntimeError(f"postgres journal initialization failed ({type(exc).__name__})") from None


def make_grouped_storage(config: Optional[Dict[str, Any]] = None) -> DocumentStore:
    """Opt-in synchronous group commit for a local SQLite journal managed by PM."""
    from .store import GroupedDocumentStore

    cfg = dict(config or {})
    if not cfg.get("db_path") or cfg.get("url") or cfg.get("dialect", "sqlite") != "sqlite":
        raise ValueError("group commit requires an explicit SQLite db_path")
    return _open_store(cfg, {}, store_class=GroupedDocumentStore)


def _open_store(cfg: Dict[str, Any], retention: Dict[str, float], *, store_class=DocumentStore) -> DocumentStore:
    """Открыть файл документов: адаптер, ``auto_vacuum``, WAL, затем ``DocumentStore`` (схема и миграция)."""
    dialect = str(cfg.get("dialect") or "sqlite")
    db_path = str(cfg.get("db_path") or DEFAULT_DB_PATH)
    busy_timeout = float(cfg.get("busy_timeout_sec") or DEFAULT_BUSY_TIMEOUT_SEC)

    if dialect == "sqlite":
        parent = os.path.dirname(os.path.abspath(db_path))
        os.makedirs(parent, exist_ok=True)
        url = str(cfg.get("url") or f"sqlite:///{db_path}")
        connect_args = {
            # Ожидание освобождения файла вместо немедленного "database is locked".
            "timeout": busy_timeout,
            # Писателей у стока два (аудит из потока команд, вердикты с линии).
            # При NullPool соединение не переживает вызова и потоков не пересекает,
            # то есть сегодня проверка не мешает; снимаем её на случай смены пула
            # (StaticPool для in-memory уже шарит соединение между потоками).
            "check_same_thread": False,
        }
    else:
        url = str(cfg.get("url") or "")
        connect_args = {}
        if not url:
            raise ValueError(f"documents: dialect={dialect!r} требует явного 'url' в конфиге")

    adapter = create_sync_adapter(
        {
            "url": url,
            "dialect": dialect,
            # Процессов-писателей несколько, и каждый форкается от родителя: пул
            # соединений через fork не переживает (см. engine_factory).
            "fork_safe": True,
            "connect_args": connect_args,
        },
        dialect=dialect,
    )
    adapter.setup()

    journal_mode = ""
    auto_vacuum = 0
    if dialect == "sqlite":
        # `auto_vacuum` идёт ДО `journal_mode=WAL`, и порядок здесь **НЕ несущий** —
        # измерено инъекцией: перенос миграции за прагму WAL не покраснил ни одного
        # теста. Причина в том, что режим ставит не PRAGMA, а `VACUUM`, а он работает
        # и на непустом файле. Порядок сохранён как страховка на случай, если однажды
        # `VACUUM` из миграции уберут «как лишний на свежем файле»: тогда шрам
        # D3/ADR-CRM-014 (WAL первым → режим молча остался нулевым) вернётся.
        auto_vacuum = _migrate_auto_vacuum(adapter, db_path)
        # query, а не execute: PRAGMA возвращает строку с принятым режимом, и нам
        # нужен ФАКТ, а не наше пожелание. Отказ принять WAL (сетевая ФС) плоскость
        # не отменяет — она продолжит работать на journal=delete, просто читатель
        # будет блокироваться писателем; режим виден в ``journal_mode``.
        journal_mode = _enable_wal(adapter, busy_timeout)
        # ``synchronous=NORMAL`` здесь НЕ ставится, хотя ObservabilityStore его ставит.
        # Он живёт в СОЕДИНЕНИИ, а адаптер берёт новое на каждый вызов: PRAGMA
        # подействовал бы ровно на то соединение, в котором выполнен, и остался бы
        # названным механизмом без обязательства — то есть строкой, которой верят.
        # Цена честного отказа мала: fsync на commit платится за документ, а
        # документы редки (аудит — единицы на инцидент).

    try:
        store = store_class(
            adapter,
            retention_sec=retention,
            dialect=dialect,
            sync_busy_timeout_sec=min(_sync_wait(cfg), busy_timeout),
        )
    except Exception:
        adapter.dispose()  # файл не держим: на Windows неотпущенный движок не даёт удалить каталог
        raise
    store.journal_mode = journal_mode  # type: ignore[attr-defined]
    store.durable_commit = dialect == "sqlite" and not cfg.get("url") and db_path != ":memory:"
    store.auto_vacuum = auto_vacuum  # type: ignore[attr-defined]
    return store


def _sync_wait(cfg: Dict[str, Any]) -> float:
    """``sync_busy_timeout_sec`` конфига (1.5i): ключа нет — умолчание молча; брак — умолчание и строка с причиной.

    Проверка — ``read_config_key`` по полю :class:`_SyncWaitSchema` (``data_schema_module``). Брак: не число,
    ``bool``, не конечное, ``≤ 0``, ``> 60``, ``None``. Режим — ключ ``config_check`` того же словаря. Писатель
    ``_logger.warning`` читается в момент вызова. Потолок ``busy_timeout_sec`` ставит вызывающий (молча).
    """
    return read_config_key(_SyncWaitSchema, cfg, "sync_busy_timeout_sec", scope="documents", warn=_logger.warning)


def _enable_wal(adapter: Any, busy_timeout: float) -> str:
    """``PRAGMA journal_mode=WAL``; режим, который файл ПРИНЯЛ.

    При одновременном открытии нового файла прагма падает ``database is locked``, и
    ``busy_timeout`` её не ждёт (проба поправки 51: 9 из 120). Повтор — только при этом
    отказе и только в пределах ``busy_timeout_sec``; прочие отказы выходят исключением.
    """
    deadline = time.monotonic() + busy_timeout
    while True:
        try:
            rows = adapter.query("PRAGMA journal_mode=WAL")
            return str(rows[0].get("journal_mode", "")) if rows else ""
        except Exception as exc:
            if not _is_locked(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(_WAL_RETRY_PAUSE_SEC)


def _migrate_auto_vacuum(adapter: Any, db_path: str) -> int:
    """Разово перевести файл БД на работающий ``auto_vacuum`` и ОЗВУЧИТЬ исход.

    Механику и замеры держит адаптер
    (:meth:`Services.sql.adapters.sqlite.SQLiteSyncAdapter.migrate_to_incremental_auto_vacuum`);
    здесь — политика: номер версии схемы плоскости и громкость.

    Озвучиваются ТРИ разных исхода, а не один: миграция прошла (названа её цена —
    ``VACUUM`` держит писателей), миграция отказала (файл занят соседним процессом —
    плоскость продолжает на режиме 0 и попробует на следующем старте), режим остался
    нулевым БЕЗ отказа (PRAGMA молча проигнорирована — самый тихий из трёх, и потому
    единственный, который иначе никто бы не заметил).

    Returns:
        Режим, который файл имеет фактически. Ноль — рабочее состояние, просто
        удаление документов не будет уменьшать файл.
    """
    migrate = getattr(adapter, "migrate_to_incremental_auto_vacuum", None)
    if not callable(migrate):
        # Диалект sqlite, но адаптер обслуживания файла не умеет — не наше дело падать.
        return 0

    outcome = migrate(SCHEMA_VERSION)
    mode = int(outcome.get("mode", 0))
    if outcome.get("error"):
        _logger.warning(
            "documents: миграция auto_vacuum на %s не выполнена (%s); плоскость работает "
            "на auto_vacuum=%s — удаление документов не уменьшит файл, попробуем на следующем старте",
            db_path,
            outcome["error"],
            mode,
        )
    elif outcome.get("migrated"):
        _logger.warning(
            "documents: миграция auto_vacuum на %s заняла %.3f с (VACUUM унаследованной БД, писатели ждали столько же)",
            db_path,
            float(outcome.get("duration_sec", 0.0)),
        )
    elif mode == 0:
        _logger.warning(
            "documents: %s остался с auto_vacuum=0 без отказа — PRAGMA проигнорирована молча; "
            "удаление документов не уменьшит файл",
            db_path,
        )
    return mode
