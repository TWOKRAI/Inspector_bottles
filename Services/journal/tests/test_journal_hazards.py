"""Тесты опасностей журнала от автора реализации (задача 1.1, поправка 1).

Гонки, повторный вход и порядок замков ``Journal``, а также то, что слепой набор назвал
непокрытым: ``NullJournal``, отказы ``make_journal_sink``, отказ не-default хранилища,
паспорт с неизвестным хранилищем, ``bad_query`` / ``storage_error``, ``after`` / ``limit``,
``STATS_KEYS``, ``seq`` при отказе ``sync``, выключенный журнал после ``close``.
Ожидаемые значения — литералы. Всё, что может зависнуть, — в daemon-потоке с дедлайном.
"""

from __future__ import annotations

import enum
import fractions
import logging
import sys
import threading
import time

import pytest

from Services.journal import current_journal, journal_of, make_journal_sink
from Services.journal.interfaces import STATS_KEYS
from Services.journal.memory_storage import MemoryStorage
from Services.journal.wiring import NullJournal, reset_current_journal

MEMORY = {"factory": "Services.journal.memory_storage:make", "config": {}}
PROBE_FACTORY = "Services.journal.tests.test_journal_hazards:make_probe"
RAISING_FACTORY = "Services.journal.tests.test_journal_hazards:make_raising"

_PROBES: dict[str, HazardStorage] = {}


class HazardStorage:
    """Хранилище-щуп: запись в список; умеет замерзать на журнале, отказывать, писать обратно."""

    def __init__(self, *, freeze_journal: str = "", fail_first: int = 0, read_raises: bool = False) -> None:
        self._lock = threading.Lock()
        self.freeze_journal = freeze_journal
        self.entered = threading.Event()
        self.release = threading.Event()
        self.fail_left = fail_first
        self.read_raises = read_raises
        self.on_write = None  # вызывается на потоке писателя ДО замка щупа
        self.rows: list[dict] = []
        self.closed = False
        self.late_writes = 0  # запись, которая шла, когда хранилище уже закрыли

    def write_batch(self, records: list[dict]) -> int:
        if self.freeze_journal and any(r["journal"] == self.freeze_journal for r in records):
            self.entered.set()
            self.release.wait(10.0)
            if self.closed:
                self.late_writes += 1
        callback, self.on_write = self.on_write, None
        if callback is not None:
            callback()
        with self._lock:
            if self.fail_left > 0:
                self.fail_left -= 1
                raise OSError("щуп: отказ записи")
            self.rows.extend(dict(r) for r in records)
        return len(records)

    def read(self, q: dict) -> dict:
        if self.read_raises:
            raise OSError("щуп: отказ чтения")
        with self._lock:
            found = [dict(r) for r in self.rows if r["journal"] == q.get("journal")]
        return {"v": 1, "records": found, "next": "", "has_more": False, "lost": False, "dropped": 0, "error": None}

    def capabilities(self) -> dict:
        return {"shared": True}

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return 0

    def policy(self) -> dict:
        return {}

    def set_policy(self, policy: dict, /) -> None:
        return None

    def close(self) -> None:
        self.closed = True
        self.release.set()


def make_probe(config: dict) -> HazardStorage:
    return _PROBES[config["key"]]


def make_raising(config: dict) -> HazardStorage:
    raise OSError("фабрика хранилища отказала")


def _probe(key: str, storage: HazardStorage) -> dict:
    _PROBES[key] = storage
    return {"factory": PROBE_FACTORY, "config": {"key": key}}


def _run_with_deadline(fn, timeout: float = 10.0):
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


@pytest.fixture
def build():
    made: list = []

    def _build(storages: dict, journals: dict, default_storage: str = "mem", **extra):
        journal = make_journal_sink(
            {"default_storage": default_storage, "storages": storages, "journals": journals, **extra}
        )
        made.append(journal)
        return journal

    yield _build
    for probe in _PROBES.values():
        probe.release.set()
    for journal in made:
        _run_with_deadline(journal.close)
    reset_current_journal()
    _PROBES.clear()


def _all_records(journal, name: str) -> list[dict]:
    out: list[dict] = []
    after = ""
    while True:
        page = journal.read({"journal": name, "after": after, "limit": 1000})
        assert page["error"] is None, page["error"]
        out.extend(page["records"])
        if not page["has_more"]:
            return out
        after = page["next"]


# --- гонки и замки ------------------------------------------------------------


def test_close_against_concurrent_writes_loses_nothing_silently(build):
    """Писатель, прошедший проверку «открыт», дописывает до закрытия хранилища."""
    journal = build({"mem": MEMORY}, {"w": {}})
    results: list[list[bool]] = [[] for _ in range(4)]
    barrier = threading.Barrier(5)

    def writer(slot: int) -> None:
        barrier.wait(5.0)
        for n in range(400):
            results[slot].append(journal.append({"kind": "w", "n": n}))

    threads = [threading.Thread(target=writer, args=(slot,), daemon=True) for slot in range(4)]
    for thread in threads:
        thread.start()
    barrier.wait(5.0)
    time.sleep(0.005)
    _run_with_deadline(lambda: journal.close(timeout=5.0), 10.0)
    for thread in threads:
        thread.join(10.0)
    assert not any(t.is_alive() for t in threads)

    accepted = sum(r.count(True) for r in results)
    refused = sum(r.count(False) for r in results)
    stats = journal.stats()["journals"]["w"]
    assert accepted + refused == 1600
    assert stats["written"] == accepted
    assert stats["rejected_closed"] == refused
    assert stats["lost_sink"] == 0  # ни одна запись не ушла в уже закрытое хранилище
    assert len(_all_records(journal, "w")) == accepted


def test_close_waits_for_writer_inside_storage(build):
    """``close`` не закрывает хранилище под пишущим, который уже внутри ``write_batch``."""
    probe = HazardStorage(freeze_journal="w")
    journal = build({"mem": _probe("slow", probe)}, {"w": {}})
    results: list[bool] = []
    writer = threading.Thread(target=lambda: results.append(journal.append({"kind": "w"})), daemon=True)
    writer.start()
    assert probe.entered.wait(5.0)
    closer = threading.Thread(target=lambda: journal.close(timeout=5.0), daemon=True)
    closer.start()
    time.sleep(0.2)

    assert probe.closed is False  # close ждёт пишущего
    assert journal.append({"kind": "w"}) is False  # новые записи уже отклоняются
    probe.release.set()
    writer.join(5.0)
    closer.join(5.0)
    assert not writer.is_alive() and not closer.is_alive()
    assert results == [True]
    assert probe.closed is True
    assert probe.late_writes == 0
    stats = journal.stats()["journals"]["w"]
    assert (stats["written"], stats["rejected_closed"], stats["lost_sink"]) == (1, 1, 0)


def test_sync_append_returns_only_after_storage_finished(build):
    """``sync``: ``append`` не возвращается, пока хранилище не закончило запись (``True`` = записан)."""
    probe = HazardStorage(freeze_journal="s")
    journal = build({"mem": _probe("gated", probe)}, {"s": {"delivery": "sync"}})
    results: list[bool] = []
    writer = threading.Thread(
        target=lambda: results.append(journal.append({"kind": "s", "summary": "gated"})), daemon=True
    )
    writer.start()
    assert probe.entered.wait(5.0)
    writer.join(timeout=0.3)
    assert writer.is_alive()  # хранилище ещё пишет — append обязан ждать
    assert results == []

    probe.release.set()
    writer.join(5.0)
    assert not writer.is_alive()
    assert results == [True]
    assert [r["summary"] for r in journal.read({"journal": "s"})["records"]] == ["gated"]


def test_flush_against_running_drain_counts_every_record(build):
    journal = build({"mem": MEMORY}, {"q": {"delivery": "queued", "queue": 100000}})

    def produce() -> None:
        for n in range(2000):
            assert journal.record("q", "tick", n=n) == n + 1

    producer = threading.Thread(target=produce, daemon=True)
    producer.start()
    while producer.is_alive():
        outcome = _run_with_deadline(lambda: journal.flush(timeout=0.01), 5.0)
        assert outcome["written"] + outcome["lost"] + outcome["pending"] <= 2000
    producer.join(5.0)

    outcome = _run_with_deadline(lambda: journal.flush(timeout=5.0), 10.0)
    assert outcome == {"written": 2000, "lost": 0, "pending": 0}
    assert [r["seq"] for r in _all_records(journal, "q")] == list(range(1, 2001))


def test_close_with_frozen_queued_storage_returns_and_counts_lost(build):
    probe = HazardStorage(freeze_journal="q")
    # 1.5j: close щупа отпускает замёрзшую запись, и поздний ответ гонялся бы со сверкой ниже
    # (прогон: outcome — pending 3, следующий stats() — inflight_on_close 0). Здесь close только
    # помечает; запись отпускается явно после сверки.
    probe.close = lambda: setattr(probe, "closed", True)
    journal = build({"mem": _probe("frozen", probe)}, {"q": {"delivery": "queued"}})
    for _ in range(3):
        assert journal.record("q", "tick") > 0

    try:
        started = time.monotonic()
        outcome = _run_with_deadline(lambda: journal.close(timeout=0.3), 5.0)
        assert time.monotonic() - started < 3.0
        # Отданное хранилищу без ответа к сроку — «в полёте на закрытии» (в pending), не lost_sink.
        assert outcome == {"written": 0, "lost": 0, "pending": 3}
        assert journal.stats()["journals"]["q"]["lost_sink"] == 0
        assert journal.stats()["journals"]["q"]["inflight_on_close"] == 3
    finally:
        probe.release.set()

    deadline = time.monotonic() + 5.0  # поздний ответ переносит записи в written
    row = journal.stats()["journals"]["q"]
    while (row["written"], row["inflight_on_close"]) != (3, 0) and time.monotonic() < deadline:
        time.sleep(0.02)
        row = journal.stats()["journals"]["q"]
    assert (row["written"], row["lost_sink"], row["inflight_on_close"]) == (3, 0, 0)


