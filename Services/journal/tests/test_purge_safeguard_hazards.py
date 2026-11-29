"""Опасности предохранителя уборки (задача 1.5f, тесты автора): гонки, повторный вход, порядок.

Источник ожиданий — ``contract-v1.md`` плана ``plans/2026-11-27_journal-unified-service``, «Дополнения
поправки 78» и П3 поправок 73, 74. Общее хранилище — настоящий SQL в ``tmp_path``; часы — подмена атрибута
``time`` модуля ``Services.journal.journal``. Вызовы, которые могут зависнуть, идут в daemon-потоке с дедлайном.
"""

from __future__ import annotations

import copy
import importlib
import logging
import sqlite3
import threading
from contextlib import closing

import pytest

from Services.documents.wiring import make_journal_storage
from Services.journal import policy
from Services.journal.wiring import make_journal_sink, reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
_HERE = "Services.journal.tests.test_purge_safeguard_hazards"

_DAY = 86_400
_MONTH = 2_592_000
_ONE_YEAR = 31_536_000
_TWO_YEARS = 63_072_000
_W0 = 1_795_046_400.0
_M0 = 1_000_000.0

_ADVANCE_RAISES: dict[str, bool] = {}
_GARBAGE_CLOCK: dict[str, bool] = {}
# Однократные крючки внутри такта у хранилища ``make_hooked``: ключ — путь файла.
_READ_HOOK: dict = {}
_ADVANCE_HOOK: dict = {}


class Clock:
    def __init__(self) -> None:
        self.wall = _W0
        self.mono = _M0
        self._lock = threading.Lock()

    def time(self) -> float:
        with self._lock:
            return self.wall

    def monotonic(self) -> float:
        with self._lock:
            return self.mono

    def sleep(self, seconds: float) -> None:
        return None

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.wall += seconds
            self.mono += seconds


def make_advance_raises(config: dict):
    """``advance_age_clock`` бросает, пока ``_ADVANCE_RAISES[путь]``."""
    store = make_journal_storage(config)
    real = store.advance_age_clock
    key = config["db_path"]

    def advance(*args):
        if _ADVANCE_RAISES.get(key):
            raise OSError("disk full")
        return real(*args)

    store.advance_age_clock = advance
    return store


def make_garbage_clock(config: dict):
    """``age_clock()`` отдаёт не конечное ``age``, пока ``_GARBAGE_CLOCK[путь]``."""
    store = make_journal_storage(config)
    real = store.age_clock
    key = config["db_path"]

    def age_clock():
        if _GARBAGE_CLOCK.get(key):
            return {"age": float("nan"), "wall": 0.0, "mono": None}
        return real()

    store.age_clock = age_clock
    return store


def make_hooked(config: dict):
    """Настоящий SQL; ``age_clock`` и ``advance_age_clock`` один раз зовут крючок теста (сосед тикает внутри такта)."""
    store = make_journal_storage(config)
    key = config["db_path"]
    real_read, real_advance = store.age_clock, store.advance_age_clock

    def age_clock():
        hook = _READ_HOOK.pop(key, None)
        return real_read() if hook is None else hook(real_read)

    def advance_age_clock(age, wall, mono, /):
        hook = _ADVANCE_HOOK.pop(key, None)
        return real_advance(age, wall, mono) if hook is None else hook(real_advance, age, wall, mono)

    store.age_clock = age_clock
    store.advance_age_clock = advance_age_clock
    return store


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    for registry in (_ADVANCE_RAISES, _GARBAGE_CLOCK, _READ_HOOK, _ADVANCE_HOOK):
        registry.clear()
    yield
    for registry in (_ADVANCE_RAISES, _GARBAGE_CLOCK, _READ_HOOK, _ADVANCE_HOOK):
        registry.clear()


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


