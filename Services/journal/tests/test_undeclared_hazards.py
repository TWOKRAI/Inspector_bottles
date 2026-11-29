"""Тесты рисков исполнителя 1.5g: края окна ``ts``, отказа необъявленному и потолка памяти.

Приёмка задачи — ``test_undeclared_and_memory_cap.py`` (слепой тестер). Здесь — то, что видно из реализации:
собственный ``ts`` журнала и окно, одна выключенная граница, негодные значения окна, сводки серий, имена с общим
началом, гонки на наборе из 32 имён и на потолке, строки лога вне замков, большая пачка и отметка ``lost``.
Ожидаемые значения — литералы. Всё, что может зависнуть, идёт в daemon-потоке с дедлайном 20 с.
"""

from __future__ import annotations

import importlib
import logging
import threading
import time

import pytest

from Services.journal import make_journal_sink
from Services.journal.memory_storage import MemoryStorage
from Services.journal.wiring import reset_current_journal

MEMORY = {"factory": "Services.journal.memory_storage:make", "config": {}}
SLOW_VERIFIER = "Services.journal.tests.test_undeclared_hazards:make_ok_verifier"
NOW = 1_800_000_000.0


class _OkVerifier:
    def verify(self, request: dict, /) -> dict:
        return {"check": "ok"}


def make_ok_verifier(config: dict) -> _OkVerifier:
    return _OkVerifier()


class _Clock:
    """Замена ``Services.journal.journal.time``: ``time()`` = ``now``, каждый вызов двигает его на ``step``."""

    def __init__(self, step: float = 0.0) -> None:
        self.now = NOW
        self.step = step

    def time(self) -> float:
        value = self.now
        self.now += self.step
        return value

    def __getattr__(self, name: str):
        return getattr(time, name)


def _bounded(fn, timeout: float = 20.0):
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _clock(monkeypatch, step: float = 0.0) -> _Clock:
    clock = _Clock(step)
    monkeypatch.setattr(importlib.import_module("Services.journal.journal"), "time", clock)
    return clock


@pytest.fixture
def build():
    made: list = []

    def _build(journals: dict | None = None, **extra):
        config = {"default_storage": "mem", "storages": {"mem": MEMORY}, "journals": journals or {"known": {}}}
        journal = _bounded(lambda: make_journal_sink({**config, **extra}))
        made.append(journal)
        return journal

    yield _build
    for journal in made:
        _bounded(journal.close)
    reset_current_journal()