# --- автор 1.5j: сводка потерь — несшитый журнал, «в полёте» у sync ------------------------


class _Lines:
    """Щуп логгера: строки WARNING после %-склейки."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def warning(self, msg: str, *args) -> None:
        self.lines.append(msg % args)


_UNWIRED_LINE = (
    "[documents] запись в журнал {!r} некуда: журнал процесса не сшит — дальше считаем молча, "
    "счётчик introspect.observability -> documents.without_sink"
)


def test_unwired_journal_write_warns_once_per_process_cuts_name_and_skips_nonpositive(monkeypatch):
    """Строка — раз за процесс (до сброса); имя режется до 64, не-str → ""; count <= 0 — ни счёта, ни строки."""
    from types import SimpleNamespace

    from multiprocess_framework.modules.process_module.managers import observability_wiring as ow

    lines = _Lines()
    monkeypatch.setattr(ow, "_unwired_log", lines)
    reset_current_journal()
    bare = SimpleNamespace()  # процесс без плоскости: without_sink = только счёт процесса
    try:
        ow.note_unwired_journal_write("", 0)
        ow.note_unwired_journal_write("neg", -3)
        assert lines.lines == []
        assert ow.document_plane_report(bare)["documents"]["without_sink"] == 0

        ow.note_unwired_journal_write("x" * 100, 2)
        ow.note_unwired_journal_write("second", 1)
        assert lines.lines == [_UNWIRED_LINE.format("x" * 64)]
        assert ow.document_plane_report(bare)["documents"]["without_sink"] == 3

        reset_current_journal()  # сброс обнуляет и счёт, и флаг строки
        assert ow.document_plane_report(bare)["documents"]["without_sink"] == 0
        ow.note_unwired_journal_write(42, 1)  # type: ignore[arg-type]
        assert lines.lines[1:] == [_UNWIRED_LINE.format("")]
        assert ow.document_plane_report(bare)["documents"]["without_sink"] == 1
    finally:
        reset_current_journal()


def test_null_journal_on_drop_runs_outside_its_lock_and_failure_is_swallowed():
    """Повторный вход из on_drop не виснет (зов вне замка); отказ on_drop не роняет пишущего."""
    calls: list[tuple[str, int]] = []
    null: NullJournal

    def reenter(journal: str, count: int) -> None:
        calls.append((journal, count))
        if len(calls) == 1:
            null.record("inner", "e")  # под замком NullJournal это зависание

    null = NullJournal(on_drop=reenter)
    assert _run_with_deadline(lambda: null.record("outer", "e"), 5.0) == 0
    assert _run_with_deadline(lambda: null.append({"kind": "a"}), 5.0) is False
    assert _run_with_deadline(lambda: null.append_records([{}, {}, {}]), 5.0) == 0
    assert calls == [("outer", 1), ("inner", 1), ("", 1), ("", 3)]
    assert null.dropped == 6  # 1 + 1 (повторный вход) + 1 + 3

    def broken(journal: str, count: int) -> None:
        raise RuntimeError("отказ счёта")

    failing = NullJournal(on_drop=broken)
    assert _run_with_deadline(lambda: failing.record("a", "e"), 5.0) == 0
    assert _run_with_deadline(lambda: failing.append_records([{}, {}]), 5.0) == 0
    assert failing.dropped == 3


def test_sync_and_unknown_journals_have_zero_in_flight_on_close(build):
    """«В полёте на закрытии» бывает только у очереди: у sync и необъявленного имени — 0."""
    journal = build({"mem": MEMORY}, {"s": {"delivery": "sync"}})
    assert journal.record("s", "tick") > 0
    assert journal.record("u", "tick") > 0
    _run_with_deadline(lambda: journal.close(0.3), 5.0)
    rows = journal.stats()["journals"]
    assert {name: (rows[name]["written"], rows[name]["inflight_on_close"]) for name in ("s", "u")} == {
        "s": (1, 0),
        "u": (1, 0),
    }


def test_queued_record_survives_drain_thread_start_failure(build, monkeypatch):
    """Поток очереди не поднялся (проба F): record — seq, не 0; запись в очереди, close её пишет; ничего не бросает."""
    original_start = threading.Thread.start

    def refuse(thread: threading.Thread) -> None:
        if thread.name.startswith("batch-drain-journal."):
            raise RuntimeError("can't start new thread")
        original_start(thread)

    journal = build({"mem": MEMORY}, {"q": {"delivery": "queued"}})
    monkeypatch.setattr(threading.Thread, "start", refuse)
    seq = _run_with_deadline(lambda: journal.record("q", "e"), 5.0)
    monkeypatch.setattr(threading.Thread, "start", original_start)

    assert seq > 0
    row = journal.stats()["journals"]["q"]
    assert {key: row[key] for key in ("accepted", "written", "lost_sink", "queue_depth")} == {
        "accepted": 1,
        "written": 0,
        "lost_sink": 0,
        "queue_depth": 1,
    }
    assert _run_with_deadline(lambda: journal.close(1.0), 5.0) == {"written": 1, "lost": 0, "pending": 0}
    assert journal.stats()["journals"]["q"]["written"] == 1


def test_thread_start_failure_voice_is_not_heard_under_journal_lock(build, monkeypatch):
    """Ревью 1.5j: голос «поток не поднялся» на пути серий звучит после замка имени, а не под ним.

    Путь: record события из collapse_events → серия под state.lock → _send → write(voice=False).
    """
    from multiprocess_framework.modules.logger_module.core import windowed_voice

    original_start = threading.Thread.start

    def refuse(thread: threading.Thread) -> None:
        if thread.name.startswith("batch-drain-journal."):
            raise RuntimeError("can't start new thread")
        original_start(thread)

    journal = build(
        {"mem": MEMORY},
        {"verdict": {"delivery": "queued", "queue": 100, "collapse_sec": 5, "collapse_events": ["refuse"]}},
    )
    journal.bind_process("p1")
    state = journal._states["verdict"]
    heard: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        windowed_voice, "log_windowed", lambda key, *a, **kw: heard.append((key, state.lock._is_owned()))
    )
    monkeypatch.setattr(threading.Thread, "start", refuse)
    seq = _run_with_deadline(lambda: journal.record("verdict", "refuse"), 5.0)
    monkeypatch.setattr(threading.Thread, "start", original_start)

    assert seq > 0
    assert heard == [("batch_drain.journal.verdict.thread", False)]


def test_blocked_sync_storage_does_not_hold_seq_or_stats_lock(build):
    probe = HazardStorage(freeze_journal="a")
    journal = build({"mem": _probe("half", probe)}, {"a": {}, "b": {}})
    outer = threading.Thread(target=lambda: journal.append({"kind": "a"}), daemon=True)
    outer.start()
    assert probe.entered.wait(5.0)

    assert _run_with_deadline(lambda: journal.record("b", "tick"), 2.0) == 1
    assert _run_with_deadline(journal.stats, 2.0)["journals"]["b"]["written"] == 1
    assert _run_with_deadline(lambda: journal.purge_expired(now=1.0), 2.0) == 0

    probe.release.set()
    outer.join(5.0)
    assert not outer.is_alive()
    assert journal.stats()["journals"]["a"]["written"] == 1


def test_storage_writing_back_into_same_journal_does_not_deadlock(build):
    probe = HazardStorage()
    journal = build({"mem": _probe("echo", probe)}, {"a": {}})
    inner: list[bool] = []
    probe.on_write = lambda: inner.append(journal.append({"kind": "a", "summary": "inner"}))

    assert _run_with_deadline(lambda: journal.append({"kind": "a", "summary": "outer"}), 5.0) is True
    assert inner == [True]
    assert [r["summary"] for r in probe.rows] == ["inner", "outer"]


# --- сборка: make_journal_sink -------------------------------------------------


@pytest.mark.parametrize(
    "config",
    [
        {"default_storage": "mem", "storages": {}, "journals": {}},
        {"default_storage": "mem", "journals": {}},
        {"default_storage": "other", "storages": {"mem": MEMORY}, "journals": {}},
        {"storages": {"mem": MEMORY}, "journals": {}},
    ],
)
def test_make_journal_sink_value_error(config):
    with pytest.raises(ValueError):
        make_journal_sink(config)


def test_default_storage_factory_error_escapes():
    with pytest.raises(OSError, match="фабрика хранилища отказала"):
        make_journal_sink({"default_storage": "bad", "storages": {"bad": {"factory": RAISING_FACTORY}}})


def test_failing_non_default_storage_disables_only_its_journals(build, caplog):
    with caplog.at_level(logging.WARNING, logger="Services.journal"):
        journal = build(
            {"mem": MEMORY, "broken": {"factory": RAISING_FACTORY, "config": {}}},
            {"on_broken": {"storage": "broken"}, "q_broken": {"storage": "broken", "delivery": "queued"}, "ok": {}},
        )
    assert any("'broken'" in r.getMessage() for r in caplog.records)
    assert journal.append({"kind": "on_broken"}) is False
    assert journal.record("q_broken", "tick") == 0
    assert journal.append({"kind": "ok"}) is True
    stats = journal.stats()["journals"]
    assert stats["on_broken"]["lost_sink"] == 1
    assert stats["q_broken"]["lost_sink"] == 1
    assert stats["ok"]["written"] == 1
    assert journal.read({"journal": "on_broken"})["error"]["code"] == "storage_error"
    assert _run_with_deadline(lambda: journal.flush(timeout=1.0)) == {"written": 0, "lost": 1, "pending": 0}


def test_passport_with_unknown_storage_goes_to_default(build, caplog):
    with caplog.at_level(logging.WARNING, logger="Services.journal"):
        journal = build({"mem": MEMORY}, {"x": {"storage": "nowhere", "title": "Икс"}})
    assert any("'nowhere'" in r.getMessage() for r in caplog.records)
    assert journal.passport("x")["storage"] == "mem"
    assert journal.passport("x")["title"] == "Икс"
    assert journal.append({"kind": "x"}) is True
    assert len(_all_records(journal, "x")) == 1
    unknown = journal.passport("never_declared")
    assert unknown == {
        "title": "",
        "storage": "mem",
        "delivery": "sync",
        "queue": 1024,
        "retry": 3,
        "retention_sec": None,
        "cap_rows": None,
        "columns": [],
        "events": [],
        "protected": False,
        "enabled": True,
        "exclude_ops": [],
        "collapse_events": [],
        "collapse_sec": 60.0,
    }


def test_extra_config_key_and_bad_passports_do_not_stop_build(build):
    journal = build(
        {"mem": MEMORY},
        {"typo": {"retension_sec": 5}, "bad": {"delivery": "fast"}, "empty": None},
        purge_interval_sec=60,
    )
    assert journal.stats()["passport_unknown_keys"] == 1
    assert journal.passport("typo")["retention_sec"] is None
    assert journal.passport("bad")["delivery"] == "sync"
    for name in ("typo", "bad", "empty"):
        assert journal.append({"kind": name}) is True


# --- чтение --------------------------------------------------------------------


def test_after_and_limit_pagination(build):
    journal = build({"mem": MEMORY}, {"p": {}})
    for n in range(5):
        journal.append({"kind": "p", "summary": f"r{n}"})

    first = journal.read({"journal": "p", "limit": 2})
    assert [r["summary"] for r in first["records"]] == ["r0", "r1"]
    assert first["has_more"] is True
    assert first["next"] == first["records"][-1]["cursor"]
    second = journal.read({"journal": "p", "limit": 2, "after": first["next"]})
    assert [r["summary"] for r in second["records"]] == ["r2", "r3"]
    third = journal.read({"journal": "p", "limit": 2, "after": second["next"]})
    assert [r["summary"] for r in third["records"]] == ["r4"]
    assert third["has_more"] is False
    empty = journal.read({"journal": "p", "after": third["next"]})
    assert empty["records"] == [] and empty["next"] == third["next"] and empty["error"] is None
    assert [r["summary"] for r in journal.read({"journal": "p", "after": ""})["records"]] == [
        "r0",
        "r1",
        "r2",
        "r3",
        "r4",
    ]
    assert all(set(r) >= {"pos", "cursor", "seq", "data", "author_verified"} for r in first["records"])


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ({"journal": "p", "bogus": 1}, "bad_query"),
        ({}, "bad_query"),
        ({"journal": ""}, "bad_query"),
        ({"journal": "p", "limit": 0}, "bad_query"),
        ({"journal": "p", "limit": 1001}, "bad_query"),
        ({"journal": "p", "limit": True}, "bad_query"),
        ({"journal": "p", "after": "не курсор"}, "bad_query"),
        ({"journal": "p", "after": 5}, "bad_query"),
        ({"journal": ["p"]}, "unsupported"),
        ({"journal": "p", "fields": ["ts"]}, "unsupported"),
        ({"journal": "p", "where": {"data": 1}}, "unsupported"),
        ({"journal": "p", "order": [["data", "asc"]]}, "unsupported"),
    ],
)
def test_read_errors(build, query, code):
    journal = build({"mem": MEMORY}, {"p": {}})
    journal.append({"kind": "p"})
    page = journal.read(query)
    assert page["error"]["code"] == code
    assert page["records"] == []
    assert isinstance(page["next"], str)
    if query.get("after") == "не курсор":
        assert page["next"] == "не курсор"


def test_storage_read_failure_is_storage_error(build):
    journal = build({"mem": _probe("unreadable", HazardStorage(read_raises=True))}, {"p": {}})
    page = journal.read({"journal": "p", "after": "c1"})
    assert page["error"]["code"] == "storage_error"
    assert page["records"] == [] and page["next"] == "c1"


# --- счётчики, seq, закрытие -----------------------------------------------------


def test_stats_keys_and_passport_journals_present_from_start(build):
    journal = build({"mem": MEMORY}, {"declared": {}})
    stats = journal.stats()
    top = {
        "process",
        "boot",
        "journals",
        "storages",
        "unknown_journal_writes",
        "reserved_rejected",
        "passport_unknown_keys",
        "bad_records",
        "bad_field_values",
        "last_sweep_ts",
        "data_normalized",
        "verifier_failed",
        "config_rev",
        "passport_bad_values",
        "command_untagged",
        "command_route_off",
        "command_route_bad",
        "sweep_without_policy",
        "storage_errors",
        "clock_uncounted",
        "sweep_policy_mismatch",
        "undeclared_rejected",
        "group_rule_bad",
        "group_hint_undeclared",
        "classify_failed",
        "group_unknown_keys",
        "policy_rejected",
        "rejected_overrides",
        "sweep_pass",
    }
    assert set(STATS_KEYS) == top
    assert set(stats) == top
    assert set(stats["journals"]) == {"declared"}
    assert set(stats["journals"]["declared"]) == {
        "delivery",
        "accepted",
        "written",
        "dropped_queue",
        "lost_sink",
        "inflight_on_close",
        "retried",
        "queue_depth",
        "disabled",
        "rejected_closed",
        "collapsed",
        "unclassified",
        "purged",
        "last_error",
    }
    assert stats["storages"] == {
        "mem": {"path": "", "policy_rev": "", "policy_current": False, "age": None, "age_lag_sec": None}
    }
    assert stats["storage_errors"] == {"mem": None}


def test_seq_consumed_by_failed_sync_write(build):
    probe = HazardStorage(fail_first=1)
    journal = build({"mem": _probe("fail1", probe)}, {"s": {}})
    assert journal.record("s", "tick") == 0
    assert journal.record("s", "tick") == 2
    assert [r["seq"] for r in probe.rows] == [2]
    stats = journal.stats()["journals"]["s"]
    assert (stats["accepted"], stats["written"], stats["lost_sink"]) == (2, 1, 1)
    assert journal.dropped == 1


def test_closed_check_comes_before_enabled(build):
    journal = build({"mem": MEMORY}, {"off": {"enabled": False}})
    assert journal.append({"kind": "off"}) is False
    _run_with_deadline(journal.close)
    assert journal.append({"kind": "off"}) is False
    assert journal.record("off", "tick") == 0
    stats = journal.stats()["journals"]["off"]
    assert (stats["disabled"], stats["rejected_closed"]) == (1, 2)


def test_bad_records_counted_in_dropped(build):
    journal = build({"mem": MEMORY}, {})
    assert journal.append("не dict") is False
    assert journal.append({"summary": "без журнала"}) is False
    assert journal.record("", "tick") == 0
    assert journal.stats()["bad_records"] == 3
    assert journal.dropped == 3 and type(journal.dropped) is int


# --- NullJournal, journal_of, current_journal ------------------------------------


def test_null_journal_contract():
    null = NullJournal()
    assert null.append({"kind": "x"}) is False
    assert null.record("x", "tick") == 0
    assert null.append_records([{"kind": "x"}, {"kind": "x"}]) == 0
    assert null.dropped == 4
    page = null.read({"journal": "x", "after": "c"})
    assert page["error"]["code"] == "not_wired" and page["records"] == [] and page["next"] == "c"
    assert null.capabilities("x") == {} and null.passport("x") == {} and null.stats() == {}
    assert null.purge_expired() == 0
    assert null.flush() == {"written": 0, "lost": 0, "pending": 0}
    assert null.close() == {"written": 0, "lost": 0, "pending": 0}


def test_journal_of_and_current_journal_fall_back_to_null(build):
    class Bare:
        document_sink = object()

    reset_current_journal()
    assert isinstance(journal_of(object()), NullJournal)
    assert isinstance(journal_of(Bare()), NullJournal)
    assert isinstance(current_journal(), NullJournal)

    first = build({"mem": MEMORY}, {})
    second = build({"mem": MEMORY}, {})
    first.bind_process("p1")
    second.bind_process("p2")
    assert current_journal() is second
    reset_current_journal()
    assert isinstance(current_journal(), NullJournal)


# --- ревью 1.1, круг 1 ------------------------------------------------------------


def test_non_str_keys_do_not_stop_the_plane(build):
    journal = build({"mem": {**MEMORY, 1: "мусор"}}, {"bad": {True: 1}, "ok": {}})
    assert journal.append({"kind": "bad"}) is True
    assert journal.append({"kind": "ok"}) is True
    assert journal.stats()["passport_unknown_keys"] == 1


def test_stored_data_not_shared_with_writer_or_reader(build):
    journal = build({"mem": MEMORY}, {"d": {}, "q": {"delivery": "queued"}})
    payload = {"list": [1, 2], "tags": {"x"}, 7: "ключ-число"}
    assert journal.append({"kind": "d", "data": payload}) is True
    payload["list"].append(3)
    (stored,) = journal.read({"journal": "d"})["records"]
    assert stored["data"] == {"list": [1, 2], "tags": "{'x'}", "7": "ключ-число"}
    stored["data"]["list"].append(9)
    assert journal.read({"journal": "d"})["records"][0]["data"]["list"] == [1, 2]

    blob: list = []
    assert journal.append({"kind": "q", "data": {"blob": blob}}) is True
    blob.extend(["x" * 100] * 200)  # после приёма: потолок 8192 уже проверен на копии
    _run_with_deadline(lambda: journal.flush(timeout=5.0))
    assert journal.read({"journal": "q"})["records"][0]["data"] == {"blob": []}


def test_log_handler_writing_into_journal_does_not_deadlock(build):
    """Строка лога об отказе хранилища не пишется под замком имени журнала."""
    probe = HazardStorage(fail_first=1)
    journal = build({"mem": _probe("logback", probe)}, {"j": {}})
    inner: list[bool] = []
    done_in_emit: list[bool] = []

    class IntoJournal(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            # обработчик со своим потоком записи (как QueueListener): ждёт его с дедлайном
            worker = threading.Thread(target=lambda: inner.append(journal.append({"kind": "j"})), daemon=True)
            worker.start()
            worker.join(2.0)
            done_in_emit.append(not worker.is_alive())

    handler = IntoJournal(level=logging.WARNING)
    logger = logging.getLogger("Services.journal")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    try:
        assert _run_with_deadline(lambda: journal.append({"kind": "j"}), 10.0) is False
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
    assert done_in_emit == [True]  # запись из обработчика прошла, пока обработчик её ждал
    assert inner == [True]


def test_huge_number_field_gets_default(build):
    journal = build({"mem": MEMORY}, {"n": {}})
    before = time.time()
    assert journal.append({"kind": "n", "ts": 10**400, "dur_ms": 10**400, "ref_seq": 10**400}) is True
    after = time.time()
    (stored,) = journal.read({"journal": "n"})["records"]
    assert before <= stored["ts"] <= after
    assert (stored["dur_ms"], stored["ref_seq"]) == (0.0, 0)
    assert journal.stats()["bad_field_values"] == 3


def test_surrogate_in_data_is_stored(build):
    journal = build({"mem": MEMORY}, {"s": {}})
    assert journal.append({"kind": "s", "data": {"t": "a\ud800b"}}) is True
    assert journal.read({"journal": "s"})["records"][0]["data"] == {"t": "a?b"}


def test_str_enum_journal_name_readable(build):
    class Name(str, enum.Enum):
        AUDIT = "audit_e"

    journal = build({"mem": MEMORY}, {"audit_e": {}})
    assert journal.record(Name.AUDIT, "tick") == 1
    assert journal.append({"kind": Name.AUDIT}) is True
    records = journal.read({"journal": "audit_e"})["records"]
    assert [(r["journal"], type(r["journal"]), r["seq"]) for r in records] == [("audit_e", str, 1), ("audit_e", str, 2)]
    assert set(journal.stats()["journals"]) == {"audit_e"}


def test_deeply_nested_cursor_is_bad_query(build):
    journal = build({"mem": MEMORY}, {"p": {}})
    page = journal.read({"journal": "p", "after": "[" * 200000})
    assert page["error"]["code"] == "bad_query"
    assert page["records"] == []


def test_bad_passport_field_drops_only_itself(build, caplog):
    with caplog.at_level(logging.WARNING, logger="Services.journal"):
        journal = build(
            {"mem": MEMORY},
            {"off": {"enabled": False, "queue": "много"}, "t": {"title": "Т", "retention_sec": "долго"}},
        )
    assert any("off.queue" in r.getMessage() for r in caplog.records)
    assert not any("много" in r.getMessage() for r in caplog.records)
    assert journal.append({"kind": "off"}) is False
    assert journal.stats()["journals"]["off"]["disabled"] == 1
    assert (journal.passport("off")["enabled"], journal.passport("off")["queue"]) == (False, 1024)
    assert (journal.passport("t")["title"], journal.passport("t")["retention_sec"]) == ("Т", None)


def test_negative_retention_and_cap_are_ignored(build):
    journal = build(
        {"mem": MEMORY},
        {"neg": {"retention_sec": -1, "cap_rows": -1}, "zero_ttl": {"retention_sec": 0}, "zero_cap": {"cap_rows": 0}},
    )
    for name in ("neg", "zero_ttl", "zero_cap"):
        for _ in range(2):
            journal.append({"kind": name, "ts": 100.0})
    assert (journal.passport("neg")["retention_sec"], journal.passport("neg")["cap_rows"]) == (None, None)
    assert journal.purge_expired(now=200.0) == 4  # 0 сохраняет смысл: zero_ttl и zero_cap убраны целиком
    assert len(journal.read({"journal": "neg"})["records"]) == 2
    assert journal.read({"journal": "zero_ttl"})["records"] == []
    assert journal.read({"journal": "zero_cap"})["records"] == []


# --- поправка 5: копия data (арбитраж CTO) ------------------------------------------


def _nested(depth: int) -> dict:
    """``data`` глубины ``depth``: сама ``data`` — уровень 1."""
    node: dict = {"leaf": 1}
    for _ in range(depth - 1):
        node = {"n": node}
    return node


def test_depth_20_data_roundtrips_equal(build):
    journal = build({"mem": MEMORY}, {"d": {}})
    assert journal.append({"kind": "d", "data": _nested(20)}) is True
    assert journal.read({"journal": "d"})["records"][0]["data"] == _nested(20)


def test_depth_500_truncated_record_not_lost(build):
    journal = build({"mem": MEMORY}, {"d": {}})
    assert journal.append({"kind": "d", "summary": "до"}) is True
    assert journal.append({"kind": "d", "summary": "глубокая", "data": _nested(500)}) is True
    assert journal.append({"kind": "d", "summary": "после"}) is True
    records = journal.read({"journal": "d"})["records"]
    assert [r["summary"] for r in records] == ["до", "глубокая", "после"]
    assert records[1]["data"] == {"_truncated": True, "_bytes": 0, "_head": ""}
    assert journal.stats()["journals"]["d"]["lost_sink"] == 0


def test_direct_port_batch_with_lock_writes_nothing():
    storage = MemoryStorage()
    with pytest.raises((TypeError, ValueError)):
        storage.write_batch([{"journal": "p", "data": {"a": 1}}, {"journal": "p", "data": {"lock": threading.Lock()}}])
    with pytest.raises(ValueError):
        storage.write_batch([{"journal": "p", "data": {"a": 1}}, {"journal": "p", "data": {"x": float("nan")}}])
    assert storage.read({"journal": "p"})["records"] == []
    assert storage.write_batch([{"journal": "p", "data": {"a": [1]}}]) == 1
    (row,) = storage.read({"journal": "p"})["records"]
    row["data"]["a"].append(2)
    assert storage.read({"journal": "p"})["records"][0]["data"] == {"a": [1]}


class _FailTwice:
    """Хранилище-дублёр: два первых ``write_batch`` отказывают ДО записи, дальше — память."""

    def __init__(self) -> None:
        self.inner = MemoryStorage()
        self.fails = 2

    def write_batch(self, records: list[dict]) -> int:
        if self.fails > 0:
            self.fails -= 1
            raise OSError("дублёр: отказ")
        return self.inner.write_batch(records)

    def read(self, q: dict) -> dict:
        return self.inner.read(q)

    def capabilities(self) -> dict:
        return self.inner.capabilities()

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return 0

    def policy(self) -> dict:
        return self.inner.policy()

    def set_policy(self, policy: dict, /) -> None:
        self.inner.set_policy(policy)

    def close(self) -> None:
        self.inner.close()


def make_fail_twice(config: dict) -> _FailTwice:
    return _FailTwice()


def test_retry_after_failing_storage_leaves_no_duplicates(build):
    # дублёр, который отказывает атомарно: повтор не даёт дублей (так было и на HEAD)
    double = build(
        {"mem": {"factory": "Services.journal.tests.test_journal_hazards:make_fail_twice", "config": {}}},
        {"q": {"delivery": "queued"}},
    )
    for _ in range(5):
        double.record("q", "tick")
    assert _run_with_deadline(lambda: double.flush(timeout=5.0)) == {"written": 5, "lost": 0, "pending": 0}
    assert sorted(r["seq"] for r in _all_records(double, "q")) == [1, 2, 3, 4, 5]

    # настоящее хранилище в памяти: глубокая запись в пачке не делает вставку частичной
    journal = build({"mem": MEMORY}, {"q": {"delivery": "queued"}})
    for n in range(51):
        journal.record("q", "tick", data=_nested(500) if n == 25 else {"n": n})
    assert _run_with_deadline(lambda: journal.flush(timeout=5.0)) == {"written": 51, "lost": 0, "pending": 0}
    assert sorted(r["seq"] for r in _all_records(journal, "q")) == list(range(1, 52))


def test_numpy_scalars_keep_their_type(build):
    np = pytest.importorskip("numpy")
    journal = build({"mem": MEMORY}, {"np": {}})
    data = {"i": np.int64(5), "b": np.bool_(True), "f": np.float32(0.5), "arr": np.array([1, 2]), "zero_d": np.array(7)}
    assert journal.append({"kind": "np", "data": data}) is True
    stored = journal.read({"journal": "np"})["records"][0]["data"]
    assert stored == {"i": 5, "b": True, "f": 0.5, "arr": [1, 2], "zero_d": 7}
    assert [type(stored[k]) for k in ("i", "b", "f", "zero_d")] == [int, bool, float, int]
    assert journal.stats()["data_normalized"] == 0


def test_colliding_keys_reported(build):
    journal = build({"mem": MEMORY}, {"c": {}})
    assert journal.append({"kind": "c", "data": {1: "a", "1": "b"}}) is True
    assert journal.read({"journal": "c"})["records"][0]["data"] == {"1": "b", "_collisions": ["1"]}
    assert journal.stats()["data_normalized"] == 1


def test_nan_becomes_none_and_counted(build):
    journal = build({"mem": MEMORY}, {"x": {}})
    assert journal.append({"kind": "x", "data": {"nan": float("nan"), "inf": [float("-inf")], "ok": 1.5}}) is True
    assert journal.read({"journal": "x"})["records"][0]["data"] == {"nan": None, "inf": [None], "ok": 1.5}
    assert journal.stats()["data_normalized"] == 2


# -- поправка 6: копия data переживает любое значение писателя -------------------------------


class _Converts:
    """Значение, чьё ``.tolist()`` выполняет действие писателя посреди нормализации."""

    def __init__(self, action) -> None:
        self._action = action

    def tolist(self) -> list:
        self._action()
        return [1]


class _Stringifies:
    """Значение, чьё ``str()`` выполняет действие писателя посреди разбора конверта."""

    def __init__(self, action, text: str) -> None:
        self._action = action
        self._text = text

    def __str__(self) -> str:
        self._action()
        return self._text


class _AttrRaises:
    """``__getattr__`` бросает не ``AttributeError``; ``str()`` работает."""

    def __getattr__(self, name):
        raise KeyError(name)

    def __str__(self) -> str:
        return "attr-raises"


class _NoStr:
    def __str__(self) -> str:
        raise ValueError("нет строки")


class _NothingWorks(_NoStr):
    """Бросает и поиск атрибута, и ``str()``."""

    def __getattr__(self, name):
        raise RuntimeError(name)


class _FakeArray:
    """Массив-щуп: целый ``size`` и счётчик вызовов ``.tolist()``."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.calls = 0

    def tolist(self) -> list:
        self.calls += 1
        return [0]


