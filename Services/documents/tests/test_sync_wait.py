"""Свой срок ожидания ``sync`` и уборка кусками (задача 1.5i, слепой RED).

Источник ожиданий — ``contract/retention.md`` плана ``plans/2026-11-27_journal-unified-service``, раздел
«Уборка вне пульса», «Литералы тестов 1.5i», пункты 1, 2, 3, 7. Реализации при написании не было.

Часы здесь настоящие: сроки меряются ``time.perf_counter()``, а срок ``W`` — это время. Подменные часы
предохранителя (``Clock``) сюда не ставятся. Хранилище — настоящий SQL во временном файле; чужой замок —
стороннее соединение с ``BEGIN IMMEDIATE``. Всё, что может зависнуть, идёт в daemon-потоке со сроком.
Ещё не существующие имена берутся внутри тестов: каждый тест краснеет отдельно.
"""

from __future__ import annotations

import copy
import logging
import math
import sqlite3
import threading
import time
from contextlib import closing, contextmanager

import pytest

from Services.documents.wiring import make_journal_storage
from Services.journal import policy
from Services.journal.memory_storage import MemoryStorage
from Services.journal.wiring import make_journal_sink, reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
SQL_FACTORY = "Services.documents.wiring:make_journal_storage"

_MONTH = 2_592_000  # 30 сут

# Двойники ``ISyncWait``, построенные фабрикой по строке (тест забирает последний).
_SLOW_STORAGES: list = []


# -- двойник ISyncWait -------------------------------------------------------------------


class _SlowSyncStorage(MemoryStorage):
    """``sync_busy_timeout_sec = 0.5``, ``write_batch_sync`` спит 3 с и считает вызовы."""

    sync_busy_timeout_sec = 0.5

    def __init__(self) -> None:
        super().__init__()
        self.sync_calls: list[int] = []

    def write_batch_sync(self, records: list[dict], wait_sec: float, /) -> int:
        self.sync_calls.append(len(records))
        time.sleep(3.0)
        return len(records)


def make_slow_sync(config: dict) -> _SlowSyncStorage:
    storage = _SlowSyncStorage()
    _SLOW_STORAGES.append(storage)
    return storage


# -- инструменты -------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)  # data/documents.db не открывается ни при какой ошибке стенда
    _SLOW_STORAGES.clear()
    yield
    _SLOW_STORAGES.clear()


@pytest.fixture
def build():
    journals = []

    def _build(config: dict):
        journal = make_journal_sink(copy.deepcopy(config))
        journals.append(journal)
        return journal

    yield _build
    for journal in journals:
        journal.close()
    reset_current_journal()


class _Call:
    """Вызов в daemon-потоке; результат, исключение и время по ``perf_counter``."""

    def __init__(self, fn, *, barrier: threading.Barrier | None = None) -> None:
        self._fn = fn
        self._barrier = barrier
        self.value = None
        self.error: BaseException | None = None
        self.elapsed: float | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            if self._barrier is not None:
                self._barrier.wait(10.0)
            started = time.perf_counter()
            try:
                self.value = self._fn()
            finally:
                self.elapsed = time.perf_counter() - started
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            self.error = exc

    def wait(self, timeout: float = 30.0) -> _Call:
        self.thread.join(timeout)
        assert not self.thread.is_alive(), f"вызов не вернулся за {timeout} с"
        if self.error is not None:
            raise self.error
        return self


def _sql_config(db) -> dict:
    """``verdict`` ``sync`` 30 сут в SQL-файле, ``busy_timeout_sec`` 3.0, ``sync_busy_timeout_sec`` 0.5; политика
    опубликована из того же конфига."""
    section = {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {
                "main": {
                    "factory": SQL_FACTORY,
                    "config": {"db_path": str(db), "busy_timeout_sec": 3.0, "sync_busy_timeout_sec": 0.5},
                }
            },
            "journals": {"verdict": {"delivery": "sync", "retention_sec": _MONTH}},
        },
    }
    resolved = policy.resolve_journal_config(section, None)
    result = _Call(lambda: policy.publish_policy(resolved)).wait().value
    assert result["failed"] == {} and result["published"], result
    return resolved["config"]