@pytest.fixture
def logs(caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    return lambda: [r.getMessage() for r in caplog.records if r.name.startswith("Services.")]


class _Hook(logging.Handler):
    """Обработчик, зовущий ``action`` на первой строке ``Services.*``; ``handle`` без замка обработчика."""

    def __init__(self, action) -> None:
        super().__init__(logging.DEBUG)
        self.action = action
        self.lines: list[str] = []

    def handle(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("Services."):
            self.lines.append(record.getMessage())
            if len(self.lines) == 1:
                self.action()
        return True


@pytest.fixture
def hook(caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    logger = logging.getLogger("Services")
    added: list[_Hook] = []

    def _add(action) -> _Hook:
        handler = _Hook(action)
        logger.addHandler(handler)
        added.append(handler)
        return handler

    yield _add
    for handler in added:
        logger.removeHandler(handler)


def _ts_of_all(journal, name: str = "known") -> list[float]:
    page = _bounded(lambda: journal.read({"journal": name, "limit": 1000}))
    assert page["error"] is None, page["error"]
    return [record["ts"] for record in page["records"]]


# -- окно ts -----------------------------------------------------------------------


def test_window_does_not_touch_journals_own_ts(build, monkeypatch):
    """``ts``, поставленный журналом, окном не проверяется: часы ушли между разбором и сверкой."""
    _clock(monkeypatch, step=10.0)
    journal = build(
        ts_past_max_sec=0,
        ts_future_max_sec=0,
        author_verifier={"factory": SLOW_VERIFIER, "config": {}},
    )

    assert _bounded(lambda: journal.record("known", "no_ts")) > 0
    assert journal.stats()["bad_field_values"] == 0
    assert _bounded(lambda: journal.record("known", "bad_ts", ts="вчера")) > 0

    assert journal.stats()["bad_field_values"] == 1  # только «ts не число», без второго раза от окна


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        ({"ts_past_max_sec": 100}, [NOW, NOW + 1_000_000.0]),
        ({"ts_future_max_sec": 100}, [0.0, NOW]),
        ({"ts_past_max_sec": None, "ts_future_max_sec": None}, [0.0, NOW + 1_000_000.0]),
    ],
    ids=["past_only", "future_only", "both_none"],
)
def test_one_sided_window(build, monkeypatch, window, expected):
    _clock(monkeypatch)
    journal = build(**window)

    def write() -> None:
        journal.record("known", "old", ts=0.0)
        journal.record("known", "new", ts=NOW + 1_000_000.0)

    _bounded(write)

    assert _ts_of_all(journal) == expected


@pytest.mark.parametrize("key", ["ts_past_max_sec", "ts_future_max_sec"])
@pytest.mark.parametrize(
    ("value", "type_name"),
    [(True, "bool"), (float("nan"), "float"), (float("inf"), "float"), (-1, "int"), (10**400, "int"), ([], "list")],
    ids=["bool", "nan", "inf", "negative", "huge", "list"],
)
def test_bad_window_value_switches_rule_off(build, logs, monkeypatch, key, value, type_name):
    _clock(monkeypatch)
    journal = build(**{key: value})

    lines = logs()
    assert len(lines) == 1, lines
    assert key in lines[0] and type_name in lines[0], lines[0]

    _bounded(lambda: journal.record("known", "old", ts=0.0))
    _bounded(lambda: journal.record("known", "new", ts=NOW + 1_000_000.0))
    assert _ts_of_all(journal) == [0.0, NOW + 1_000_000.0]


def test_series_summary_is_not_checked_again(build, monkeypatch):
    clock = _clock(monkeypatch)
    journal = build({"known": {"collapse_events": ["x"], "collapse_sec": 60}}, ts_past_max_sec=100)

    def write() -> None:
        journal.record("known", "x", ts=NOW)
        journal.record("known", "x", ts=NOW)
        clock.now = NOW + 10_000.0  # к сводке ts последнего повтора уже за окном
        journal.flush()

    _bounded(write)

    assert _ts_of_all(journal) == [NOW, NOW]
    assert journal.stats()["bad_field_values"] == 0


# -- отказ необъявленному ----------------------------------------------------------


def test_names_sharing_first_128_chars_get_one_line(build, logs, caplog):
    journal = build(undeclared="reject")
    caplog.clear()

    _bounded(lambda: [journal.record("n" * 128 + tail, "x") for tail in ("a", "b", "c")])

    assert len(logs()) == 1, logs()
    assert journal.stats()["undeclared_rejected"] == 3


def test_surrogate_name_line_is_encodable(build, logs, caplog):
    journal = build(undeclared="reject")
    caplog.clear()

    assert _bounded(lambda: journal.record("bad\udcff", "x")) == 0

    [line] = logs()
    line.encode("utf-8")  # не бросает
    assert "bad?" in line


class _SaltedStr(str):
    """Имя писателя со своим ``__hash__``: по нему объявленное не находится, а новое состояние создалось бы."""

    __slots__ = ()

    def __hash__(self) -> int:
        return 1


def test_str_subclass_name_does_not_create_state(build):
    journal = build(undeclared="reject")

    assert _bounded(lambda: journal.record(_SaltedStr("known"), "x")) > 0
    assert _bounded(lambda: journal.append_records([{"kind": _SaltedStr("known")}])) == 1

    assert list(journal.stats()["journals"]) == ["known"]
    assert journal.stats()["unknown_journal_writes"] == 0


@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
def test_reject_line_is_outside_stats_lock(build, hook, closed):
    """Обработчик строки зовёт ``stats()`` и пишет то же имя: под ``_stats_lock`` это зависание."""
    journal = build(undeclared="reject")
    if closed:
        _bounded(journal.close)
    seen: list[int] = []

    def action() -> None:
        seen.append(journal.stats()["undeclared_rejected"])
        journal.record("typo", "x")

    handler = hook(action)

    assert _bounded(lambda: journal.record("typo", "x"), timeout=5.0) == 0

    assert seen == [1]
    assert len(handler.lines) == 1, handler.lines
    assert journal.stats()["undeclared_rejected"] == 2


def test_32_lines_under_concurrent_rejects(build, logs, caplog):
    journal = build(undeclared="reject")
    caplog.clear()
    gate = threading.Barrier(8)

    def worker(index: int) -> None:
        gate.wait(10)
        for number in range(200):
            journal.record(f"w{index}_{number}", "x")

    def run() -> None:
        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    _bounded(run)

    assert len(logs()) == 32, len(logs())
    assert journal.stats()["undeclared_rejected"] == 1600
    assert list(journal.stats()["journals"]) == ["known"]


def test_prebuilt_config_object_keeps_keys(monkeypatch):
    from Services.journal.interfaces import JournalSinkConfig

    _clock(monkeypatch)
    config = JournalSinkConfig(
        default_storage="mem",
        storages={"mem": MEMORY},
        journals={"known": {}},
        undeclared="reject",
        ts_past_max_sec=100,
    )
    journal = _bounded(lambda: make_journal_sink(config))
    try:
        assert _bounded(lambda: journal.record("typo", "x")) == 0
        _bounded(lambda: journal.record("known", "x", ts=0.0))
        assert _ts_of_all(journal) == [NOW]
    finally:
        _bounded(journal.close)
        reset_current_journal()


# -- потолок памяти ----------------------------------------------------------------


def _pos(storage, name: str = "j") -> list[int]:
    page = _bounded(lambda: storage.read({"journal": name, "limit": 1000}))
    return [record["pos"] for record in page["records"]]


def test_batch_larger_than_cap_keeps_tail_of_each_journal():
    storage = MemoryStorage(max_rows_per_journal=2)
    batch = [{"journal": name} for name in ("a", "b", "a", "a", "a", "b")]

    assert _bounded(lambda: storage.write_batch(batch)) == 6

    assert _pos(storage, "a") == [4, 5]
    assert _pos(storage, "b") == [2, 6]
    assert (storage.evicted("a"), storage.evicted("b")) == (2, 0)


def test_eviction_does_not_lower_purge_mark():
    """``purge`` по ``ts`` снял позднюю строку; вытеснение ранней не сдвигает отметку ``lost`` назад."""
    storage = MemoryStorage(max_rows_per_journal=3)
    _bounded(lambda: storage.write_batch([{"journal": "j", "ts": ts} for ts in (10.0, 10.0, 1.0)]))
    cursor = _bounded(lambda: storage.read({"journal": "j", "limit": 2}))["next"]  # pos 2
    assert _bounded(lambda: storage.purge("j", older_than_ts=5.0)) == 1  # удалена pos 3

    _bounded(lambda: storage.write_batch([{"journal": "j", "ts": 10.0}, {"journal": "j", "ts": 10.0}]))

    assert _pos(storage) == [2, 4, 5]  # вытеснена pos 1
    page = _bounded(lambda: storage.read({"journal": "j", "after": cursor}))
    assert page["lost"] is True


def test_eviction_line_handler_writes_same_journal(hook):
    storage = MemoryStorage(max_rows_per_journal=2)
    handler = hook(lambda: storage.write_batch([{"journal": "j"}]))

    def write() -> None:
        for _ in range(3):
            storage.write_batch([{"journal": "j"}])

    _bounded(write, timeout=5.0)

    assert len(handler.lines) == 1, handler.lines
    assert _pos(storage) == [3, 4]
    assert storage.evicted("j") == 2


def test_cap_holds_under_concurrent_writers_and_reader():
    storage = MemoryStorage(max_rows_per_journal=50)
    stop = threading.Event()
    bad: list = []

    def reader() -> None:
        while not stop.is_set():
            page = storage.read({"journal": "j", "limit": 1000})
            seen = [record["pos"] for record in page["records"]]
            if len(seen) > 50 or seen != sorted(set(seen)):
                bad.append(seen)

    def writer() -> None:
        for _ in range(500):
            storage.write_batch([{"journal": "j"}] * 3)

    def run() -> None:
        watcher = threading.Thread(target=reader, daemon=True)
        watcher.start()
        writers = [threading.Thread(target=writer, daemon=True) for _ in range(4)]
        for thread in writers:
            thread.start()
        for thread in writers:
            thread.join()
        stop.set()
        watcher.join()

    _bounded(run)

    assert bad == []
    assert _pos(storage) == list(range(5951, 6001))
    assert storage.evicted("j") == 5950


# -- строка вытеснения вне замков имён (ревью стадии 5) ------------------------------

CAP_ONE = {"factory": "Services.journal.memory_storage:make", "config": {"max_rows_per_journal": 1}}


class _OnEviction(logging.Handler):
    """Зовёт ``action(имя)`` на каждую строку о потолке; ``handle`` без замка обработчика."""

    def __init__(self, action) -> None:
        super().__init__(logging.DEBUG)
        self.action = action
        self.names: list[str] = []

    def handle(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.name.startswith("Services.") and "потолка" in message:
            name = message.split("'")[1]
            self.names.append(name)
            self.action(name)
        return True


@pytest.fixture
def on_eviction(caplog):
    caplog.set_level(logging.DEBUG, logger="Services")
    logger = logging.getLogger("Services")
    added: list[_OnEviction] = []

    def _add(action) -> _OnEviction:
        handler = _OnEviction(action)
        logger.addHandler(handler)
        added.append(handler)
        return handler

    yield _add
    for handler in added:
        logger.removeHandler(handler)


def _write(journal, name: str, way: str) -> None:
    if way == "record":
        journal.record(name, "x")
    else:
        journal.append_records([{"kind": name}])


def _free_for_another_thread(journal, name: str) -> bool:
    """Успевает ли другой поток записать в ``name``: нет — замок имени держит зовущий."""
    thread = threading.Thread(target=lambda: journal.record(name, "probe"), daemon=True)
    thread.start()
    thread.join(2.0)
    return not thread.is_alive()


@pytest.mark.parametrize("way", ["record", "append_records"])
def test_cross_writing_log_handler_does_not_deadlock(build, on_eviction, way):
    journal = build({"a": {}, "b": {}}, storages={"mem": CAP_ONE})
    _bounded(lambda: [_write(journal, name, way) for name in ("a", "b")])
    both = threading.Barrier(2)

    def action(name: str) -> None:
        try:
            both.wait(2.0)  # обе строки сказаны одновременно: каждый поток — со своими замками
        except threading.BrokenBarrierError:
            pass
        _write(journal, "b" if name == "a" else "a", way)

    handler = on_eviction(action)
    threads = [threading.Thread(target=_write, args=(journal, name, way), daemon=True) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(8.0)

    assert [thread.is_alive() for thread in threads] == [False, False]
    assert sorted(handler.names) == ["a", "b"]


@pytest.mark.parametrize("way", ["record", "append_records"])
def test_eviction_line_once_per_journal_and_outside_name_lock(build, on_eviction, way):
    journal = build({"a": {}, "b": {}}, storages={"mem": CAP_ONE})
    free: list[bool] = []
    handler = on_eviction(lambda name: free.append(_free_for_another_thread(journal, name)))

    _bounded(lambda: [_write(journal, name, way) for name in ("a", "b") for _ in range(3)])

    assert handler.names == ["a", "b"]
    assert free == [True, True]


@pytest.mark.parametrize("way", ["record", "append_records"])
def test_raising_log_handler_does_not_change_write_accounting(build, on_eviction, way):
    journal = build({"a": {}}, storages={"mem": CAP_ONE})

    def action(name: str) -> None:
        raise RuntimeError("обработчик бросил")

    handler = on_eviction(action)
    results: list = []

    def run() -> None:
        for _ in range(2):  # вторая запись вытесняет первую — строка о потолке
            if way == "record":
                results.append(journal.record("a", "x"))
            else:
                results.append(journal.append_records([{"kind": "a"}]))

    _bounded(run)
    stats = journal.stats()
    row = stats["journals"]["a"]

    assert handler.names == ["a"]
    assert all(value > 0 for value in results), results
    assert (row["accepted"], row["written"], row["lost_sink"], stats["bad_records"]) == (2, 2, 0, 0)


class _ScriptedStorage(MemoryStorage):
    """Память с потолком 1: ``before`` — один раз перед записью журнала ``a``; ``fail`` — бросить после записи."""

    def __init__(self) -> None:
        super().__init__(max_rows_per_journal=1)
        self.before = None
        self.fail = False

    def write_batch(self, records: list[dict]) -> int:
        before = self.before
        if before is not None and records[0]["journal"] == "a":
            self.before = None
            before()
        written = super().write_batch(records)
        if self.fail:
            raise RuntimeError("после записи")
        return written


def make_scripted(config: dict) -> _ScriptedStorage:
    return _ScriptedStorage()


SCRIPTED = {"factory": "Services.journal.tests.test_undeclared_hazards:make_scripted", "config": {}}


@pytest.mark.parametrize("way", ["record", "append_records"])
def test_nested_write_keeps_lines_outside_outer_lock(build, on_eviction, way):
    """Хранилище пишет в ``b`` изнутри записи ``a``: обе строки — после замка ``a``."""
    journal = build({"a": {}, "b": {}}, storages={"mem": SCRIPTED})
    _bounded(lambda: [_write(journal, name, way) for name in ("a", "b")])
    free: list[bool] = []
    handler = on_eviction(lambda name: free.append(_free_for_another_thread(journal, "a")))
    journal._storages["mem"].before = lambda: _write(journal, "b", way)

    _bounded(lambda: _write(journal, "a", way))

    assert sorted(handler.names) == ["a", "b"]
    assert free == [True, True]


@pytest.mark.parametrize("way", ["record", "append_records"])
def test_raising_write_batch_keeps_line_and_closes_collector(build, on_eviction, way):
    journal = build({"a": {}}, storages={"mem": SCRIPTED})
    _bounded(lambda: _write(journal, "a", way))
    journal._storages["mem"].fail = True
    handler = on_eviction(lambda name: None)

    _bounded(lambda: _write(journal, "a", way))

    assert handler.names == ["a"]
    direct = MemoryStorage(max_rows_per_journal=1)
    _bounded(lambda: direct.write_batch([{"journal": "d"}] * 2))
    assert handler.names == ["a", "d"]  # сборщик закрыт: прямое обращение пишет строку сразу


def test_huge_clock_gap_assembles_with_default(build, logs):
    journal = build(clock_gap_max_sec=10**400)

    [line] = logs()
    assert "clock_gap_max_sec" in line and "int" in line
    assert "0000000000" not in line  # значение в строку не идёт
    assert journal._clock_gap_max_sec == 5_184_000.0