class _ItemsRaise(dict):
    def items(self):
        raise RuntimeError("щуп: items() бросает")


class _IterRaises(list):
    def __iter__(self):
        raise RuntimeError("щуп: __iter__ бросает")


def _data(journal, name: str) -> list:
    return [r["data"] for r in _all_records(journal, name)]


def test_dict_mutated_during_normalization_still_written(build):
    journal = build({"mem": MEMORY}, {"d": {}})
    inner: dict = {}
    inner["m"] = _Converts(lambda: inner.__setitem__("late", 1))  # писатель добавил ключ посреди обхода
    inner["z"] = 2
    assert journal.append({"kind": "d", "data": {"inner": inner}}) is True
    record: dict = {"kind": "d", "event": "e"}
    record["summary"] = _Stringifies(lambda: record.__setitem__("late", 1), "s")  # меняет саму запись
    record["op"] = "o"
    assert journal.append(record) is True
    rows = _all_records(journal, "d")
    assert [r["data"] for r in rows] == [{"inner": {"m": [1], "z": 2}}, {}]
    assert (rows[1]["event"], rows[1]["summary"], rows[1]["op"]) == ("e", "s", "o")
    assert (journal.stats()["bad_records"], journal.stats()["data_normalized"]) == (0, 0)


def test_list_mutated_during_normalization_still_written(build):
    journal = build({"mem": MEMORY}, {"l": {}})
    items: list = []

    def rewrite() -> None:  # писатель переписал список посреди обхода
        items.clear()
        items.append("late")

    items.extend([_Converts(rewrite), 2])
    assert journal.append({"kind": "l", "data": {"items": items}}) is True
    assert _data(journal, "l") == [{"items": [[1], 2]}]
    assert journal.stats()["bad_records"] == 0