@contextmanager
def _foreign_lock(db):
    conn = sqlite3.connect(str(db), timeout=0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            conn.execute("ROLLBACK")
    finally:
        conn.close()


def _last_error(journal, name: str = "verdict") -> dict:
    error = journal.stats()["journals"][name]["last_error"]
    assert error is not None, "last_error пуст"
    return error


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute(query, params).fetchall()


# -- 1 -----------------------------------------------------------------------------------


def test_sync_write_gives_up_after_sync_wait(tmp_path, build):
    """Чужой замок: ``sync``-запись отказывает через срок ``sync`` (0,5 с), а не через ``busy_timeout`` (3 с)."""
    db = tmp_path / "documents.db"
    journal = build(_sql_config(db))

    with _foreign_lock(db):
        call = _Call(lambda: journal.record("verdict", "e0")).wait()
        assert call.value == 0
        assert 0.45 <= call.elapsed < 1.0, f"record вернулся через {call.elapsed:.3f} с"
        error = _last_error(journal)
        assert (error["cause"], error["code"]) == ("OperationalError", "SQLITE_BUSY")

    # Замок снят — запись проходит.
    assert _Call(lambda: journal.record("verdict", "e1")).wait().value > 0


# -- 2 -----------------------------------------------------------------------------------


def test_sync_wait_bounded_behind_own_process_writer(tmp_path, build):
    """Свой же процесс держит замок хранилища или имени: ``sync``-запись всё равно ждёт не дольше своего срока."""
    # Плечо 1: замок экземпляра держит уборка своего процесса, ждущая чужой замок файла.
    db = tmp_path / "arm1.db"
    journal = build(_sql_config(db))
    with _foreign_lock(db):
        purger = _Call(lambda: journal.purge_expired(journal="verdict"))
        time.sleep(0.3)
        assert purger.thread.is_alive(), "стенд: уборка не ждёт замка — плечо пустое"
        call = _Call(lambda: journal.record("verdict", "e0")).wait()
        assert call.value == 0
        assert call.elapsed < 1.0, f"плечо 1: record вернулся через {call.elapsed:.3f} с"
        assert _last_error(journal)["cause"] == "ProcessLockTimeout"
        purger.wait()  # дождаться до снятия замка: уборка отказывает своим busy_timeout

    # Плечо 2: три писателя разом, друг за другом на замке имени.
    db = tmp_path / "arm2.db"
    journal = build(_sql_config(db))
    with _foreign_lock(db):
        barrier = threading.Barrier(3)
        calls = [_Call(lambda i=i: journal.record("verdict", f"e{i}"), barrier=barrier) for i in range(3)]
        for call in calls:
            call.wait()
        assert [call.value for call in calls] == [0, 0, 0]
        slowest = max(call.elapsed for call in calls)
        assert slowest < 1.0, f"плечо 2: самый долгий record {slowest:.3f} с"

    # Плечо 3: хранилище-двойник, чья запись идёт 3 с; второй писатель его не дожидается.
    journal = build(
        {
            "default_storage": "slow",
            "storages": {"slow": {"factory": f"{__name__}:make_slow_sync", "config": {}}},
            "journals": {"verdict": {"delivery": "sync", "retention_sec": _MONTH}},
        }
    )
    storage = _SLOW_STORAGES[-1]
    first = _Call(lambda: journal.record("verdict", "first"))
    time.sleep(0.1)
    second = _Call(lambda: journal.record("verdict", "second")).wait()
    assert second.value == 0
    assert second.elapsed < 1.0, f"плечо 3: второй record вернулся через {second.elapsed:.3f} с"
    assert _last_error(journal)["cause"] == "ProcessLockTimeout"
    first.wait()
    assert len(storage.sync_calls) == 1


# -- 3 -----------------------------------------------------------------------------------


def test_sync_wait_key_values(tmp_path, caplog):
    """Действующее значение ``sync_busy_timeout_sec``: умолчание, годные значения, потолок ``busy_timeout``, брак."""
    from Services.journal import interfaces

    caplog.set_level(logging.INFO, logger="Services.documents.wiring")

    def opened(label: str, **config):
        caplog.clear()
        store = make_journal_storage({"db_path": str(tmp_path / f"{label}.db"), **config})
        try:
            value = store.sync_busy_timeout_sec
        finally:
            store.close()
        lines = [r.getMessage() for r in caplog.records if "sync_busy_timeout_sec" in r.getMessage()]
        return value, lines

    assert opened("absent") == (2.0, [])
    assert opened("quarter", sync_busy_timeout_sec=0.25) == (0.25, [])
    assert opened("capped", sync_busy_timeout_sec=5.0, busy_timeout_sec=3.0)[0] == 3.0

    bad = (
        (0, "не больше 0"),
        (-1, "не больше 0"),
        ("x", "строка, нужно число"),
        (True, "bool, нужно число"),
        (math.nan, "не конечное число"),
        (math.inf, "не конечное число"),
        (None, "тип NoneType, нужно число"),
        (61, "больше 60"),
    )
    for index, (raw, reason) in enumerate(bad):
        line = f"documents: sync_busy_timeout_sec негоден — {reason}; взято 2.0"
        assert opened(f"bad{index}", sync_busy_timeout_sec=raw) == (2.0, [line]), f"значение {raw!r}"

    # Порт: DocumentStore — это ISyncWait.
    store = make_journal_storage({"db_path": str(tmp_path / "port.db")})
    try:
        assert isinstance(store, interfaces.ISyncWait)
    finally:
        store.close()


# -- 7 -----------------------------------------------------------------------------------


def test_purge_releases_lock_between_chunks(tmp_path):
    """Во время уборки 200 000 строк писатель того же хранилища вклинивается: каждый вызов короче 1 с."""
    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db)})
    try:
        for _ in range(20):
            assert store.write_batch([{"journal": "verdict", "event": "e"} for _ in range(10_000)]) == 10_000
        assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'verdict'") == [(200_000,)]

        stop = threading.Event()
        warmed = threading.Event()
        calls: list[tuple[float, float, int]] = []  # (начало, конец, возврат)
        errors: list[str] = []

        def writer() -> None:
            while not stop.is_set():
                started = time.perf_counter()
                try:
                    written = store.write_batch_sync([{"journal": "audit", "event": "w"}], 2.0)
                except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
                    errors.append(f"{type(exc).__name__}: {exc}")
                    warmed.set()
                    return
                calls.append((started, time.perf_counter(), written))
                warmed.set()
                stop.wait(0.01)

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        try:
            assert warmed.wait(10.0), "писатель не сделал ни одного вызова за 10 с"
            assert errors == []
            purge_started = time.perf_counter()
            purge = _Call(lambda: store.purge("verdict", keep_last=0)).wait(180.0)
            purge_ended = time.perf_counter()
        finally:
            stop.set()
            thread.join(10.0)
        assert not thread.is_alive(), "писатель завис"

        assert errors == []
        # КОНТРОЛЬ: писатель действительно работал во время уборки.
        during = [c for c in calls if purge_started <= c[0] <= purge_ended]
        assert during, f"ни один вызов писателя не пришёлся на уборку ({purge.elapsed:.3f} с)"
        assert [c[2] for c in calls] == [1] * len(calls)
        assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'audit'") == [(len(calls),)]
        longest = max(end - start for start, end, _ in calls)
        assert longest < 1.0, f"самый долгий вызов писателя {longest:.3f} с при уборке {purge.elapsed:.3f} с"
        assert purge.value == 200_000
        mark = _sql(db, "SELECT value FROM journal_meta WHERE key = 'purged:verdict'")
        assert int(mark[0][0]) == 200_000
    finally:
        store.close()


