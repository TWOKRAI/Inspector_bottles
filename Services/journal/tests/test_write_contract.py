"""Приёмочные тесты задачи 1.1a (слепой RED): пачка, имена на ``_``, проверка автора, входные ключи.

Источники ожиданий: ``plans/2026-11-27_journal-unified-service/tasks/1.1a.md``, ``contract-v1.md``
(«Пачка, отказы, ключи входа», «Порт проверки автора»), ``design.md`` Д3, Д4, Д9. ``journal.py`` и
``memory_storage.py`` автор тестов не читал. Новые имена из ``interfaces.py`` не импортируются:
литералы строками. Журнал собирается только фабрикой ``make_journal_sink``; хранилище — настоящее
в памяти внутри шпиона ``SpyStorage``. Всё, что может зависнуть, — в daemon-потоке с дедлайном.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

import pytest

from Services.journal import make_journal_sink
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import reset_current_journal

MEMORY = {"factory": "Services.journal.memory_storage:make", "config": {}}
SPY_FACTORY = "Services.journal.tests.test_write_contract:make_spy"
BROKEN_FACTORY = "Services.journal.tests.test_write_contract:make_broken_storage"
VERIFIER_FACTORY = "Services.journal.tests.test_write_contract:make_verifier"

# Метки, по которым ищется утечка в записи и в строки лога.
SECRET_PASS = "SECRET-PASS-9f3a"
SECRET_MESSAGE = "SECRET-MESSAGE-51c2"
SECRET_CONFIG = "SECRET-CONFIG-77d0"
WRITER_CURSOR = "writer-cursor-4b1e"

_SPIES: dict[str, SpyStorage] = {}
_VERIFIERS: dict[str, FakeVerifier] = {}


class SpyStorage:
    """Настоящее хранилище в памяти и след вызовов ``write_batch``; умеет отказывать и замерзать."""

    def __init__(self, *, raises: bool = False, freeze_journal: str = "", yield_gil: bool = False) -> None:
        self._inner = make_memory({})
        self._lock = threading.Lock()
        self.raises = raises
        self.freeze_journal = freeze_journal
        self.yield_gil = yield_gil
        self.entered = threading.Event()
        self.release = threading.Event()
        self.batches: list[list[dict]] = []
        self.threads: list[int] = []

    def write_batch(self, records: list[dict]) -> int:
        with self._lock:
            self.batches.append([dict(r) for r in records])
            self.threads.append(threading.get_ident())
        if self.freeze_journal and any(r["journal"] == self.freeze_journal for r in records):
            self.entered.set()
            self.release.wait(15.0)  # потолок: поток не может повиснуть навсегда
        if self.yield_gil:
            time.sleep(0)  # отдаёт GIL, пока вызывающий держит замки имён пачки
        if self.raises:
            raise OSError("щуп: отказ записи")
        return self._inner.write_batch(records)

    def written_records(self) -> list[dict]:
        with self._lock:
            return [record for batch in self.batches for record in batch]

    def read(self, q: dict) -> dict:
        return self._inner.read(q)

    def capabilities(self) -> dict:
        return self._inner.capabilities()

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return self._inner.purge(journal, older_than_ts=older_than_ts, keep_last=keep_last)

    def policy(self) -> dict:
        return {}

    def set_policy(self, policy: dict, /) -> None:
        return None

    def close(self) -> None:
        self.release.set()
        self._inner.close()


def make_spy(config: dict) -> SpyStorage:
    return _SPIES[config["key"]]


def make_broken_storage(config: dict) -> SpyStorage:
    raise OSError("фабрика хранилища отказала")


class VerifierBoom(Exception):
    """Отказ ``verify``."""


class FactoryBoom(Exception):
    """Отказ фабрики проверяющего."""


class FakeVerifier:
    """Проверяющий-щуп: помнит запросы и потоки, отвечает функцией ``reply``."""

    def __init__(self, reply) -> None:
        self._reply = reply
        self.requests: list[dict] = []
        self.threads: list[int] = []

    def verify(self, request: dict, /) -> dict:
        self.requests.append(dict(request))  # значения те же объекты: тождество credential сохраняется
        self.threads.append(threading.get_ident())
        return self._reply(request)


def make_verifier(config: dict):
    """Фабрика ``author_verifier``: щуп по ключу; ``mode`` задаёт отказ фабрики."""
    mode = config.get("mode", "")
    if mode == "boom":
        raise FactoryBoom(f"{SECRET_MESSAGE} {config!r}")
    if mode == "junk":
        return object()  # не IAuthorVerifier
    return _VERIFIERS[config["key"]]


def _spy(key: str, spy: SpyStorage) -> dict:
    _SPIES[key] = spy
    return {"factory": SPY_FACTORY, "config": {"key": key}}


def _verifier_spec(key: str, verifier: FakeVerifier) -> dict:
    _VERIFIERS[key] = verifier
    return {"factory": VERIFIER_FACTORY, "config": {"key": key, "secret": SECRET_CONFIG}}


def _run_with_deadline(fn, timeout: float = 5.0):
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


def _batch(journal, records):
    return _run_with_deadline(lambda: journal.append_records(records))


def _flush(journal) -> dict:
    return _run_with_deadline(lambda: journal.flush(timeout=4.0))


def _records(journal, name: str) -> list[dict]:
    page = journal.read({"journal": name, "limit": 1000})
    assert page["error"] is None, page["error"]
    return page["records"]


@pytest.fixture
def build():
    """Фабрика журналов с уборкой; зависший журнал тест убирает из ``build.made`` сам."""
    made: list = []

    def _build(storages: dict, journals: dict, default_storage: str = "mem", **extra):
        journal = make_journal_sink(
            {"default_storage": default_storage, "storages": storages, "journals": journals, **extra}
        )
        made.append(journal)
        return journal

    _build.made = made
    yield _build
    for spy in _SPIES.values():
        spy.release.set()
    for journal in made:
        _run_with_deadline(journal.close, 10.0)
    reset_current_journal()
    _SPIES.clear()
    _VERIFIERS.clear()


# --- пачка ----------------------------------------------------------------------


def test_append_records_one_batch_per_storage(build):
    mem, side = SpyStorage(), SpyStorage()
    journal = build(
        {"mem": _spy("one_mem", mem), "side": _spy("one_side", side)},
        {"a": {}, "c": {}, "off": {"enabled": False}, "d": {"storage": "side"}},
    )
    batch = [
        {"kind": "a", "summary": "a1"},
        {"kind": "_x"},
        "не dict",
        {"kind": "off"},
        {"kind": "a", "summary": "a2"},
        {"kind": "c", "summary": "c1"},
    ]

    assert _batch(journal, batch) == 3
    # один write_batch на хранилище: два журнала вместе, порядок и seq — по входному списку
    assert [[(r["journal"], r["seq"], r["summary"]) for r in b] for b in mem.batches] == [
        [("a", 1, "a1"), ("a", 2, "a2"), ("c", 1, "c1")]
    ]
    assert side.batches == []
    assert [r["seq"] for r in _records(journal, "a")] == [1, 2]
    stats = journal.stats()
    assert stats["reserved_rejected"] == 1
    assert stats["bad_records"] == 1
    assert stats["journals"]["off"]["disabled"] == 1
    assert "_x" not in stats["journals"]
    assert (stats["journals"]["a"]["accepted"], stats["journals"]["a"]["written"]) == (2, 2)
    assert journal.dropped == 1  # только негодный элемент

    # два хранилища в одной пачке: по одному вызову на каждое
    assert _batch(journal, [{"kind": "d"}, {"kind": "a"}, {"kind": "d"}, {"kind": "c"}]) == 4
    assert [[(r["journal"], r["seq"]) for r in b] for b in side.batches] == [[("d", 1), ("d", 2)]]
    assert len(mem.batches) == 2
    assert [(r["journal"], r["seq"]) for r in mem.batches[1]] == [("a", 3), ("c", 2)]

    # пустой список: хранилище не зовётся
    assert _batch(journal, []) == 0
    assert (len(mem.batches), len(side.batches)) == (2, 1)
    assert journal.stats()["bad_records"] == 1

    # не list
    assert _batch(journal, None) == 0
    assert journal.stats()["bad_records"] == 2

    _run_with_deadline(journal.close)
    assert _batch(journal, [{"kind": "a"}, {"kind": "a"}]) == 0
    assert journal.stats()["journals"]["a"]["rejected_closed"] == 2
    assert (len(mem.batches), len(side.batches)) == (2, 1)


def test_append_records_queued_journal_written_before_return(build):
    good, bad = SpyStorage(), SpyStorage(raises=True)
    journal = build(
        {
            "mem": _spy("q_good", good),
            "bad": _spy("q_bad", bad),
            "gone": {"factory": BROKEN_FACTORY, "config": {}},
        },
        {
            "q": {"delivery": "queued"},
            "q_bad": {"delivery": "queued", "storage": "bad", "retry": 3},
            "q_gone": {"delivery": "queued", "storage": "gone"},
        },
    )
    callers: list[int] = []

    def call() -> int:
        callers.append(threading.get_ident())
        return journal.append_records([{"kind": "q", "summary": "one"}, {"kind": "q", "summary": "two"}])

    assert _run_with_deadline(call) == 2
    assert good.threads == callers  # один write_batch и на потоке вызывающего, а не на потоке слива
    assert [r["summary"] for r in _records(journal, "q")] == ["one", "two"]  # без flush
    stats = journal.stats()["journals"]["q"]
    assert (stats["accepted"], stats["written"], stats["lost_sink"]) == (2, 2, 0)
    assert _flush(journal)["pending"] == 0

    # бросающее хранилище: повторов нет и у queued
    assert _batch(journal, [{"kind": "q_bad"}, {"kind": "q_bad"}]) == 0
    assert _flush(journal) == {"written": 2, "lost": 2, "pending": 0}
    stats = journal.stats()["journals"]["q_bad"]
    assert (stats["accepted"], stats["written"], stats["lost_sink"], stats["retried"]) == (2, 0, 2, 0)
    assert [[r["seq"] for r in b] for b in bad.batches] == [[1, 2]]  # ровно один write_batch при retry 3

    # отказавшая группа и группа без хранилища не мешают соседней; seq отказа израсходован
    assert _batch(journal, [{"kind": "q_bad"}, {"kind": "q_gone"}, {"kind": "q", "summary": "three"}]) == 1
    journals = journal.stats()["journals"]
    assert (journals["q_bad"]["lost_sink"], journals["q_gone"]["lost_sink"], journals["q"]["written"]) == (3, 1, 3)
    assert _flush(journal)["pending"] == 0
    assert [[r["seq"] for r in b] for b in bad.batches] == [[1, 2], [3]]


def test_append_records_opposite_journal_order_no_deadlock(build):
    spy = SpyStorage(yield_gil=True)
    journal = build({"mem": _spy("cross", spy)}, {"a": {}, "b": {}})
    barrier = threading.Barrier(2)
    results: list[list[int]] = [[], []]
    errors: list[str] = []

    def writer(slot: int, order: tuple[str, str]) -> None:
        try:
            barrier.wait(5.0)
            for _ in range(1000):
                results[slot].append(journal.append_records([{"kind": name} for name in order]))
        except BaseException as exc:  # noqa: BLE001 — исключения потоков собираются
            errors.append(repr(exc))

    threads = [
        threading.Thread(target=writer, args=(0, ("a", "b")), daemon=True),
        threading.Thread(target=writer, args=(1, ("b", "a")), daemon=True),
    ]
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5.0
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        stuck = any(thread.is_alive() for thread in threads)
    finally:
        sys.setswitchinterval(old_interval)
    if stuck:
        build.made.remove(journal)  # close ждёт пачку в полёте: зависший журнал не закрываем
    assert not stuck, f"взаимная блокировка: сделано вызовов {[len(r) for r in results]}"
    assert errors == []
    assert results == [[2] * 1000, [2] * 1000]
    stats = journal.stats()["journals"]
    assert (stats["a"]["written"], stats["b"]["written"]) == (2000, 2000)
    # якорь: потоки действительно пересеклись (последовательный прогон даёт ровно одну смену потока)
    switches = sum(1 for left, right in zip(spy.threads, spy.threads[1:]) if left != right)
    assert switches >= 2, f"потоки не пересеклись (смен: {switches}) — прогон ничего не доказал"


# --- имена на "_" ---------------------------------------------------------------


def test_underscore_journal_refused_and_counted(build):
    spy = SpyStorage()
    journal = build({"mem": _spy("reserved", spy)}, {"ok": {}, "_off": {"enabled": False}})

    assert journal.record("_policy", "x") == 0
    assert journal.append({"kind": "_policy"}) is False
    assert _batch(journal, [{"kind": "_policy"}]) == 0
    stats = journal.stats()
    assert stats["reserved_rejected"] == 3
    assert spy.batches == []
    assert "_policy" not in stats["journals"]
    assert (journal.dropped, stats["bad_records"], stats["unknown_journal_writes"]) == (0, 0, 0)
    page = journal.read({"journal": "_policy"})
    assert page["error"] is None
    assert page["records"] == []

    # отказ по имени раньше enabled
    assert journal.record("_off", "x") == 0
    stats = journal.stats()
    assert stats["reserved_rejected"] == 4
    assert stats["journals"].get("_off", {}).get("disabled", 0) == 0

    # якорь: то же хранилище пишет обычный журнал, и вызов write_batch виден
    assert journal.record("ok", "x") == 1
    assert [r["journal"] for r in spy.written_records()] == ["ok"]

    # отказ по имени раньше close
    _run_with_deadline(journal.close)
    assert journal.record("_policy", "x") == 0
    assert journal.append({"kind": "_policy"}) is False
    assert _batch(journal, [{"kind": "_policy"}]) == 0
    stats = journal.stats()
    assert stats["reserved_rejected"] == 7
    assert "_policy" not in stats["journals"]
    assert journal.dropped == 0  # в rejected_closed отказ по имени не идёт


# --- проверка автора ------------------------------------------------------------


def test_author_check_empty_without_verifier(build):
    writer = {"author": "ivan", "author_check": "ok", "author_verified": True}
    for extra in ({}, {"author_verifier": {}}):
        journal = build({"mem": MEMORY}, {"a": {}}, **extra)
        assert journal.append({"kind": "a", **writer}) is True
        assert journal.record("a", "tick", **writer) == 2
        assert journal.record("a", "tick", data={"author_check": "своё"}, **writer) == 3

        stored = _records(journal, "a")
        assert [r["author_check"] for r in stored] == ["", "", ""], extra
        assert all(r["author_verified"] is False for r in stored), extra
        # ни data, ни data["extra.*"]; содержимое data писателя не просматривается
        assert [r["data"] for r in stored] == [{}, {}, {"author_check": "своё"}], extra
        assert [r["author"] for r in stored] == ["ivan", "ivan", "ivan"], extra


def test_verifier_result_sets_author_check(build):
    # щуп отвечает значением subject; лишние ключи ответа журнал не читает
    verifier = FakeVerifier(lambda request: {"check": request["subject"], "author": "mallory", "extra": 1})
    journal = build(
        {"mem": MEMORY},
        {"a": {}, "q": {"delivery": "queued"}, "off": {"enabled": False}},
        author_verifier=_verifier_spec("result", verifier),
    )
    credential = {"pass": object()}  # непрозрачный объект писателя

    seq = journal.record(
        "a",
        "admit",
        credential=credential,
        author="ivan",
        origin="gui",
        op=7,
        subject="ok",
        ts=123.5,
        author_check="expired",
        author_verified=False,
    )
    assert seq == 1
    (stored,) = _records(journal, "a")
    assert stored["author_check"] == "ok"
    assert stored["author_verified"] is True
    assert stored["author"] == "ivan"
    assert stored["data"] == {}
    (request,) = verifier.requests
    assert set(request) == {"credential", "author", "origin", "journal", "event", "op", "subject", "ts", "group"}
    assert request["credential"] is credential
    assert {key: value for key, value in request.items() if key != "credential"} == {
        "author": "ivan",
        "origin": "gui",
        "journal": "a",
        "event": "admit",
        "op": "7",
        "subject": "ok",
        "ts": 123.5,
        "group": "",
    }

    # без credential и прочих полей: значения конверта после разбора входа
    writer = {"author_check": "ok", "author_verified": True}
    assert journal.append({"kind": "a", "event": "change", "subject": "no_pass", **writer}) is True
    stored = _records(journal, "a")[-1]
    assert verifier.requests[-1] == {
        "credential": None,
        "author": "",
        "origin": "",
        "journal": "a",
        "event": "change",
        "op": "",
        "subject": "no_pass",
        "ts": stored["ts"],
        "group": "",
    }

    for check in ("", "expired", "bad_signature", "no_verifier"):
        assert journal.append({"kind": "a", "subject": check, **writer}) is True
    stored = _records(journal, "a")
    assert [(r["author_check"], r["author_verified"]) for r in stored] == [
        ("ok", True),
        ("no_pass", False),
        ("", False),
        ("expired", False),
        ("bad_signature", False),
        ("no_verifier", False),
    ]
    assert verifier.threads == [threading.get_ident()] * 6
    assert journal.stats()["verifier_failed"] == 0

    # queued: проверяющий зовётся на потоке писателя, а не на потоке слива
    assert journal.record("q", "tick", subject="ok") == 1
    assert verifier.threads[6:] == [threading.get_ident()]
    _flush(journal)
    assert [(r["author_check"], r["author_verified"]) for r in _records(journal, "q")] == [("ok", True)]

    # пачка: проверяющий на каждой записи, на потоке вызывающего
    callers: list[int] = []

    def call() -> int:
        callers.append(threading.get_ident())
        return journal.append_records([{"kind": "a", "subject": "ok"}, {"kind": "a", "subject": "expired"}])

    assert _run_with_deadline(call) == 2
    assert verifier.threads[7:] == callers * 2
    assert [r["author_check"] for r in _records(journal, "a")[-2:]] == ["ok", "expired"]

    # отклонённые записи (имя на "_", выключен, негодна, закрыт) до проверяющего не доходят
    assert len(verifier.requests) == 9
    assert journal.record("_x", "tick", subject="ok") == 0
    assert journal.record("off", "tick", subject="ok") == 0
    assert journal.append({"subject": "ok"}) is False
    assert _batch(journal, [{"kind": "_x"}, {"kind": "off"}, "не dict"]) == 0
    _run_with_deadline(journal.close)
    assert journal.record("a", "tick", subject="ok") == 0
    assert _batch(journal, [{"kind": "a", "subject": "ok"}]) == 0
    assert len(verifier.requests) == 9


def test_verifier_raising_never_loses_record(build, caplog):
    answers = {
        "none": None,
        "zzz": {"check": "zzz"},
        "self": {"check": "verifier_failed"},
        "number": {"check": 5},
        "list": {"check": ["ok"]},
        "empty": {},
        "string": "ok",
    }

    def reply(request: dict):
        if request["subject"] == "raise":
            raise VerifierBoom(f"{SECRET_MESSAGE} {request!r}")
        return answers[request["subject"]]

    verifier = FakeVerifier(reply)
    writer = {"credential": SECRET_PASS, "author_check": "ok", "author_verified": True}
    with caplog.at_level(logging.DEBUG, logger="Services.journal"):
        journal = build(
            {"mem": MEMORY},
            {"a": {}, "q": {"delivery": "queued"}},
            author_verifier=_verifier_spec("raising", verifier),
        )
        # бросил; вернул None; вернул check вне набора
        for number, subject in enumerate(("raise", "none", "zzz"), start=1):
            assert journal.record("a", "tick", subject=subject, **writer) == number
        stored = _records(journal, "a")
        assert [(r["subject"], r["author_check"], r["author_verified"]) for r in stored] == [
            ("raise", "verifier_failed", False),
            ("none", "verifier_failed", False),
            ("zzz", "verifier_failed", False),
        ]
        assert journal.stats()["verifier_failed"] == 3

        # прочее вне набора: сам verifier_failed, не-строка, нет check, ответ не dict
        for subject in ("self", "number", "list", "empty", "string"):
            assert journal.append({"kind": "a", "subject": subject, **writer}) is True
        assert journal.stats()["verifier_failed"] == 8

        # append, пачка и queued при бросающем проверяющем
        assert journal.append({"kind": "a", "subject": "raise", **writer}) is True
        assert _batch(journal, [{"kind": "a", "subject": "raise", **writer} for _ in range(2)]) == 2
        assert journal.record("q", "tick", subject="raise", **writer) == 1
        _flush(journal)
        stored = _records(journal, "a") + _records(journal, "q")
        assert [r["author_check"] for r in stored] == ["verifier_failed"] * 12
        assert all(r["author_verified"] is False for r in stored)
        assert journal.stats()["verifier_failed"] == 12
        assert journal.dropped == 0

        # проверяющего построить не вышло -> no_verifier, построение журнала не падает, есть строка лога
        broken_specs = {
            "бросила": {"factory": VERIFIER_FACTORY, "config": {"mode": "boom", "secret": SECRET_CONFIG}},
            "не IAuthorVerifier": {"factory": VERIFIER_FACTORY, "config": {"mode": "junk", "secret": SECRET_CONFIG}},
            "нет factory": {"config": {"secret": SECRET_CONFIG}},
            "не разрешилась": {
                "factory": "Services.journal.tests.test_write_contract:no_such_factory",
                "config": {"secret": SECRET_CONFIG},
            },
        }
        # контроль: строки, которые такая же сборка пишет и без отказа проверяющего, в счёт не идут
        seen = len(caplog.records)
        assert build({"mem": MEMORY}, {"a": {}}).record("a", "tick", **writer) == 1
        usual = {r.getMessage() for r in caplog.records[seen:]}
        for case, spec in broken_specs.items():
            seen = len(caplog.records)
            broken = build({"mem": MEMORY}, {"a": {}}, author_verifier=spec)
            assert broken.record("a", "tick", **writer) == 1, case
            (record,) = _records(broken, "a")
            assert (record["author_check"], record["author_verified"]) == ("no_verifier", False), case
            lines = [
                r.getMessage()
                for r in caplog.records[seen:]
                if r.name.startswith("Services.journal") and r.getMessage() not in usual
            ]
            assert lines, f"{case}: нет строки лога об отказе фабрики проверяющего"
            if case == "бросила":
                assert any("FactoryBoom" in line for line in lines), lines

    # строки лога несут только имя класса: ни сообщения (и repr), ни config, ни запроса
    for secret in (SECRET_MESSAGE, SECRET_CONFIG, SECRET_PASS):
        assert secret not in caplog.text


# --- входные ключи --------------------------------------------------------------


def test_credential_never_stored(build):
    verifier = FakeVerifier(lambda request: {"check": "ok"})
    modes = {
        "без проверяющего": {},
        "с проверяющим": {"author_verifier": _verifier_spec("credential", verifier)},
        "проверяющий не построен": {"author_verifier": {"factory": VERIFIER_FACTORY, "config": {"mode": "boom"}}},
    }
    for number, (mode, extra) in enumerate(modes.items()):
        spy = SpyStorage()
        journal = build({"mem": _spy(f"cred{number}", spy)}, {"a": {}, "q": {"delivery": "queued"}}, **extra)
        credential = {"token": SECRET_PASS}

        assert journal.append({"kind": "a", "credential": credential, "foo": "bar"}) is True
        assert journal.record("a", "tick", credential=credential, data={"credential": "своё"}) == 2
        assert journal.record("q", "tick", credential=credential) == 1
        _flush(journal)
        assert _batch(journal, [{"kind": "a", "credential": credential}]) == 1

        stored = _records(journal, "a") + _records(journal, "q")
        written = spy.written_records()
        assert len(written) == 4, mode
        # ни data, ни data["extra.credential"]; своё содержимое data писателя остаётся
        assert [r["data"] for r in stored] == [{"foo": "bar"}, {"credential": "своё"}, {}, {}], mode
        assert all("credential" not in r for r in stored + written), mode
        assert SECRET_PASS not in repr(stored), mode
        assert SECRET_PASS not in repr(written), mode
    # якорь: credential действительно был во входе и дошёл до проверяющего
    assert [r["credential"] for r in verifier.requests] == [{"token": SECRET_PASS}] * 4


def test_cursor_key_on_write_ignored(build):
    spy = SpyStorage()
    journal = build({"mem": _spy("cursor", spy)}, {"a": {}})

    assert journal.append({"kind": "a", "cursor": WRITER_CURSOR, "foo": "bar"}) is True
    assert journal.record("a", "tick", cursor=WRITER_CURSOR, data={"cursor": "своё"}) == 2
    stored = _records(journal, "a")
    assert [r["data"] for r in stored] == [{"foo": "bar"}, {"cursor": "своё"}]
    assert WRITER_CURSOR not in [r["cursor"] for r in stored]
    assert len(spy.written_records()) == 2  # якорь: след записи не пуст
    assert WRITER_CURSOR not in repr(spy.written_records())
    stats = journal.stats()
    assert (stats["bad_records"], stats["bad_field_values"], stats["data_normalized"]) == (0, 0, 0)

    assert _batch(journal, [{"kind": "a", "cursor": WRITER_CURSOR}]) == 1
    assert _records(journal, "a")[-1]["data"] == {}
    assert len(spy.written_records()) == 3
    assert WRITER_CURSOR not in repr(spy.written_records())


# --- зависшая sync-запись -------------------------------------------------------


def test_queued_record_not_blocked_by_hanging_sync_write(build):
    spy = SpyStorage(freeze_journal="s")
    journal = build({"mem": _spy("hanging", spy)}, {"s": {"delivery": "sync"}, "q": {"delivery": "queued"}})
    results: list[int] = []
    writer = threading.Thread(target=lambda: results.append(journal.record("s", "tick")), daemon=True)
    writer.start()
    assert spy.entered.wait(5.0)

    assert _run_with_deadline(lambda: journal.record("q", "tick"), 2.0) == 1
    assert _run_with_deadline(lambda: journal.append({"kind": "q"}), 2.0) is True
    # якорь: sync-запись всё это время действительно висела в хранилище
    assert writer.is_alive()
    assert results == []

    spy.release.set()
    writer.join(5.0)
    assert not writer.is_alive()
    assert results == [1]
    assert _flush(journal) == {"written": 2, "lost": 0, "pending": 0}