def test_concurrent_writer_mutation_no_refusals(build):
    journal = build({"mem": MEMORY}, {"a": {}})
    shared = {f"k{i}": i for i in range(500)}
    stop = threading.Event()

    def mutate() -> None:  # другой поток писателя: добавил ключ, отдал GIL, убрал
        n = 0
        while not stop.is_set():
            n += 1
            shared["x"] = n
            time.sleep(0)
            del shared["x"]
            time.sleep(0)

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-4)
    mutator = threading.Thread(target=mutate, daemon=True)
    mutator.start()
    try:
        results = _run_with_deadline(
            lambda: [journal.append({"kind": "a", "data": {"state": shared}}) for _ in range(1000)], 60.0
        )
    finally:
        stop.set()
        mutator.join(5.0)
        sys.setswitchinterval(old_interval)
    assert not mutator.is_alive()
    assert results.count(False) == 0
    assert journal.stats()["bad_records"] == 0
    states = [d["state"] for d in _data(journal, "a")]
    assert len(states) == 1000
    assert {len(set(s) - {"x"}) for s in states} == {500}


def test_getattr_raising_value_falls_back_to_str(build):
    journal = build({"mem": MEMORY}, {"g": {}})
    assert journal.append({"kind": "g", "data": {"v": _AttrRaises(), "ok": 1}}) is True
    assert _data(journal, "g") == [{"v": "attr-raises", "ok": 1}]
    assert (journal.stats()["bad_records"], journal.stats()["data_normalized"]) == (0, 1)