# -- опасности автора (1.5i, часть A: хранилище) -----------------------------------------
#
# Не слепые: их пишет исполнитель хранилища. Каждая — наблюдаемый итог (строки в файле, отметка, счётчики,
# время), всё зависающее — в daemon-потоке со сроком.

_REC_VERDICT = {"journal": "verdict", "event": "e"}
_REC_AUDIT = {"journal": "audit", "event": "w"}


class _PauseHook:
    """Замена ``time`` в ``Services.documents.store``: ``sleep`` (пауза между кусками) сперва зовёт ``on_pause``."""

    def __init__(self, on_pause) -> None:
        self._on_pause = on_pause

    def __getattr__(self, name: str):
        return getattr(time, name)

    def sleep(self, seconds: float) -> None:
        self._on_pause(seconds)
        time.sleep(seconds)


def _mark(db, journal: str = "verdict") -> int:
    return int(_sql(db, "SELECT value FROM journal_meta WHERE key = ?", (f"purged:{journal}",))[0][0])


def test_hazard_chunk_failure_keeps_written_chunks_and_reports_removed(tmp_path, monkeypatch):
    """Третий кусок упёрся в чужой замок: два записанных куска удалены, отметка по ним, ``removed`` = 4000."""
    from Services.documents import store as store_module
    from Services.journal.interfaces import StorageFailure

    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db), "busy_timeout_sec": 0.2})
    holder = sqlite3.connect(str(db), timeout=0, isolation_level=None, check_same_thread=False)
    pauses: list[float] = []
    try:
        assert store.write_batch([dict(_REC_VERDICT) for _ in range(5000)]) == 5000

        def on_pause(seconds: float) -> None:
            pauses.append(seconds)
            if len(pauses) == 2:
                holder.execute("BEGIN IMMEDIATE")  # чужой замок между вторым и третьим куском

        monkeypatch.setattr(store_module, "time", _PauseHook(on_pause))
        with pytest.raises(StorageFailure) as caught:
            _Call(lambda: store.purge("verdict", keep_last=0)).wait(30.0)
        holder.execute("ROLLBACK")

        failure = caught.value
        assert (failure.removed, failure.failure_cause, failure.failure_code) == (
            4000,
            "OperationalError",
            "SQLITE_BUSY",
        )
        assert pauses == [0.025, 0.025]
        assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'verdict'") == [(1000,)]
        assert _mark(db) == 4000
        # Возврата страниц после отказа нет: ни шага, ни отказа шага.
        assert (store.pages_reclaimed, store.reclaim_failed) == (0, 0)

        # Следующая уборка доделывает остаток.
        assert _Call(lambda: store.purge("verdict", keep_last=0)).wait(30.0).value == 1000
        assert _mark(db) == 5000
    finally:
        holder.close()
        store.close()


