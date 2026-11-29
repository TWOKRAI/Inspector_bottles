"""Предохранитель уборки: часы возраста хранилища, политика не своей ревизии (задача 1.5f, слепой RED).

Источник ожиданий — ``tasks/1.5f.md`` и ``contract-v1.md`` плана
``plans/2026-11-27_journal-unified-service``: «Дополнения поправки 78» («Инвариант», «Хранимое состояние,
ключ, порт», «Правило такта», «Литералы REDS 1.5f») и П3 поправок 73 и 74. Реализации при написании не было.

Часы — подмена атрибута ``time`` модуля ``Services.journal.journal``; настоящих пауз нет. Общее хранилище —
настоящий SQL (``Services/documents/store.py``) в ``tmp_path``. Все ожидаемые значения — литералы.
Ещё не существующие имена берутся внутри тестов: каждый тест краснеет отдельно.

«Такт» — ``purge_expired()``. «``advance``» — стенные и монотонные часы вместе («+N» контракта).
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
MEMORY_FACTORY = "Services.journal.memory_storage:make"
_HERE = "Services.journal.tests.test_purge_safeguard"

_DAY = 86_400
_MONTH = 2_592_000  # 30 сут
_ONE_YEAR = 31_536_000
_TWO_YEARS = 63_072_000
_W0 = 1_795_046_400.0  # начальные стенные часы (литерал RED 7; полночь UTC)
_M0 = 1_000_000.0  # начальные монотонные: «перезагрузка» ставит 60.0, это меньше

# Журнал вызовов часов возраста и переключатель отказа у двойников; ключ — путь файла.
_AGE_CALLS: dict[str, list[str]] = {}
_AGE_RAISES: dict[str, bool] = {}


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


# -- фабрики-двойники: настоящий SQL, обёрнуты только методы часов возраста ------------


def make_spy_age(config: dict):
    """Считает вызовы ``age_clock`` и ``advance_age_clock``; поведение хранилища не меняет."""
    store = make_journal_storage(config)
    calls = _AGE_CALLS.setdefault(config["db_path"], [])
    for name in ("age_clock", "advance_age_clock"):
        real = getattr(store, name, None)
        if real is not None:
            setattr(store, name, _counted(real, name, calls))
    return store


def _counted(real, name: str, calls: list[str]):
    def call(*args, **kwargs):
        calls.append(name)
        return real(*args, **kwargs)

    return call


def make_toggle_age(config: dict):
    """``age_clock()`` бросает, пока ``_AGE_RAISES[путь]``."""
    store = make_journal_storage(config)
    real = getattr(store, "age_clock", None)
    if real is not None:
        key = config["db_path"]

        def age_clock():
            if _AGE_RAISES.get(key):
                raise OSError("age clock unreadable")
            return real()

        store.age_clock = age_clock
    return store


# -- инструменты -------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    _AGE_CALLS.clear()
    _AGE_RAISES.clear()
    yield
    _AGE_CALLS.clear()
    _AGE_RAISES.clear()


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


def _tick(journal) -> int:
    return _bounded(journal.purge_expired)


def _sql_storage(path, factory: str = SQL_FACTORY) -> dict:
    return {"factory": factory, "config": {"db_path": str(path)}}


def _passport(retention: int, **extra) -> dict:
    return {"delivery": "sync", "retention_sec": retention, **extra}


def _resolved(journals: dict, storages: dict, *, default: str = "main", **config) -> dict:
    section = {
        "factory": SINK_FACTORY,
        "config": {"default_storage": default, "storages": storages, "journals": journals, **config},
    }
    return policy.resolve_journal_config(section, None)


def _published(journals: dict, storages: dict, *, default: str = "main", **config) -> dict:
    """Опубликовать политику и вернуть конфиг сборки той же ревизии."""
    resolved = _resolved(journals, storages, default=default, **config)
    result = _bounded(lambda: policy.publish_policy(resolved))
    assert result["failed"] == {} and result["published"], result
    return resolved["config"]


def _verdict_config(db, retention: int = _MONTH, **extra) -> dict:
    return _published({"verdict": _passport(retention, **extra)}, {"main": _sql_storage(db)})


def _write(journal, name: str, count: int, prefix: str = "e") -> None:
    for i in range(count):
        assert journal.record(name, f"{prefix}{i}") > 0


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute(query, params).fetchall()


def _events(path, kind: str = "verdict") -> list[str]:
    return [row[0] for row in _sql(path, "SELECT event FROM documents WHERE kind = ? ORDER BY pos", (kind,))]


def _entry(journal, storage: str = "main") -> dict:
    return journal.stats()["storages"][storage]


def _age_clock(db) -> dict | None:
    store = make_journal_storage({"db_path": str(db)})
    try:
        assert hasattr(store, "age_clock"), "у DocumentStore нет age_clock (порт IAgeClock, 1.5f)"
        return store.age_clock()
    finally:
        store.close()


def _age_points(db) -> list[tuple]:
    return _sql(db, 'SELECT "age", "pos", "wall", "mono" FROM journal_age ORDER BY "age"')


def _aged_rows(config: dict, clock: Clock, build) -> float | None:
    """8 записей возраста 15 сут по часам возраста, процесс закрыт; возврат — ``age`` из ``stats()``."""
    first = build(config)
    assert _tick(first) == 0
    _write(first, "verdict", 8)
    assert _tick(first) == 0
    clock.advance(15 * _DAY)
    assert _tick(first) == 0
    age = _entry(first).get("age")
    first.close()
    return age


# -- RED 1 --------------------------------------------------------------------------------


def test_forward_jump_while_running_keeps_rows(tmp_path, clock, build, caplog):
    """Стенные часы прыгнули вперёд на ходу: по сроку не удаляется; память держится монотонными часами."""
    from Services.journal.interfaces import STATS_KEYS

    db = tmp_path / "documents.db"
    process = build(_verdict_config(db))
    memory = build(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": MEMORY_FACTORY, "config": {}}},
            "journals": {"memo": _passport(_MONTH)},
        }
    )
    caplog.set_level(logging.INFO, logger="Services.journal")

    def uncounted_lines() -> list[str]:
        return [r.getMessage() for r in caplog.records if "не засчитано" in r.getMessage()]

    assert _tick(process) == 0
    _write(process, "verdict", 8)
    _write(memory, "memo", 8)
    assert (_tick(process), _tick(memory)) == (0, 0)
    clock.advance(15 * _DAY)
    assert (_tick(process), _tick(memory)) == (0, 0)
    assert uncounted_lines() == []

    # Прошёл час (оба вида часов), и стенные часы прыгнули ещё на 20 сут. Только при таком чтении
    # «wall +20 сут, mono +3600» литерал age_lag_sec == 1 728 000.0 сходится с определением w - age.
    clock.advance(3600)
    clock.wall += 20 * _DAY
    assert _tick(process) == 0, "скачок стенных часов состарил записи"
    assert len(_events(db)) == 8
    stats = process.stats()
    assert stats["clock_uncounted"] == 1
    assert "clock_uncounted" in STATS_KEYS
    assert stats["storages"]["main"]["age"] == pytest.approx(1_796_346_000.0, abs=1)
    assert stats["storages"]["main"]["age_lag_sec"] == pytest.approx(1_728_000.0, abs=1)
    line = "хранилище журнала 'main': часы ПК разошлись с часами возраста на +20.0 сут — не засчитано"
    assert uncounted_lines() == [line]
    # Плечо 2 — хранилище в памяти (без IAgeClock).
    assert _tick(memory) == 0, "память: скачок стенных часов состарил записи"
    assert len(memory.read({"journal": "memo"})["records"]) == 8

    clock.advance(16 * _DAY)
    assert _tick(process) == 8
    assert _events(db) == []
    # Одна строка на событие: следующий такт считает от нового wall.
    assert uncounted_lines() == [line]
    assert process.stats()["clock_uncounted"] == 1
    # КОНТРОЛЬ памяти: срок прошёл и по монотонным часам — удаляется.
    assert _tick(memory) == 8


# -- RED 2 --------------------------------------------------------------------------------


def test_new_process_same_boot_after_jump(tmp_path, clock, build):
    """Процесс, запущенный после скачка в той же загрузке, засчитывает только монотонное время."""
    db = tmp_path / "documents.db"
    config = _verdict_config(db)
    age_first = _aged_rows(config, clock, build)

    clock.wall += 20 * _DAY
    clock.mono += 600
    second = build(config)
    assert _tick(second) == 0, "новый процесс поверил скачку стенных часов"
    assert len(_events(db)) == 8
    assert _entry(second)["age"] - age_first == pytest.approx(600.0, abs=0.1)


# -- RED 3 --------------------------------------------------------------------------------


def test_reboot_gap_counted_up_to_limit(tmp_path, clock, build):
    """Через перезагрузку засчитывается разрыв стенных часов от 0 до ``clock_gap_max_sec`` включительно."""
    # Плечо 1: 21 сут простоя засчитаны — записи 15 + 21 > 30 сут удалены первым тактом.
    db = tmp_path / "gap21.db"
    config = _verdict_config(db)
    _aged_rows(config, clock, build)
    clock.mono = 60.0
    clock.wall += 21 * _DAY
    assert _tick(build(config)) == 8
    assert _events(db) == []

    # Плечо 2: 61 сут — не засчитаны, действует только потолок. Потолок публикуется после набора
    # возраста: при cap_rows с самого начала первые такты уже оставили бы 5 записей.
    clock.wall, clock.mono = _W0, _M0
    db = tmp_path / "gap61.db"
    age_before = _aged_rows(_verdict_config(db), clock, build)
    clock.mono = 60.0
    clock.wall += 61 * _DAY
    capped = build(_verdict_config(db, cap_rows=5))
    assert _tick(capped) == 3, "разрыв сверх предела засчитан"
    assert _events(db) == ["e3", "e4", "e5", "e6", "e7"]
    assert age_before == 1_796_342_400.0
    assert _entry(capped)["age"] == 1_796_342_400.0
    assert capped.stats()["clock_uncounted"] == 1

    # Обе стороны границы: умолчание 5 184 000 и ключ конфига clock_gap_max_sec.
    cases = (
        ({}, 5_184_000, 5_184_000.0),
        ({}, 5_184_001, 0.0),
        ({"clock_gap_max_sec": 86_400}, 86_400, 86_400.0),
        ({"clock_gap_max_sec": 86_400}, 86_401, 0.0),
    )
    for index, (extra, gap, grown) in enumerate(cases):
        clock.wall, clock.mono = _W0, _M0
        db = tmp_path / f"limit{index}.db"
        config = _published({"verdict": _passport(_ONE_YEAR)}, {"main": _sql_storage(db)}, **extra)
        before = build(config)
        assert _tick(before) == 0
        before.close()
        clock.mono = 60.0
        clock.wall += gap
        after = build(config)
        assert _tick(after) == 0
        assert _entry(after)["age"] - _W0 == grown, f"ключ {extra}, разрыв {gap}"


# -- RED 4 --------------------------------------------------------------------------------


def test_clock_behind_then_fixed_never_ages_rows(tmp_path, clock, build):
    """Часы 2000 года при загрузке, затем исправлены: записи старятся только доказанным временем."""
    db = tmp_path / "documents.db"
    config = _verdict_config(db)
    first = build(config)
    assert _tick(first) == 0
    first.close()

    clock.mono = 60.0
    clock.wall = 946_684_800.0
    second = build(config)
    _write(second, "verdict", 5)
    # КОНТРОЛЬ установки: записи действительно написаны по неверным часам.
    assert _sql(db, "SELECT ts FROM documents") == [(946_684_800.0,)] * 5
    # Такт при часах позади: отрицательный разрыв — 0, часы возраста не идут назад.
    assert _tick(second) == 0
    entry = _entry(second)
    assert entry.get("age") == 1_795_046_400.0
    assert entry.get("age_lag_sec") == -848_361_600.0

    clock.mono += 180.0
    clock.wall = _W0 + 180.0
    for _ in range(2):
        clock.advance(3600)
        assert _tick(second) == 0, "исправление часов состарило записи"
    clock.advance(29 * _DAY)
    assert _tick(second) == 0
    assert len(_events(db)) == 5
    clock.advance(2 * _DAY)
    assert _tick(second) == 5
    assert _events(db) == []


# -- RED 5 --------------------------------------------------------------------------------


def test_writer_ts_not_used_for_age(tmp_path, clock, build):
    """``ts`` писателя (0, −400 сут, +400 сут) на удаление по сроку не влияет."""
    db = tmp_path / "documents.db"
    process = build(_verdict_config(db))
    assert _tick(process) == 0
    for event, ts in (("zero", 0.0), ("past", _W0 - 400 * _DAY), ("future", _W0 + 400 * _DAY)):
        assert process.append({"journal": "verdict", "event": event, "ts": ts}) is True
    # КОНТРОЛЬ установки: ts писателя лёг в файл как есть.
    assert _sql(db, "SELECT ts FROM documents ORDER BY pos") == [(0.0,), (1_760_486_400.0,), (1_829_606_400.0,)]

    assert _tick(process) == 0, "запись удалена по ts писателя"
    assert _events(db) == ["zero", "past", "future"]
    clock.advance(31 * _DAY)
    assert _tick(process) == 3
    assert _events(db) == []


# -- RED 6 --------------------------------------------------------------------------------


def test_explicit_now_and_narrowed_call_leave_age_clock(tmp_path, clock, build):
    """Явный ``now`` часы возраста не читает и не двигает; вызов с ``journal=`` читает, но не двигает."""
    db = tmp_path / "documents.db"
    config = _published({"verdict": _passport(_MONTH)}, {"main": _sql_storage(db, f"{_HERE}:make_spy_age")})
    process = build(config)
    calls = _AGE_CALLS[str(db)]
    assert _tick(process) == 0
    _write(process, "verdict", 4)
    before = _age_clock(db)
    assert before is not None

    calls.clear()
    assert _bounded(lambda: process.purge_expired(now=_W0 + 400 * _DAY)) == 4
    assert calls == []
    assert _age_clock(db) == before

    clock.advance(3600)
    calls.clear()
    assert _bounded(lambda: process.purge_expired(journal="verdict")) == 0
    assert "advance_age_clock" not in calls
    assert _age_clock(db) == before
    assert _tick(process) == 0
    assert _age_clock(db)["age"] - before["age"] == pytest.approx(3600.0, abs=1e-3)

    # «То же вычисление и удаление»: суженный вызов удаляет по часам возраста и всё равно их не двигает.
    _write(process, "verdict", 2, "late")
    assert _tick(process) == 0
    clock.advance(31 * _DAY)
    frozen = _age_clock(db)
    calls.clear()
    assert _bounded(lambda: process.purge_expired(journal="verdict")) == 2
    assert "advance_age_clock" not in calls
    assert _age_clock(db) == frozen


# -- RED 7 --------------------------------------------------------------------------------


def test_deliberate_shortening_applies_first_sweep(tmp_path, clock, build):
    """Срок 1 год → 30 сут: первый такт пересобранного процесса удаляет всё, что старше 30 сут."""
    clock.wall = 1_795_046_400.0
    db = tmp_path / "documents.db"
    long_lived = build(_verdict_config(db, _ONE_YEAR))
    for i in range(60):
        assert long_lived.record("verdict", f"e{i:02d}") > 0
        assert _tick(long_lived) == 0
        clock.advance(_DAY)
    long_lived.close()

    shortened = build(_verdict_config(db, _MONTH))
    clock.advance(3600)
    assert _tick(shortened) == 31
    assert _events(db) == [f"e{i:02d}" for i in range(31, 60)]
    # Удаление шло по часам возраста, набранным тактами, а не по ts.
    entry = _entry(shortened)
    assert entry.get("age") == 1_800_234_000.0
    assert entry.get("age_lag_sec") == 0.0


# -- RED 8 --------------------------------------------------------------------------------


def test_stale_policy_keeps_lengthened_retention(tmp_path, clock, build):
    """П3: в файле политика не своей ревизии — действует больший из двух сроков."""
    from Services.journal.interfaces import STATS_KEYS

    # (срок сборки процесса, срок политики в файле): больший берётся с любой стороны.
    for index, (own, published) in enumerate(((_TWO_YEARS, _ONE_YEAR), (_ONE_YEAR, _TWO_YEARS))):
        db = tmp_path / f"p3-{index}.db"
        storages = {"main": _sql_storage(db)}
        own_config = _resolved({"audit": _passport(own)}, storages)["config"]
        file_config = _published({"audit": _passport(published)}, storages)
        stale = build(own_config)
        assert stale.record("audit", "kept") > 0
        for step in range(11):
            clock.advance(50 * _DAY)
            assert _tick(stale) == 0, f"плечо {index}: удалено на такте {step + 1}"
        assert _events(db, "audit") == ["kept"]
        assert stale.stats()["sweep_policy_mismatch"] == 11
        assert "sweep_policy_mismatch" in STATS_KEYS
        assert _entry(stale)["policy_current"] is False

        if index == 0:
            # КОНТРОЛЬ: процесс той же ревизии, что и политика файла (1 год), тот же путь.
            current = build(file_config)
            assert _tick(current) == 1
            assert _events(db, "audit") == []
            assert current.stats()["sweep_policy_mismatch"] == 0
            assert _entry(current)["policy_current"] is True


# -- RED 9 --------------------------------------------------------------------------------


def _file_14(path, ts_values: list[float], *, numbered: bool) -> None:
    """Файл 1.4 без ``journal_age`` со строками, вставленными мимо хранилища."""
    make_journal_storage({"db_path": str(path)}).close()
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        conn.execute("DROP TABLE IF EXISTS journal_age")
        for i, ts in enumerate(ts_values, 1):
            conn.execute(
                "INSERT INTO documents (doc_id, kind, ts, source, summary, payload_json, pos) "
                "VALUES (?, 'verdict', ?, '', '', '{}', ?)",
                (f"d{i}", ts, i if numbered else 0),
            )
        if numbered:
            conn.execute("UPDATE journal_meta SET value = ? WHERE key = 'pos'", (str(len(ts_values)),))
        conn.commit()


def test_age_clock_port_and_seed(tmp_path):
    """Порт ``IAgeClock`` на настоящем файле: верх не убывает, гонка, прореживание, посев."""
    interfaces = importlib.import_module("Services.journal.interfaces")
    assert hasattr(interfaces, "IAgeClock"), "в Services.journal.interfaces нет порта IAgeClock (1.5f)"

    opened = []

    def open_store(path):
        store = make_journal_storage({"db_path": str(path)})
        opened.append(store)
        return store

    try:
        db = tmp_path / "port.db"
        first = open_store(db)
        assert isinstance(first, interfaces.IAgeClock)
        assert first.age_clock() is None

        def add_documents(count: int) -> None:
            for _ in range(count):
                assert first.append({"kind": "verdict", "ts": 1.0}) is True

        add_documents(3)
        assert first.advance_age_clock(100.0, 1_000.0, 10.0) == 100.0
        assert first.age_clock() == {"age": 100.0, "wall": 1_000.0, "mono": 10.0}
        assert _age_points(db) == [(100.0, 3, 1_000.0, 10.0)]
        add_documents(2)
        # Меньшее значение не пишет ничего (В2, вердикт CTO): верхняя точка прежняя целиком.
        assert first.advance_age_clock(50.0, 2_000.0, 20.0) == 100.0
        state = first.age_clock()
        assert state == {"age": 100.0, "wall": 1_000.0, "mono": 10.0}
        assert type(state["age"]) is float
        assert _age_points(db) == [(100.0, 3, 1_000.0, 10.0)]

        # Два объекта на одном файле в двух потоках.
        second = open_store(db)
        barrier = threading.Barrier(2)
        returned: dict[float, float] = {}
        errors: list[str] = []

        def advance(store, age: float) -> None:
            try:
                barrier.wait(timeout=10.0)
                returned[age] = store.advance_age_clock(age, age, age)
            except Exception as exc:  # noqa: BLE001 — переносится в поток теста
                errors.append(repr(exc))

        threads = [
            threading.Thread(target=advance, args=(first, 200.0), daemon=True),
            threading.Thread(target=advance, args=(second, 300.0), daemon=True),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30.0)
            assert not thread.is_alive(), "advance_age_clock не вернулся за 30 с"
        assert errors == []
        assert returned[300.0] == 300.0
        assert returned[200.0] in (200.0, 300.0)  # зависит от того, кто успел первым
        assert first.age_clock()["age"] == 300.0
        # Тот же случай в заданном порядке: сосед с меньшим значением пишет вторым.
        assert first.advance_age_clock(250.0, 3_000.0, 30.0) == 300.0
        assert second.age_clock() == {"age": 300.0, "wall": 300.0, "mono": 300.0}
        assert 250.0 not in [row[0] for row in _age_points(db)]

        # Прореживание: 200 точек с шагом в час.
        thin_db = tmp_path / "thin.db"
        thin = open_store(thin_db)

        def advance_hourly() -> None:
            for i in range(200):
                value = float(i * 3600)
                thin.advance_age_clock(value, value, value)

        _bounded(advance_hourly)
        ages = [row[0] for row in _age_points(thin_db)]
        assert len(ages) == 171
        assert ages[:3] == [82_800.0, 108_000.0, 111_600.0]  # в старых сутках остаётся наибольшая
        assert ages[-1] == 716_400.0

        # Посев файла 1.4: строки без номера нумеруются по ts, затем точка на сутки.
        seed_db = tmp_path / "seed.db"
        _file_14(seed_db, [864_000.0, 432_000.0, 950_400.0], numbered=False)
        seeded = open_store(seed_db)
        assert _sql(seed_db, "SELECT ts, pos FROM documents ORDER BY pos") == [
            (432_000.0, 1),
            (864_000.0, 2),
            (950_400.0, 3),
        ]
        expected = [
            (432_000.0, 1, 432_000.0, None),
            (864_000.0, 2, 864_000.0, None),
            (950_400.0, 3, 950_400.0, None),
        ]
        assert _age_points(seed_db) == expected
        assert seeded.age_clock() == {"age": 950_400.0, "wall": 950_400.0, "mono": None}
        open_store(seed_db)  # повторное открытие посев не повторяет
        assert _age_points(seed_db) == expected

        # Бегущий максимум ts по pos, только конечные ts > 0 (порядок pos не равен порядку ts).
        running_db = tmp_path / "running.db"
        _file_14(running_db, [float("inf"), 0.0, 864_000.0, 432_000.0, 950_400.0], numbered=True)
        open_store(running_db)
        assert _age_points(running_db) == [
            (864_000.0, 4, 864_000.0, None),
            (950_400.0, 5, 950_400.0, None),
        ]
    finally:
        for store in opened:
            store.close()


# -- RED 10 -------------------------------------------------------------------------------


def test_two_storages_independent_and_failure_isolated(tmp_path, clock, build):
    """``age_clock()`` одного хранилища бросает: у него только потолок, соседнее убирается по сроку."""
    db_a, db_b = tmp_path / "a.db", tmp_path / "b.db"
    config = _published(
        # Журнал отказывающего хранилища — первым: его отказ не должен останавливать такт.
        {"second": _passport(_MONTH, storage="b", cap_rows=5), "first": _passport(_MONTH, storage="a")},
        {"a": _sql_storage(db_a), "b": _sql_storage(db_b, f"{_HERE}:make_toggle_age")},
        default="a",
    )
    process = build(config)
    assert _tick(process) == 0
    _write(process, "first", 4, "a")
    _write(process, "second", 5, "old")
    assert _tick(process) == 0
    age_before = _entry(process, "a").get("age")
    clock.advance(31 * _DAY)
    _write(process, "second", 3, "new")
    _AGE_RAISES[str(db_b)] = True

    removed = _tick(process)

    assert removed == 7, "ожидалось: 4 из a по сроку и 3 из b по потолку"
    assert _events(db_a, "first") == []
    # У b по сроку не удалено ничего, хотя «old» старше срока: остались две из них.
    assert _events(db_b, "second") == ["old3", "old4", "new0", "new1", "new2"]
    assert _entry(process, "a")["age"] - age_before == 2_678_400.0
    errors = process.stats()["storage_errors"]
    assert errors["a"] is None
    assert errors["b"]["op"] == "purge"
