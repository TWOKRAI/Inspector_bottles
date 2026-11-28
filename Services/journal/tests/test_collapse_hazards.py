"""Hazard-тесты автора задачи 1.1c: замки серий схлопывания (contract-v1, «Дополнения поправки 54»).

Чего не покрыл слепой RED (``docs/reviews/2026-11-28_task-1.1c-tester.md``, «Не проверено»): замок серий
не взят в срок у ``flush`` и ``close``; ``purge_expired`` не ждёт занятый замок; хранилище, пишущее в тот
же журнал изнутри ``write_batch``; ``close`` против ``flush`` в полёте; строки лога — после замка.
Каждое тело — в daemon-потоке со сроком: взаимная блокировка даёт красный тест, а не зависший прогон.
"""

from __future__ import annotations

import logging
import math
import threading
import time

import pytest

from Services.journal import make_journal_sink
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import reset_current_journal
from multiprocess_framework.modules.logger_module.core.windowed_voice import reset_process_voices

FACTORY = "Services.journal.tests.test_collapse_hazards:make_probe"
_PROBES: dict[str, Probe] = {}


class Probe:
    """Хранилище в памяти со щупом: ``hook(records)`` до записи; ``hang`` — замереть на условии."""

    def __init__(self) -> None:
        self._inner = make_memory({})
        self._lock = threading.Lock()
        self.batches: list[list[dict]] = []
        self.hang = None  # callable(records) -> bool: замереть до release
        self.fail = None  # callable(records) -> bool: бросить
        self.after = None  # callable(records): после записи
        self.entered = threading.Event()
        self.release = threading.Event()

    @property
    def calls(self) -> int:
        with self._lock:
            return len(self.batches)

    def write_batch(self, records: list[dict]) -> int:
        with self._lock:
            self.batches.append([dict(r) for r in records])
        if self.hang is not None and self.hang(records):
            self.hang = None  # замирает один раз
            self.entered.set()
            self.release.wait(15.0)
        if self.fail is not None and self.fail(records):
            self.fail = None
            raise OSError("щуп: отказ записи")
        count = self._inner.write_batch(records)
        if self.after is not None:
            self.after(records)
        return count

    def read(self, q: dict) -> dict:
        return self._inner.read(q)

    def capabilities(self) -> dict:
        return self._inner.capabilities()

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return self._inner.purge(journal, older_than_ts=older_than_ts, keep_last=keep_last)

    def policy(self) -> dict:
        return self._inner.policy()

    def set_policy(self, policy: dict, /) -> None:
        self._inner.set_policy(policy)

    def close(self) -> None:
        self.release.set()
        self._inner.close()


def make_probe(config: dict) -> Probe:
    return _PROBES[config["key"]]


def _run(fn, timeout: float):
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


