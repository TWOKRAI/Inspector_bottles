"""Отметка прохода уборки: один полный проход общего хранилища за интервал (задача 1.5i, слепой RED).

Источник ожиданий — ``contract/retention.md`` плана ``plans/2026-11-27_journal-unified-service``, раздел
«Уборка вне пульса», «Литералы тестов 1.5i», пункты 4, 5, 6, 10. Реализации при написании не было.

Установка — как у литералов предохранителя: ``make_journal_sink``, общее SQL-хранилище во временном файле,
``verdict`` 30 сут, политика ``publish_policy(resolve_journal_config(...))`` из того же конфига; часы —
объект ``Clock`` вместо ``Services.journal.journal.time``. «Такт» здесь — ``purge_periodic(3600.0)``.
"""

from __future__ import annotations

import copy
import importlib
import json
import math
import sqlite3
import threading
import time
from contextlib import closing

import pytest

from Services.documents.wiring import make_journal_storage
from Services.journal import policy
from Services.journal.wiring import make_journal_sink, reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
SQL_FACTORY = "Services.documents.wiring:make_journal_storage"

_DAY = 86_400
_MONTH = 2_592_000  # 30 сут
_TEN_YEARS = 315_360_000
_W0 = 1_795_046_400.0
_M0 = 1_000_000.0


class Clock:
    """Замена модуля ``time`` в ``Services.journal.journal``."""

    def __init__(self) -> None:
        self.wall = _W0
        self.mono = _M0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        return None

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)


@pytest.fixture
def clock(monkeypatch):
    value = Clock()
    monkeypatch.setattr(importlib.import_module("Services.journal.journal"), "time", value)
    return value


@pytest.fixture
def build(clock):
    journals = []

    def _build(config: dict):
        journal = make_journal_sink(copy.deepcopy(config))
        journals.append(journal)
        return journal

    yield _build
    for journal in journals:
        journal.close()
    reset_current_journal()


