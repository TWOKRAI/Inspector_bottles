# -*- coding: utf-8 -*-
"""``DocumentStore`` — плоскость документов и SQL-хранилище журнала поверх ``Services/sql``.

Своего движка и пула здесь нет: старую таблицу и индексы собирает ``DDLBuilder`` из
``SQLMeta`` схемы, запросы идут через адаптер — ровно как в ``action_log``.

**Хранилище журнала (задача 1.4).** Тот же объект реализует порт ``IJournalStorage``
(``write_batch``, ``read``, ``purge``, ``policy``, ``set_policy``, ``close``, ``capabilities``):
к таблице ``documents`` добавлены колонки конверта (``schema.JOURNAL_COLUMNS``), рядом —
``journal_meta`` (эпоха, счётчик ``pos``, политика, отметки уборки). Литералы —
``contract-v1.md`` плана ``plans/2026-11-27_journal-unified-service``: «Дополнения поправки 48»
и «51»; разбор запроса и строки — общий с памятью (``Services.journal.storage_query``).
Порт работает с транзакционным адаптером SQLite и отдельным ``PostgresJournalStore``.

**Часы возраста (задача 1.5f, поправка 78).** Тот же объект реализует ``IAgeClock`` (``age_clock``,
``advance_age_clock``, ``purge_aged``): таблица ``journal_age`` — контрольные точки ``(age, pos, wall, mono)``;
удаление по сроку из общего хранилища идёт по точкам, ``ts`` записи не читается. Файл без таблицы получает её
и посев по бегущему максимуму ``ts`` на шаге схемы после нумерации ``pos``.

**Транзакции.** pysqlite открывает транзакцию только перед изменяющим оператором: ``SELECT``
первым замка записи не держит, и соседняя запись между ним и ``UPDATE`` теряется. Поэтому
первый оператор каждой пишущей транзакции здесь — изменяющий (счётчик, отметка уборки).
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional

import sqlalchemy
from sqlalchemy import text

from Services.journal.interfaces import ENVELOPE_V1_FIELDS, ERROR_BAD_QUERY, FILTER_OPS, StorageFailure
from Services.journal.storage_query import (
    FILTER_KINDS,
    SORT_KINDS,
    BadQuery,
    ReadPlan,
    export_cursor,
    page,
    plan_read,
    stored_row,
)
from Services.sql.core.ddl_builder import DDLBuilder
from Services.sql.interfaces import ISyncEngineAdapter

from .group_commit import GroupClient, GroupWriter, remaining
from .schema import (
    JOURNAL_COLUMNS,
    JOURNAL_INDEXES,
    DocumentRow,
    from_document_row,
    journal_column_ddl,
    payload_dict,
    to_document_row,
)

__all__ = ["DocumentStore"]

_TABLE = "documents"
_OLD_COLUMNS = ("doc_id", "kind", "ts", "source", "summary", "payload_json")
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1

#: Предел ожидания шага схемы при «database is locked» (поправка 56); больше — ``busy_timeout``.
SCHEMA_WAIT_SEC = 60.0
_SCHEMA_RETRY_PAUSE_SEC = 0.05

# Колонки конверта, у которых имя колонки = имя поля конверта: без ``pos`` (его ставит счётчик)
# и без ``grp`` (поле ``group``, отображает ``_sql_row``).
_ENVELOPE_COLUMNS = tuple(name for name, _, _ in JOURNAL_COLUMNS if name not in ("pos", "grp"))

# Поле конверта → выражение SQL. ``NULL`` в старых ``source``/``summary`` читается как ``""``,
# и отбор с порядком видят то же значение (поправка 51).
_FIELD_EXPR: Dict[str, str] = {name: f'"{name}"' for name in SORT_KINDS}
_FIELD_EXPR.update(journal='"kind"', source="COALESCE(\"source\", '')", summary="COALESCE(\"summary\", '')")
_FIELD_EXPR.update(group='"grp"')
_SELECT = ", ".join([f'{_FIELD_EXPR[name]} AS "{name}"' for name in FILTER_KINDS] + ['"payload_json"', '"pos"'])
_SQL_OPS = {"eq": "=", "gte": ">=", "lte": "<=", "gt": ">", "lt": "<"}

_META_DDL = 'CREATE TABLE IF NOT EXISTS "journal_meta" ("key" TEXT PRIMARY KEY, "value" TEXT)'
_META_READ = 'SELECT "value" FROM "journal_meta" WHERE "key" = :key'
_META_SEED = 'INSERT INTO "journal_meta" ("key", "value") VALUES (:key, :value) ON CONFLICT ("key") DO NOTHING'
_META_SET = (
    'INSERT INTO "journal_meta" ("key", "value") VALUES (:key, :value) '
    'ON CONFLICT ("key") DO UPDATE SET "value" = excluded."value"'
)
_POS_BUMP = 'UPDATE "journal_meta" SET "value" = CAST("value" AS INTEGER) + :n WHERE "key" = \'pos\''
_META_KEYS = 'SELECT "key" FROM "journal_meta" WHERE "key" IN (\'epoch\', \'pos\')'
# Частичный индекс строк без номера: проверка «нумеровать ли» на открытии не читает всю таблицу.
_UNNUMBERED_INDEX = "ix_documents_pos_unnumbered"
_UNNUMBERED_DDL = f'CREATE INDEX IF NOT EXISTS "{_UNNUMBERED_INDEX}" ON "documents" ("pos") WHERE "pos" = 0'
_HAS_UNNUMBERED = 'SELECT 1 FROM "documents" WHERE "pos" = 0 LIMIT 1'
_MARK_RAISE = 'UPDATE "journal_meta" SET "value" = :mark WHERE "key" = :key AND CAST("value" AS INTEGER) < :mark'
# Строки с ``pos = 0`` (до 1.4 и дописанные старой версией после отката) — номера после счётчика
# одним оператором: коррелированный подзапрос на 4000 строк держал замок 0.62 с. ``rowid`` —
# только SQLite (ограничение Д13).
_RENUMBER = (
    'UPDATE "documents" SET "pos" = numbered."base" + numbered."rn" '
    'FROM (SELECT d.rowid AS "rid", ROW_NUMBER() OVER (ORDER BY d."ts", d.rowid) AS "rn", '
    '(SELECT CAST("value" AS INTEGER) FROM "journal_meta" WHERE "key" = \'pos\') AS "base" '
    'FROM "documents" AS d WHERE d."pos" = 0) AS numbered '
    'WHERE "documents".rowid = numbered."rid"'
)

# Часы возраста (1.5f, поправка 78). Строка — контрольная точка «записи с pos ≤ pos_k уже были в файле, когда
# часы возраста показывали age_k»; строка с наибольшим age — состояние часов. Только добавляется.
_AGE_TABLE = "journal_age"
_AGE_DDL = (
    f'CREATE TABLE IF NOT EXISTS "{_AGE_TABLE}" '
    '("age" REAL PRIMARY KEY, "pos" INTEGER NOT NULL, "wall" REAL NOT NULL, "mono" REAL)'
)
_AGE_EMPTY = f'SELECT NOT EXISTS (SELECT 1 FROM "{_AGE_TABLE}")'  # nosec B608 — имя таблицы — константа
# Строка, годная для посева (вердикт CTO 2026-11-29, В1): номер есть и ``0 < ts ≤ w_open``; ``w_open`` —
# один отсчёт ``time.time()`` на шаг схемы. Строка «из будущего» (часы ПК вперёд, мусор писателя) не входит:
# иначе верх часов возраста ушёл бы туда, и следующий такт удалил бы всё.
_SEED_ROW = '"pos" > 0 AND "ts" > 0 AND "ts" <= :w_open'
_HAS_SEED_ROWS = f'SELECT 1 FROM "{_TABLE}" WHERE {_SEED_ROW} LIMIT 1'  # nosec B608
# Посев одним оператором: бегущий максимум ts по pos (строки с негодным ts не входят вовсе — их время
# не доказано), точка на сутки бегущего максимума (наибольший максимум, наибольший pos); mono — NULL.
_AGE_SEED = (
    f'INSERT INTO "{_AGE_TABLE}" ("age", "pos", "wall", "mono") '  # nosec B608
    'SELECT MAX(r."run"), MAX(r."pos"), MAX(r."run"), NULL '
    f'FROM (SELECT "pos", MAX("ts") OVER (ORDER BY "pos") AS "run" FROM "{_TABLE}" WHERE {_SEED_ROW}) AS r '
    f'WHERE NOT EXISTS (SELECT 1 FROM "{_AGE_TABLE}") '
    'GROUP BY CAST(r."run" / 86400 AS INTEGER)'
)
_AGE_TOP = f'SELECT "age", "wall", "mono" FROM "{_AGE_TABLE}" ORDER BY "age" DESC LIMIT 1'  # nosec B608
# Первый оператор подъёма — изменяющий: сравнение с верхом идёт под замком записи, сосед не впишется между.
# В2 (вердикт CTO): ``age`` ниже верха — не пишется ничего (ни точки, ни ``pos``/``wall``/``mono`` верхней):
# отставший вызов не подменяет верхней точке показание часов. Равен верху — заменяются ``pos``, ``wall``, ``mono``.
# Условие в ``WHERE`` заодно развязывает UPSERT после SELECT в SQLite.
_AGE_ADVANCE = (
    f'INSERT INTO "{_AGE_TABLE}" ("age", "pos", "wall", "mono") '  # nosec B608
    'SELECT :age, (SELECT CAST("value" AS INTEGER) FROM "journal_meta" WHERE "key" = \'pos\'), :wall, :mono '
    f'WHERE :age >= COALESCE((SELECT MAX("age") FROM "{_AGE_TABLE}"), :age) '
    'ON CONFLICT ("age") DO UPDATE SET "pos" = excluded."pos", "wall" = excluded."wall", "mono" = excluded."mono"'
)
_AGE_MAX = f'SELECT MAX("age") FROM "{_AGE_TABLE}"'  # nosec B608
_AGE_THIN = (
    f'DELETE FROM "{_AGE_TABLE}" WHERE "age" < :edge AND "age" NOT IN '  # nosec B608
    f'(SELECT MAX("age") FROM "{_AGE_TABLE}" WHERE "age" < :edge GROUP BY CAST("age" / 86400 AS INTEGER))'
)
_AGE_UPTO = f'SELECT MAX("pos") FROM "{_AGE_TABLE}" WHERE "age" <= :before'  # nosec B608
#: Точки старше недели от верха прореживаются до одной на сутки.
AGE_THIN_AFTER_SEC = 604_800.0
_DAY_SEC = 86_400

# Уборка кусками (1.5i, ``contract/retention.md`` «Уборка кусками»): строк в куске; пауза после куска и после шага
# возврата страниц — вне транзакции и вне замка экземпляра (``RLock`` не FIFO: без паузы уборка взяла бы его снова
# раньше ждущего писателя); страниц в шаге возврата.
PURGE_CHUNK_ROWS = 2000
PURGE_CHUNK_PAUSE_SEC = 0.025
RECLAIM_CHUNK_PAGES = 256
_CHUNK_TOP = f'SELECT MAX("pos") FROM (SELECT "pos" FROM "{_TABLE}" WHERE {{where}} ORDER BY "pos" LIMIT :chunk)'  # nosec B608
_CHUNK_DELETE = (
    f'DELETE FROM "{_TABLE}" WHERE rowid IN '  # nosec B608 — rowid: только SQLite (Д13)
    f'(SELECT rowid FROM "{_TABLE}" WHERE {{where}} ORDER BY "pos" LIMIT :chunk)'
)

#: Срок записи ``sync`` по умолчанию, с (1.5i): 2 × наибольший вердикт замера 1.6 (992 мс), вверх до целой секунды.
DEFAULT_SYNC_BUSY_TIMEOUT_SEC = 2.0
# Отметка прохода уборки (1.5i, порт ``ISweepStamp``).
_STAMP_KEY = "sweep_stamp"


def _insert_sql(columns: List[str], *, with_pos: bool) -> str:
    names = [*columns, "pos"] if with_pos else list(columns)
    cols = ", ".join(f'"{name}"' for name in names)
    marks = ", ".join(f":{name}" for name in names)
    return f'INSERT INTO "{_TABLE}" ({cols}) VALUES ({marks})'  # nosec B608 — колонки из схемы, значения bind


def _failure(action: str, exc: BaseException, *, removed: int = 0) -> StorageFailure:
    """Отказ хранилища: только имя класса — в ``str(exc)`` SQLAlchemy лежат SQL и параметры.

    Причина и код (1.5e) — от отказа драйвера (``orig`` у SQLAlchemy): его класс и ``sqlite_errorname``.
    ``removed`` (1.5i) — строки, которые уборка удалила до отказа (записанные куски).
    """
    orig = getattr(exc, "orig", None)
    origin = exc if orig is None else orig
    return StorageFailure(
        f"DocumentStore.{action}: отказ хранилища ({type(exc).__name__})",
        action=action,
        failure_cause=type(origin).__name__,
        failure_code=getattr(origin, "sqlite_errorname", None) or getattr(origin, "sqlstate", None) or "",
        removed=removed,
    )


def _stamp_lets(raw: Any, rev: str, min_age: float, moment: float) -> bool:
    """Отметка прохода пускает: её нет или она не читается, чужая ревизия, часы назад (перезагрузка), срок вышел."""
    try:
        stamp = json.loads(raw)
        mono = float(stamp["mono"])
        owner = stamp["rev"]
    except (TypeError, ValueError, KeyError, IndexError, OverflowError):  # OverflowError: целое mono за пределами float
        return True
    if not math.isfinite(mono):
        return True
    return owner != rev or moment < mono or moment - mono >= min_age


def _closed_failure(action: str, message: str) -> StorageFailure:
    return StorageFailure(message, action=action, failure_cause="StoreClosed")


def _is_locked(exc: BaseException) -> bool:
    """Отказ — «database is locked» драйвера (SQLAlchemy кладёт его в ``orig``)."""
    orig = getattr(exc, "orig", exc)
    return isinstance(orig, sqlite3.OperationalError) and "database is locked" in str(orig)


def _purge_age(value: Any) -> Optional[float]:
    """``older_than_ts`` как в памяти: NaN — условия нет, число вне float — ``inf`` своего знака."""
    if value is None:
        return None
    try:
        age = float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf
    return None if math.isnan(age) else age


def _keep(keep_last: Any) -> Optional[int]:
    """Потолок уборки: ``None`` — без потолка; иначе в ``[0, int64]``."""
    return None if keep_last is None else max(0, min(int(keep_last), _INT64_MAX))


def _utf8_ok(value: str) -> bool:
    """pysqlite кодирует UTF-8 строго: одиночный суррогат — ``UnicodeEncodeError`` на привязке."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _sql_value_ok(value: Any) -> bool:
    """Значение помещается в SQLite: целое — в int64, строка — без одиночных суррогатов."""
    if isinstance(value, bool) or value is None:
        return True
    if isinstance(value, int):
        return _INT64_MIN <= value <= _INT64_MAX
    if isinstance(value, str):
        return _utf8_ok(value)
    return True