def _run_threads(targets, timeout: float = 60.0) -> list[str]:
    errors: list[str] = []

    def wrap(fn):
        def run():
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
                errors.append(repr(exc))

        return run

    threads = [threading.Thread(target=wrap(fn), daemon=True) for fn in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout)
        assert not thread.is_alive(), f"поток не вернулся за {timeout} с"
    return errors


def _storage(path, factory: str = SQL_FACTORY) -> dict:
    return {"factory": factory, "config": {"db_path": str(path)}}


def _resolved(journals: dict, storages: dict, **config) -> dict:
    section = {
        "factory": SINK_FACTORY,
        "config": {"default_storage": next(iter(storages)), "storages": storages, "journals": journals, **config},
    }
    return policy.resolve_journal_config(section, None)


def _published(journals: dict, storages: dict, **config) -> dict:
    resolved = _resolved(journals, storages, **config)
    result = _bounded(lambda: policy.publish_policy(resolved))
    assert result["failed"] == {} and result["published"], result
    return resolved["config"]


def _verdict(retention: int = _MONTH, **extra) -> dict:
    return {"delivery": "sync", "retention_sec": retention, **extra}


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute(query, params).fetchall()


def _count(path, kind: str = "verdict") -> int:
    return _sql(path, "SELECT COUNT(*) FROM documents WHERE kind = ?", (kind,))[0][0]


def _points(path) -> list[tuple]:
    return _sql(path, 'SELECT "age", "pos" FROM journal_age ORDER BY "age"')


# -- гонки ---------------------------------------------------------------------------


def test_sweep_concurrent_with_writer_never_deletes_early(tmp_path, clock, build):
    """Писатель и такты на одном файле из двух потоков: за время меньше срока не удалено ничего.

    Точка часов берёт счётчик ``pos`` под замком записи: запись после точки имеет больший ``pos`` и точкой
    не покрыта. После срока удаляется ровно то, что покрыто точками; ``pos`` точек не убывает с ``age``.
    """
    db = tmp_path / "documents.db"
    process = build(_published({"verdict": _verdict()}, {"main": _storage(db)}))
    removed: list[int] = []
    start = threading.Barrier(2)

    def writer():
        start.wait(10)
        for i in range(200):
            assert process.record("verdict", f"e{i}") > 0

    def sweeper():
        start.wait(10)
        for _ in range(40):
            removed.append(process.purge_expired())
            clock.advance(3600)

    assert _run_threads([writer, sweeper]) == []
    assert sum(removed) == 0
    assert _count(db) == 200
    points = _points(db)
    assert [pos for _, pos in points] == sorted(pos for _, pos in points)

    # Такт после писателя (часы W0 + 40 ч) покрывает все 200. Первая точка — W0: за час до срока от неё
    # не удалено ничего; через срок от последней точки — удалено всё.
    assert _bounded(process.purge_expired) == 0
    clock.advance(_MONTH - 41 * 3600)
    assert _bounded(process.purge_expired) == 0
    clock.advance(41 * 3600)
    assert _bounded(process.purge_expired) == 200


def test_two_processes_on_one_storage_count_time_once(tmp_path, clock, build):
    """Два журнала на одном файле тактуют одновременно: время засчитано один раз, верх не убывает."""
    db = tmp_path / "documents.db"
    config = _published({"verdict": _verdict()}, {"main": _storage(db)})
    first, second = build(config), build(config)
    assert _bounded(first.purge_expired) == 0

    for _ in range(10):
        clock.advance(_DAY)
        barrier = threading.Barrier(2)

        def tick(journal, barrier=barrier):
            barrier.wait(10)
            journal.purge_expired()

        assert _run_threads([lambda: tick(first), lambda: tick(second)]) == []

    store = make_journal_storage({"db_path": str(db)})
    try:
        assert store.age_clock()["age"] == _W0 + 10 * _DAY
    finally:
        store.close()
    ages = [age for age, _ in _points(db)]
    assert ages == sorted(set(ages))
    assert first.stats()["clock_uncounted"] == 0
    assert second.stats()["clock_uncounted"] == 0


