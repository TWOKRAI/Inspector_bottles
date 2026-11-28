"""Приёмочные тесты задачи 1.1c (слепой RED): схлопывание повторов в библиотеке журнала.

Источники ожиданий: ``plans/2026-11-27_journal-unified-service/tasks/1.1c.md`` (REDS, ACCEPTANCE) и
``contract-v1.md``, «Дополнения поправки 54» (единственный источник литералов схлопывания).
``journal.py`` и ``memory_storage.py`` автор тестов не читал. Новые имена из ``interfaces.py`` берутся
через ``getattr``: до реализации тест падает ассертом, а не импортом. Журнал собирается только фабрикой
``make_journal_sink``; хранилище — настоящее в памяти внутри шпиона. Наблюдается только внешнее: строки
хранилища, ``stats()``, возвраты вызовов и вызовы ``write_batch``. Тело каждого теста идёт в
daemon-потоке со сроком: взаимная блокировка — красный тест, а не зависший прогон.
"""

from __future__ import annotations

import functools
import sys
import threading
import time

import pytest

from Services.journal import interfaces, make_journal_sink
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import reset_current_journal

SPY_FACTORY = "Services.journal.tests.test_collapse:make_spy"
BROKEN_FACTORY = "Services.journal.tests.test_collapse:make_broken_storage"
VERIFIER_FACTORY = "Services.journal.tests.test_collapse:make_verifier"

_SPIES: dict[str, SpyStorage] = {}
_VERIFIERS: dict[str, CredentialVerifier] = {}


class SpyStorage:
    """Настоящее хранилище в памяти и след вызовов ``write_batch``; умеет отказывать и замерзать."""

    def __init__(self, *, raises: bool = False, hang_first_then_raise: bool = False, shared: bool = False) -> None:
        self._inner = make_memory({})
        self._lock = threading.Lock()
        self.raises = raises
        self.hang_first_then_raise = hang_first_then_raise
        self.shared = shared
        self.entered = threading.Event()
        self.release = threading.Event()
        self.batches: list[list[dict]] = []

    @property
    def calls(self) -> int:
        with self._lock:
            return len(self.batches)

    def write_batch(self, records: list[dict]) -> int:
        with self._lock:
            self.batches.append([dict(r) for r in records])
            number = len(self.batches)
        if self.hang_first_then_raise and number == 1:
            self.entered.set()
            self.release.wait(15.0)  # потолок: поток не может повиснуть навсегда
            raise OSError("щуп: отказ первой записи")
        if self.raises:
            raise OSError("щуп: отказ записи")
        return self._inner.write_batch(records)

    def read(self, q: dict) -> dict:
        return self._inner.read(q)

    def capabilities(self) -> dict:
        caps = dict(self._inner.capabilities())
        if self.shared:
            caps["shared"] = True
        return caps

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return self._inner.purge(journal, older_than_ts=older_than_ts, keep_last=keep_last)

    def policy(self) -> dict:
        return self._inner.policy()

    def set_policy(self, policy: dict, /) -> None:
        self._inner.set_policy(policy)

    def close(self) -> None:
        self.release.set()
        self._inner.close()


def make_spy(config: dict) -> SpyStorage:
    return _SPIES[config["key"]]


def make_broken_storage(config: dict) -> SpyStorage:
    raise OSError("щуп: фабрика хранилища отказала")


class CredentialVerifier:
    """Проверяющий: ``credential == "good"`` → ``ok``, иначе ``no_pass``; помнит число вызовов."""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    def verify(self, request: dict, /) -> dict:
        self.requests.append(dict(request))
        return {"check": "ok" if request["credential"] == "good" else "no_pass"}


def make_verifier(config: dict) -> CredentialVerifier:
    return _VERIFIERS[config["key"]]


def _verifier_spec(verifier: CredentialVerifier) -> dict:
    key = f"v{len(_VERIFIERS)}"
    _VERIFIERS[key] = verifier
    return {"factory": VERIFIER_FACTORY, "config": {"key": key}}


def _run_with_deadline(fn, timeout: float):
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