def _check_sql_values(plan: ReadPlan) -> None:
    """Запрос, который память приняла бы, а SQLite не вместит, → ``bad_query`` (поправки 48, 51)."""
    values: List[Any] = [plan.journal, plan.since, plan.until]
    for _, op, value in plan.where:
        values.extend(value if op == "in" else (value,))
    if not all(_sql_value_ok(value) for value in values):
        raise BadQuery(ERROR_BAD_QUERY, "значение запроса вне int64 или строка с одиночным суррогатом")
    if plan.cursor_pos is not None:
        cursor = [plan.cursor_pos, *(plan.cursor_key or [])]
        if not all(_sql_value_ok(value) for value in cursor):
            raise BadQuery(ERROR_BAD_QUERY, "курсор 'after' вне int64 или с одиночным суррогатом")


def _sql_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Строка ``stored_row`` → колонки таблицы. Не вмещается в SQLite → ``ValueError``."""
    out: Dict[str, Any] = {
        "doc_id": uuid.uuid4().hex,
        "kind": row["journal"],
        "ts": row["ts"],
        "source": row["source"],
        "summary": row["summary"],
        "payload_json": row["data"],
    }
    for name in _ENVELOPE_COLUMNS:
        out[name] = row[name]
    out["grp"] = row["group"]
    out["author_verified"] = int(row["author_verified"])
    for name, value in out.items():
        if not _sql_value_ok(value):
            raise ValueError(f"write_batch: колонка {name!r} — целое вне int64 или строка с одиночным суррогатом")
    return out


class DocumentStore:
    """Долговечное хранилище документов со сроком хранения ПО ВРЕМЕНИ и хранилище журнала.

    Реализует ``IDocumentStore`` (и тем самым ``IDocumentSink``) — см.
    :mod:`Services.documents.interfaces`, там же контракт Pre/Post и обоснование границ —
    и порт ``Services.journal.interfaces.IJournalStorage`` (задача 1.4).
    """

    durable_commit = False

    def __init__(
        self,
        adapter: ISyncEngineAdapter,
        retention_sec: Optional[Dict[str, float]] = None,
        *,
        clock: Callable[[], float] = time.time,
        dialect: str = "sqlite",
        sync_busy_timeout_sec: float = DEFAULT_SYNC_BUSY_TIMEOUT_SEC,
    ) -> None:
        """
        Args:
            sync_busy_timeout_sec: действующий срок записи ``sync`` (порт ``ISyncWait``, 1.5i); проверку ключа
                и потолок ``busy_timeout_sec`` делает фабрика (``wiring``).
            adapter: синхронный адаптер движка БД.
            retention_sec: срок хранения per-kind в секундах. Род, которого здесь нет,
                НЕ удаляется никогда — молчание конфига не является разрешением потерять
                документ о качестве. ``None`` → не удаляется ничего.
            clock: источник времени. Зависимость, а не глобальный вызов: иначе тест
                смог бы задать время только патчем модуля ``time``, то есть для всего
                процесса.
            dialect: диалект для DDL.

        Raises:
            RuntimeError: миграция таблицы журнала не удалась (текст — только имя класса отказа).
        """
        self._adapter = adapter
        self._retention = dict(retention_sec or {})
        self._now = clock
        self._dialect = dialect
        # Сериализация записи: sqlite-соединение не потокобезопасно при общем
        # использовании, а писателей у плоскости минимум два (аудит из потока команд
        # и вердикты с линии).
        self._lock = threading.RLock()
        #: Отказы записи. Терять документ можно (сбой БД не должен ронять линию),
        #: молчать о потере — нельзя.
        self.dropped = 0
        #: Сколько страниц ретеншен вернул ОС за жизнь стора. Без этого числа
        #: «файл уменьшился» пришлось бы доказывать размером файла, а он меняется
        #: и от записи соседа (3.1).
        self.pages_reclaimed = 0
        #: Отказы возврата страниц. Уборка не удалась — документы всё равно удалены,
        #: и это не повод ронять такт heartbeat; но и не повод молчать.
        self.reclaim_failed = 0
        self._closed = False
        self._epoch = ""
        #: Срок записи ``sync``, с (порт ``ISyncWait``): его берёт журнал как ``W`` на весь вызов.
        self.sync_busy_timeout_sec = float(sync_busy_timeout_sec)

        self._ensure_schema(dialect)
        # Базовая миграция журнала только для SQLite. Двойники без ``connection``
        # (``test_store_auto_vacuum.py``) и прочие диалекты (Д13) живут как до 1.4.
        self._journal = dialect == "sqlite" and callable(getattr(adapter, "connection", None))
        if self._journal:
            self._ensure_journal_schema()

    def _ensure_schema(self, dialect: str) -> None:
        """Создать таблицу и индексы, если их нет (idempotent)."""
        from Services.sql.adapters.schema_mapper import SchemaBaseMapper

        for stmt in DDLBuilder(SchemaBaseMapper()).build_create_table(DocumentRow, dialect=dialect):
            self._adapter.execute(stmt)

    # ------------------------------------------------------------------
    # Схема журнала (задача 1.4): колонки → journal_meta → индексы → нумерация
    # ------------------------------------------------------------------

    def _ensure_journal_schema(self) -> None:
        """Довести таблицу до схемы журнала. Только добавляет: файл вердиктов живёт годами.

        Колонки добавляются по одной. Отказ ``ADD COLUMN`` — повторный осмотр НОВЫМ инспектором
        (старый кэширует колонки): колонка есть — её добавил сосед, дальше; нет — отказ.
        Индексы — только после всех колонок.

        Пишущий оператор шага отказал «database is locked» (сосед держит замок дольше
        ``busy_timeout``) — шаг повторяется с нового осмотра, пока с начала открытия не прошло
        ``max(SCHEMA_WAIT_SEC, busy_timeout)``; последняя попытка может добавить ещё один
        ``busy_timeout``. Прочие отказы — исключением сразу (поправка 56).
        """
        started = time.monotonic()
        limit = None
        while True:
            try:
                self._schema_step()
                return
            except Exception as exc:  # noqa: BLE001 — наружу только имя класса
                if limit is None:
                    limit = max(SCHEMA_WAIT_SEC, self._busy_timeout_sec())
                if not _is_locked(exc) or time.monotonic() - started >= limit:
                    raise _failure("open", exc) from None
                time.sleep(_SCHEMA_RETRY_PAUSE_SEC)

    def _schema_step(self) -> None:
        """Один шаг схемы с нового осмотра: осмотр только чтением, пишется лишь недостающее.

        Полная схема — ни одного пишущего оператора: открытие не берёт замок записи, и чужой
        ``BEGIN IMMEDIATE`` ему не мешает (поправка 56).
        """
        with self._adapter.connection() as conn:
            inspector = sqlalchemy.inspect(conn)
            present = {column["name"] for column in inspector.get_columns(_TABLE)}
            has_meta = inspector.has_table("journal_meta")
            has_age = inspector.has_table(_AGE_TABLE)
            indexes = {row[1] for row in conn.exec_driver_sql(f'PRAGMA index_list("{_TABLE}")')}
            keys = set(conn.execute(text(_META_KEYS)).scalars()) if has_meta else set()
        for name, kind, default in JOURNAL_COLUMNS:
            if name in present:
                continue
            ddl = f'ALTER TABLE "{_TABLE}" ADD COLUMN {journal_column_ddl(name, kind, default, self._dialect)}'
            try:
                with self._adapter.connection() as conn:
                    conn.execute(text(ddl))
            except Exception:  # noqa: BLE001 — гонка открытия различается осмотром, не текстом отказа
                if name not in self._column_names():
                    raise
        if not has_meta:
            with self._adapter.connection() as conn:
                conn.execute(text(_META_DDL))
        missing = [(key, value) for key, value in (("epoch", uuid.uuid4().hex), ("pos", "0")) if key not in keys]
        if missing:
            with self._adapter.connection() as conn:
                # Эпоха — из таблицы после вставки: у соседа могла быть своя.
                for key, value in missing:
                    conn.execute(text(_META_SEED), {"key": key, "value": value})
        for index, columns in JOURNAL_INDEXES:
            if index not in indexes:
                cols = ", ".join(f'"{column}"' for column in columns)
                with self._adapter.connection() as conn:
                    conn.execute(text(f'CREATE INDEX IF NOT EXISTS "{index}" ON "{_TABLE}" ({cols})'))
        if _UNNUMBERED_INDEX not in indexes:
            with self._adapter.connection() as conn:
                conn.execute(text(_UNNUMBERED_DDL))
        with self._adapter.connection() as conn:
            unnumbered = conn.execute(text(_HAS_UNNUMBERED)).first() is not None
        if unnumbered:
            with self._adapter.connection() as conn:
                # Первый оператор — изменяющий: замок записи до чтения счётчика.
                renumbered = conn.execute(text(_RENUMBER)).rowcount
                if renumbered:
                    conn.execute(text(_POS_BUMP), {"n": renumbered})
        self._ensure_age_table(has_age)
        with self._adapter.connection() as conn:
            self._epoch = str(conn.execute(text(_META_READ), {"key": "epoch"}).scalar_one())

    def _ensure_age_table(self, has_age: bool) -> None:
        """Часы возраста (1.5f): таблицы нет — создать; пуста и есть годные строки — посев (после нумерации ``pos``).

        Осмотр — чтением; пишущий оператор только при недостающем. Посев защищён ``NOT EXISTS``: открытие
        соседом в ту же секунду точек не удваивает.
        """
        if not has_age:
            with self._adapter.connection() as conn:
                conn.execute(text(_AGE_DDL))
        bound = {"w_open": time.time()}  # В1: один отсчёт на шаг схемы, тот же в проверке и в посеве
        with self._adapter.connection() as conn:
            empty = bool(conn.execute(text(_AGE_EMPTY)).scalar())
            seedable = empty and conn.execute(text(_HAS_SEED_ROWS), bound).first() is not None
        if seedable:
            with self._adapter.connection() as conn:
                conn.execute(text(_AGE_SEED), bound)

    def _busy_timeout_sec(self) -> float:
        """``busy_timeout`` соединения (его ставит фабрика); не прочесть — 0."""
        try:
            with self._adapter.connection() as conn:
                return float(conn.exec_driver_sql("PRAGMA busy_timeout").scalar() or 0) / 1000.0
        except Exception:  # noqa: BLE001 — предел ожидания тогда SCHEMA_WAIT_SEC
            return 0.0

    def _column_names(self) -> set:
        with self._adapter.connection() as conn:
            return {column["name"] for column in sqlalchemy.inspect(conn).get_columns(_TABLE)}

    def _require_port(self) -> None:
        if not self._journal:
            raise StorageFailure(
                "DocumentStore: порт журнала требует SQLite-адаптер с connection(); "
                "здесь — плоскость документов до 1.4",
                action="port",
                failure_cause="NoPort",
            )

    @contextmanager
    def _port_connection(self) -> Iterator[Any]:
        """Соединение для чтения, политики и уборки; после ``close`` адаптер поднимается заново."""
        if self._closed:
            with self._lock:  # подъём адаптера после close — не из двух потоков сразу
                self._adapter.setup()  # type: ignore[attr-defined]
        with self._adapter.connection() as conn:  # type: ignore[attr-defined]
            yield conn

    def _insert_rows(self, rows: List[Dict[str, Any]], *, deadline: Optional[float] = None) -> None:
        """Вставить строки одной транзакцией; ``pos`` — из счётчика, по порядку входа.

        Первый оператор — ``UPDATE`` счётчика: он берёт замок записи, и сосед не прочтёт то же
        значение. Без порта журнала (двойники, прочие диалекты) — вставка шести колонок, как до 1.4.

        ``deadline`` (1.5i, ``write_batch_sync``; по ``time.monotonic``): замок экземпляра — с остатком срока, не
        взят → ``StorageFailure`` ``ProcessLockTimeout``; первый оператор соединения вызова — ``PRAGMA busy_timeout``
        на остаток (мс, не меньше 1). ``busy_timeout`` живёт в соединении, а соединение у каждого вызова своё
        (``NullPool``): следующий вызов снова получает ``busy_timeout`` фабрики.
        """
        columns = list(rows[0])
        if not self._journal:
            with self._lock:
                for row in rows:
                    self._adapter.execute(_insert_sql(columns, with_pos=False), row)
            return
        insert = _insert_sql(columns, with_pos=True)
        if deadline is None:
            with self._lock, self._adapter.connection() as conn:  # type: ignore[attr-defined]
                self._insert_numbered(conn, insert, rows)
            return
        if not self._lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise StorageFailure(
                "DocumentStore.write_batch_sync: замок экземпляра не взят за срок sync",
                action="write_batch",
                failure_cause="ProcessLockTimeout",
            )
        try:
            with self._adapter.connection() as conn:  # type: ignore[attr-defined]
                rest_ms = max(1, int((deadline - time.monotonic()) * 1000))
                conn.exec_driver_sql(f"PRAGMA busy_timeout = {rest_ms}").close()  # целое, не привязка: PRAGMA
                self._insert_numbered(conn, insert, rows)
        finally:
            self._lock.release()

    @staticmethod
    def _insert_numbered(conn: Any, insert: str, rows: List[Dict[str, Any]]) -> None:
        """Счётчик ``pos`` (первый оператор — изменяющий), его чтение, вставка с номерами."""
        conn.execute(text(_POS_BUMP), {"n": len(rows)})
        top = int(conn.execute(text(_META_READ), {"key": "pos"}).scalar_one())
        first = top - len(rows) + 1
        conn.execute(text(insert), [{**row, "pos": first + i} for i, row in enumerate(rows)])

    # ------------------------------------------------------------------
    # IDocumentSink
    # ------------------------------------------------------------------

    def append(self, document: Dict[str, Any]) -> bool:
        """Записать документ. См. контракт в ``interfaces.IDocumentSink.append``."""
        try:
            kind = document["kind"]
            ts = document["ts"]
        except (KeyError, TypeError):
            self.dropped += 1
            return False
        if not isinstance(kind, str) or not kind or self._closed:
            self.dropped += 1
            return False

        try:
            row = to_document_row({**document, "kind": kind, "ts": float(ts)}, doc_id=uuid.uuid4().hex)
        except (TypeError, ValueError):
            self.dropped += 1
            return False

        try:
            self._insert_rows([{name: getattr(row, name) for name in _OLD_COLUMNS}])
            return True
        except Exception:  # noqa: BLE001 — сбой хранилища не имеет права уронить писателя
            # Исключение наружу не выходит по контракту: append зовётся из пути смены
            # конфигурации и с линии. Потеря названа счётчиком, а не молчанием.
            self.dropped += 1
            return False

    # ------------------------------------------------------------------
    # IDocumentStore
    # ------------------------------------------------------------------

    def query(
        self,
        kind: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Страница документов, свежие первыми. Контракт — в ``interfaces``."""
        if limit <= 0:
            raise ValueError("limit обязан быть > 0")
        if offset < 0:
            raise ValueError("offset обязан быть >= 0")

        clauses: List[str] = []
        params: Dict[str, Any] = {}
        if kind is not None:
            clauses.append('"kind" = :kind')
            params["kind"] = kind
        if since is not None:
            clauses.append('"ts" >= :since')
            params["since"] = float(since)
        if until is not None:
            clauses.append('"ts" <= :until')
            params["until"] = float(until)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params["limit"] = int(limit)
        params["offset"] = int(offset)
        # Шесть старых колонок, не ``*``: колонки конверта журнала наверх не выходят (поправка 48).
        cols = ", ".join(f'"{name}"' for name in _OLD_COLUMNS)
        sql = f'SELECT {cols} FROM "{_TABLE}"{where} ORDER BY "ts" DESC LIMIT :limit OFFSET :offset'  # nosec B608

        with self._lock:
            rows = self._adapter.query(sql, params)
        return [from_document_row(DocumentRow.model_validate(r)) for r in rows]

    def purge_expired(self, now: Optional[float] = None) -> int:
        """Удалить документы с истёкшим сроком. Контракт — в ``interfaces``."""
        moment = self._now() if now is None else float(now)
        removed = 0
        with self._lock:
            for kind, ttl in self._retention.items():
                if ttl is None or ttl <= 0:
                    # Срок 0/отрицательный трактуем как «не задан», а не «удалить всё»:
                    # опечатка в конфиге не должна стирать документы о качестве.
                    continue
                sql = f'DELETE FROM "{_TABLE}" WHERE "kind" = :kind AND "ts" < :cutoff'  # nosec B608
                removed += int(self._adapter.execute(sql, {"kind": kind, "cutoff": moment - float(ttl)}) or 0)
        if removed:
            self._reclaim_free_pages()
        return removed

    def _reclaim_free_pages(self, was_closed: Optional[bool] = None) -> None:
        """Отдать ОС страницы, освободившиеся после удаления документов.

        **Почему это часть ретеншена, а не отдельная забота.** ``DELETE`` в SQLite не
        уменьшает файл: страницы уходят во freelist и ждут новых строк. Ретеншен, который
        удаляет документы и не возвращает байты, выполняет свою букву и не выполняет
        смысла — «приёмник не пухнет». Замер (2026-08-11): 20 000 строк, удалено 95 % —
        файл 8.71 МиБ до возврата страниц и 0.44 МиБ после.

        Вне ``self._lock``: работа идёт на своём соединении, наш замок сериализует только
        наши записи, а держать его на время уборки значило бы блокировать писателей линии
        дольше, чем это делает сам SQLite.

        Отсутствие способности у адаптера — не отказ: PostgreSQL/MySQL сами управляют
        своим хозяйством, и звать их нечем. Проверка та же, что у :meth:`close` с
        ``dispose``.

        **Шагами (1.5i).** По ``RECLAIM_CHUNK_PAGES`` страниц за шаг, каждый — свой оператор со своим замком записи
        файла, между шагами — пауза ``PURGE_CHUNK_PAUSE_SEC``: возврат 10 000 страниц одним оператором держал
        файл 1,2 с. Цикл кончается: шаг вернул меньше просимого (свободных страниц не осталось; 0 — нет
        продвижения); отказ (``reclaim_failed`` +1); хранилище закрыли после начала (``was_closed`` — состояние на
        входе в уборку; ``None`` — на входе сюда).
        """
        if self._dialect != "sqlite":
            return
        reclaim = getattr(self._adapter, "incremental_vacuum", None)
        if not callable(reclaim):
            return
        if was_closed is None:
            was_closed = self._closed
        while not (self._closed and not was_closed):
            try:
                got = int(reclaim(RECLAIM_CHUNK_PAGES))
            except Exception:  # noqa: BLE001 — документы уже удалены; такт уборки ронять нельзя
                self.reclaim_failed += 1
                return
            if got > 0:
                self.pages_reclaimed += got
            if got < RECLAIM_CHUNK_PAGES:
                return
            time.sleep(PURGE_CHUNK_PAUSE_SEC)

    def close(self) -> None:
        """Освободить движок БД (graceful teardown процесса).

        Симметрия с ``ObservabilityStore.close`` не косметическая: на Windows
        неотпущенный файл БД не даёт удалить каталог, и тест, забывший закрыть стор,
        падает не там, где ошибся, а в уборке ``tmp_path``.

        Порт журнала: дальше ``write_batch``, ``set_policy`` и старый ``append`` отказывают;
        ``read``, ``policy`` и ``purge`` работают, поднимая адаптер заново. Повтор — не ошибка.
        """
        self._closed = True
        dispose = getattr(self._adapter, "dispose", None)
        if callable(dispose):
            dispose()

    def count(self, kind: Optional[str] = None) -> int:
        """Число документов (опц. по роду) — для проб и вкладки."""
        where = ' WHERE "kind" = :kind' if kind is not None else ""
        params = {"kind": kind} if kind is not None else {}
        sql = f'SELECT COUNT(*) AS cnt FROM "{_TABLE}"{where}'  # nosec B608
        with self._lock:
            rows = self._adapter.query(sql, params)
        return int(rows[0].get("cnt", 0)) if rows else 0

    # ------------------------------------------------------------------
    # IJournalStorage (задача 1.4)
    # ------------------------------------------------------------------

    def write_batch(self, records: List[Dict[str, Any]]) -> int:
        """Всё или ничего: пачка проверяется до первого оператора, вставка — одной транзакцией.

        Поле не своего типа, целое вне int64, одиночный суррогат в строке или в ``data`` →
        ``ValueError``, пачка не записана. Отказ БД → ``RuntimeError`` с именем класса отказа.
        """
        self._require_port()
        rows = [_sql_row(stored_row(record)) for record in list(records)]
        if self._closed:
            raise _closed_failure("write_batch", "DocumentStore закрыто: запись не принимается")
        if not rows:
            return 0
        try:
            self._insert_rows(rows)
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("write_batch", exc) from None
        return len(rows)

    def write_batch_sync(self, records: List[Dict[str, Any]], wait_sec: float, /) -> int:
        """``write_batch`` со сроком ``wait_sec`` на весь вызов (порт ``ISyncWait``, 1.5i).

        Срок — от входа в вызов: замок экземпляра ждётся не дольше остатка, ``busy_timeout`` соединения вызова —
        остаток. Замок не взят → ``StorageFailure`` ``ProcessLockTimeout``, пачка не записана; чужой замок файла
        дольше остатка → ``StorageFailure`` ``OperationalError``/``SQLITE_BUSY``. Прочее — как ``write_batch``.
        """
        started = time.monotonic()
        self._require_port()
        wait = float(wait_sec)
        if not math.isfinite(wait):
            raise ValueError("write_batch_sync: wait_sec — конечное число")
        rows = [_sql_row(stored_row(record)) for record in list(records)]
        if self._closed:
            raise _closed_failure("write_batch", "DocumentStore закрыто: запись не принимается")
        if not rows:
            return 0
        try:
            self._insert_rows(rows, deadline=started + wait)
        except StorageFailure:
            raise
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("write_batch", exc) from None
        return len(rows)

    def claim_pass(self, rev: str, min_age_sec: float, now: Callable[[], float], /) -> bool:
        """Взять проход уборки (порт ``ISweepStamp``, 1.5i): одна транзакция под замком экземпляра.

        Посев ключа ``sweep_stamp`` — первый оператор, изменяющий (замок записи файла), затем ``m = now()``, затем
        чтение отметки: так ``m`` и отметка соседа упорядочены замком, и из процессов, пришедших разом, проход
        берёт один. Правила — ``ISweepStamp.claim_pass``. ``now()`` вернул не конечное число → ``ValueError``,
        транзакция откатана.
        """
        self._require_port()
        if not isinstance(rev, str) or not rev:
            raise ValueError("claim_pass: rev — непустая строка")
        min_age = float(min_age_sec)
        if not math.isfinite(min_age) or min_age < 0:
            raise ValueError("claim_pass: min_age_sec — конечное число не меньше 0")
        if self._closed:
            raise _closed_failure("claim_pass", "DocumentStore закрыто: отметка прохода не берётся")
        try:
            with self._lock, self._adapter.connection() as conn:  # type: ignore[attr-defined]
                conn.execute(text(_META_SEED), {"key": _STAMP_KEY, "value": ""})
                if self._dialect == "postgresql":
                    conn.execute(text(_META_READ + " FOR UPDATE"), {"key": _STAMP_KEY})
                moment = float(now())
                if not math.isfinite(moment):
                    raise ValueError("claim_pass: now() вернул не конечное число")
                raw = conn.execute(text(_META_READ), {"key": _STAMP_KEY}).scalar()
                if not _stamp_lets(raw, rev, min_age, moment):
                    return False
                stamp = json.dumps({"rev": rev, "mono": moment, "wall": time.time()})
                conn.execute(text(_META_SET), {"key": _STAMP_KEY, "value": stamp})
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("claim_pass", exc) from None
        return True

    def read(self, q: Dict[str, Any]) -> Dict[str, Any]:
        """Страница по запросу v1: сначала строки, затем отметка уборки (отдельные чтения)."""
        self._require_port()
        after = q.get("after") if isinstance(q, dict) else None
        echo = after if isinstance(after, str) else ""
        try:
            plan = plan_read(q, self._epoch)
            _check_sql_values(plan)
        except BadQuery as bad:
            return page([], echo, False, False, {"code": bad.code, "detail": bad.detail})
        sql, params = _select(plan, postgres=self._dialect == "postgresql")
        try:
            with self._port_connection() as conn:  # без замка экземпляра: запись не ждёт чтения
                rows = conn.execute(text(sql), params).mappings().all()
                purged = conn.execute(text(_META_READ), {"key": f"purged:{plan.journal}"}).scalar()
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("read", exc) from None
        has_more = len(rows) > plan.limit
        out = [self._export(row, plan.fields) for row in rows[: plan.limit]]
        mark = int(purged) if purged is not None else 0
        lost = plan.foreign_epoch or (plan.pos_asc and plan.cursor_pos is not None and plan.cursor_pos < mark)
        next_cursor = out[-1]["cursor"] if out else echo
        return page(out, next_cursor, has_more, lost, None)

    def _export(self, row: Any, fields: List[str]) -> Dict[str, Any]:
        """Запись конверта из строки: поля — из колонок, ``data`` — разобранный ``payload_json``."""
        record: Dict[str, Any] = {}
        for name in ENVELOPE_V1_FIELDS:
            record[name] = payload_dict(row["payload_json"]) if name == "data" else row[name]
        record["author_verified"] = bool(record["author_verified"])
        record["pos"] = row["pos"]
        record["cursor"] = export_cursor(self._epoch, record, fields)
        return record

    def capabilities(self) -> Dict[str, Any]:
        self._require_port()
        return {
            "shared": True,
            "durable": True,
            "filter": list(FILTER_KINDS),
            "filter_ops": list(FILTER_OPS),
            "sort": list(SORT_KINDS),
            "text": False,
            "data_filter": False,
            "count": False,
            "cap": True,
            "retention": True,
        }

    def purge(
        self,
        journal: str,
        *,
        older_than_ts: Optional[float] = None,
        keep_last: Optional[int] = None,
    ) -> int:
        """Удалить ``ts < older_than_ts``, затем сверх ``keep_last`` самые старые по ``pos``.

        Первый оператор — вставка отметки ``purged:<журнал>`` (замок записи); отметка не убывает.
        """
        self._require_port()
        older = _purge_age(older_than_ts)
        keep = _keep(keep_last)
        if older is None and keep is None:
            return 0
        aged = None if older is None else ('"ts" < :older', '"ts" >= :older', {"older": older})
        return self._purge_rows("purge", journal, lambda conn: aged, keep)

    def _purge_rows(
        self, action: str, journal: str, aged_of: Callable[[Any], Optional[tuple]], keep: Optional[int]
    ) -> int:
        """Уборка кусками (1.5i): порог срока, порог потолка, затем куски по ``PURGE_CHUNK_ROWS``.

        Порог срока — ``aged_of(conn)`` в первой транзакции после изменяющего первого оператора (посев отметки):
        ``(удаляемые, выжившие, параметры)`` условия срока или ``None``. Порог потолка — ``pos``
        (``keep`` + 1)-й новейшей из выживших срока, чтением вне транзакции записи: новые строки приходят только
        выше. Каждый кусок — своя транзакция под замком экземпляра: посев отметки ``purged:<журнал>`` первым
        оператором, ``MAX(pos)`` куска, удаление, отметка вверх. Кусок меньше полного — конец. После куска, который
        удалил строки, — пауза ``PURGE_CHUNK_PAUSE_SEC`` вне замка.

        Хранилище закрыли после начала вызова → выход с суммой записанных кусков, без возврата страниц. Кусок
        отказал → ``StorageFailure`` с ``removed`` = сумма записанных кусков (они остаются удалёнными, отметка
        поднята по ним); возврата страниц нет — свободные вернёт следующая уборка.
        """
        mark_key = f"purged:{journal}"
        was_closed = self._closed  # закрытое до вызова чистится как раньше: адаптер поднимается заново
        params: Dict[str, Any] = {"journal": journal, "chunk": PURGE_CHUNK_ROWS}
        chosen: List[str] = []
        try:
            with self._lock, self._port_connection() as conn:
                conn.execute(text(_META_SEED), {"key": mark_key, "value": "0"})
                aged = aged_of(conn)
            if aged is None and keep is None:
                return 0
            if aged is not None:
                chosen.append(aged[0])
                params.update(aged[2])
            if keep is not None:
                cap = self._ceiling_pos(journal, aged, keep)
                if cap is not None:
                    chosen.append('"pos" <= :cap')
                    params["cap"] = cap
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure(action, exc) from None
        if not chosen:
            return 0
        where = f'"kind" = :journal AND ({" OR ".join(chosen)})'
        delete = _CHUNK_DELETE
        if self._dialect == "postgresql":
            # Only the internal SQL template is composed here. All values are bound via params.
            delete = (
                "WITH removed AS ("  # nosec B608
                + delete.replace("rowid", "doc_id")
                + " RETURNING pos) SELECT max(pos), count(*) FROM removed"  # nosec B608
            )
        top_sql, delete_sql = text(_CHUNK_TOP.format(where=where)), text(delete.format(where=where))
        removed = 0
        while True:
            try:
                with self._lock:
                    if self._closed and not was_closed:
                        return removed
                    with self._port_connection() as conn:
                        conn.execute(text(_META_SEED), {"key": mark_key, "value": "0"})
                        if self._dialect == "postgresql":
                            conn.execute(text(_META_READ + " FOR UPDATE"), {"key": mark_key})
                            # READ COMMITTED gives successive statements different snapshots.
                            top, count = conn.execute(delete_sql, params).one()
                        else:
                            top = conn.execute(top_sql, params).scalar()
                            count = int(conn.execute(delete_sql, params).rowcount or 0)
                        if top is not None:
                            mark = _MARK_RAISE
                            if self._dialect == "postgresql":
                                mark = (
                                    "UPDATE journal_meta SET value=CAST(:mark AS TEXT) "
                                    "WHERE key=:key AND CAST(value AS BIGINT)<:mark"
                                )
                            conn.execute(text(mark), {"key": mark_key, "mark": int(top)})
            except Exception as exc:  # noqa: BLE001 — наружу только имя класса
                raise _failure(action, exc, removed=removed) from None
            removed += count
            if count:
                time.sleep(PURGE_CHUNK_PAUSE_SEC)  # вне транзакции и вне замка: ждущий писатель входит здесь
            if count < PURGE_CHUNK_ROWS:
                break
        if removed:
            self._reclaim_free_pages(was_closed)
        return removed

    def _ceiling_pos(self, journal: str, aged: Optional[tuple], keep: int) -> Optional[int]:
        """``pos`` (``keep`` + 1)-й новейшей записи журнала из выживших срока; таких нет — ``None``.

        Чтение вне транзакции записи и без замка экземпляра (1.5i): писатели его не ждут.
        """
        params: Dict[str, Any] = {"journal": journal, "keep": keep}
        survivors = '"kind" = :journal'
        if aged is not None:
            survivors += f" AND {aged[1]}"
            params.update(aged[2])
        sql = f'SELECT "pos" FROM "{_TABLE}" WHERE {survivors} ORDER BY "pos" DESC LIMIT 1 OFFSET :keep'  # nosec B608
        with self._port_connection() as conn:
            value = conn.execute(text(sql), params).scalar()
        return None if value is None else int(value)

    # ------------------------------------------------------------------
    # IAgeClock (задача 1.5f, поправка 78)
    # ------------------------------------------------------------------

    def age_clock(self) -> Optional[Dict[str, Any]]:
        """Верхняя точка ``{"age", "wall", "mono"}``; точек нет — ``None``. Работает и после ``close``."""
        self._require_port()
        try:
            with self._port_connection() as conn:
                row = conn.execute(text(_AGE_TOP)).first()
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("age_clock", exc) from None
        if row is None:
            return None
        return {"age": float(row[0]), "wall": float(row[1]), "mono": None if row[2] is None else float(row[2])}

    def advance_age_clock(self, age: float, wall: float, mono: float, /) -> float:
        """Поднять часы одной транзакцией; возврат — верхний ``age`` после неё.

        ``age`` выше верха — новая точка ``(age, счётчик pos, wall, mono)``; равен верху — у верхней заменяются
        ``pos``, ``wall``, ``mono``; ниже — не пишется ничего (В2). Первый оператор — вставка со сравнением внутри
        (замок записи до чтения верха и счётчика): два процесса на одном файле не опустят верх, не впишут точку со
        своим меньшим значением и не подменят верхней точке показание часов.
        """
        self._require_port()
        values = [float(age), float(wall), float(mono)]
        if not all(math.isfinite(value) for value in values):
            raise ValueError("advance_age_clock: age, wall, mono — конечные числа")
        params = {"age": values[0], "wall": values[1], "mono": values[2]}
        try:
            with self._lock, self._port_connection() as conn:
                advance = _AGE_ADVANCE
                if self._dialect == "postgresql":
                    conn.execute(text(_META_READ + " FOR UPDATE"), {"key": "pos"})
                    advance = _AGE_ADVANCE.replace("AS INTEGER", "AS BIGINT")
                conn.execute(text(advance), params)
                top = float(conn.execute(text(_AGE_MAX)).scalar_one())
                conn.execute(text(_AGE_THIN), {"edge": top - AGE_THIN_AFTER_SEC})
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("advance_age_clock", exc) from None
        return top

    def purge_aged(self, journal: str, *, before_age: Optional[float], keep_last: Optional[int]) -> int:
        """Удалить ``pos ≤ upto`` (``upto`` — наибольший ``pos`` точек с ``age ≤ before_age``), затем сверх потолка.

        ``ts`` записей не читается. ``upto`` читается в той же транзакции, после изменяющего первого оператора.
        """
        self._require_port()
        before = _purge_age(before_age)
        keep = _keep(keep_last)
        if before is None and keep is None:
            return 0

        def aged_of(conn: Any) -> Optional[tuple]:
            if before is None:
                return None
            upto = conn.execute(text(_AGE_UPTO), {"before": before}).scalar()
            if upto is None:
                return None
            return '"pos" <= :upto', '"pos" > :upto', {"upto": int(upto)}

        return self._purge_rows("purge", journal, aged_of, keep)

    def policy(self) -> Dict[str, Any]:
        """Глубокая копия последней политики; без политики — ``{}``. Работает и после ``close``."""
        self._require_port()
        try:
            with self._port_connection() as conn:
                value = conn.execute(text(_META_READ), {"key": "policy"}).scalar()
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("policy", exc) from None
        return json.loads(value) if value is not None else {}

    def set_policy(self, policy: Dict[str, Any], /) -> None:
        """Заменить политику целиком (ключ ``policy`` в ``journal_meta``); отказ — прежняя остаётся."""
        self._require_port()
        if not isinstance(policy, dict):
            raise TypeError(f"DocumentStore.set_policy: политика не dict, а {type(policy).__name__}")
        # ensure_ascii: одиночный суррогат уходит экранированным, а не отказом привязки.
        value = json.dumps(policy, allow_nan=False)
        if self._closed:
            raise _closed_failure("set_policy", "DocumentStore закрыто: политика не принимается")
        try:
            with self._lock, self._adapter.connection() as conn:  # type: ignore[attr-defined]
                conn.execute(text(_META_SET), {"key": "policy", "value": value})
        except Exception as exc:  # noqa: BLE001 — наружу только имя класса
            raise _failure("set_policy", exc) from None


