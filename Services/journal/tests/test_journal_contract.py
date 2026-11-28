"""Приёмочные тесты контракта журнала (задача 1.1, слепой RED).

Источники ожиданий: ``plans/2026-11-27_journal-unified-service/tasks/1.1.md``,
``contract-v1.md``, ``design.md`` (Д3–Д8). Реализацию автор тестов не читал.
Журнал собирается только фабрикой ``make_journal_sink`` и проверяется по наблюдаемому
эффекту: возвраты, прочитанные записи, ``stats()``, вызовы тестового хранилища.
Всё, что может зависнуть, идёт в daemon-потоке с дедлайном (pytest-timeout нет).
"""

from __future__ import annotations

import sys
import threading
import time

import pytest

from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

MEMORY_FACTORY = "Services.journal.memory_storage:make"
PROBE_FACTORY = "Services.journal.tests.test_journal_contract:make_probe"

# Тестовые хранилища, которые отдаёт фабрика ``make_probe`` по ключу из конфига.
_PROBES: dict[str, ProbeStorage] = {}


class ProbeStorage:
    """Хранилище-щуп: помнит вызовы ``write_batch``, умеет отказывать и замерзать."""

    def __init__(self, fail_first: int = 0, gate: threading.Event | None = None) -> None:
        self._lock = threading.Lock()
        self.fail_left = fail_first
        self.gate = gate
        self.call_times: list[float] = []
        self.written: list[dict] = []

    @property
    def calls(self) -> int:
        with self._lock:
            return len(self.call_times)

    def write_batch(self, records: list[dict]) -> int:
        with self._lock:
            self.call_times.append(time.perf_counter())
        if self.gate is not None:
            self.gate.wait(30.0)  # потолок: поток слива не может повиснуть навсегда
        with self._lock:
            if self.fail_left > 0:
                self.fail_left -= 1
                raise OSError("probe: хранилище отказало")
            self.written.extend(dict(r) for r in records)
        return len(records)

    def read(self, q: dict) -> dict:
        with self._lock:
            found = [dict(r) for r in self.written if r.get("journal") == q.get("journal")]
        return {"v": 1, "records": found, "next": "", "has_more": False, "lost": False, "dropped": 0, "error": None}

    def capabilities(self) -> dict:
        return {}

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return 0

    def policy(self) -> dict:
        return {}

    def set_policy(self, policy: dict, /) -> None:
        return None

    def close(self) -> None:
        return None


def make_probe(config: dict) -> ProbeStorage:
    """Фабрика ``storages.<имя>``: отдаёт заранее приготовленный щуп."""
    return _PROBES[config["key"]]


def _probe_spec(key: str, probe: ProbeStorage) -> dict:
    _PROBES[key] = probe
    return {"factory": PROBE_FACTORY, "config": {"key": key}}


def _memory_spec() -> dict:
    return {"factory": MEMORY_FACTORY, "config": {}}


def _run_with_deadline(fn, timeout: float = 10.0):
    """Позвать ``fn`` в daemon-потоке; зависание — падение теста, исключение — наружу."""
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
    """Фабрика журналов с уборкой. Если ни один не собрался, заглушки в teardown не зовутся."""
    made: list = []

    def _build(storages: dict, journals: dict, default_storage: str = "mem"):
        journal = make_journal_sink({"default_storage": default_storage, "storages": storages, "journals": journals})
        made.append(journal)
        return journal

    yield _build
    for probe in _PROBES.values():
        if probe.gate is not None:
            probe.gate.set()
    if made:
        for journal in made:
            _run_with_deadline(journal.close)
        reset_current_journal()
    _PROBES.clear()


def _page(journal, name: str, **query) -> dict:
    page = journal.read({"journal": name, **query})
    assert page["error"] is None, page["error"]
    return page


def _records(journal, name: str, **query) -> list[dict]:
    return _page(journal, name, **query)["records"]


class _SlowHashName(str):
    """Имя журнала с python-уровневым ``__hash__``.

    Любое обращение к словарю по такому имени отпускает GIL, поэтому незащищённое
    «прочитал seq — записал seq+1» перемежается между потоками. Для реализации с
    замком это обычная строка.
    """

    def __hash__(self) -> int:
        time.sleep(0)
        return str.__hash__(self)