def _bounded(fn, timeout: float = 60.0):
    """Вызов в daemon-потоке с дедлайном: зависание — красный тест, а не вечный прогон."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box["value"]


def _verdict_config(db, retention: int = _MONTH) -> dict:
    """Опубликовать политику и вернуть конфиг сборки той же ревизии."""
    section = {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {"main": {"factory": SQL_FACTORY, "config": {"db_path": str(db)}}},
            "journals": {"verdict": {"delivery": "sync", "retention_sec": retention}},
        },
    }
    resolved = policy.resolve_journal_config(section, None)
    result = _bounded(lambda: policy.publish_policy(resolved))
    assert result["failed"] == {} and result["published"], result
    return resolved["config"]


def _tick(journal, interval: float = 3600.0) -> int:
    return _bounded(lambda: journal.purge_periodic(interval))


def _passed(journal) -> bool:
    return journal.stats()["sweep_pass"]["main"]


def _write8(journal) -> None:
    for i in range(8):
        assert journal.record("verdict", f"e{i}") > 0


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute(query, params).fetchall()


def _points(db) -> int:
    return _sql(db, "SELECT COUNT(*) FROM journal_age")[0][0]


def _stamp_raw(db) -> str:
    rows = _sql(db, "SELECT value FROM journal_meta WHERE key = 'sweep_stamp'")
    assert len(rows) == 1, f"ключа sweep_stamp в journal_meta нет: {rows}"
    return rows[0][0]


# -- 4 -----------------------------------------------------------------------------------


def test_one_pass_per_interval_among_four_journals(tmp_path, clock, build):
    """Четыре журнала на одном файле с разными фазами: за интервал полный проход делает ровно один."""
    from Services.journal.interfaces import STATS_KEYS

    db = tmp_path / "documents.db"
    config = _verdict_config(db)
    journals = [build(config) for _ in range(4)]
    before_first = journals[0].stats().get("sweep_pass")

    for number in range(3):
        for journal in journals:  # +0, +900, +1800, +2700 с круга
            _tick(journal)
            clock.advance(900)
        assert [_passed(journal) for journal in journals] == [True, False, False, False], f"круг {number + 1}"

    assert _points(db) == 3
    ages = [journal.stats()["storages"]["main"]["age"] for journal in journals]
    assert ages[0] is not None, "стенд: у делавшего проход нет age"
    assert ages[1:] == [None, None, None]
    assert before_first == {}, "до первого purge_periodic sweep_pass — пустой dict"
    assert "sweep_pass" in STATS_KEYS


# -- 5 -----------------------------------------------------------------------------------


def test_stamp_expiry_reboot_and_manual_ticks(tmp_path, clock, build):
    """Граница срока отметки, перезагрузка ПК, закрытый держатель; ручные такты отметку не читают и не пишут."""
    # Плечо 1: граница interval - min(60, interval / 10) = 3540.
    db = tmp_path / "edge.db"
    config = _verdict_config(db)
    a, b = build(config), build(config)
    _tick(a)
    assert _passed(a) is True
    clock.advance(3539)
    _tick(b)
    assert _passed(b) is False
    clock.advance(1)
    _tick(b)
    assert _passed(b) is True
    _tick(a)
    assert _passed(a) is False

    # Плечо 2: монотонные часы меньше отметки (перезагрузка ПК).
    clock.wall, clock.mono = _W0, _M0
    db = tmp_path / "reboot.db"
    config = _verdict_config(db)
    a, b = build(config), build(config)
    _tick(a)
    clock.mono = 60.0
    _tick(b)
    assert _passed(b) is True

    # Плечо 3: закрытие делавшего проход отметку не освобождает.
    clock.wall, clock.mono = _W0, _M0
    db = tmp_path / "closed.db"
    config = _verdict_config(db)
    a, b = build(config), build(config)
    _tick(a)
    a.close()
    clock.advance(1)
    _tick(b)
    assert _passed(b) is False
    clock.advance(3539)  # +3540 от прохода A
    _tick(b)
    assert _passed(b) is True

    # Плечо 4: ручные такты идут мимо отметки.
    clock.wall, clock.mono = _W0, _M0
    db = tmp_path / "manual.db"
    config = _verdict_config(db)
    a, b = build(config), build(config)
    _tick(a, 7_776_000.0)
    stamp = _stamp_raw(db)
    _write8(a)
    assert _bounded(a.purge_expired) == 0
    clock.advance(31 * _DAY)
    points = _points(db)
    assert _tick(b, 7_776_000.0) == 0
    assert b.stats()["sweep_pass"]["main"] is False
    assert _points(db) == points, "пропущенный проход поднял часы возраста"
    assert _bounded(lambda: b.purge_expired(journal="verdict")) == 8
    assert _stamp_raw(db) == stamp


# -- 6 -----------------------------------------------------------------------------------


def test_foreign_revision_never_blocks_own(tmp_path, clock, build):
    """Процесс чужой ревизии отметку не берёт: своя ревизия удаляет в свой срок."""
    db = tmp_path / "documents.db"
    foreign_config = _verdict_config(db, _TEN_YEARS)
    own_config = _verdict_config(db, _MONTH)  # опубликована позже: политика файла — эта ревизия
    a, b = build(foreign_config), build(own_config)

    _tick(b)
    _write8(b)
    _tick(a)
    _tick(b)
    assert b.stats()["sweep_pass"]["main"] is False

    clock.advance(31 * _DAY)
    assert _tick(a) == 0
    assert a.stats()["sweep_pass"] == {}
    assert _tick(b) == 8


# -- 10 ----------------------------------------------------------------------------------


def _probe_write_lock(db) -> str:
    """``BEGIN IMMEDIATE`` вторым соединением без ожидания: ``"free"`` или текст отказа."""
    conn = sqlite3.connect(str(db), timeout=0, isolation_level=None)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            return str(exc)
        conn.execute("ROLLBACK")
        return "free"
    finally:
        conn.close()


def test_stamp_claim_contract(tmp_path):
    """``claim_pass``: правила отметки, ``now()`` внутри транзакции записи, из четырёх разом — ровно один."""
    db = tmp_path / "documents.db"
    store = make_journal_storage({"db_path": str(db)})
    try:
        probes: list[str] = []

        def claim(rev: str, min_age: float, at: float):
            def now() -> float:
                probes.append(_probe_write_lock(db))
                return at

            return _bounded(lambda: store.claim_pass(rev, min_age, now))

        wall_before = time.time()
        assert claim("r1", 100.0, 1000.0) is True
        assert claim("r1", 100.0, 1050.0) is False
        assert claim("r1", 100.0, 1100.0) is True
        assert claim("r2", 100.0, 1101.0) is True
        assert claim("r2", 100.0, 50.0) is True
        wall_after = time.time()
        stamp = json.loads(_stamp_raw(db))
        assert (stamp["rev"], stamp["mono"]) == ("r2", 50.0)
        assert wall_before <= stamp["wall"] <= wall_after
        assert probes == ["database is locked"] * 5, "now() вызван вне транзакции записи"

        with closing(sqlite3.connect(str(db), timeout=10.0)) as conn, conn:
            assert conn.execute("UPDATE journal_meta SET value = '{' WHERE key = 'sweep_stamp'").rowcount == 1
        # 60 - 50 < 100: с читаемой отметкой был бы False.
        assert claim("r2", 100.0, 60.0) is True

        with pytest.raises(ValueError):
            claim("", 100.0, 70.0)
        with pytest.raises(ValueError):
            claim("r2", math.nan, 70.0)
    finally:
        store.close()

    # Плечо 2: четыре хранилища на одном файле разом, за чужим замком 0,3 с; 20 новых файлов.
    for attempt in range(20):
        path = tmp_path / f"race{attempt}.db"
        stores = [make_journal_storage({"db_path": str(path)}) for _ in range(4)]
        try:
            results: list = [None] * 4
            barrier = threading.Barrier(5)

            def run(index: int, stores=stores, results=results, barrier=barrier) -> None:
                try:
                    barrier.wait(10.0)
                    results[index] = stores[index].claim_pass("r1", 3540.0, time.monotonic)
                except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
                    results[index] = f"{type(exc).__name__}: {exc}"

            holder = sqlite3.connect(str(path), timeout=0, isolation_level=None)
            try:
                holder.execute("BEGIN IMMEDIATE")
                threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(4)]
                for thread in threads:
                    thread.start()
                barrier.wait(10.0)
                time.sleep(0.3)
                holder.execute("ROLLBACK")
            finally:
                holder.close()
            for thread in threads:
                thread.join(30.0)
            assert not any(thread.is_alive() for thread in threads), f"повтор {attempt}: claim_pass завис"
            assert sorted(results, key=repr) == [False, False, False, True], f"повтор {attempt}: {results}"
        finally:
            for each in stores:
                each.close()

    # Порт: DocumentStore — это ISweepStamp.
    from Services.journal import interfaces

    store = make_journal_storage({"db_path": str(tmp_path / "port.db")})
    try:
        assert isinstance(store, interfaces.ISweepStamp)
    finally:
        store.close()


# -- опасности автора (1.5i, часть B: журнал) --------------------------------------------
#
# Не слепые: их пишет исполнитель журнала. Хранилище без ``ISweepStamp`` и с отказом ``claim_pass`` — подкласс
# ``DocumentStore``, экземпляру которого фабрика меняет ``__class__`` (НЕ ``monkeypatch`` на ``DocumentStore``:
# кэш ABC протокола помнит прошлый положительный ``isinstance``).

from Services.documents.store import DocumentStore  # noqa: E402
from Services.journal.interfaces import StorageFailure  # noqa: E402
from Services.journal.memory_storage import MemoryStorage  # noqa: E402


class _NoStamp(DocumentStore):
    claim_pass = None  # протокол ISweepStamp не выполнен


class _BusyStamp(DocumentStore):
    def claim_pass(self, rev, min_age_sec, now, /):
        raise StorageFailure(
            "отметка не взята", action="claim_pass", failure_cause="OperationalError", failure_code="SQLITE_BUSY"
        )


_STORE_CLASS: list = [None]  # класс, который фабрика ставит следующему хранилищу; None — как есть


def make_switch_storage(config: dict):
    store = make_journal_storage(config)
    if _STORE_CLASS[0] is not None:
        store.__class__ = _STORE_CLASS[0]
    return store


@pytest.fixture
def switch():
    _STORE_CLASS[0] = None
    yield _STORE_CLASS
    _STORE_CLASS[0] = None


def _switch_config(db) -> dict:
    """Как ``_verdict_config``, но фабрика хранилища — ``make_switch_storage`` (политика той же ревизии)."""
    section = {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {"main": {"factory": f"{__name__}:make_switch_storage", "config": {"db_path": str(db)}}},
            "journals": {"verdict": {"delivery": "sync", "retention_sec": _MONTH}},
        },
    }
    resolved = policy.resolve_journal_config(section, None)
    result = _bounded(lambda: policy.publish_policy(resolved))
    assert result["failed"] == {} and result["published"], result
    return resolved["config"]


def _rows(db) -> int:
    return _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'verdict'")[0][0]


def test_hazard_storage_without_sweep_stamp_sweeps_every_tick(tmp_path, clock, build, switch):
    """Хранилище без ``ISweepStamp``: отметка не спрашивается (``sweep_pass == {}``, строки ``sweep_stamp``
    нет), каждый такт — полный проход."""
    db = tmp_path / "documents.db"
    config = _switch_config(db)
    switch[0] = _NoStamp
    a, b = build(config), build(config)
    _tick(a)
    _tick(b)
    assert a.stats()["sweep_pass"] == {} and b.stats()["sweep_pass"] == {}
    assert _sql(db, "SELECT COUNT(*) FROM journal_meta WHERE key = 'sweep_stamp'") == [(0,)]
    _write8(a)
    _tick(a)  # точка часов возраста после записей: их возраст доказан порядком
    clock.advance(31 * _DAY)
    assert _tick(b) == 8, "без отметки такт удаляет по сроку"
    assert _rows(db) == 0


def test_hazard_claim_pass_failure_skips_storage(tmp_path, clock, build, switch):
    """``claim_pass`` бросает: хранилище пропущено (ни удаления, ни ``advance_age_clock``),
    ``storage_errors.main.op == "purge"``, ``sweep_pass == {"main": False}``."""
    db = tmp_path / "documents.db"
    config = _switch_config(db)
    a = build(config)
    switch[0] = _BusyStamp
    b = build(config)
    _tick(a)  # A берёт отметку и ставит точку часов возраста
    _write8(a)
    assert _bounded(a.purge_expired) == 0  # ручной такт: точка часов после записей, отметку не трогает
    clock.advance(31 * _DAY)
    points = _points(db)

    assert _tick(b) == 0
    assert b.stats()["storage_errors"]["main"]["op"] == "purge"
    assert b.stats()["sweep_pass"] == {"main": False}
    assert _points(db) == points, "пропущенный проход поднял часы возраста"
    assert b.stats()["storages"]["main"]["age"] is None
    assert _rows(db) == 8
    assert _tick(a) == 8, "стенд: записи удалимы — плечо B не пустое"


_EVENTS: list = []


class _GatedPurgeStorage(MemoryStorage):
    """``purge`` пишет начало и конец и ждёт ``gate`` до 5 с; ``close`` пишет «close»."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.started = threading.Event()
        self.removed: object = None  # не None — purge бросает StorageFailure(removed=...)

    def purge(self, journal, *, older_than_ts=None, keep_last=None):
        _EVENTS.append("purge-start")
        self.started.set()
        if self.removed is not None:
            raise StorageFailure(
                "кусок отказал",
                action="purge",
                failure_cause="OperationalError",
                failure_code="SQLITE_BUSY",
                removed=self.removed,
            )
        self.gate.wait(5.0)
        _EVENTS.append("purge-end")
        return super().purge(journal, older_than_ts=older_than_ts, keep_last=keep_last)

    def close(self) -> None:
        _EVENTS.append("close")
        super().close()


