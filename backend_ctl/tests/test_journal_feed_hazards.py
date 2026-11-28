# -*- coding: utf-8 -*-
"""Задача 1.3d: опасности питателя журнала, которых нет в приёмочном файле (порядок, stop, гонка).

Фейк подменяет ``run_journal`` в модуле питателя: связка с настоящим ``run_journal`` и драйвером
проверена в ``test_journal_feed.py``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from backend_ctl import journal_feed
from backend_ctl.events import EventHub


def _record(seq: int) -> dict:
    return {"journal": "audit", "process": "alpha", "seq": seq, "cursor": f"c{seq}"}


class _Journal:
    """Один процесс, один журнал: ``rows`` растёт, ``after`` вида ``cN`` отдаёт записи после N."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rows: list[dict] = []
        self.on_read: Callable[[], dict | None] = lambda: None
        monkeypatch.setattr(journal_feed, "run_journal", self)

    def __call__(self, drv: Any, args: dict) -> dict:
        if args["op"] == "journals":
            entry = {"status": "ok", "journals": {"audit": {"storage": "m"}}, "storages": {"m": {"shared": False}}}
            return {"success": True, "by_process": {"alpha": entry}, "missing": []}
        override = self.on_read()
        if override is not None:
            return override
        done = int(args.get("after", "c0")[1:])
        page = self.rows[done:]
        return {"status": "ok", "records": page, "next": f"c{done + len(page)}", "has_more": False}


def _seqs(hub: EventHub) -> list:
    return [item["event"].get("seq") for item in hub.page("journal")["items"]]


def test_failed_push_redelivers_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """Курсор двигается после записи в плоскость: сбой записи даёт повтор, а не тихую потерю."""

    class FlakyHub(EventHub):
        failures = 1

        def push_plane(self, plane: str, view: dict) -> None:
            if self.failures:
                self.failures -= 1
                raise RuntimeError("кольцо сломалось")
            super().push_plane(plane, view)

    journal = _Journal(monkeypatch)
    hub = FlakyHub()
    feed = journal_feed.JournalFeed(object(), hub)
    feed.poll_once()  # приём
    journal.rows.append(_record(1))

    with pytest.raises(RuntimeError):
        feed.poll_once()
    assert feed.poll_once() == 1
    assert _seqs(hub) == [1]


def test_answer_that_arrives_after_stop_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """``close()`` рвёт команду в полёте: её отказ не должен стать ``journal_feed_error``."""
    journal = _Journal(monkeypatch)
    hub = EventHub()
    feed = journal_feed.JournalFeed(object(), hub)
    feed.poll_once()

    def stop_during_read() -> dict:
        feed.stop()
        return {"success": False, "error": "closed"}

    journal.on_read = stop_during_read
    assert feed.poll_once() == 0
    assert _seqs(hub) == []


def test_two_concurrent_ticks_do_not_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    """``poll_once`` из чужого потока поверх такта своего: запись кладётся один раз."""
    journal = _Journal(monkeypatch)
    hub = EventHub()
    feed = journal_feed.JournalFeed(object(), hub)
    feed.poll_once()
    journal.rows.append(_record(1))
    journal.on_read = lambda: time.sleep(0.2)  # окно: оба такта читают один курсор

    ticks = [threading.Thread(target=feed.poll_once, daemon=True) for _ in range(2)]
    for tick in ticks:
        tick.start()
    for tick in ticks:
        tick.join(5.0)

    assert not any(tick.is_alive() for tick in ticks)
    assert _seqs(hub) == [1]


@pytest.mark.parametrize("stuck", ["c1", ""], ids=["cursor", "no_cursor"])
def test_stuck_lost_page_reports_once_per_cursor(monkeypatch: pytest.MonkeyPatch, stuck: str) -> None:
    """Поправка 52: ``lost`` при неподвижном курсоре — одна запись, сдвиг курсора даёт право на новую."""
    journal = _Journal(monkeypatch)
    hub = EventHub()
    feed = journal_feed.JournalFeed(object(), hub)

    def lost_page(next_cursor: str) -> Callable[[], dict]:
        return lambda: {"status": "ok", "records": [], "next": next_cursor, "has_more": False, "lost": True}

    def lost_count() -> int:
        return sum(item["event"]["kind"] == "journal_lost" for item in hub.page("journal")["items"])

    journal.on_read = lambda: {"status": "ok", "records": [], "next": stuck, "has_more": False, "lost": False}
    feed.poll_once()  # приём: курсор пары = stuck

    journal.on_read = lost_page(stuck)
    for _ in range(5):
        feed.poll_once()
    assert lost_count() == 1

    journal.on_read = lost_page("c7")  # курсор сдвинулся этой страницей: тот же отправленный after, тишина
    feed.poll_once()
    assert lost_count() == 1
    for _ in range(3):  # новое значение after = c7: одна новая запись на все такты
        feed.poll_once()
    assert lost_count() == 2