def _select(plan: ReadPlan, *, postgres: bool = False) -> tuple:
    """``SELECT`` страницы: отбор, keyset после ``(key, pos)``, порядок полей и ``pos``, ``LIMIT limit+1``."""
    clauses = ['"kind" = :journal']
    params: Dict[str, Any] = {"journal": plan.journal, "limit": plan.limit + 1}
    for i, (field, op, value) in enumerate(plan.where):
        expr, name = _FIELD_EXPR[field], f"w{i}"
        if postgres and field == "author_verified":
            value = [int(v) for v in value] if op == "in" else int(value)
        if op == "in":
            # psycopg arrays require a single element type. Do not round int64
            # sequence numbers through float when matching a mixed list.
            if postgres and FILTER_KINDS[field] == "num":
                if field in ("ts", "dur_ms"):
                    value = [float(v) for v in value]
                else:
                    value = [int(v) for v in value if -(2**63) <= v < 2**63 and int(v) == v]
            if not value:
                clauses.append("0 = 1")  # пустой список — ничего
                continue
            if postgres:
                clauses.append(f"{expr} = ANY(:{name})")
                params[name] = value
                continue
            # Один параметр на весь список: предел числа параметров SQLite не достигается.
            clauses.append(f'{expr} IN (SELECT "value" FROM json_each(:{name}))')  # nosec B608
            params[name] = json.dumps(value)
        elif op == "prefix":
            if not value:
                continue  # ``""`` — все записи
            # Поддерево по границе точки диапазоном, не ``LIKE``: ``_`` и регистр значения — буквальные;
            # ``/`` — следующий за ``.`` знак, диапазон — ровно строки с приставкой ``p.``.
            clauses.append(f"({expr} = :{name} OR ({expr} >= :{name} || '.' AND {expr} < :{name} || '/'))")
            params[name] = value
        else:
            clauses.append(f"{expr} {_SQL_OPS[op]} :{name}")
            params[name] = value
    if plan.since is not None:
        clauses.append('"ts" >= :since')
        params["since"] = plan.since
    if plan.until is not None:
        clauses.append('"ts" <= :until')
        params["until"] = plan.until
    # Повтор поля в ``order`` (и ``pos`` среди полей) — по первому вхождению: при равенстве первого
    # повтор равен тоже, а цепочка ``OR`` на 400 полей упирается в предел глубины выражения SQLite.
    terms: List[str] = []
    dirs: List[bool] = []
    picks: List[int] = []
    for i, term in enumerate([*plan.fields, "pos"]):
        if term not in terms:
            terms.append(term)
            dirs.append(plan.desc[i])
            picks.append(i)
    if plan.cursor_pos is not None:
        given = [*(plan.cursor_key or []), plan.cursor_pos]
        values = [given[i] for i in picks]
        if postgres:
            values = [int(v) if type(v) is bool else v for v in values]
        alternatives = []
        for i, term in enumerate(terms):
            parts = [f"{_FIELD_EXPR[terms[j]]} = :k{j}" for j in range(i)]
            parts.append(f"{_FIELD_EXPR[term]} {'<' if dirs[i] else '>'} :k{i}")
            alternatives.append("(" + " AND ".join(parts) + ")")
        clauses.append("(" + " OR ".join(alternatives) + ")")
        params.update({f"k{j}": value for j, value in enumerate(values)})
    order = ", ".join(
        f"{_FIELD_EXPR[term]} {'DESC' if down else 'ASC'}" for term, down in zip(terms, dirs, strict=True)
    )
    sql = f'SELECT {_SELECT} FROM "{_TABLE}" WHERE {" AND ".join(clauses)} ORDER BY {order} LIMIT :limit'  # nosec B608
    return sql, params