def test_stale_process_cannot_pull_age_down(tmp_path, clock, build):
    """Процесс со старым показанием часов (прочёл до соседа) пишет точку с верхом, а не со своим значением."""
    db = tmp_path / "documents.db"
    config = _published({"verdict": _verdict()}, {"main": _storage(db)})
    process = build(config)
    assert _bounded(process.purge_expired) == 0
    for i in range(3):
        assert process.record("verdict", f"e{i}") > 0
    store = make_journal_storage({"db_path": str(db)})
    try:
        assert store.advance_age_clock(_W0 + 40 * _DAY, _W0, _M0) == _W0 + 40 * _DAY  # сосед ушёл вперёд
        # Свой такт: верх 40 сут, точка не опускается к своему W0 и не помечает записи старыми.
        assert _bounded(process.purge_expired) == 0
        assert store.age_clock()["age"] == _W0 + 40 * _DAY
    finally:
        store.close()
    assert _count(db) == 3
    assert _W0 not in [age for age, pos in _points(db) if pos == 3]


# -- повторный вход ------------------------------------------------------------------


def test_log_handler_writing_journal_inside_tick_does_not_hang(tmp_path, clock, build):
    """Строка «не засчитано» уходит обработчику, который сам пишет в журнал: такт не виснет, запись есть."""
    db = tmp_path / "documents.db"
    process = build(_published({"verdict": _verdict(), "log": _verdict()}, {"main": _storage(db)}))
    assert _bounded(process.purge_expired) == 0

    class Reentrant(logging.Handler):
        def emit(self, record):
            if "не засчитано" in record.getMessage():
                process.record("log", "uncounted")

    handler = Reentrant()
    logger = logging.getLogger("Services.journal")
    logger.addHandler(handler)
    old_level = logger.level
    logger.setLevel(logging.INFO)
    try:
        clock.wall += 20 * _DAY
        assert _bounded(process.purge_expired, timeout=30.0) == 0
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
    assert _count(db, "log") == 1
    assert process.stats()["clock_uncounted"] == 1


# -- отказы и порядок ----------------------------------------------------------------


def test_advance_failure_keeps_neighbour_and_stats(tmp_path, clock, build):
    """``advance_age_clock`` бросил: такт не бросает, соседнее хранилище убрано и его часы подняты."""
    db_a, db_b = tmp_path / "a.db", tmp_path / "b.db"
    config = _published(
        {"first": _verdict(storage="a"), "second": _verdict(storage="b")},
        {"b": _storage(db_b, f"{_HERE}:make_advance_raises"), "a": _storage(db_a)},
    )
    process = build(config)
    assert _bounded(process.purge_expired) == 0
    assert process.record("first", "x") > 0
    assert process.record("second", "x") > 0
    assert _bounded(process.purge_expired) == 0
    age_b = process.stats()["storages"]["b"]["age"]
    _ADVANCE_RAISES[str(db_b)] = True
    clock.advance(31 * _DAY)

    assert _bounded(process.purge_expired) == 2  # удаление по уже записанным точкам у обоих
    entries = process.stats()["storages"]
    assert entries["b"]["age"] == age_b  # верх последнего удавшегося такта
    assert entries["a"]["age"] == _W0 + 31 * _DAY
    _ADVANCE_RAISES[str(db_b)] = False
    assert _bounded(process.purge_expired) == 0
    assert process.stats()["storages"]["b"]["age"] == _W0 + 31 * _DAY


