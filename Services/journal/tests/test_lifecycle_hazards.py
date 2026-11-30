"""Опасности жизненного цикла журнала с доставкой ``queued`` (задача 1.2).

Журнал собирается настоящей фабрикой ``make_journal_sink`` над настоящей памятью; «медленное» и
«висящее» хранилища — та же память с задержкой на записи. Всё, что может зависнуть, идёт в
daemon-потоке со сроком.
"""

from __future__ import annotations

import threading
import time

import pytest

from Services.journal import make_journal_sink
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import reset_current_journal

_MEMORY = "Services.journal.memory_storage:make"
_SLOW = "Services.journal.tests.test_lifecycle_hazards:make_slow"
_HANGING = "Services.journal.tests.test_lifecycle_hazards:make_hanging"

_WRITERS = 4
_RECORDS_BEFORE_CLOSE = 50  # столько записей каждый поток делает до вызова close

# Затвор висящего писателя: заводится тестом заново, открывается в teardown.
_GATE = threading.Event()
_ENTERED = threading.Event()


class _Delayed:
    """Память, у которой ``write_batch`` сначала ждёт ``before()``; остальное — как у памяти."""

    def __init__(self, before) -> None:
        self._inner = make_memory({})
        self._before = before

    def write_batch(self, records):
        self._before()
        return self._inner.write_batch(records)

    def read(self, q):
        return self._inner.read(q)

    def capabilities(self):
        return self._inner.capabilities()

    def purge(self, journal, *, older_than_ts=None, keep_last=None):
        return self._inner.purge(journal, older_than_ts=older_than_ts, keep_last=keep_last)

    def policy(self):
        return {}

    def set_policy(self, policy, /):
        return None

    def close(self):
        self._inner.close()


def make_slow(config: dict) -> _Delayed:
    return _Delayed(lambda: time.sleep(0.02))


def _hang() -> None:
    _ENTERED.set()
    _GATE.wait(30.0)  # потолок: поток слива не висит вечно


def make_hanging(config: dict) -> _Delayed:
    return _Delayed(_hang)


def _journal(factory: str, queue: int):
    return make_journal_sink(
        {
            "default_storage": "s",
            "storages": {"s": {"factory": factory, "config": {}}},
            "journals": {"j": {"delivery": "queued", "queue": queue}},
        }
    )


def _in_thread(fn, deadline: float):
    """Позвать ``fn`` в daemon-потоке; не вернулся за ``deadline`` секунд — падение теста."""
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(deadline)
    assert not thread.is_alive(), f"вызов не вернулся за {deadline} с"
    if "error" in box:
        raise box["error"]
    return box["value"]


def _stored_seqs(journal) -> list[int]:
    seqs: list[int] = []
    query = {"journal": "j", "limit": 1000}
    for _ in range(1000):
        page = journal.read(dict(query))
        assert page["error"] is None, page["error"]
        seqs.extend(record["seq"] for record in page["records"])
        if not page["has_more"]:
            return seqs
        query["after"] = page["next"]
    pytest.fail("страницы не кончаются")


def _race_record_with_close(factory: str, queue: int) -> dict:
    """4 потока зовут ``record``; посреди них — ``close(timeout=1)``."""
    journal = _journal(factory, queue)
    stop = threading.Event()
    warmed = [threading.Event() for _ in range(_WRITERS)]
    returns: list[list[int]] = [[] for _ in range(_WRITERS)]
    errors: list[BaseException] = []

    def writer(index: int) -> None:
        mine = returns[index]
        try:
            while not stop.is_set() and len(mine) < 20000:
                mine.append(journal.record("j", "e"))
                if len(mine) >= _RECORDS_BEFORE_CLOSE:
                    warmed[index].set()
                time.sleep(0.0005)
        except BaseException as exc:  # noqa: BLE001 — это и есть проверяемое
            errors.append(exc)
        finally:
            warmed[index].set()

    threads = [threading.Thread(target=writer, args=(i,), daemon=True) for i in range(_WRITERS)]
    try:
        for thread in threads:
            thread.start()
        for event in warmed:
            assert event.wait(10.0), "поток записи не разогнался"
        _in_thread(lambda: journal.close(timeout=1), 10.0)
        time.sleep(0.05)  # записи после close — отказ, а не исключение
    finally:
        stop.set()
        for thread in threads:
            thread.join(10.0)
    assert not any(thread.is_alive() for thread in threads), "поток записи завис"

    # Дождаться устоявшегося исхода: пачка в полёте могла дописываться после возврата close.
    deadline = time.monotonic() + 10.0
    while True:
        before = _in_thread(lambda: journal.flush(0.1), 10.0)
        stored = _stored_seqs(journal)
        after = _in_thread(lambda: journal.flush(0.1), 10.0)
        if (before == after and after["pending"] == 0) or time.monotonic() > deadline:
            break
        time.sleep(0.05)

    flat = [value for chunk in returns for value in chunk]
    return {
        "errors": errors,
        "accepted": [value for value in flat if value != 0],
        "refused": flat.count(0),
        "stored": stored,
        "outcome": after,
    }


@pytest.fixture(autouse=True)
def _clean_current():
    yield
    reset_current_journal()


@pytest.mark.parametrize(
    "factory, queue",
    [(_MEMORY, 100000), (_SLOW, 8)],
    ids=["memory", "slow_overflowing"],
)
def test_record_during_close_keeps_accounts(factory, queue):
    result = _race_record_with_close(factory, queue)
    assert result["errors"] == []
    # без этих трёх проверка пуста: close обязан попасть в середину записи
    assert result["stored"], "в хранилище ничего не дошло"
    assert result["refused"] > 0, "ни одной записи после close"
    if factory == _SLOW:
        assert result["outcome"]["lost"] > 0, "очередь не переполнилась"

    stored, accepted, outcome = result["stored"], result["accepted"], result["outcome"]
    assert len(stored) == len(set(stored)), "seq в хранилище повторяется"
    assert len(accepted) == len(set(accepted)), "record вернул один seq дважды"
    assert set(stored) <= set(accepted), "в хранилище есть seq, которого record не возвращал"
    assert len(accepted) == len(stored) + outcome["lost"] + outcome["pending"]


def test_flush_returns_while_writer_hangs():
    _GATE.clear()
    _ENTERED.clear()
    journal = _journal(_HANGING, 16)
    try:
        assert journal.record("j", "e") == 1
        assert _ENTERED.wait(5.0), "поток слива не дошёл до write_batch"
        outcome = _in_thread(lambda: journal.flush(0.2), 2.0)
        assert outcome == {"written": 0, "lost": 0, "pending": 1}
    finally:
        _GATE.set()
        _in_thread(lambda: journal.close(timeout=2), 10.0)