def _deadline(seconds: float):
    """Всё тело теста — в daemon-потоке со сроком."""

    def decorate(test):
        @functools.wraps(test)
        def wrapper(*args, **kwargs):
            _run_with_deadline(lambda: test(*args, **kwargs), seconds)

        return wrapper

    return decorate


@pytest.fixture
def build():
    """Фабрика журналов с уборкой. ``journals`` — паспорта; хранилище ``mem`` — свой шпион."""
    made: list = []

    def _build(journals: dict, *, spy: SpyStorage | None = None, extra_storages: dict | None = None, **config):
        spy = spy or SpyStorage()
        key = f"s{len(_SPIES)}"
        _SPIES[key] = spy
        storages = {"mem": {"factory": SPY_FACTORY, "config": {"key": key}}, **(extra_storages or {})}
        journal = make_journal_sink({"default_storage": "mem", "storages": storages, "journals": journals, **config})
        made.append(journal)
        return journal, spy

    yield _build
    for spy in _SPIES.values():
        spy.release.set()
    try:
        for journal in made:
            _run_with_deadline(journal.close, 10.0)
    finally:
        reset_current_journal()
        _SPIES.clear()
        _VERIFIERS.clear()


def _collapsing(**passport) -> dict:
    """Паспорт со схлопыванием ``refuse``."""
    return {"collapse_events": ["refuse"], **passport}


def _rows(journal, name: str = "d") -> list[dict]:
    page = journal.read({"journal": name, "limit": 1000})
    assert page["error"] is None, page["error"]
    return page["records"]


def _brief(journal, name: str = "d") -> list[tuple]:
    """Строки журнала по порядку записи: ``(seq, subject, repeats)``."""
    return [(r["seq"], r["subject"], r["repeats"]) for r in _rows(journal, name)]


def _counts(journal, name: str = "d") -> dict:
    """Счётчики журнала; нет ключа ``collapsed`` → ``None`` (падает ассерт, а не ``KeyError``)."""
    stats = journal.stats()["journals"][name]
    return {key: stats.get(key) for key in ("accepted", "written", "lost_sink", "collapsed")}


def _c(accepted: int, written: int, lost_sink: int, collapsed: int) -> dict:
    return {"accepted": accepted, "written": written, "lost_sink": lost_sink, "collapsed": collapsed}


# --- 1. первая пишется, повторы считаются --------------------------------------


@_deadline(30.0)
def test_first_written_followers_counted_not_written(build):
    verifier = CredentialVerifier()
    passport = {"collapse_events": ["refuse", "deny"]}
    journal, spy = build({"d": dict(passport), "e": dict(passport)}, author_verifier=_verifier_spec(verifier))
    base = {
        "subject": "robot1",
        "op": "move_to",
        "reason_code": "mode_manual",
        "reason": "ручной режим",
        "origin": "gui",
        "author": "operator",
        "outcome": "failed",
        "credential": "good",
    }

    def write(name: str = "d", event: str = "refuse", **changed) -> int:
        return journal.record(name, event, **{**base, **changed})

    assert write() == 1
    assert _counts(journal) == _c(1, 1, 0, 0)

    # повтор: растёт только collapsed, хранилище не зовётся, возврат — seq первой
    assert write() == 1
    assert spy.calls == 1
    assert _counts(journal) == _c(1, 1, 0, 1)
    # поля вне ключа повтор не разрывают
    other_fields = {
        "summary": "другая",
        "level": "ERROR",
        "source": "plc",
        "subject_kind": "device",
        "job_id": "job-2",
        "ref_seq": 7,
        "dur_ms": 5.0,
        "ts": 123.0,
        "data": {"n": 2},
    }
    assert write(**other_fields) == 1
    assert _counts(journal) == _c(1, 1, 0, 2)
    # verify зовётся на каждой записи, на повторе тоже
    assert len(verifier.requests) == 3
    # счётчики процесса считают каждый вызов, повтор тоже
    assert journal.stats()["bad_field_values"] == 0
    assert write(ts="не число") == 1
    assert journal.stats()["bad_field_values"] == 1
    assert _counts(journal) == _c(1, 1, 0, 3)

    # смена одного поля ключа (или author_check) — новая первая; её повтор считается
    variants = [
        ("subject", {"subject": "robot2"}),
        ("op", {"op": "stop"}),
        ("reason_code", {"reason_code": "busy"}),
        ("reason", {"reason": "занят"}),
        ("origin", {"origin": "mcp"}),
        ("author", {"author": "agent"}),
        ("outcome", {"outcome": "cancelled"}),
        ("author_check", {"credential": "bad"}),
        ("event", {"event": "deny"}),
    ]
    for number, (field, changed) in enumerate(variants):
        seq, collapsed = 2 + number, 3 + number
        assert write(**changed) == seq, f"{field}: другое значение — новая первая"
        assert _counts(journal) == _c(seq, seq, 0, collapsed), f"{field}: первая"
        assert write(**changed) == seq, f"{field}: повтор новой серии"
        assert _counts(journal) == _c(seq, seq, 0, collapsed + 1), f"{field}: повтор"
    assert _counts(journal) == _c(10, 10, 0, 12)
    # девятое поле ключа — журнал: те же значения в другом журнале — своя первая
    assert write("e") == 1
    assert write("e") == 1
    assert _counts(journal, "e") == _c(1, 1, 0, 1)
    assert [r["subject"] for r in _rows(journal, "e")] == ["robot1"]

    # другие ключи серию не закрывают
    assert write() == 1
    assert _counts(journal) == _c(10, 10, 0, 13)
    # ключ берётся из значений конверта после разбора входа: 5 и "5" — один ключ
    assert write(subject=5) == 11
    assert write(subject="5") == 11
    assert _counts(journal) == _c(11, 11, 0, 14)

    rows = _rows(journal)
    assert [r["seq"] for r in rows] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    assert [r["repeats"] for r in rows] == [1] * 11
    assert spy.calls == 12  # 11 первых в d и одна в e