def test_garbage_age_clock_applies_only_cap(tmp_path, clock, build):
    """Не конечное ``age`` в верхней точке — как отказ чтения: по сроку ничего, потолок действует."""
    db = tmp_path / "documents.db"
    process = build(
        _published({"verdict": _verdict(cap_rows=2)}, {"main": _storage(db, f"{_HERE}:make_garbage_clock")})
    )
    assert _bounded(process.purge_expired) == 0
    for i in range(2):
        assert process.record("verdict", f"e{i}") > 0
    assert _bounded(process.purge_expired) == 0
    clock.advance(31 * _DAY)
    assert process.record("verdict", "late") > 0
    _GARBAGE_CLOCK[str(db)] = True

    assert _bounded(process.purge_expired) == 1  # только потолок: 3 → 2
    assert [row[0] for row in _sql(db, "SELECT event FROM documents ORDER BY pos")] == ["e1", "late"]
    assert process.stats()["storage_errors"]["main"]["op"] == "purge"


@pytest.mark.parametrize("bad", ["600", True, float("inf"), float("nan"), -1, None])
def test_bad_clock_gap_key_falls_back_to_default(tmp_path, clock, build, caplog, bad):
    """Негодный ``clock_gap_max_sec`` — умолчание 5 184 000 и строка лога; разрыв ровно 60 сут засчитан."""
    db = tmp_path / "documents.db"
    caplog.set_level(logging.WARNING, logger="Services.journal")
    config = _published({"verdict": _verdict(_ONE_YEAR)}, {"main": _storage(db)}, clock_gap_max_sec=bad)
    before = build(config)
    assert _bounded(before.purge_expired) == 0
    before.close()
    assert [r.getMessage() for r in caplog.records if "clock_gap_max_sec" in r.getMessage()]
    clock.mono = 60.0
    clock.wall += 5_184_000
    after = build(config)
    assert _bounded(after.purge_expired) == 0
    assert after.stats()["storages"]["main"]["age"] == _W0 + 5_184_000


def test_stale_policy_applies_with_explicit_now_and_narrowed_call(tmp_path, clock, build):
    """П3 при явном ``now`` и при ``journal=``: больший срок; счётчик +1 за каждый вызов."""
    db = tmp_path / "documents.db"
    storages = {"main": _storage(db)}
    own = _resolved({"audit": _verdict(_TWO_YEARS)}, storages)["config"]
    _published({"audit": _verdict(_ONE_YEAR)}, storages)
    stale = build(own)
    assert stale.record("audit", "kept") > 0

    assert _bounded(lambda: stale.purge_expired(now=_W0 + 400 * _DAY)) == 0  # по политике удалилось бы
    assert _bounded(lambda: stale.purge_expired(now=_W0 + 400 * _DAY, journal="audit")) == 0
    assert stale.stats()["sweep_policy_mismatch"] == 2
    assert _bounded(lambda: stale.purge_expired(now=_W0 + 731 * _DAY, journal="audit")) == 1
    assert stale.stats()["sweep_policy_mismatch"] == 3


def test_seed_skips_rows_with_unproven_time(tmp_path):
    """Посев: строка с негодным ``ts`` в конце суток в точку не входит — её время не доказано (вопрос D)."""
    db = tmp_path / "seed.db"
    make_journal_storage({"db_path": str(db)}).close()
    with closing(sqlite3.connect(str(db), timeout=10.0)) as conn:
        conn.execute("DROP TABLE journal_age")
        for i, ts in enumerate([864_000.0, float("inf"), 950_400.0, 0.0], 1):
            conn.execute(
                "INSERT INTO documents (doc_id, kind, ts, source, summary, payload_json, pos) "
                "VALUES (?, 'verdict', ?, '', '', '{}', ?)",
                (f"d{i}", ts, i),
            )
        conn.execute("UPDATE journal_meta SET value = '4' WHERE key = 'pos'")
        conn.commit()
    store = make_journal_storage({"db_path": str(db)})
    try:
        assert _points(db) == [(864_000.0, 1), (950_400.0, 3)]
        # Строка 4 (ts 0) не покрыта ни одной точкой: по сроку не удаляется, пока такт не поставит точку.
        assert store.purge_aged("verdict", before_age=1e12, keep_last=None) == 3
        assert _sql(db, "SELECT pos FROM documents") == [(4,)]
    finally:
        store.close()