def test_hazard_store_closed_between_chunks_stops_purge(tmp_path, monkeypatch):
    """Хранилище закрыли после первого куска: уборка выходит с 2000, без второго куска и без возврата страниц."""
    from Services.documents import store as store_module

    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db)})
    pauses: list[float] = []
    try:
        assert store.write_batch([dict(_REC_VERDICT) for _ in range(5000)]) == 5000

        def on_pause(seconds: float) -> None:
            pauses.append(seconds)
            if len(pauses) == 1:
                store.close()

        monkeypatch.setattr(store_module, "time", _PauseHook(on_pause))
        assert _Call(lambda: store.purge("verdict", keep_last=0)).wait(30.0).value == 2000
        assert pauses == [0.025]
        assert (store.pages_reclaimed, store.reclaim_failed) == (0, 0)
        assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'verdict'") == [(3000,)]
        assert _mark(db) == 2000
    finally:
        store.close()


class _StepVacuumAdapter:
    """Двойник адаптера без ``connection``: удаление старой плоскости «удалило» строку, шаги возврата — по сценарию.

    После сценария каждый шаг отдаёт полный шаг: реализация без выхода по сценарию крутилась бы вечно.
    """

    def __init__(self, steps: list) -> None:
        self._steps = list(steps)
        self.calls: list = []

    def execute(self, sql: str, params: dict | None = None) -> int:
        return 1

    def incremental_vacuum(self, pages=None) -> int:
        self.calls.append(pages)
        step = self._steps.pop(0) if self._steps else 256
        if isinstance(step, BaseException):
            raise step
        return step


@pytest.mark.parametrize(
    ("steps", "calls", "reclaimed", "failed"),
    [
        ([256, 256, 0], 3, 512, 0),  # нет продвижения
        ([256, sqlite3.OperationalError("database is locked"), 256], 2, 256, 1),  # отказ
        ([256, 100], 2, 356, 0),  # меньше шага: свободных не осталось
    ],
    ids=["no-progress", "error", "drained"],
)
def test_hazard_reclaim_loop_exits(steps, calls, reclaimed, failed):
    """Цикл возврата страниц кончается на нуле, на отказе и на неполном шаге; шаг — 256 страниц."""
    from Services.documents.store import DocumentStore

    adapter = _StepVacuumAdapter(steps)
    store = DocumentStore(adapter, retention_sec={"audit": 10.0}, dialect="sqlite")
    assert _Call(store.purge_expired).wait(10.0).value == 1
    assert adapter.calls == [256] * calls
    assert (store.pages_reclaimed, store.reclaim_failed) == (reclaimed, failed)