# --- 2. возврат повтора и отсутствие пропуска seq -------------------------------


@_deadline(20.0)
def test_follower_returns_first_seq_no_gap(build):
    journal, _spy = build({"d": _collapsing()})

    assert journal.record("d", "refuse", subject="a") == 1
    assert journal.record("d", "refuse", subject="a") == 1
    assert journal.record("d", "refuse", subject="a") == 1
    assert journal.record("d", "other", subject="x") == 2  # повторы seq не расходуют
    assert journal.append({"kind": "d", "event": "refuse", "subject": "b"}) is True
    assert journal.append({"kind": "d", "event": "refuse", "subject": "b"}) is True
    assert journal.record("d", "refuse", subject="b") == 3  # seq первой, записанной через append
    assert journal.record("d", "refuse", subject="a") == 1  # возврат — своей первой, не последней записи
    assert journal.record("d", "other", subject="y") == 4

    assert [(r["seq"], r["subject"]) for r in _rows(journal)] == [(1, "a"), (2, "x"), (3, "b"), (4, "y")]
    assert _counts(journal) == _c(4, 4, 0, 5)


# --- 3. чередующиеся ключи -------------------------------------------------------


@_deadline(20.0)
def test_interleaved_keys_collapse_each(build):
    journal, _spy = build({"d": _collapsing()})

    def write(subject: str) -> int:
        return journal.record("d", "refuse", subject=subject)

    assert [write(s) for s in ("A", "B", "A", "B", "A", "B")] == [1, 2, 1, 2, 1, 2]
    assert _brief(journal) == [(1, "A", 1), (2, "B", 1)]
    assert _counts(journal) == _c(2, 2, 0, 4)

    journal.flush()
    assert _brief(journal) == [(1, "A", 1), (2, "B", 1), (3, "A", 2), (4, "B", 2)]
    assert _counts(journal) == _c(4, 4, 0, 4)

    # порядок сводок — порядок открытия серий, а не порядок последнего повтора; flush серии закрыл
    assert [write(s) for s in ("C", "D", "D", "C")] == [5, 6, 6, 5]
    journal.flush()
    assert _brief(journal)[4:] == [(5, "C", 1), (6, "D", 1), (7, "C", 1), (8, "D", 1)]
    assert write("A") == 9  # серия A закрыта первым flush — снова первая