# -- вердикт CTO 2026-11-29: посев (В1) и сосед внутри такта (В2, В3) ---------------------


@pytest.mark.parametrize("bad_ts", [_W0 + 34_560_000, _W0 * 1000, 1e300])
def test_seed_ignores_rows_from_the_future(tmp_path, clock, build, monkeypatch, bad_ts):
    """В1: строка с ``ts`` позже часов открытия в посев не входит, верх часов возраста туда не уходит.

    Литералы — вердикт CTO: точки ``[(W0 − 3 сут, 2), (W0 − 1, 6)]``; такт — 0; +27 сут — 1; +3 сут — 3.
    """
    monkeypatch.setattr(importlib.import_module("Services.documents.store"), "time", clock)
    db = tmp_path / "documents.db"
    config = _published({"audit": _verdict(), "verdict": _verdict(_ONE_YEAR)}, {"main": _storage(db)})
    first = build(config)
    for name, ts in (
        ("audit", _W0 - 259_200),
        ("verdict", _W0 - 259_200),
        ("audit", _W0 - 60),
        ("verdict", _W0 - 60),
        ("audit", bad_ts),
        ("audit", _W0 - 1),
    ):
        assert first.record(name, "e", ts=ts) > 0
    first.close()

    second = build(config)
    assert _points(db) == [(1_794_787_200.0, 2), (1_795_046_399.0, 6)]
    assert _bounded(second.purge_expired) == 0
    clock.advance(27 * _DAY)
    assert _bounded(second.purge_expired) == 1
    clock.advance(3 * _DAY)
    assert _bounded(second.purge_expired) == 3
    assert _count(db, "verdict") == 2


def _top_age(path) -> float:
    store = make_journal_storage({"db_path": str(path)})
    try:
        return store.age_clock()["age"]
    finally:
        store.close()


@pytest.mark.parametrize(
    ("case", "expected"),
    [("before_read", 4200.0), ("before_advance", 4200.0), ("false_reboot", 3605.0)],
)
def test_neighbour_tick_inside_tick_counts_proven_time_once(tmp_path, clock, build, case, expected):
    """Сосед тикает внутри такта ``A`` (таблица CTO): после следующего такта без хода времени — доказанное время.

    ``before_read`` — между началом такта ``A`` и его ``age_clock()`` (В3); ``before_advance`` — перед его
    ``advance_age_clock`` (В2); ``false_reboot`` — стенные +20 сут до такта ``A``, исправлены до соседа (В3).
    """
    db = tmp_path / "documents.db"
    plain = _published({"audit": _verdict()}, {"main": _storage(db)})
    hooked = copy.deepcopy(plain)
    hooked["storages"]["main"]["factory"] = f"{_HERE}:make_hooked"
    first, neighbour = build(hooked), build(plain)
    assert _bounded(first.purge_expired) == 0  # точка (W0, wall W0, mono M0)
    if case == "false_reboot":
        clock.wall += 20 * _DAY
    clock.advance(3600)

    def read_hook(real):
        if case == "false_reboot":
            clock.wall -= 20 * _DAY
            clock.advance(5)
        else:
            clock.advance(600)
        neighbour.purge_expired()
        return real()

    def advance_hook(real, age, wall, mono):
        clock.advance(600)
        neighbour.purge_expired()
        return real(age, wall, mono)

    if case == "before_advance":
        _ADVANCE_HOOK[str(db)] = advance_hook
    else:
        _READ_HOOK[str(db)] = read_hook
    assert _bounded(first.purge_expired) == 0
    assert _READ_HOOK == {} and _ADVANCE_HOOK == {}  # крючок сработал
    assert _bounded(neighbour.purge_expired) == 0  # время не идёт
    assert _top_age(db) - _W0 == expected