def _background(fn) -> tuple[threading.Thread, dict]:
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["value"] = repr(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, box


@pytest.fixture
def build():
    made: list = []

    def _build(passport: dict | None = None):
        probe = Probe()
        key = f"p{len(_PROBES)}"
        _PROBES[key] = probe
        journal = make_journal_sink(
            {
                "default_storage": "mem",
                "storages": {"mem": {"factory": FACTORY, "config": {"key": key}}},
                "journals": {"d": {"collapse_events": ["refuse"], **(passport or {})}},
            }
        )
        made.append(journal)
        return journal, probe

    yield _build
    for probe in _PROBES.values():
        probe.release.set()
    try:
        for journal in made:
            _run(journal.close, 10.0)
    finally:
        reset_current_journal()
        _PROBES.clear()


def _brief(journal) -> list[tuple]:
    page = journal.read({"journal": "d", "limit": 1000})
    assert page["error"] is None, page["error"]
    return [(r["seq"], r["subject"], r["repeats"]) for r in page["records"]]


def _subject(name: str):
    return lambda records: any(r.get("subject") == name for r in records)


def _summary(records: list[dict]) -> bool:
    return any("collapse" in r.get("data", {}) for r in records)


# --- замок серий не взят в срок --------------------------------------------------


@pytest.mark.parametrize("call", ["flush", "close"])
def test_series_lock_not_taken_in_time_writes_no_summary_and_logs_count(build, caplog, call):
    def body():
        journal, probe = build()
        assert journal.record("d", "refuse", subject="секрет-a") == 1
        assert journal.record("d", "refuse", subject="секрет-a") == 1
        probe.hang = _subject("секрет-b")
        writer, box = _background(lambda: journal.record("d", "refuse", subject="секрет-b"))
        assert probe.entered.wait(5.0), "запись b не дошла до хранилища"
        started = time.monotonic()
        with caplog.at_level(logging.WARNING, logger="Services.journal"):
            getattr(journal, call)(timeout=0.3)
        assert time.monotonic() - started < 3.0, f"{call} ждал замок дольше срока"
        assert probe.calls == 2, "сводка записана без замка серий"
        lines = [r.getMessage() for r in caplog.records if "замок серий не взят" in r.getMessage()]
        assert len(lines) == 1, [r.getMessage() for r in caplog.records]
        assert call in lines[0] and "2" in lines[0]  # серии a и b открыты
        assert "секрет" not in lines[0], "строка лога несёт значения"
        probe.release.set()
        writer.join(5.0)
        # close закрыл хранилище, пока b висела: её запись отказала
        assert not writer.is_alive() and box["value"] == (2 if call == "flush" else 0)
        return journal, probe

    journal, probe = _run(body, 20.0)
    if call == "flush":  # замок свободен — следующий flush сводит a
        journal.flush(timeout=2.0)
        assert _brief(journal) == [(1, "секрет-a", 1), (2, "секрет-b", 1), (3, "секрет-a", 1)]


def test_purge_does_not_wait_for_busy_series_lock(build):
    def body():
        journal, probe = build({"collapse_sec": 0.05})
        assert [journal.record("d", "refuse", subject="a") for _ in range(2)] == [1, 1]
        probe.hang = _subject("b")
        writer, box = _background(lambda: journal.record("d", "refuse", subject="b"))
        assert probe.entered.wait(5.0)
        time.sleep(0.15)  # серия a истекла, замок держит запись b
        started = time.monotonic()
        assert journal.purge_expired() == 0
        assert time.monotonic() - started < 1.0, "purge_expired ждал занятый замок серий"
        assert probe.calls == 2
        probe.release.set()
        writer.join(5.0)
        assert box["value"] == 2
        assert journal.purge_expired() == 0  # следующий такт: замок свободен
        assert _brief(journal) == [(1, "a", 1), (2, "b", 1), (3, "a", 1)]

    _run(body, 20.0)


# --- хранилище пишет в тот же журнал изнутри write_batch -------------------------


def test_reentrant_storage_sees_whole_series_table(build):
    def body():
        journal, probe = build()
        inner: list = []

        def after(records: list[dict]) -> None:
            if records[0]["subject"] == "outer" and records[0]["repeats"] == 1 and not inner:
                inner.append(journal.record("d", "refuse", subject="outer"))  # повтор до конца записи первой
                inner.append(journal.record("d", "refuse", subject="inner"))
                inner.append(journal.record("d", "refuse", subject="inner"))

        probe.after = after
        assert journal.record("d", "refuse", subject="outer") == 1
        assert inner == [1, 2, 2]
        journal.flush(timeout=2.0)
        assert _brief(journal) == [(1, "outer", 1), (2, "inner", 1), (3, "outer", 1), (4, "inner", 1)]
        assert journal.stats()["journals"]["d"]["collapsed"] == 2

    _run(body, 20.0)


def test_summary_write_reopening_series_does_not_loop_flush(build):
    def body():
        journal, probe = build()
        nested: list = []

        def after(records: list[dict]) -> None:
            if _summary(records) and len(nested) < 100:  # потолок: мутант без снимка не виснет навсегда
                nested.append(journal.record("d", "refuse", subject="k"))
                nested.append(journal.record("d", "refuse", subject="k"))

        probe.after = after
        assert [journal.record("d", "refuse", subject="k") for _ in range(2)] == [1, 1]
        journal.flush(timeout=2.0)
        # сводка серии 1 открыла серию 3 изнутри write_batch; этот flush её не закрывает
        assert nested == [3, 3]
        assert _brief(journal) == [(1, "k", 1), (2, "k", 1), (3, "k", 1)]

    _run(body, 20.0)


# --- close против flush в полёте --------------------------------------------------


def test_close_waits_for_flush_in_flight_and_writes_summary_once(build):
    def body():
        journal, probe = build()
        assert [journal.record("d", "refuse", subject="k") for _ in range(3)] == [1, 1, 1]
        probe.hang = _summary
        flusher, _ = _background(lambda: journal.flush(timeout=10.0))
        assert probe.entered.wait(5.0), "сводка flush не дошла до хранилища"
        closer, closed = _background(lambda: journal.close(timeout=10.0))
        closer.join(0.3)
        assert closer.is_alive(), "close не ждал flush в полёте"
        probe.release.set()
        flusher.join(5.0)
        closer.join(5.0)
        assert not flusher.is_alive() and not closer.is_alive()
        assert closed["value"] == {"written": 0, "lost": 0, "pending": 0}  # sync-журнал: счёт только queued
        assert _brief(journal) == [(1, "k", 1), (2, "k", 2)]
        counts = journal.stats()["journals"]["d"]
        assert (counts["accepted"], counts["written"], counts["collapsed"]) == (2, 2, 2)

    _run(body, 20.0)


# --- строки лога — после выхода из замка серий ------------------------------------


class _WritesFromOtherThread(logging.Handler):
    """Обработчик лога пишет в тот же журнал с другого потока и ждёт: под замком серий он бы повис."""

    def __init__(self, journal) -> None:
        super().__init__(logging.WARNING)
        self.journal = journal
        self.results: list = []

    def emit(self, record: logging.LogRecord) -> None:
        if "запись не удалась" not in record.getMessage():
            return
        thread, box = _background(lambda: self.journal.record("d", "refuse", subject="from-log"))
        thread.join(1.0)
        self.results.append(box.get("value", "повис"))


def test_storage_failure_log_line_after_series_lock(build, caplog):
    def body():
        journal, probe = build()
        probe.fail = _subject("a")
        handler = _WritesFromOtherThread(journal)
        logger = logging.getLogger("Services.journal")
        with caplog.at_level(logging.WARNING, logger="Services.journal"):
            logger.addHandler(handler)
            try:
                assert journal.record("d", "refuse", subject="a") == 0
            finally:
                logger.removeHandler(handler)
        assert handler.results == [2], "строка лога вышла под замком серий"
        assert journal.record("d", "refuse", subject="a") == 0  # повтор неудавшейся первой

    _run(body, 20.0)


# --- ревью стадии 5: вытеснение, пустая таблица у close, огромный срок ----------------------


def _summaries(journal) -> list[tuple]:
    page = journal.read({"journal": "d", "limit": 1000})
    assert page["error"] is None, page["error"]
    return [(r["seq"], r["subject"], r["repeats"]) for r in page["records"] if "collapse" in r["data"]]


def test_eviction_summary_writing_same_key_keeps_its_repeats(build):
    """Замечание 2: хранилище изнутри сводки вытеснения пишет тот же ключ — повтор не регистрируется поверх."""

    def body():
        journal, probe = build()
        nested: list = []

        def after(records: list[dict]) -> None:
            if _summary(records) and not nested:
                nested.extend(journal.record("d", "refuse", subject="x") for _ in range(3))

        probe.after = after
        assert [journal.record("d", "refuse", subject=f"k{n}") for n in range(64)] == list(range(1, 65))
        assert journal.record("d", "refuse", subject="k0") == 1
        # x вытесняет k0; сводка k0 (seq 65) изнутри открывает серию x (seq 66) и два её повтора
        assert journal.record("d", "refuse", subject="x") == 66
        assert nested == [66, 66, 66]
        journal.flush(timeout=2.0)
        assert _summaries(journal) == [(65, "k0", 1), (67, "x", 3)]
        assert journal.stats()["journals"]["d"]["collapsed"] == 4

    _run(body, 30.0)


def test_eviction_summary_opening_other_series_keeps_table_at_limit(build):
    """Замечание 2: серия, открытая изнутри сводки вытеснения, не выводит таблицу за 64."""

    def body():
        journal, probe = build()
        nested: list = []

        def after(records: list[dict]) -> None:
            if _summary(records) and not nested:
                nested.extend(journal.record("d", "refuse", subject="n") for _ in range(2))

        probe.after = after
        for n in range(64):  # 64 серии, у каждой повтор
            assert [journal.record("d", "refuse", subject=f"k{n}") for _ in range(2)] == [n + 1, n + 1]
        journal.record("d", "refuse", subject="x")  # вытесняет k0; сводка k0 изнутри открывает серию n
        journal.record("d", "refuse", subject="x")
        before = len(_summaries(journal))
        journal.flush(timeout=2.0)
        assert len(_summaries(journal)) - before <= 64, "открытых серий больше COLLAPSE_MAX_SERIES"
        journal.close(timeout=2.0)
        assert journal.stats()["journals"]["d"]["collapsed"] == sum(r[2] for r in _summaries(journal))

    _run(body, 30.0)


def test_close_logs_when_series_lock_busy_and_table_empty(build, caplog):
    """Замечание 3: замок занят записью сводки, таблица в это время пуста — close пишет строку лога."""

    def body():
        journal, probe = build({"collapse_sec": 0.05})
        assert [journal.record("d", "refuse", subject="a") for _ in range(2)] == [1, 1]
        time.sleep(0.15)  # серия a истекла
        probe.hang = _summary  # сводку a пишет следующая запись; серия a уже снята, b ещё не открыта
        writer, _ = _background(lambda: journal.record("d", "refuse", subject="b"))
        assert probe.entered.wait(5.0), "сводка a не дошла до хранилища"
        with caplog.at_level(logging.WARNING, logger="Services.journal"):
            journal.close(timeout=0.3)
        lines = [r.getMessage() for r in caplog.records if "замок серий не взят" in r.getMessage()]
        assert len(lines) == 1 and "close" in lines[0], [r.getMessage() for r in caplog.records]
        probe.release.set()
        writer.join(5.0)
        assert not writer.is_alive()

    _run(body, 20.0)


@pytest.mark.parametrize("timeout", [math.inf, 1e7])
@pytest.mark.parametrize("call", ["flush", "close"])
def test_huge_timeout_still_writes_summaries(build, call, timeout):
    """Замечание 4: срок больше ``threading.TIMEOUT_MAX`` не роняет ожидание замка серий."""

    def body():
        journal, _probe = build()
        assert [journal.record("d", "refuse", subject="a") for _ in range(2)] == [1, 1]
        getattr(journal, call)(timeout=timeout)
        assert _brief(journal) == [(1, "a", 1), (2, "a", 1)]

    _run(body, 20.0)


# --- поправка 57: обработчик логов пишет в тот же queued-журнал -------------------------


class _MirrorToJournal(logging.Handler):
    """Настоящий обработчик логов (свой ``RLock`` в ``handle``): зеркалит строки в тот же журнал."""

    def __init__(self, journal, slow_thread: str) -> None:
        super().__init__(logging.WARNING)
        self.journal = journal
        self.slow_thread = slow_thread
        self.in_handler = threading.Event()
        self.messages: list[str] = []
        self._local = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._local, "busy", False):
            return  # своя запись в журнал вернулась строкой лога — без рекурсии
        self._local.busy = True
        try:
            self.messages.append(record.getMessage())
            if threading.current_thread().name == self.slow_thread:
                self.in_handler.set()
                time.sleep(0.5)  # окно: второй поток берёт замок серий и доходит до голоса очереди
            self.journal.record("d", "refuse", subject="from-log")
        finally:
            self._local.busy = False