# --- 4. таблица серий полна ------------------------------------------------------


@_deadline(30.0)
def test_series_table_full_writes_oldest(build):
    assert getattr(interfaces, "COLLAPSE_MAX_SERIES", None) == 64
    journal, _spy = build({"d": _collapsing()})

    def write(n: int) -> int:
        return journal.record("d", "refuse", subject=f"k{n}")

    assert [write(n) for n in range(64)] == list(range(1, 65))
    # повторы в обратном порядке: давнее всех повторялась k63, а открыта раньше всех k0
    assert [write(n) for n in range(63, -1, -1)] == list(range(64, 0, -1))
    assert _counts(journal) == _c(64, 64, 0, 64)

    assert write(64) == 66
    assert _brief(journal)[64:] == [(65, "k0", 1), (66, "k64", 1)]
    assert "collapse" in _rows(journal)[64]["data"]
    assert _rows(journal)[65]["data"] == {}

    assert write(1) == 2  # k1 ещё открыта — повтор
    assert len(_rows(journal)) == 66

    assert write(0) == 68  # k0 вытеснена раньше — снова первая, вытесняет k1
    assert _brief(journal)[66:] == [(67, "k1", 2), (68, "k0", 1)]
    assert len(_rows(journal)) == 68
    assert _counts(journal) == _c(68, 68, 0, 65)


# --- 5. когда и какой пишется сводка ---------------------------------------------