def test_seq_monotonic_two_threads(build):
    names = (_SlowHashName("a"), _SlowHashName("b"))
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for round_no in range(5):
            journal = build({"mem": _memory_spec()}, {"a": {}, "b": {}})
            barrier = threading.Barrier(2)
            got: list[dict[str, list[int]]] = [{"a": [], "b": []}, {"a": [], "b": []}]
            errors: list[str] = []

            def writer(slot: int, journal=journal, barrier=barrier, got=got, errors=errors) -> None:
                try:
                    barrier.wait(5.0)
                    for i in range(1000):
                        name = names[i % 2]
                        got[slot][str(name)].append(journal.record(name, "tick"))
                except BaseException as exc:  # noqa: BLE001
                    errors.append(repr(exc))

            threads = [threading.Thread(target=writer, args=(slot,), daemon=True) for slot in (0, 1)]
            for thread in threads:
                thread.start()
            deadline = time.monotonic() + 10.0
            for thread in threads:
                thread.join(max(0.0, deadline - time.monotonic()))
            assert not any(t.is_alive() for t in threads), f"раунд {round_no}: потоки не кончили за 10 с"
            assert errors == []

            for name in ("a", "b"):
                returned = sorted(got[0][name] + got[1][name])
                assert returned == list(range(1, 1001)), f"раунд {round_no}, журнал {name}: возвращённые seq"
                stored = sorted(r["seq"] for r in _records(journal, name, limit=1000))
                assert stored == list(range(1, 1001)), f"раунд {round_no}, журнал {name}: записанные seq"
    finally:
        sys.setswitchinterval(old_interval)


def test_sync_append_true_means_readable(build):
    journal = build({"mem": _memory_spec()}, {"verdict": {"delivery": "sync"}})

    before = time.time()
    accepted = journal.append({"kind": "verdict", "summary": "брак"})
    after = time.time()
    page = _page(journal, "verdict")  # без flush

    assert accepted is True
    assert page["v"] == 1
    assert len(page["records"]) == 1
    record = page["records"][0]
    assert record["v"] == 1
    assert record["journal"] == "verdict"
    assert record["summary"] == "брак"
    assert record["seq"] == 1
    assert isinstance(record["boot"], str) and record["boot"] != ""
    assert before <= record["ts"] <= after
    assert isinstance(record["cursor"], str)
    assert page["next"] == record["cursor"]


def test_envelope_input_rules(build):
    journal = build({"mem": _memory_spec()}, {"verdict": {}, "audit": {}, "big": {}, "pos_rules": {}})
    journal.bind_process("proc_a")

    # append: kind сильнее journal; None -> умолчание; лишний ключ и свой seq -> data
    assert (
        journal.append(
            {
                "kind": "verdict",
                "journal": "audit",
                "source": "robot_control",
                "summary": None,
                "foo": "bar",
                "seq": 7,
                "process": "spoof",  # поля библиотеки писатель не перекрывает
                "boot": "spoof",
                "v": 9,
            }
        )
        is True
    )
    assert journal.append({"journal": "verdict", "source": ""}) is True
    first, second = _records(journal, "verdict")
    assert first["journal"] == "verdict"
    assert first["source"] == "robot_control"
    assert first["process"] == "proc_a"
    assert first["v"] == 1
    assert first["boot"] != "spoof"
    assert first["summary"] == ""
    assert first["seq"] == 1
    assert first["data"] == {"foo": "bar", "seq": 7}
    assert second["source"] == "proc_a"
    assert second["data"] == {}
    assert _records(journal, "audit") == []

    # record: позиционные journal и event сильнее одноимённых ключей и kind
    assert journal.record("pos_rules", "admit", **{"journal": "audit", "event": "other", "kind": "audit"}) == 1
    (positional,) = _records(journal, "pos_rules")
    assert positional["event"] == "admit"
    assert positional["data"] == {}
    assert _records(journal, "audit") == []

    # потолок data = 8192 байта utf-8 JSON; '{"blob": ""}' занимает 12 байт
    for blob in ("x" * 10000, "x" * 8180, "x" * 8181, "ж" * 4100):
        assert journal.append({"kind": "big", "data": {"blob": blob}}) is True
    huge, exact, over, cyrillic = [r["data"] for r in _records(journal, "big")]
    assert huge == {"_truncated": True, "_bytes": 10012, "_head": '{"blob": "' + "x" * 1014}
    assert exact == {"blob": "x" * 8180}  # ровно 8192 — не режется
    assert over == {"_truncated": True, "_bytes": 8193, "_head": '{"blob": "' + "x" * 1014}
    assert cyrillic == {"_truncated": True, "_bytes": 8212, "_head": '{"blob": "' + "ж" * 1014}