_GATED_PURGE: list = []


def make_gated_purge(config: dict) -> _GatedPurgeStorage:
    storage = _GatedPurgeStorage()
    _GATED_PURGE.append(storage)
    return storage


def _gated_purge_journal():
    """Без ``Clock``: ``close`` ждёт по настоящим часам."""
    _EVENTS.clear()
    _GATED_PURGE.clear()
    return make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": f"{__name__}:make_gated_purge", "config": {}}},
            "journals": {"verdict": {"delivery": "sync", "retention_sec": 60}},
        }
    )


def test_hazard_closed_journal_never_starts_sweep_step_and_close_waits():
    """Закрытый журнал шаг уборки не начинает; ``close`` ждёт идущий шаг (порядок «начало, конец, close»)."""
    journal = _gated_purge_journal()
    try:
        journal.close()
        assert _bounded(lambda: journal.purge_periodic(3600.0), 10.0) == 0
        assert "purge-start" not in _EVENTS
        assert journal.stats()["sweep_pass"] == {}
    finally:
        reset_current_journal()

    journal = _gated_purge_journal()
    storage = _GATED_PURGE[-1]
    try:
        sweeper = threading.Thread(target=lambda: journal.purge_periodic(3600.0), daemon=True)
        sweeper.start()
        assert storage.started.wait(5.0), "стенд: уборка не дошла до purge"
        closer = threading.Thread(target=lambda: journal.close(2.0), daemon=True)
        closer.start()
        time.sleep(0.3)
        assert "close" not in _EVENTS, f"close не ждёт идущий шаг: {_EVENTS}"
        storage.gate.set()
        sweeper.join(10.0)
        closer.join(10.0)
        assert not sweeper.is_alive() and not closer.is_alive()
        assert _EVENTS == ["purge-start", "purge-end", "close"]
    finally:
        storage.gate.set()
        journal.close()
        reset_current_journal()


@pytest.mark.parametrize(("removed", "expected"), [(4000, 4000), (True, 0), (-3, 0)])
def test_hazard_purge_failure_counts_removed_chunks(removed, expected):
    """Отказ уборки после записанных кусков: ``removed`` идёт в ``purged`` и в возврат; ``True`` и ``-3`` — 0."""
    journal = _gated_purge_journal()
    _GATED_PURGE[-1].removed = removed
    try:
        assert _bounded(lambda: journal.purge_periodic(3600.0), 10.0) == expected
        row = journal.stats()["journals"]["verdict"]
        assert row["purged"] == expected
        assert row["last_error"]["op"] == "purge"
    finally:
        journal.close()
        reset_current_journal()


@pytest.mark.parametrize("interval", [0, -1.0, math.nan, math.inf, True])
def test_hazard_purge_periodic_rejects_bad_interval_before_storage(interval):
    """Негодный интервал — ``ValueError`` до любого вызова хранилища."""
    journal = _gated_purge_journal()
    try:
        with pytest.raises(ValueError):
            journal.purge_periodic(interval)
        assert _EVENTS == []
    finally:
        journal.close()
        reset_current_journal()