@_deadline(40.0)
def test_flush_and_close_write_summary(build):
    # 5.1 состав сводки (flush)
    verifier = CredentialVerifier()
    journal, _spy = build({"d": _collapsing()}, author_verifier=_verifier_spec(verifier), node="line-7")
    key = {
        "subject": "robot1",
        "op": "move_to",
        "reason_code": "mode_manual",
        "reason": "ручной режим",
        "origin": "gui",
        "author": "operator",
        "outcome": "failed",
        "credential": "good",
    }
    first = {
        "level": "WARNING",
        "summary": "первая",
        "source": "plc",
        "subject_kind": "device",
        "job_id": "job-1",
        "ref_seq": 5,
        "dur_ms": 12.5,
        "data": {"n": 1},
    }
    later = {
        "level": "ERROR",
        "summary": "поздняя",
        "source": "gui",
        "subject_kind": "other",
        "job_id": "job-9",
        "ref_seq": 6,
        "dur_ms": 99.0,
        "data": {"n": 2},
        "repeats": 7,
    }
    assert journal.record("d", "refuse", ts=1000.0, **key, **first) == 1
    assert journal.record("d", "refuse", ts=5000.0, **key, **later) == 1
    assert journal.record("d", "refuse", ts=1002.0, **key, **later) == 1  # ts — последнего повтора, не больший
    journal.flush()

    rows = _rows(journal)
    assert [r["seq"] for r in rows] == [1, 2]
    head, summary = rows
    assert (head["repeats"], head["data"], head["ts"]) == (1, {"n": 1}, 1000.0)
    expected = {
        "v": 1,
        "journal": "d",
        "event": "refuse",
        "subject": "robot1",
        "op": "move_to",
        "reason_code": "mode_manual",
        "reason": "ручной режим",
        "origin": "gui",
        "author": "operator",
        "outcome": "failed",
        "level": "WARNING",
        "level_no": 13,
        "summary": "первая",
        "source": "plc",
        "subject_kind": "device",
        "author_check": "ok",
        "ts": 1002.0,
        "repeats": 2,
        "data": {"collapse": {"first_ts": 1000.0, "first_seq": 1}},
        "job_id": "",
        "ref_seq": 0,
        "dur_ms": 0.0,
        "node": "line-7",
        "seq": 2,
    }
    assert {name: summary[name] for name in expected} == expected
    for name in ("process", "boot", "author_verified"):
        assert summary[name] == head[name], name
    assert len(verifier.requests) == 3  # для сводки verify не зовётся
    assert _counts(journal) == _c(2, 2, 0, 2)
    # сводка закрыла серию: тот же ключ — снова первая
    assert journal.record("d", "refuse", ts=2000.0, **key) == 3

    # 5.2 без повторов сводки нет, серия всё равно закрыта
    journal, _spy = build({"d": _collapsing()})
    assert journal.record("d", "refuse", subject="solo") == 1
    journal.flush()
    assert _brief(journal) == [(1, "solo", 1)]
    assert journal.record("d", "refuse", subject="solo") == 2

    # 5.3 срок идёт по часам процесса: ни ts записи, ни now уборки в нём не участвуют
    journal, _spy = build({"d": _collapsing()})
    assert journal.record("d", "refuse", subject="a", ts=1000.0) == 1
    assert journal.record("d", "refuse", subject="a", ts=999_999.0) == 1
    assert journal.purge_expired(now=time.time() + 100_000.0) == 0
    assert _brief(journal) == [(1, "a", 1)]
    assert _counts(journal) == _c(1, 1, 0, 1)

    # 5.4 срок истёк — сводка на записи другого события
    journal, _spy = build({"d": _collapsing(collapse_sec=0.05)})
    assert [journal.record("d", "refuse", subject="a", ts=0.0) for _ in range(2)] == [1, 1]
    time.sleep(0.15)
    assert journal.record("d", "other", subject="x", ts=0.0) == 3
    assert _brief(journal) == [(1, "a", 1), (2, "a", 1), (3, "x", 1)]
    assert _rows(journal)[1]["data"] == {"collapse": {"first_ts": 0.0, "first_seq": 1}}

    # 5.5 срок проверяется раньше сравнения ключа: тот же ключ после срока — сводка и новая первая
    journal, _spy = build({"d": _collapsing(collapse_sec=0.05)})
    assert [journal.record("d", "refuse", subject="a", ts=0.0) for _ in range(2)] == [1, 1]
    time.sleep(0.15)
    assert journal.record("d", "refuse", subject="a", ts=0.0) == 3
    assert _brief(journal) == [(1, "a", 1), (2, "a", 1), (3, "a", 1)]
    assert _counts(journal) == _c(3, 3, 0, 1)

    # 5.6 purge_expired: журнал без retention_sec и cap_rows, журнал общего хранилища; journal= — только он
    shared = SpyStorage(shared=True)
    _SPIES["shared"] = shared
    journal, _spy = build(
        {
            "d": _collapsing(collapse_sec=0.05),
            "e": _collapsing(collapse_sec=0.05),
            "g": _collapsing(collapse_sec=0.05, storage="common"),
        },
        extra_storages={"common": {"factory": SPY_FACTORY, "config": {"key": "shared"}}},
    )
    for name in ("d", "e", "g"):
        assert [journal.record(name, "refuse", subject=name, ts=0.0) for _ in range(2)] == [1, 1]
    time.sleep(0.15)
    assert journal.purge_expired(journal="d") == 0
    assert _brief(journal, "d") == [(1, "d", 1), (2, "d", 1)]
    assert _brief(journal, "e") == [(1, "e", 1)]
    assert [(r["journal"], r["seq"]) for batch in shared.batches for r in batch] == [("g", 1)]
    assert journal.purge_expired() == 0
    assert _brief(journal, "e") == [(1, "e", 1), (2, "e", 1)]
    assert [(r["journal"], r["seq"]) for batch in shared.batches for r in batch] == [("g", 1), ("g", 2)]

    # 5.7 flush и close пишут все открытые серии всех журналов
    journal, _spy = build({"d": _collapsing(), "e": _collapsing()})
    for name, subject in (("d", "a"), ("d", "b"), ("e", "c")):
        journal.record(name, "refuse", subject=subject)
        journal.record(name, "refuse", subject=subject)
    journal.flush()
    assert _brief(journal, "d") == [(1, "a", 1), (2, "b", 1), (3, "a", 1), (4, "b", 1)]
    assert _brief(journal, "e") == [(1, "c", 1), (2, "c", 1)]

    for name, subject in (("d", "a"), ("d", "b"), ("e", "c")):
        journal.record(name, "refuse", subject=subject)
        journal.record(name, "refuse", subject=subject)
        journal.record(name, "refuse", subject=subject)
    journal.close()
    assert _brief(journal, "d")[4:] == [(5, "a", 1), (6, "b", 1), (7, "a", 2), (8, "b", 2)]
    assert _brief(journal, "e")[2:] == [(3, "c", 1), (4, "c", 2)]

    # 5.8 после close: повтор прежнего ключа — отказ, а не повтор; сводок больше нет
    collapsed = _counts(journal)["collapsed"]
    assert collapsed == 6  # a, b: 1 + 2 повтора каждый
    assert journal.record("d", "refuse", subject="a") == 0
    assert journal.append({"kind": "d", "event": "refuse", "subject": "a"}) is False
    assert journal.stats()["journals"]["d"]["rejected_closed"] == 2
    assert _counts(journal)["collapsed"] == 6
    journal.flush()
    journal.purge_expired()
    assert len(_rows(journal, "d")) == 8