def test_queued_overflow_counts_dropped_per_journal(build):
    gate = threading.Event()
    probe = ProbeStorage(gate=gate)
    queued = {"delivery": "queued", "queue": 4}
    journal = build({"mem": _probe_spec("frozen", probe)}, {"a": dict(queued), "b": dict(queued)})

    def produce() -> None:
        for n in range(2):
            journal.record("b", "tick", n=n)
        for n in range(20):
            journal.record("a", "tick", n=n)

    try:
        _run_with_deadline(produce, 5.0)  # queued не ждёт замёрзшее хранилище
        stats = journal.stats()["journals"]
        dropped_a = stats["a"]["dropped_queue"]
        assert stats["b"]["dropped_queue"] == 0
        # очередь 4 + не больше 4 в полёте у потока слива: из 20 потеряно от 12 до 16
        assert 12 <= dropped_a <= 16
        assert stats["a"]["accepted"] == 20
        assert journal.dropped == dropped_a
    finally:
        gate.set()

    outcome = _run_with_deadline(lambda: journal.flush(timeout=5.0))
    assert outcome == {"written": 22 - dropped_a, "lost": dropped_a, "pending": 0}
    assert [r["data"]["n"] for r in probe.written if r["journal"] == "b"] == [0, 1]
    survivors_a = [r["data"]["n"] for r in probe.written if r["journal"] == "a"]
    assert survivors_a[-1] == 19  # DROP_OLDEST: самая новая уцелела
    assert len(survivors_a) == 20 - dropped_a
    assert _page(journal, "a")["dropped"] == dropped_a
    assert _page(journal, "b")["dropped"] == 0


def test_queued_failed_batch_retried_then_lost(build):
    queued = {"delivery": "queued"}  # retry по умолчанию 3 — всего 4 попытки

    # три исключения — четвёртая попытка записала
    probe3 = ProbeStorage(fail_first=3)
    journal3 = build({"mem": _probe_spec("fail3", probe3)}, {"h": dict(queued)})
    journal3.record("h", "tick")
    outcome = _run_with_deadline(lambda: journal3.flush(timeout=5.0))
    stats = journal3.stats()["journals"]["h"]
    assert outcome == {"written": 1, "lost": 0, "pending": 0}
    assert [r["seq"] for r in probe3.written] == [1]
    assert probe3.calls == 4
    assert stats["retried"] == 3
    assert stats["written"] == 1
    assert stats["lost_sink"] == 0
    t = probe3.call_times
    gaps = [t[1] - t[0], t[2] - t[1], t[3] - t[2]]
    # паузы 0.05 / 0.2 / 0.8 с (допуск на гранулярность таймера Windows)
    assert gaps[0] >= 0.03 and gaps[1] >= 0.17 and gaps[2] >= 0.75, gaps

    # четыре исключения — пачка потеряна, пятой попытки нет
    probe4 = ProbeStorage(fail_first=4)
    journal4 = build({"mem": _probe_spec("fail4", probe4)}, {"h": dict(queued)})
    journal4.record("h", "tick")
    outcome = _run_with_deadline(lambda: journal4.flush(timeout=5.0))
    stats = journal4.stats()["journals"]["h"]
    assert outcome == {"written": 0, "lost": 1, "pending": 0}
    assert probe4.written == []
    assert probe4.calls == 4
    assert stats["retried"] == 3
    assert stats["lost_sink"] == 1
    assert journal4.dropped == 1

    # отказ не убил поток слива: следующая запись доходит
    journal4.record("h", "tick")
    outcome = _run_with_deadline(lambda: journal4.flush(timeout=5.0))
    assert outcome == {"written": 1, "lost": 1, "pending": 0}
    assert [r["seq"] for r in probe4.written] == [2]