def test_hazard_write_batch_sync_gives_up_on_instance_lock(tmp_path):
    """Замок экземпляра держит своя уборка (ждёт чужой замок файла 3 с): ``write_batch_sync`` отказывает за свой
    срок причиной ``ProcessLockTimeout`` и не пишет ничего; замок свободен — пишет."""
    from Services.journal.interfaces import StorageFailure

    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db), "busy_timeout_sec": 3.0})
    try:
        with _foreign_lock(db):
            purger = _Call(lambda: store.purge("verdict", keep_last=0))
            time.sleep(0.3)
            assert purger.thread.is_alive(), "стенд: уборка не ждёт замка — опасность не воспроизведена"
            call = _Call(lambda: store.write_batch_sync([dict(_REC_AUDIT)], 0.3))
            call.thread.join(5.0)
            assert not call.thread.is_alive(), "write_batch_sync не вернулся за 5 с"
            assert isinstance(call.error, StorageFailure), call.error
            assert call.error.failure_cause == "ProcessLockTimeout"
            assert 0.25 <= call.elapsed < 1.0, f"write_batch_sync вернулся через {call.elapsed:.3f} с"
            purger.thread.join(10.0)
            assert not purger.thread.is_alive(), "уборка не вернулась"
        assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'audit'") == [(0,)]
        assert _Call(lambda: store.write_batch_sync([dict(_REC_AUDIT)], 0.3)).wait(5.0).value == 1
        assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'audit'") == [(1,)]
    finally:
        store.close()


def test_hazard_sync_busy_timeout_stays_on_its_connection(tmp_path):
    """``PRAGMA busy_timeout`` срока ``sync`` живёт только в соединении вызова: следующий ``write_batch`` ждёт
    чужой замок свои 3 с и пишет, а не отказывает через 0,3 с."""
    from Services.journal.interfaces import StorageFailure

    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db), "busy_timeout_sec": 3.0})
    holder = sqlite3.connect(str(db), timeout=0, isolation_level=None, check_same_thread=False)
    try:
        holder.execute("BEGIN IMMEDIATE")
        sync = _Call(lambda: store.write_batch_sync([dict(_REC_AUDIT)], 0.3))
        sync.thread.join(5.0)
        assert not sync.thread.is_alive(), "write_batch_sync не вернулся за 5 с"
        assert isinstance(sync.error, StorageFailure), sync.error
        assert (sync.error.failure_cause, sync.error.failure_code) == ("OperationalError", "SQLITE_BUSY")
        assert 0.25 <= sync.elapsed < 1.0, f"write_batch_sync вернулся через {sync.elapsed:.3f} с"

        plain = _Call(lambda: store.write_batch([dict(_REC_AUDIT)]))
        time.sleep(0.8)
        assert plain.thread.is_alive(), "write_batch не ждёт свой busy_timeout: срок sync протёк в другое соединение"
        holder.execute("ROLLBACK")
        assert plain.wait(10.0).value == 1
    finally:
        holder.close()
        store.close()


# -- опасности автора (1.5i, часть B: журнал) --------------------------------------------
#
# Срок ``W`` журнала — на весь вызов писателя: замки имён (``_store``, ``_write_group``, ``_submit_open``,
# ``_close_batch_series``) и сводки серий одного прохода. Двойник ``ISyncWait`` держит запись по событию или
# спит ``delay``; и ``write_batch``, и ``write_batch_sync`` идут через задержку, так что прежний путь (без срока)
# краснеет временем, а не стендом. Всё зависающее — в daemon-потоке со сроком.

_GATED_STORAGES: list = []


class _GatedSyncStorage(MemoryStorage):
    """``sync_busy_timeout_sec = 0.3``; запись ждёт ``gate`` до 5 с (``hold``) или спит ``delay``."""

    sync_busy_timeout_sec = 0.3

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, list[tuple], float | None]] = []  # (вид, [(event, repeats)], wait_sec)
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.hold = False
        self.delay = 0.0

    def _slow(self, kind: str, records: list[dict], wait_sec: float | None) -> None:
        self.calls.append((kind, [(r.get("event"), r.get("repeats")) for r in records], wait_sec))
        self.entered.set()
        if self.hold:
            self.gate.wait(5.0)
        elif self.delay:
            time.sleep(self.delay)

    def write_batch(self, records: list[dict]) -> int:
        self._slow("plain", records, None)
        return super().write_batch(records)

    def write_batch_sync(self, records: list[dict], wait_sec: float, /) -> int:
        self._slow("sync", records, wait_sec)
        return super().write_batch(records)