# --- 6. что не схлопывается никогда; разбор паспорта ------------------------------


@_deadline(30.0)
def test_admit_outcome_and_unlisted_never_collapsed(build):
    journal, _spy = build({"d": {"collapse_events": ["admit", "outcome", "refuse"]}})
    assert journal.stats()["passport_bad_values"] == 2
    assert journal.passport("d").get("collapse_events") == ["refuse"]
    events = ["admit", "admit", "outcome", "outcome", "other", "other", "refuse", "refuse"]
    assert [journal.record("d", event, subject="a") for event in events] == [1, 2, 3, 4, 5, 6, 7, 7]
    assert _counts(journal) == _c(7, 7, 0, 1)

    for forbidden in ("admit", "outcome"):
        journal, _spy = build({"d": {"collapse_events": [forbidden]}})
        assert journal.stats()["passport_bad_values"] == 1, forbidden
        assert journal.passport("d").get("collapse_events") == [], forbidden
        assert [journal.record("d", forbidden) for _ in range(2)] == [1, 2], forbidden

    # значение не список строк → [] и +1
    for bad_events in ("refuse", ["refuse", 5], {"refuse": True}):
        journal, _spy = build({"d": {"collapse_events": bad_events}})
        assert journal.stats()["passport_bad_values"] == 1, repr(bad_events)
        assert journal.passport("d").get("collapse_events") == [], repr(bad_events)
        assert [journal.record("d", "refuse") for _ in range(2)] == [1, 2], repr(bad_events)

    # негодный collapse_sec → 60.0, +1; схлопывание при этом работает
    for bad_sec in (-1, float("nan"), float("inf"), True, "5", None):
        journal, _spy = build({"d": _collapsing(collapse_sec=bad_sec)})
        assert journal.stats()["passport_bad_values"] == 1, repr(bad_sec)
        assert journal.passport("d").get("collapse_sec") == 60.0, repr(bad_sec)
        assert [journal.record("d", "refuse") for _ in range(2)] == [1, 1], repr(bad_sec)

    # int — годное значение
    journal, _spy = build({"d": _collapsing(collapse_sec=5)})
    assert journal.stats()["passport_bad_values"] == 0
    assert journal.passport("d").get("collapse_sec") == 5.0
    assert [journal.record("d", "refuse") for _ in range(2)] == [1, 1]

    # 0 — схлопывание журнала выключено: пишется каждая запись
    journal, _spy = build({"d": _collapsing(collapse_sec=0)})
    assert journal.stats()["passport_bad_values"] == 0
    assert journal.passport("d").get("collapse_sec") == 0
    assert [journal.record("d", "refuse") for _ in range(3)] == [1, 2, 3]
    assert _counts(journal) == _c(3, 3, 0, 0)

    # умолчания: у объявленного без ключей и у необъявленного журнала ничего не схлопывается
    journal, _spy = build({"d": {}})
    for name in ("d", "never_declared"):
        passport = journal.passport(name)
        assert (passport.get("collapse_events"), passport.get("collapse_sec")) == ([], 60.0), name
        assert [journal.record(name, "refuse") for _ in range(2)] == [1, 2], name
        assert _counts(journal, name) == _c(2, 2, 0, 0), name
    assert "collapse_events" in interfaces.PASSPORT_LIVE_FIELDS
    assert "collapse_sec" in interfaces.PASSPORT_LIVE_FIELDS