def _two_threads_with_mirror(journal, second) -> tuple[list[str], list[str]]:
    """T1 — строка лога в обработчик (он ждёт), T2 — ``second()``; вернуть (живые потоки, строки обработчика)."""
    handler = _MirrorToJournal(journal, "T1")
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    try:
        t1 = threading.Thread(target=lambda: logging.getLogger("app.journal57").warning("x"), name="T1", daemon=True)
        t2 = threading.Thread(target=second, name="T2", daemon=True)
        t1.start()
        assert handler.in_handler.wait(5.0), "обработчик не начал строку"
        t2.start()
        t1.join(8.0)
        t2.join(8.0)
        return [t.name for t in (t1, t2) if t.is_alive()], list(handler.messages)
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        # При регрессии зависший поток держит замок обработчика, и logging.shutdown на выходе
        # процесса ждёт его без срока: прогон не краснеет, а висит. Новый замок это снимает.
        handler.createLock()


def test_log_handler_writing_same_queued_journal_does_not_block_writers(build):
    """Поправка 57: голос вытеснения очереди — после замка серий; иначе ABBA с замком обработчика."""

    def body():
        reset_process_voices()  # окно голоса — 5 с на процесс
        journal, probe = build({"delivery": "queued", "queue": 1})
        probe.hang = lambda records: True  # сток стоит: первая пачка висит
        try:
            assert journal.record("d", "refuse", subject="a") == 1
            assert probe.entered.wait(5.0), "дренаж не дошёл до хранилища"
            assert journal.record("d", "refuse", subject="b") == 2  # очередь полна, вытеснения нет
            alive, messages = _two_threads_with_mirror(journal, lambda: journal.record("d", "refuse", subject="c"))
        finally:
            probe.release.set()
        assert alive == [], f"взаимная блокировка: живы {alive}"
        assert any("переполнена" in m for m in messages), messages

    _run(body, 30.0)


def test_log_handler_writing_same_queued_journal_flush_path(build):
    """Поправка 57, путь ``flush``: сводка под замком серий вытесняет запись очереди, голос — после замка."""

    def body():
        reset_process_voices()
        journal, probe = build({"delivery": "queued", "queue": 8})
        probe.hang = lambda records: True
        try:
            assert journal.record("d", "refuse", subject="a") == 1
            assert probe.entered.wait(5.0), "дренаж не дошёл до хранилища"
            assert [journal.record("d", "refuse", subject=f"s{n}") for n in range(8)] == list(range(2, 10))
            assert journal.record("d", "refuse", subject="a") == 1  # повтор: сводке a есть что сводить
            alive, messages = _two_threads_with_mirror(journal, lambda: journal.flush(timeout=1.0))
        finally:
            probe.release.set()
        assert alive == [], f"взаимная блокировка: живы {alive}"
        assert any("переполнена" in m for m in messages), messages

    _run(body, 30.0)