class GroupedDocumentStore(DocumentStore):
    """The PM owns the writer. Children cannot fall back to a second writer."""

    _writer = None
    _client = None

    def can_confirm(self):
        return self.durable_commit and self._client is not None and self._client.channel.fileno() >= 0

    def start_writer(self):
        if self._writer is not None or self._client is not None or self._closed:
            raise RuntimeError("journal writer already bound or closed")
        self._writer = GroupWriter(self._commit, self._adapter.connection)
        self._client = GroupClient(self._writer.connect())
        return self._writer.connect

    def bind_writer(self, channel):
        if self._client is not None or self._closed:
            raise RuntimeError("journal client already bound or closed")
        self._client = GroupClient(channel)

    def _commit(self, conn, records, deadline):
        rows = [_sql_row(stored_row(record)) for record in records]
        sql = _insert_sql(list(rows[0]), with_pos=True)
        ms = max(1, int(remaining(deadline) * 1000))
        conn.exec_driver_sql(f"PRAGMA busy_timeout = {ms}").close()
        self._insert_numbered(conn, sql, rows)
        # A busy handler can return long after its nominal timeout. Roll
        # back if the deadline expired before beginning the durable commit.
        remaining(deadline)
        conn.commit()
        return len(rows)

    def write_batch_sync(self, records, wait_sec, /):
        if self._closed or self._client is None:
            raise RuntimeError("journal writer unavailable")
        if not records:
            return 0
        return self._client.write(records, time.monotonic() + wait_sec)

    def close(self):
        if self._client is not None:
            self._client.channel.close()
        if self._writer is not None:
            self._writer.close()
        super().close()

    @staticmethod
    def _insert_numbered(conn, insert, rows):
        # Serialize with retention/other SQLite writers before checking a replay.
        # The existing doc_id PK is enough. Never acknowledge changed content.
        conn.execute(text(_POS_BUMP), {"n": 0})
        fresh = _unseen_rows(conn, rows)
        if fresh:
            DocumentStore._insert_numbered(conn, insert, fresh)