def test_disabled_journal_returns_zero_no_storage_call(build):
    probe = ProbeStorage()
    journal = build(
        {"mem": _probe_spec("disabled", probe)},
        {"off": {"enabled": False}, "off_q": {"enabled": False, "delivery": "queued"}, "on": {}},
    )

    for name in ("off", "off_q"):
        assert journal.append({"kind": name}) is False
        assert journal.record(name, "tick") == 0
    _run_with_deadline(lambda: journal.flush(timeout=2.0))

    assert probe.calls == 0
    stats = journal.stats()["journals"]
    assert stats["off"]["disabled"] == 2
    assert stats["off_q"]["disabled"] == 2
    assert journal.dropped == 0
    # контроль: то же хранилище подключено и пишет включённый журнал
    assert journal.append({"kind": "on"}) is True
    assert probe.calls == 1


def test_unknown_journal_written_and_readable(build):
    side = ProbeStorage()
    journal = build(
        {"side": _probe_spec("side", side), "mem": _memory_spec()},
        {"sided": {"storage": "side"}, "known": {"retention_sec": 10}},
        default_storage="mem",
    )

    assert journal.append({"kind": "mystery", "ts": 100.0, "summary": "first"}) is True
    assert journal.record("mystery", "tick", ts=100.0, summary="second") == 2

    records = _records(journal, "mystery")
    assert [r["summary"] for r in records] == ["first", "second"]
    assert [r["seq"] for r in records] == [1, 2]
    assert side.calls == 0  # пишется в default_storage, а не в первое попавшееся
    stats = journal.stats()
    assert stats["unknown_journal_writes"] == 2
    assert stats["journals"]["mystery"]["delivery"] == "sync"
    assert stats["journals"]["mystery"]["written"] == 2

    # неизвестный журнал не убирается; известный с тем же возрастом — убран
    assert journal.append({"kind": "known", "ts": 100.0}) is True
    assert journal.purge_expired(now=1000.0) == 1
    assert _records(journal, "known") == []
    assert [r["summary"] for r in _records(journal, "mystery")] == ["first", "second"]


def test_purge_expired_by_memory_passport(build):
    journal = build({"mem": _memory_spec()}, {"t": {"retention_sec": 10}, "keep": {}})
    journal.append({"kind": "t", "ts": 100.0, "summary": "old"})
    journal.append({"kind": "t", "ts": 195.0, "summary": "fresh"})
    journal.append({"kind": "keep", "ts": 1.0, "summary": "forever"})

    assert journal.purge_expired(now=200.0) == 1
    assert [r["summary"] for r in _records(journal, "t")] == ["fresh"]

    # граница строгая: удаляется ts < now - retention_sec, ровно 190.0 остаётся
    journal.append({"kind": "t", "ts": 190.0, "summary": "edge"})
    assert journal.purge_expired(now=200.0) == 0
    assert [r["summary"] for r in _records(journal, "t")] == ["fresh", "edge"]

    # фреймворк зовёт без аргументов: now = time.time()
    assert journal.purge_expired() == 2
    assert _records(journal, "t") == []
    assert [r["summary"] for r in _records(journal, "keep")] == ["forever"]

    # потолок cap_rows: удаляются старые по pos (порядку записи), а не по ts
    capped = build({"mem": _memory_spec()}, {"c": {"cap_rows": 2}})
    for ts, summary in ((300.0, "w1"), (100.0, "w2"), (200.0, "w3")):
        capped.append({"kind": "c", "ts": ts, "summary": summary})
    assert capped.purge_expired() == 1
    assert [r["summary"] for r in _records(capped, "c")] == ["w2", "w3"]