# --- 7. отказ хранилища -----------------------------------------------------------


@_deadline(20.0)
def test_failing_sink_still_collapses(build):
    journal, spy = build({"d": _collapsing()}, spy=SpyStorage(raises=True))

    assert journal.record("d", "refuse", subject="a", ts=1000.0) == 0
    assert journal.record("d", "refuse", subject="a", ts=1001.0) == 0
    assert journal.record("d", "refuse", subject="a", ts=1002.0) == 0
    assert spy.calls == 1  # одна попытка на первую, ни одной на повтор
    assert _counts(journal) == _c(1, 0, 1, 2)

    assert journal.append({"kind": "d", "event": "refuse", "subject": "b"}) is False
    assert journal.append({"kind": "d", "event": "refuse", "subject": "b"}) is False
    assert spy.calls == 2
    assert _counts(journal) == _c(2, 0, 2, 3)

    # сводка идёт путём записи журнала; first_seq — израсходованный seq неудавшейся первой
    journal.flush()
    assert spy.calls == 4  # повторы есть у обеих серий: две сводки
    assert _counts(journal) == _c(4, 0, 4, 3)
    summaries = [(r["subject"], r["seq"], r["repeats"], r["data"]) for batch in spy.batches[2:] for r in batch]
    assert summaries == [
        ("a", 3, 2, {"collapse": {"first_ts": 1000.0, "first_seq": 1}}),
        ("b", 4, 1, {"collapse": {"first_ts": spy.batches[1][0]["ts"], "first_seq": 2}}),
    ]

    # хранилища нет (фабрика не-default хранилища бросила): то же самое
    journal, _spy = build(
        {"d": _collapsing(storage="broken")},
        extra_storages={"broken": {"factory": BROKEN_FACTORY, "config": {}}},
    )
    assert journal.record("d", "refuse", subject="a") == 0
    assert journal.record("d", "refuse", subject="a") == 0
    assert journal.append({"kind": "d", "event": "refuse", "subject": "a"}) is False
    counts = _counts(journal)
    assert (counts["written"], counts["lost_sink"], counts["collapsed"]) == (0, 1, 2)


# --- 8. два потока, одна серия ----------------------------------------------------


def _writer(journal, subject: str, results: list, slot: int, barrier=None) -> threading.Thread:
    """Daemon-поток с одной записью ``refuse``; возврат (или исключение) — в ``results[slot]``."""

    def target() -> None:
        try:
            if barrier is not None:
                barrier.wait(5.0)
            results[slot] = journal.record("d", "refuse", subject=subject)
        except BaseException as exc:  # noqa: BLE001
            results[slot] = repr(exc)

    return threading.Thread(target=target, daemon=True)


@_deadline(60.0)
def test_two_threads_identical_one_series(build):
    # а) 200 раундов одновременного старта: один write_batch и один повтор на раунд
    journal, spy = build({"d": _collapsing()})
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for round_no in range(200):
            calls = spy.calls
            results: list = [None, None]
            barrier = threading.Barrier(2)
            threads = [_writer(journal, f"r{round_no}", results, slot, barrier) for slot in (0, 1)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10.0)
            assert not any(t.is_alive() for t in threads), f"раунд {round_no}: поток не вернулся"
            assert spy.calls - calls == 1, f"раунд {round_no}: вызовы write_batch"
            assert _counts(journal)["collapsed"] == round_no + 1, f"раунд {round_no}: collapsed"
            first_seq = 2 * round_no + 1  # на раунд расходуются первая и её сводка
            assert results == [first_seq, first_seq], f"раунд {round_no}: возвраты"
            journal.flush()  # сводка раунда закрывает серию
    finally:
        sys.setswitchinterval(old_interval)

    # б) шов: первая запись висит в хранилище и потом отказывает — повтор ждёт её итога
    journal, spy = build({"d": _collapsing()}, spy=SpyStorage(hang_first_then_raise=True))
    results = [None, None]
    first, second = _writer(journal, "same", results, 0), _writer(journal, "same", results, 1)
    try:
        first.start()
        assert spy.entered.wait(5.0), "первая запись не дошла до хранилища"
        second.start()
        second.join(0.2)
        assert second.is_alive(), f"повтор вернулся раньше конца первой: {results[1]!r}"
    finally:
        spy.release.set()
    first.join(10.0)
    second.join(10.0)
    assert not first.is_alive() and not second.is_alive()
    assert results == [0, 0]
    assert spy.calls == 1
    assert _counts(journal) == _c(1, 0, 1, 1)