def _unseen_rows(conn, rows, *, allow_anonymous=False):
    fresh = {}
    for row in rows:
        if not row["boot"] or not row["process"] or row["seq"] <= 0:
            if allow_anonymous:
                # Direct calls to the storage port can omit the journal envelope.
                fresh[row["doc_id"]] = row
                continue
            raise ValueError("missing journal identity")
        key = [row[k] for k in ("boot", "process", "kind", "seq")]
        doc_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:32]
        row["doc_id"] = doc_id
        previous = fresh.get(doc_id)
        if previous is None:
            previous = (
                conn.execute(text("SELECT * FROM documents WHERE doc_id = :id"), {"id": doc_id})
                .mappings()
                .one_or_none()
            )
        if previous is None:
            fresh[doc_id] = row
        elif any(previous[k] != v for k, v in row.items()):
            raise ValueError("journal identity conflict")
    return list(fresh.values())


class PostgresJournalStore(DocumentStore):
    """Journal v1 on PostgreSQL. All connections use the inspector_journal schema.

    The position row serializes commits so a cursor cannot advance past a
    still-uncommitted lower position. Plain sequences do not provide this.
    """

    durable_commit = True

    def __init__(self, adapter, *, dialect, sync_busy_timeout_sec, schema):
        self._schema = schema
        super().__init__(adapter, dialect=dialect, sync_busy_timeout_sec=sync_busy_timeout_sec)
        self._journal = True

    def _ensure_schema(self, dialect):
        if dialect != "postgresql":
            raise ValueError("PostgreSQL required")
        with self._adapter.connection() as conn:
            # Concurrent CREATE IF NOT EXISTS can still race on catalog rows.
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(617843011, 1)")
            if not conn.execute(text("SELECT to_regnamespace(:name)"), {"name": self._schema}).scalar():
                conn.exec_driver_sql("CREATE SCHEMA " + conn.dialect.identifier_preparer.quote(self._schema))
            if conn.exec_driver_sql("SELECT current_schema()").scalar_one() != self._schema:
                raise RuntimeError("unexpected journal schema")
            existing = conn.exec_driver_sql(
                "SELECT count(*) FROM pg_catalog.pg_class WHERE relnamespace=current_schema()::regnamespace "
                "AND relname IN ('documents','journal_meta','journal_age')"
            ).scalar_one()
            if existing not in (0, 3):
                raise RuntimeError("incomplete postgres journal schema")
            if not existing:
                # DDL on an active journal can invert the writer's pos -> documents lock order.
                self._create_tables(conn, dialect)
                for key, value in (("pos", "0"), ("epoch", uuid.uuid4().hex)):
                    conn.execute(text(_META_SEED), {"key": key, "value": value})
            self._epoch = conn.execute(text(_META_READ), {"key": "epoch"}).scalar_one()
            pos = int(conn.execute(text(_META_READ + " FOR UPDATE"), {"key": "pos"}).scalar_one())
            if not self._epoch or pos < conn.exec_driver_sql("SELECT COALESCE(max(pos),0) FROM documents").scalar_one():
                raise RuntimeError("inconsistent postgres journal cursor")
            self._verify_durability(conn)

    @staticmethod
    def _create_tables(conn, dialect):
        extra = ", ".join(
            journal_column_ddl(name, kind, default, dialect).replace(" TEXT ", ' TEXT COLLATE "C" ')
            for name, kind, default in JOURNAL_COLUMNS
        )
        conn.exec_driver_sql(
            'CREATE TABLE IF NOT EXISTS documents (doc_id TEXT PRIMARY KEY, kind TEXT COLLATE "C" NOT NULL, '
            'ts DOUBLE PRECISION NOT NULL, source TEXT COLLATE "C" NOT NULL, summary TEXT COLLATE "C" NOT NULL, '
            f"payload_json TEXT NOT NULL, {extra}, UNIQUE(pos))"
        )
        for name, columns in JOURNAL_INDEXES:
            names = ", ".join(f'"{c}"' for c in columns)
            conn.exec_driver_sql(f'CREATE INDEX IF NOT EXISTS "{name}" ON documents ({names})')
        conn.exec_driver_sql(_META_DDL)
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS journal_age (age DOUBLE PRECISION PRIMARY KEY, "
            "pos BIGINT NOT NULL, wall DOUBLE PRECISION, mono DOUBLE PRECISION)"
        )

    def _verify_durability(self, conn):
        # IF NOT EXISTS accepts unlogged tables. A later ALTER or reconnect can
        # also invalidate the startup check. Verify while the transaction holds
        # locks on documents and journal_meta, including on an exact replay.
        safe = conn.execute(
            text(
                "SELECT count(*) FROM pg_catalog.pg_class c "
                "WHERE c.relnamespace = current_schema()::regnamespace AND current_schema() = :schema "
                "AND current_setting('fsync') = 'on' AND current_setting('full_page_writes') = 'on' "
                "AND current_setting('synchronous_commit') = 'on' "
                "AND (SELECT value FROM journal_meta WHERE key='epoch') = :epoch "
                "AND c.relname IN ('documents', 'journal_meta', 'journal_age') "
                "AND c.relkind = 'r' AND c.relpersistence = 'p' "
                "AND NOT (c.relrowsecurity OR c.relhasrules OR c.relispartition) "
                "AND NOT EXISTS (SELECT FROM pg_catalog.pg_trigger t WHERE t.tgrelid=c.oid)"
            ),
            {"schema": self._schema, "epoch": self._epoch},
        ).scalar_one()
        if safe != 3:
            raise RuntimeError("unsafe postgres journal configuration")

    def _insert_rows(self, rows, *, deadline=None):
        deadline = deadline if deadline is not None else time.monotonic() + self.sync_busy_timeout_sec
        if not self._lock.acquire(timeout=remaining(deadline)):
            raise TimeoutError("journal lock timeout")
        try:
            with self._adapter.connection() as conn:
                ms = max(1, int(remaining(deadline) * 1000))
                conn.exec_driver_sql(f"SET LOCAL statement_timeout = {ms}")
                conn.exec_driver_sql("SET LOCAL synchronous_commit = on")
                pos = int(conn.execute(text(_META_READ + " FOR UPDATE"), {"key": "pos"}).scalar_one())
                fresh = _unseen_rows(conn, rows, allow_anonymous=True)
                if fresh:
                    sql = _insert_sql(list(fresh[0]), with_pos=True)
                    numbered = [{**row, "pos": pos + i} for i, row in enumerate(fresh, 1)]
                    conn.execute(text(sql), numbered)
                    end = pos + len(fresh)
                    saved = (
                        conn.execute(
                            text("SELECT * FROM documents WHERE pos > :start AND pos <= :end ORDER BY pos"),
                            {"start": pos, "end": end},
                        )
                        .mappings()
                        .all()
                    )
                    if saved != numbered:
                        raise RuntimeError("postgres journal write mismatch")
                    updated = conn.execute(text(_META_SET + " RETURNING value"), {"key": "pos", "value": str(end)})
                    if updated.scalar_one() != str(end):
                        raise RuntimeError("postgres journal position mismatch")
                self._verify_durability(conn)
                remaining(deadline)
            # A late commit is an unknown outcome to a caller with a deadline.
            remaining(deadline)
        finally:
            self._lock.release()