def test_huge_fraction_falls_back(build):
    journal = build({"mem": MEMORY}, {"f": {}})
    data = {"v": fractions.Fraction(10**400), "half": fractions.Fraction(1, 2)}
    assert journal.append({"kind": "f", "data": data}) is True
    assert _data(journal, "f") == [{"v": "1" + "0" * 400, "half": 0.5}]
    assert (journal.stats()["bad_records"], journal.stats()["data_normalized"]) == (0, 1)


def test_str_raising_value_becomes_none(build):
    journal = build({"mem": MEMORY}, {"n": {}})
    assert journal.append({"kind": "n", "data": {"plain": _NoStr(), "nothing": _NothingWorks(), "ok": "s"}}) is True
    assert _data(journal, "n") == [{"plain": None, "nothing": None, "ok": "s"}]
    assert (journal.stats()["bad_records"], journal.stats()["data_normalized"]) == (0, 2)


def test_key_with_raising_str_becomes_none_key(build):
    journal = build({"mem": MEMORY}, {"k": {}})
    assert journal.append({"kind": "k", "data": {_NoStr(): 1}}) is True
    assert journal.append({"kind": "k", "data": {_NoStr(): 1, "None": 2}}) is True  # обычное правило совпадения
    assert _data(journal, "k") == [{"None": 1}, {"None": 2, "_collisions": ["None"]}]
    assert (journal.stats()["bad_records"], journal.stats()["data_normalized"]) == (0, 3)


def test_huge_int_does_not_lose_record(build):
    journal = build({"mem": MEMORY}, {"i": {}})
    old_limit = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)  # умолчание CPython; окружение могло его снять
    try:
        assert journal.append({"kind": "i", "data": {"big": 10**5000, "ok": 7, "edge": 10**4299}}) is True
    finally:
        sys.set_int_max_str_digits(old_limit)
    (data,) = _data(journal, "i")
    assert (data["big"], data["ok"], data["edge"] == 10**4299) == (None, 7, True)
    assert (journal.stats()["bad_records"], journal.stats()["data_normalized"]) == (0, 1)


def test_big_array_is_not_expanded(build):
    journal = build({"mem": MEMORY}, {"a": {}})
    big, edge, above = _FakeArray(10**6), _FakeArray(8192), _FakeArray(8193)
    assert journal.append({"kind": "a", "data": {"img": big, "n": 1}}) is True
    assert journal.append({"kind": "a", "data": {"img": edge}}) is True  # ровно потолок — ещё разворачивается
    assert journal.append({"kind": "a", "data": {"img": above}}) is True
    truncated = {"_truncated": True, "_bytes": 0, "_head": ""}
    assert _data(journal, "a") == [truncated, {"img": [0]}, truncated]
    assert (big.calls, edge.calls, above.calls) == (0, 1, 0)


def test_real_numpy_image_is_not_expanded(build):
    np = pytest.importorskip("numpy")
    journal = build({"mem": MEMORY}, {"a": {}})
    assert journal.append({"kind": "a", "data": {"img": np.zeros((480, 640, 3), dtype=np.uint8)}}) is True
    assert journal.append({"kind": "a", "data": {"small": np.arange(3)}}) is True
    assert _data(journal, "a") == [{"_truncated": True, "_bytes": 0, "_head": ""}, {"small": [0, 1, 2]}]