def make_gated_sync(config: dict) -> _GatedSyncStorage:
    storage = _GatedSyncStorage()
    _GATED_STORAGES.append(storage)
    return storage


def _gated_config(**passport) -> dict:
    return {
        "default_storage": "gated",
        "storages": {"gated": {"factory": f"{__name__}:make_gated_sync", "config": {}}},
        "journals": {"verdict": {"delivery": "sync", **passport}},
    }


def _counts(journal, name: str = "verdict") -> tuple[int, int, int]:
    row = journal.stats()["journals"][name]
    return row["accepted"], row["written"], row["lost_sink"]


def test_queued_waits_busy_timeout_not_sync_wait(tmp_path, build):
    """Страж: ``queued``-журнал на хранилище со сроком ``sync`` ждёт свой ``busy_timeout_sec`` (3 с), а не
    ``sync_busy_timeout_sec`` (0,5 с): чужой замок 1,2 с запись не теряет (``retention.md``, страж автора)."""
    db = tmp_path / "documents.db"
    journal = build(
        {
            "default_storage": "main",
            "storages": {
                "main": {
                    "factory": SQL_FACTORY,
                    "config": {"db_path": str(db), "busy_timeout_sec": 3.0, "sync_busy_timeout_sec": 0.5},
                }
            },
            "journals": {"audit": {"delivery": "queued", "retry": 0}},
        }
    )
    with _foreign_lock(db):
        assert journal.record("audit", "w") > 0
        time.sleep(1.2)
    journal.flush(5.0)
    row = journal.stats()["journals"]["audit"]
    assert (row["written"], row["lost_sink"]) == (1, 0), row
    assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'audit'") == [(1,)]


def test_hazard_queued_only_batch_waits_busy_timeout(tmp_path, build):
    """Пачка, где группа хранилища ``ISyncWait`` — только записи ``queued``-журнала: прежний ``write_batch`` и
    ``busy_timeout_sec`` (3 с), не срок ``sync`` (0,5 с). Чужой замок 1,2 с запись не теряет."""
    db = tmp_path / "documents.db"
    journal = build(
        {
            "default_storage": "main",
            "storages": {
                "main": {
                    "factory": SQL_FACTORY,
                    "config": {"db_path": str(db), "busy_timeout_sec": 3.0, "sync_busy_timeout_sec": 0.5},
                }
            },
            "journals": {"audit": {"delivery": "queued", "retry": 0}},
        }
    )
    with _foreign_lock(db):
        call = _Call(lambda: journal.append_records([{"journal": "audit", "event": "w"}]))
        time.sleep(1.2)
        assert call.thread.is_alive(), "пачка вернулась раньше снятия замка: она не ждала busy_timeout"
    call.wait()
    assert call.value == 1
    row = journal.stats()["journals"]["audit"]
    assert (row["written"], row["lost_sink"]) == (1, 0), row
    assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'audit'") == [(1,)]


def test_hazard_batch_name_lock_bounded_by_sync_wait(tmp_path, build):
    """``_write_group``: замок имени держит свой же писатель — пачка ждёт не дольше ``W`` и хранилище не зовёт;
    чужой замок файла — пачка отказывает за ``W`` причиной ``SQLITE_BUSY``."""
    journal = build(_gated_config())
    storage = _GATED_STORAGES[-1]
    storage.hold = True
    first = _Call(lambda: journal.record("verdict", "a"))
    assert storage.entered.wait(2.0), "стенд: первая запись не дошла до хранилища"
    second = _Call(lambda: journal.append_records([{"journal": "verdict", "event": "b"}])).wait()
    storage.gate.set()
    first.wait()
    assert second.elapsed < 1.0, f"пачка ждала замок имени {second.elapsed:.3f} с"
    assert second.value == 0
    assert _last_error(journal)["cause"] == "ProcessLockTimeout"
    assert [(kind, [event for event, _ in events]) for kind, events, _ in storage.calls] == [("sync", ["a"])]
    wait_sec = storage.calls[0][2]
    # Допуск 1e-6: rest = (start + W) - now (journal.py:1347) на больших показаниях monotonic даёт W + эпсилон float.
    assert 0.0 < wait_sec <= 0.3 + 1e-6, f"хранилищу отдан не остаток срока: {wait_sec}"
    assert _counts(journal) == (2, 1, 1), "accepted != written + lost_sink"

    # Плечо 2: SQL, чужой замок файла.
    db = tmp_path / "documents.db"
    journal = build(_sql_config(db))
    with _foreign_lock(db):
        call = _Call(lambda: journal.append_records([{"journal": "verdict", "event": "b"}])).wait()
        assert 0.45 <= call.elapsed < 1.0, f"пачка вернулась через {call.elapsed:.3f} с"
        assert call.value == 0
        error = _last_error(journal)
        assert (error["cause"], error["code"]) == ("OperationalError", "SQLITE_BUSY")