# --- 9. queued: решение «повтор» — до очереди -------------------------------------


@_deadline(30.0)
def test_queued_journal_collapses_before_queue(build):
    journal, spy = build({"d": _collapsing(delivery="queued")})

    assert [journal.record("d", "refuse", subject="a") for _ in range(5)] == [1, 1, 1, 1, 1]
    stats = journal.stats()["journals"]["d"]
    assert (stats["accepted"], stats.get("collapsed")) == (1, 4)

    assert journal.flush(timeout=5.0) == {"written": 2, "lost": 0, "pending": 0}
    assert [r["seq"] for r in _rows(journal)] == [1, 2]
    assert [r["repeats"] for r in _rows(journal)] == [1, 4]

    # close пишет сводку открытой серии раньше, чем закрывает очередь
    record = {"kind": "d", "event": "refuse", "subject": "a"}
    assert [journal.append(dict(record)) for _ in range(3)] == [True, True, True]
    assert journal.close(timeout=5.0) == {"written": 4, "lost": 0, "pending": 0}
    assert [(r["seq"], r["repeats"]) for r in _rows(journal)] == [(1, 1), (2, 4), (3, 1), (4, 2)]
    assert [r["seq"] for batch in spy.batches for r in batch] == [1, 2, 3, 4]


# --- 10. пачка ---------------------------------------------------------------------


@_deadline(30.0)
def test_batch_writes_open_series_summary_first(build):
    journal, spy = build({"d": _collapsing(), "e": _collapsing()})

    def write(subject: str, name: str = "d") -> int:
        return journal.record(name, "refuse", subject=subject)

    def written(batch: list[dict]) -> list[tuple]:
        return [(r["journal"], r["seq"], r["subject"], r["repeats"]) for r in batch]

    # A, B с повторами (B повторена раньше A), C без повторов; в e своя открытая серия
    assert [write(s) for s in ("A", "B", "C", "B", "A", "A")] == [1, 2, 3, 2, 1, 1]
    assert [write("A", "e"), write("A", "e")] == [1, 1]
    calls = spy.calls
    assert calls == 4

    item = {"kind": "d", "event": "refuse", "subject": "A"}
    assert journal.append_records([dict(item), dict(item)]) == 2  # сводки в счёт пачки не входят
    new = spy.batches[calls:]
    assert [row for batch in new for row in written(batch)] == [
        ("d", 4, "A", 2),
        ("d", 5, "B", 1),
        ("d", 6, "A", 1),
        ("d", 7, "A", 1),
    ]
    assert written(new[-1]) == [("d", 6, "A", 1), ("d", 7, "A", 1)]  # пачка не схлопнута и идёт без сводок
    assert _counts(journal) == _c(7, 7, 0, 3)

    # серии закрыты, пачка новых не открыла: следующий refuse пишется, и схлопывание продолжается
    assert write("A") == 8
    assert write("B") == 9
    assert write("C") == 10
    assert write("A") == 8
    assert _counts(journal) == _c(10, 10, 0, 4)
    # журнала e в пачке не было — его серия открыта
    assert write("A", "e") == 1
    assert _counts(journal, "e") == _c(1, 1, 0, 2)

    # серии закрываются у каждого журнала пачки, и на пачке других событий тоже
    batch = [{"kind": "d", "event": "other", "subject": "x"}, {"kind": "e", "event": "other", "subject": "y"}]
    assert journal.append_records(batch) == 2
    assert _brief(journal, "d")[10:] == [(11, "A", 1), (12, "x", 1)]
    assert _rows(journal, "d")[10]["data"]["collapse"]["first_seq"] == 8
    assert _brief(journal, "e") == [(1, "A", 1), (2, "A", 2), (3, "y", 1)]