def test_container_whose_snapshot_raises_still_written(build):
    journal = build({"mem": MEMORY}, {"s": {}})
    assert journal.append({"kind": "s", "data": {"d": _ItemsRaise(a=1), "l": _IterRaises([1, 2])}}) is True
    assert journal.append({"kind": "s", "data": _ItemsRaise(top=1)}) is True
    assert journal.append(_ItemsRaise(kind="s", event="e", summary="whole record")) is True
    rows = _all_records(journal, "s")
    assert [r["data"] for r in rows] == [{"d": {"a": 1}, "l": [1, 2]}, {"top": 1}, {}]
    assert (rows[2]["event"], rows[2]["summary"]) == ("e", "whole record")
    assert journal.stats()["bad_records"] == 0


# -- задача 1.1a: края пачки, проверяющий, замки и лог ---------------------------------------

HAZARD_VERIFIER = "Services.journal.tests.test_journal_hazards:make_hazard_verifier"
_HAZARD_VERIFIERS: dict[str, object] = {}


def make_hazard_verifier(config: dict):
    return _HAZARD_VERIFIERS[config["key"]]


class _ShortReturn(HazardStorage):
    """Хранилище, которое пишет пачку и возвращает заданное число вместо ``len``."""

    def __init__(self) -> None:
        super().__init__()
        self.answer: object = 0

    def write_batch(self, records: list[dict]) -> int:
        super().write_batch(records)
        return self.answer


class _FreezeOthers(HazardStorage):
    """Замерзает на любом потоке, кроме ``free_ident`` (поток вызывающего пачку)."""

    def __init__(self) -> None:
        super().__init__(freeze_journal="q")
        self.free_ident = -1

    def write_batch(self, records: list[dict]) -> int:
        if threading.get_ident() == self.free_ident:
            with self._lock:
                self.rows.extend(dict(r) for r in records)
            return len(records)
        return super().write_batch(records)


def test_batch_short_return_counts_tail_as_lost(build):
    probe = _ShortReturn()
    journal = build({"mem": _probe("short", probe)}, {"a": {}, "b": {}})
    probe.answer = 1  # из трёх записано только первая
    assert journal.append_records([{"kind": "a"}, {"kind": "b"}, {"kind": "a"}]) == 1
    journals = journal.stats()["journals"]
    assert [(journals[n]["written"], journals[n]["lost_sink"]) for n in ("a", "b")] == [(1, 1), (0, 1)]
    probe.answer = 5  # больше длины пачки — не больше длины
    assert journal.append_records([{"kind": "a"}, {"kind": "b"}]) == 2
    probe.answer = None  # не целое — ничего не записано
    assert journal.append_records([{"kind": "b"}]) == 0
    journals = journal.stats()["journals"]
    assert [(journals[n]["written"], journals[n]["lost_sink"]) for n in ("a", "b")] == [(2, 1), (1, 2)]
    assert journal.dropped == 3


def test_close_waits_for_batch_in_flight(build):
    probe = HazardStorage(freeze_journal="s")
    journal = build({"mem": _probe("batch_close", probe)}, {"s": {}})
    results: list[int] = []
    batch = threading.Thread(target=lambda: results.append(journal.append_records([{"kind": "s"}])), daemon=True)
    batch.start()
    assert probe.entered.wait(5.0)
    closer = threading.Thread(target=lambda: journal.close(timeout=5.0), daemon=True)
    closer.start()
    closer.join(0.3)
    assert closer.is_alive()  # close ждёт пачку, хранилище ещё не закрыто
    assert probe.closed is False
    probe.release.set()
    batch.join(5.0)
    closer.join(5.0)
    assert not batch.is_alive() and not closer.is_alive()
    assert results == [1]
    assert (probe.closed, probe.late_writes) == (True, 0)


def test_batch_beside_queued_worker_keeps_counters(build):
    probe = _FreezeOthers()
    journal = build({"mem": _probe("beside", probe)}, {"q": {"delivery": "queued"}})
    assert journal.record("q", "one") == 1
    assert probe.entered.wait(5.0)  # поток слива замёрз в хранилище
    assert journal.record("q", "two") == 2

    def call() -> int:
        probe.free_ident = threading.get_ident()
        return journal.append_records([{"kind": "q", "summary": "b1"}, {"kind": "q", "summary": "b2"}])

    assert _run_with_deadline(call, 5.0) == 2  # замёрзший слив пачку не держит
    assert _run_with_deadline(lambda: journal.flush(timeout=0.2), 5.0) == {"written": 2, "lost": 0, "pending": 2}
    probe.release.set()
    assert _run_with_deadline(lambda: journal.flush(timeout=5.0), 10.0) == {"written": 4, "lost": 0, "pending": 0}
    assert sorted(r["seq"] for r in probe.rows) == [1, 2, 3, 4]
    assert journal.stats()["journals"]["q"]["accepted"] == 4


def test_verifier_writing_into_journal_does_not_recurse(build):
    class Auditing:
        def __init__(self) -> None:
            self.journal = None
            self.calls = 0

        def verify(self, request: dict, /) -> dict:
            self.calls += 1
            self.journal.record("audit", "verified")  # проверяющий пишет в журнал на потоке писателя
            return {"check": "ok"}

    verifier = Auditing()
    _HAZARD_VERIFIERS["auditing"] = verifier
    journal = build(
        {"mem": MEMORY},
        {"a": {}, "audit": {}},
        author_verifier={"factory": HAZARD_VERIFIER, "config": {"key": "auditing"}},
    )
    verifier.journal = journal
    try:
        assert _run_with_deadline(lambda: journal.record("a", "x"), 10.0) == 1
    finally:
        _HAZARD_VERIFIERS.clear()
    assert verifier.calls == 1
    assert [r["author_check"] for r in _all_records(journal, "a")] == ["ok"]
    assert [r["author_check"] for r in _all_records(journal, "audit")] == ["verifier_failed"]
    assert journal.stats()["verifier_failed"] == 1