def test_hazard_collapsing_record_bounded_on_series_lock(build):
    """``_submit_open``: схлопываемая запись берёт замок серий со сроком ``W`` — не ждёт чужую долгую запись."""
    journal = build(_gated_config(collapse_sec=60, collapse_events=["e"]))
    storage = _GATED_STORAGES[-1]
    storage.hold = True
    first = _Call(lambda: journal.record("verdict", "x"))
    assert storage.entered.wait(2.0), "стенд: первая запись не дошла до хранилища"
    second = _Call(lambda: journal.record("verdict", "e")).wait()
    storage.gate.set()
    first.wait()
    assert second.elapsed < 1.0, f"схлопываемая запись ждала {second.elapsed:.3f} с"
    assert second.value == 0
    assert _last_error(journal)["cause"] == "ProcessLockTimeout"
    assert len(storage.calls) == 1
    assert _counts(journal) == (2, 1, 1), "accepted != written + lost_sink"


def test_hazard_batch_series_close_bounded(build):
    """``_close_batch_series``: замок серий журнала пачки держит писатель — пачка ждёт не дольше ``W``, её запись
    этого журнала теряется (``ProcessLockTimeout``), хранилище не зовётся."""
    journal = build(_gated_config(collapse_sec=60, collapse_events=["e"]))
    storage = _GATED_STORAGES[-1]
    storage.hold = True
    first = _Call(lambda: journal.record("verdict", "e"))  # серия открыта до записи, замок серий — у писателя
    assert storage.entered.wait(2.0), "стенд: первая запись не дошла до хранилища"
    second = _Call(lambda: journal.append_records([{"journal": "verdict", "event": "z"}])).wait()
    storage.gate.set()
    first.wait()
    assert second.elapsed < 1.0, f"пачка ждала замок серий {second.elapsed:.3f} с"
    assert second.value == 0
    assert _last_error(journal)["cause"] == "ProcessLockTimeout"
    assert len(storage.calls) == 1
    assert _counts(journal) == (2, 1, 1), "accepted != written + lost_sink"


def test_hazard_series_summaries_share_one_sync_wait(build):
    """Сводки серий одного прохода — общий срок ``W`` (0,3 с), а не свежий на каждую: 5 сводок по 0,2 с не
    пишутся все, пачка возвращается раньше 1 с, недописанное — ``lost_sink`` с ``ProcessLockTimeout``."""
    journal = build(_gated_config(collapse_sec=60, collapse_events=["e"]))
    storage = _GATED_STORAGES[-1]
    for i in range(5):  # 5 серий, у каждой один повтор
        for _ in range(2):
            assert journal.record("verdict", "e", subject=f"s{i}") > 0
    assert _counts(journal) == (5, 5, 0), "стенд: серии не открылись"
    storage.calls.clear()
    storage.delay = 0.2

    call = _Call(lambda: journal.append_records([{"journal": "verdict", "event": "z"}])).wait()

    summaries = [events for _, events, _ in storage.calls if events[0][0] == "e"]  # сводки серий события "e"
    assert len(summaries) == len(storage.calls), f"стенд: запись пачки дошла до хранилища: {storage.calls}"
    assert call.elapsed < 1.0, f"сводки и пачка шли {call.elapsed:.3f} с — срок W свежий на каждую сводку"
    assert 1 <= len(summaries) <= 3, f"сводок записано {len(summaries)} из 5"
    assert call.value == 0, "запись пачки прошла после истёкшего срока"
    assert _last_error(journal)["cause"] == "ProcessLockTimeout"
    lost = 5 - len(summaries) + 1  # недописанные сводки и запись пачки
    assert _counts(journal) == (5 + 5 + 1, 5 + len(summaries), lost), "accepted != written + lost_sink"