def test_batch_failure_log_line_outside_name_locks(build):
    """Строка лога об отказе пачки не пишется под замками имён группы."""
    probe = HazardStorage(fail_first=1)
    journal = build({"mem": _probe("batch_log", probe)}, {"j": {}, "k": {}})
    inner: list[bool] = []
    done_in_emit: list[bool] = []

    class IntoJournal(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            worker = threading.Thread(target=lambda: inner.append(journal.append({"kind": "j"})), daemon=True)
            worker.start()
            worker.join(2.0)
            done_in_emit.append(not worker.is_alive())

    handler = IntoJournal(level=logging.WARNING)
    logger = logging.getLogger("Services.journal")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    try:
        assert _run_with_deadline(lambda: journal.append_records([{"kind": "j"}, {"kind": "k"}]), 15.0) == 0
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
    assert done_in_emit and all(done_in_emit)  # запись из обработчика прошла, пока он её ждал
    assert inner and all(inner)


def test_reserved_passport_dropped_with_warning(build, caplog):
    with caplog.at_level(logging.WARNING, logger="Services.journal"):
        journal = build({"mem": MEMORY}, {"_policy": {}, "ok": {}})
    assert set(journal.stats()["journals"]) == {"ok"}
    assert any("_policy" in r.getMessage() for r in caplog.records)
    assert journal.record("_policy", "x") == 0
    assert journal.stats()["reserved_rejected"] == 1


# -- ревью стадии 5 задачи 1.1a: замок имени пачки, защита на поток, снимок пачки --------------


class _CountingProbe(HazardStorage):
    """Щуп, который считает вызовы ``write_batch`` до замерзания."""

    def __init__(self, freeze_journal: str) -> None:
        super().__init__(freeze_journal=freeze_journal)
        self.calls = 0

    def write_batch(self, records: list[dict]) -> int:
        with self._lock:
            self.calls += 1
        return super().write_batch(records)


def test_batch_holds_name_lock_against_single_write(build):
    probe = _CountingProbe(freeze_journal="a")
    journal = build({"mem": _probe("batch_lock", probe)}, {"a": {}})
    batch_result: list[int] = []
    single_result: list[int] = []
    batch = threading.Thread(target=lambda: batch_result.append(journal.append_records([{"kind": "a"}])), daemon=True)
    batch.start()
    assert probe.entered.wait(5.0)  # write_batch пачки замёрз под замком имени "a"
    single = threading.Thread(target=lambda: single_result.append(journal.record("a", "x")), daemon=True)
    single.start()
    single.join(0.3)
    assert single.is_alive()  # одиночная запись ждёт замок имени
    assert probe.calls == 1  # и до хранилища не дошла
    probe.release.set()
    batch.join(5.0)
    single.join(5.0)
    assert not batch.is_alive() and not single.is_alive()
    assert (batch_result, single_result, probe.calls) == ([1], [2], 2)


def test_verifier_guard_is_per_thread(build):
    inside, go = threading.Event(), threading.Event()
    subjects: list[str] = []

    class Slow:
        def verify(self, request: dict, /) -> dict:
            subjects.append(request["subject"])
            if request["subject"] == "slow":
                inside.set()
                go.wait(5.0)
            return {"check": "ok"}

    _HAZARD_VERIFIERS["slow"] = Slow()
    try:
        journal = build(
            {"mem": MEMORY}, {"a": {}}, author_verifier={"factory": HAZARD_VERIFIER, "config": {"key": "slow"}}
        )
    finally:
        _HAZARD_VERIFIERS.clear()
    slow = threading.Thread(target=lambda: journal.record("a", "x", subject="slow"), daemon=True)
    slow.start()
    assert inside.wait(5.0)  # поток 1 стоит внутри verify
    # seq ставится после verify: запись потока 2 получает 1, пока поток 1 ещё внутри verify
    assert _run_with_deadline(lambda: journal.record("a", "y", subject="fast"), 5.0) == 1
    assert subjects == ["slow", "fast"]  # для записи потока 2 verify позван
    go.set()
    slow.join(5.0)
    assert not slow.is_alive()
    checks = {r["subject"]: (r["author_check"], r["author_verified"]) for r in _all_records(journal, "a")}
    assert checks == {"slow": ("ok", True), "fast": ("ok", True)}
    assert journal.stats()["verifier_failed"] == 0


def test_batch_walks_snapshot_of_records(build):
    cap = 50  # потолок роста: регрессия «живой обход» кончается, а не висит

    class Grows(dict):
        """Документ, чей ``get`` дописывает в список пачки ещё один такой же."""

        target: list = []
        grown = 0

        def get(self, key, default=None):
            if Grows.grown < cap:
                Grows.grown += 1
                Grows.target.append(Grows(kind="a"))
            return super().get(key, default)

    journal = build({"mem": MEMORY}, {"a": {}})
    records: list = [Grows(kind="a")]
    Grows.target = records
    assert _run_with_deadline(lambda: journal.append_records(records), 10.0) == 1
    assert len(_all_records(journal, "a")) == 1

    _run_with_deadline(journal.close)
    Grows.grown = 0
    records[:] = [Grows(kind="a")]
    assert _run_with_deadline(lambda: journal.append_records(records), 10.0) == 0
    assert journal.stats()["journals"]["a"]["rejected_closed"] == 1
    # подкласс list с бросающим __iter__ после close: исключение наружу не выходит
    assert _run_with_deadline(lambda: journal.append_records(_IterRaises([{"kind": "a"}])), 10.0) == 0
    assert journal.stats()["journals"]["a"]["rejected_closed"] == 2


# --- 1.1b: каталог, заглушки протокола, отказ внутри stats() ----------------------


class _CapsGate(HazardStorage):
    """Щуп каталога: ``capabilities()`` один раз ждёт, пока другой поток запишет новое имя.

    Каталог, который держит ``_states_lock`` вокруг вызова хранилища, вешает писателя (он ждёт тот же
    замок на ``_state``); каталог, который обходит живой словарь, ловит «dictionary changed size».
    """

    def __init__(self) -> None:
        super().__init__()
        self.armed = False
        self.journal = None
        self.writer_done = threading.Event()
        self.writer_in_time: bool | None = None  # итог ожидания внутри вызова хранилища

    def capabilities(self) -> dict:
        if self.armed:
            self.armed = False

            def write_new_name() -> None:
                self.journal.record("fresh", "tick")
                self.writer_done.set()

            threading.Thread(target=write_new_name, daemon=True).start()
            self.writer_in_time = self.writer_done.wait(3.0)
        return {"shared": False}


def test_journals_snapshot_against_concurrent_new_name(build):
    probe = _CapsGate()
    journal = build({"mem": _probe("caps", probe)}, {"a": {}, "b": {}})
    probe.journal = journal
    probe.armed = True

    catalog = _run_with_deadline(journal.journals, 10.0)
    # писатель закончил, пока каталог стоял внутри вызова хранилища: замок каталога он не ждал
    assert probe.writer_in_time is True, "запись нового имени ждала замок каталога"
    assert set(catalog["journals"]) == {"a", "b"}  # снимок до записи нового имени
    assert catalog["storages"] == {"mem": {"factory": PROBE_FACTORY, "status": "ok", "shared": False}}
    after = _run_with_deadline(journal.journals, 10.0)
    assert after["journals"]["fresh"]["declared"] is False


def test_reconfigure_stub_answers_and_changes_nothing(build):
    journal = build({"mem": MEMORY}, {"v": {"title": "Брак"}})
    rev = journal.stats()["config_rev"]
    assert len(rev) == 12
    other = {"default_storage": "mem", "storages": {"mem": dict(MEMORY)}, "journals": {"v": {"title": "Иной"}}}
    stub = {"applied": [], "needs_restart": [], "rejected": {}, "config_rev": rev}
    assert _run_with_deadline(lambda: journal.reconfigure(other)) == stub
    assert _run_with_deadline(lambda: journal.reconfigure(None)) == stub  # не dict — тоже не бросает
    assert journal.passport("v")["title"] == "Брак"
    assert journal.stats()["config_rev"] == rev


def test_command_observer_calls_observe_and_swallows_its_error(build, monkeypatch, caplog):
    from Services.journal import command_events

    journal = build({"mem": MEMORY}, {})
    calls: list = []

    def observe(target, phase, ctx):
        calls.append((target, phase, ctx))
        raise RuntimeError("SECRET-OBSERVE-77")

    monkeypatch.setattr(command_events, "observe", observe)
    ctx = {"command": "x", "phase": "refused"}
    with caplog.at_level(logging.DEBUG, logger="Services.journal"):
        assert _run_with_deadline(lambda: journal.command_observer("refused", ctx)) is None
    assert calls == [(journal, "refused", ctx)]
    assert "SECRET-OBSERVE-77" not in caplog.text
    assert command_events.__all__ == ["observe"]


def test_failure_inside_stats_and_journals_does_not_escape(build, monkeypatch):
    journal = build({"mem": MEMORY}, {"a": {}})

    def broken(state):
        raise RuntimeError("щуп: счётчики")

    monkeypatch.setattr(journal, "_counters", broken)
    assert _run_with_deadline(journal.stats) == {}
    monkeypatch.setattr(journal, "_factories", None)  # .get у None бросает внутри каталога
    catalog = _run_with_deadline(journal.journals)
    assert (catalog["v"], catalog["journals"], catalog["storages"]) == (1, {}, {})


def test_null_journal_new_members():
    from Services.journal.interfaces import IJournal

    null = NullJournal()
    assert isinstance(null, IJournal)
    assert null.journals() == {}
    assert null.reconfigure({"journals": {}}) == {"applied": [], "needs_restart": [], "rejected": {}, "config_rev": ""}
    assert null.command_observer("refused", {}) is None
    assert null.dropped == 0
    assert null.purge_expired(journal="a") == 0


# --- поправка 18: purge_expired(journal=...) — тот же такт, суженный до журнала ------------


def _purge_set(build):
    passports = {"a": {"retention_sec": 10, "cap_rows": 2}, "b": {"retention_sec": 10, "cap_rows": 2}, "plain": {}}
    journal = build({"mem": MEMORY}, passports)
    for name in ("a", "b", "plain"):
        for ts in (100.0, 195.0, 196.0, 197.0):
            assert journal.append({"kind": name, "ts": ts}) is True
    return journal


def _ts(journal, name: str) -> list[float]:
    return [r["ts"] for r in _all_records(journal, name)]


def test_manual_purge_equals_tick_neighbour_untouched(build):
    manual = _purge_set(build)
    # срок: ts < 190 уходит (100.0); потолок 2: из трёх оставшихся уходит самая старая (195.0)
    assert _run_with_deadline(lambda: manual.purge_expired(now=200.0, journal="a")) == 2
    assert _ts(manual, "a") == [196.0, 197.0]
    assert _ts(manual, "b") == [100.0, 195.0, 196.0, 197.0]  # сосед с тем же сроком не тронут
    assert _ts(manual, "plain") == [100.0, 195.0, 196.0, 197.0]

    # копия того же набора: полный такт даёт для a то же самое
    tick = _purge_set(build)
    assert _run_with_deadline(lambda: tick.purge_expired(now=200.0)) == 4
    assert _ts(tick, "a") == _ts(manual, "a") == [196.0, 197.0]
    assert _ts(tick, "b") == [196.0, 197.0]

    # неизвестное имя, "", журнал без срока и потолка → 0
    for name in ("nope", "", "plain"):
        assert _run_with_deadline(lambda name=name: manual.purge_expired(now=200.0, journal=name)) == 0


def test_manual_purge_does_not_move_last_sweep_ts(build):
    journal = _purge_set(build)
    assert journal.stats()["last_sweep_ts"] is None
    assert _run_with_deadline(lambda: journal.purge_expired(now=200.0, journal="a")) == 2
    assert journal.stats()["last_sweep_ts"] is None  # суженный вызов — не полный такт
    # ts < 290: у a уходят обе оставшиеся, у b — все четыре
    assert _run_with_deadline(lambda: journal.purge_expired(now=300.0)) == 6
    assert journal.stats()["last_sweep_ts"] == 300.0
    assert _run_with_deadline(lambda: journal.purge_expired(now=400.0, journal="b")) == 0
    assert journal.stats()["last_sweep_ts"] == 300.0


# --- ревью 1.1b (поправка 22): мера страницы, detail, исключение с бросающим __repr__ ------


def _pages(journal, name: str) -> list[dict]:
    pages: list[dict] = []
    after = ""
    while True:
        page = _run_with_deadline(lambda: journal.read({"journal": name, "limit": 1000, "after": after}), 20.0)
        pages.append(page)
        assert page["error"] is None, page["error"]
        if not page["has_more"]:
            return pages
        assert len(pages) < 10, "дочитка не сходится"
        after = page["next"]


def test_page_measure_survives_surrogate_and_huge_int(build):
    journal = build({"mem": MEMORY}, {"a": {}})
    secret_summary = "s" * 200_000 + "\udcff"
    assert journal.record(
        "a", "login", author="PRIVATE-AUTHOR", data={"pin": "PRIVATE-PIN-4711"}, summary=secret_summary
    )
    assert journal.record("a", "huge", level_no=10**5000) == 2
    assert journal.record("a", "op", op="o\udcff", subject="x\udcff") == 3
    assert journal.record("a", "tail") == 4
    # 1.1d (поправка 19): запись вне шкалы не пишет 10**5000 — level_no из level (нет → 0), счётчик +1
    assert [r["level_no"] for r in _all_records(journal, "a")][1] == 0
    assert journal.stats()["bad_field_values"] == 1
    # такое значение может вернуть только чужое хранилище: кладём его в строку хранилища напрямую
    (huge_row,) = [r for r in journal._storages["mem"]._rows["a"] if r["event"] == "huge"]
    huge_row["level_no"] = 10**5000  # мера записи не берётся: dumps бросает

    pages = _pages(journal, "a")
    assert [r["event"] for p in pages for r in p["records"]] == ["login", "huge", "op", "tail"]
    # запись без меры уходит на странице одна: [login], [huge], [op, tail]
    assert [[r["event"] for r in p["records"]] for p in pages] == [["login"], ["huge"], ["op", "tail"]]


def test_read_error_detail_is_class_name_only(build, monkeypatch):
    probe = HazardStorage()

    def read_raises(q):
        raise OSError("PRIVATE-PIN-4711")

    probe.read = read_raises
    journal = build({"mem": MEMORY, "p": _probe("detail", probe)}, {"a": {}, "b": {"storage": "p"}})
    page = _run_with_deadline(lambda: journal.read({"journal": "b"}))
    assert page["error"] == {"code": "storage_error", "detail": "OSError"}

    import Services.journal.journal as journal_module

    def cap_raises(page):
        raise ValueError("PRIVATE-AUTHOR")

    monkeypatch.setattr(journal_module, "_cap_page", cap_raises)
    assert journal.record("a", "e") == 1
    page = _run_with_deadline(lambda: journal.read({"journal": "a"}))
    assert page["error"] == {"code": "storage_error", "detail": "ValueError"}


class _ReprRaises(Exception):
    """Исключение, у которого и ``repr``, и ``str`` бросают."""

    def __repr__(self) -> str:
        raise RuntimeError("repr бросил")

    def __str__(self) -> str:
        raise RuntimeError("str бросил")


class _BadReprStorage(HazardStorage):
    def capabilities(self) -> dict:
        raise _ReprRaises()

    def write_batch(self, records: list[dict]) -> int:
        raise _ReprRaises()


def make_bad_repr(config: dict) -> HazardStorage:
    raise _ReprRaises()


def test_exception_with_raising_repr_does_not_escape(build):
    bad = _BadReprStorage()
    journal = build(
        {
            "mem": MEMORY,
            "bad": _probe("bad_repr", bad),
            "dead": {"factory": "Services.journal.tests.test_journal_hazards:make_bad_repr", "config": {}},
        },
        {"b": {"storage": "bad"}, "d": {"storage": "dead"}},
    )  # сборка не бросает: фабрика не-default хранилища бросила исключение с бросающим __repr__
    assert _run_with_deadline(lambda: journal.capabilities("b")) == {}
    assert _run_with_deadline(lambda: journal.append({"kind": "b"})) is False
    counters = journal.stats()["journals"]["b"]
    assert (counters["lost_sink"], journal.stats()["bad_records"]) == (1, 0)  # отказ хранилища, не «плохая запись»
    catalog = _run_with_deadline(journal.journals)
    assert catalog["journals"]["b"]["capabilities"] == {}
    assert catalog["storages"]["dead"]["status"] == "failed"


def test_catalog_keys_are_plain_str(build):
    class Name(str):
        pass

    journal = build({"mem": MEMORY}, {})
    assert journal.record(Name("sub"), "e") == 1
    catalog = _run_with_deadline(journal.journals)
    assert [type(key) for key in catalog["journals"]] == [str]
    assert [type(key) for key in journal.stats()["journals"]] == [str]


# --- 1.1d: строки лога путей записи, шкала важности, node, каталог конверта ----------------


def test_write_path_failure_logs_class_name_only(build, monkeypatch, caplog):
    """Поправка 23: сбой разбора на append, record и в пачке — строка с именем класса, без трассировки."""
    journal = build({"mem": MEMORY}, {"a": {}})

    def accept_raises(*args, **kwargs):
        raise KeyError("SECRET-WRITE-5150")

    def group_raises(items, deadline=None):
        raise LookupError("SECRET-BATCH-6060")

    with caplog.at_level(logging.DEBUG, logger="Services.journal"):
        monkeypatch.setattr(journal, "_accept", accept_raises)
        assert _run_with_deadline(lambda: journal.append({"kind": "a"})) is False  # _submit
        assert _run_with_deadline(lambda: journal.record("a", "e")) == 0  # _submit
        assert _run_with_deadline(lambda: journal.append_records([{"kind": "a"}])) == 0  # _accept_batch
        monkeypatch.undo()
        monkeypatch.setattr(journal, "_write_group", group_raises)
        assert _run_with_deadline(lambda: journal.append_records([{"kind": "a"}])) == 0  # append_records

    messages = [r.getMessage() for r in caplog.records]
    assert sum("KeyError" in m for m in messages) == 3
    assert sum("LookupError" in m for m in messages) == 1
    assert "SECRET-" not in caplog.text
    assert [r for r in caplog.records if r.exc_info] == []
    assert journal.stats()["bad_records"] == 3  # append, record, элемент пачки; сбой пачки целиком — не «плохая запись»


def test_level_no_from_enum_level_and_int_subclass(build):
    """Поправка 25: level_no — по исходному объекту level; подкласс int в шкале пишется обычным целым."""
    from multiprocess_framework.modules.logger_module.log_enums import LogLevel

    class Sev(enum.IntEnum):
        HIGH = 20

    class ValueRaises:
        @property
        def value(self):
            raise RuntimeError("щуп: value бросил")

    journal = build({"mem": MEMORY}, {"a": {}})
    assert journal.record("a", "enum", level=LogLevel.ERROR) == 1
    assert journal.record("a", "intenum", level_no=Sev.HIGH) == 2
    assert journal.record("a", "value_raises", level=ValueRaises()) == 3
    rows = _all_records(journal, "a")
    assert [(r["level"], r["level_no"], type(r["level_no"])) for r in rows[:2]] == [
        ("LogLevel.ERROR", 17, int),
        ("", 20, int),
    ]
    assert rows[2]["level_no"] == 0  # severity_of бросил → 0, запись есть
    assert journal.stats()["bad_field_values"] == 0


def test_node_from_schema_object_and_writer_cannot_override(build):
    """``make_journal_sink(JournalSinkConfig(...))`` тоже несёт node; ключ писателя node молча снят."""
    from Services.journal.interfaces import JournalSinkConfig

    config = JournalSinkConfig(default_storage="mem", storages={"mem": MEMORY}, journals={"a": {}}, node="L-7")
    journal = _run_with_deadline(lambda: make_journal_sink(config))
    try:
        assert journal.append({"kind": "a", "node": "forged", "repeats": 99}) is True
        (row,) = _all_records(journal, "a")
        assert (row["node"], row["repeats"], row["data"]) == ("L-7", 1, {})
    finally:
        _run_with_deadline(journal.close)


def test_node_with_surrogate_is_cleaned(build):
    """``node`` с одиночным суррогатом (так его отдаёт YAML) не доходит до записи: она обязана кодироваться в UTF-8."""
    from Services.journal.interfaces import JournalSinkConfig

    node = "line" + chr(0xDCFF)
    config = JournalSinkConfig(default_storage="mem", storages={"mem": MEMORY}, journals={"a": {}}, node=node)
    journal = _run_with_deadline(lambda: make_journal_sink(config))
    try:
        assert journal.append({"kind": "a"}) is True
        (row,) = _all_records(journal, "a")
        assert row["node"] == "line?"
    finally:
        _run_with_deadline(journal.close)


def test_envelope_catalog_is_a_fresh_copy_per_call(build):
    """Каталог конверта неизменен: правка ответа вызывающим не портит следующий ответ, в том числе из потоков."""
    journal = build({"mem": MEMORY}, {})
    first = _run_with_deadline(journal.journals)["envelope"]
    first[0]["title"] = "испорчено"
    first.pop()
    errors: list = []

    def reader() -> None:
        for _ in range(200):
            envelope = journal.journals()["envelope"]
            if len(envelope) != 28 or envelope[0]["title"] == "испорчено":
                errors.append(envelope[0])
                return

    threads = [threading.Thread(target=reader, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10.0)
    assert [t for t in threads if t.is_alive()] == []
    assert errors == []
    assert _run_with_deadline(journal.journals)["envelope"][0] == {
        "field": "v",
        "title": "Версия конверта",
        "type": "int",
        "order": 1,
    }
