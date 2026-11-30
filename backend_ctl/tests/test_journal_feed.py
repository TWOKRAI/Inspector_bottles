# -*- coding: utf-8 -*-
"""Задача 1.3d: приёмка плоскости ``journal`` в событиях ``backend_ctl`` и питателя ``JournalFeed``.

Слепой тестер, ДО реализации. Источник: ``plans/2026-11-27_journal-unified-service/tasks/1.3d.md``
и ``contract-v1.md`` («Дополнения поправки 43» и «44»; новая сильнее).

Фейк — настоящий ``BackendDriver`` с подменёнными ``request``, ``_discover_processes`` и
``capabilities`` (как ``_fake`` в ``test_journal_tools.py``). Ответ ``journal.read`` фейка учитывает
``after``, ``limit``, ``has_more``, ``lost``. Проверяется наблюдаемое: записи плоскости, ушедшие
команды с их ``data``, потоки с именем питателя.

``backend_ctl.journal_feed`` импортируется внутри тестов: пока модуля нет, каждый тест краснеет сам.
"""

from __future__ import annotations

import copy
import importlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from backend_ctl.conditions import setup_condition
from backend_ctl.driver import BackendDriver
from backend_ctl.events import PLANES, EventHub
from backend_ctl.mcp_tools import build_registry, call_tool
from backend_ctl.protocol import Capabilities, ProcessCapabilities

FEED_THREAD = "backend-ctl-journal-feed"


def _feed_module() -> Any:
    return importlib.import_module("backend_ctl.journal_feed")


# ---------------------------------------------------------------------------
# Фейк
# ---------------------------------------------------------------------------


def _envelope(process: str, **fields: Any) -> dict:
    leaf = {"status": "ok", "process": process, "boot": f"boot-{process}", "config_rev": "rev1", **fields}
    return {"success": True, "result": leaf}


def _refused(process: str, reason: str) -> dict:
    leaf = {"status": "error", "reason": reason, "process": process, "boot": "", "config_rev": ""}
    return {"success": False, "result": leaf}


def _timeout() -> dict:
    return {"success": False, "error": "timeout", "request_id": "r-1"}


class _Backend:
    """Бэкенд на проводе: каталог журналов по процессам и страницы ``journal.read``.

    ``layout`` — ``{процесс: {журнал: хранилище}}``; порядок ключей — порядок ``capabilities``.
    Записи общего хранилища (``shared``) лежат под ключом хранилища, прочие — под ключом процесса.
    Курсор записи — ``"<владелец>/<журнал>@<pos>"``.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, layout: dict, *, shared: tuple[str, ...] = ()) -> None:
        self.layout: dict[str, dict[str, str]] = {proc: dict(j) for proc, j in layout.items()}
        self.shared = set(shared)
        self.records: dict[tuple[str, str], list[dict]] = {}
        self.sent: list[tuple[str, str, dict, float | None]] = []
        self.caps_calls = 0
        self.caps_mode = "ok"  # "ok" | "refuse" | "raise"
        self.down: set[str] = set()  # не отвечают на journal.journals
        self.override: dict[tuple[str, str], Callable[[str, dict], dict]] = {}
        self.lost: set[tuple[str, str]] = set()  # разовый lost следующей страницы пары
        self.gate: threading.Event | None = None  # read ждёт его
        self.entered = threading.Event()  # read дошёл до провода
        self.drv = BackendDriver(default_timeout=5.0)
        monkeypatch.setattr(self.drv, "request", self._request)
        monkeypatch.setattr(self.drv, "_discover_processes", self._discover)
        monkeypatch.setattr(self.drv, "capabilities", self._capabilities)

    # -- провод ---------------------------------------------------------

    def _discover(self, *, timeout: float | None = None) -> list[str]:
        return sorted(self.layout)

    def _capabilities(self, *args: Any, **kwargs: Any) -> Capabilities:
        self.caps_calls += 1
        if self.caps_mode == "raise":
            raise RuntimeError("нет каталога")
        procs = list(self.layout)
        cards = {
            name: ProcessCapabilities(ok=True, process=name, commands=[], router_handlers=[], registers={})
            for name in procs
        }
        topology = {} if self.caps_mode == "refuse" else {name: {} for name in procs}
        return Capabilities(ok=True, processes=cards, topology=topology, channels=[])

    def _request(self, message: dict, timeout: float | None = None) -> dict:
        command = message["command"]
        target = message["targets"][0]
        if command == "state.get_subtree":
            return {"success": True, "result": {"subtree": {name: {} for name in self.layout}}}
        data = copy.deepcopy(message["data"])
        self.sent.append((target, command, data, timeout))
        if command == "journal.journals":
            return self._catalog(target)
        assert command == "journal.read", f"неожиданная команда {command}"
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(10.0)
        custom = self.override.get((target, data["journal"]))
        if custom is not None:
            return custom(target, data)
        return self.page(target, data)

    def _catalog(self, process: str) -> dict:
        if process in self.down:
            return _timeout()
        own = self.layout[process]
        return _envelope(
            process,
            v=1,
            default_storage="mem",
            envelope=[],
            journals={
                name: {"declared": True, "passport": {}, "storage": storage, "capabilities": {}, "unknown_keys": []}
                for name, storage in own.items()
            },
            storages={
                storage: {"factory": "", "status": "ok", "shared": storage in self.shared} for storage in own.values()
            },
        )

    def page(self, process: str, data: dict) -> dict:
        journal = data["journal"]
        owner = self._owner(process, journal)
        after = data.get("after")
        pos = int(after.rsplit("@", 1)[1]) if after else 0
        rest = [r for r in self.records.get((owner, journal), []) if r["pos"] > pos]
        page = rest[: data["limit"]]
        lost = (process, journal) in self.lost
        self.lost.discard((process, journal))
        return _envelope(
            process,
            v=1,
            records=copy.deepcopy(page),
            next=page[-1]["cursor"] if page else (after or f"{owner}/{journal}@0"),
            has_more=len(rest) > len(page),
            lost=lost,
            dropped=0,
            error=None,
        )

    def _owner(self, process: str, journal: str) -> str:
        storage = self.layout[process][journal]
        return storage if storage in self.shared else process

    # -- управление -----------------------------------------------------

    def add(self, process: str, journal: str, count: int = 1, **extra: Any) -> None:
        owner = self._owner(process, journal)
        rows = self.records.setdefault((owner, journal), [])
        for _ in range(count):
            pos = len(rows) + 1
            rows.append(
                {
                    "v": 1,
                    "journal": journal,
                    "ts": 1000.0 + pos,
                    "process": f"writer-{process}",
                    "boot": "b1",
                    "seq": pos,
                    "event": f"event-{pos}",
                    "level": "info",
                    "summary": f"summary-{pos}",
                    "data": {"k": pos},
                    "pos": pos,
                    "cursor": f"{owner}/{journal}@{pos}",
                    **extra,
                }
            )

    def reads(self, process: str | None = None, journal: str | None = None) -> list[dict]:
        return [
            data
            for target, command, data, _ in list(self.sent)
            if command == "journal.read"
            and (process is None or target == process)
            and (journal is None or data["journal"] == journal)
        ]

    def readers(self, journal: str) -> set[str]:
        return {
            target
            for target, command, data, _ in list(self.sent)
            if command == "journal.read" and data["journal"] == journal
        }


@pytest.fixture
def make(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., _Backend]]:
    built: list[_Backend] = []

    def factory(layout: dict, **kwargs: Any) -> _Backend:
        backend = _Backend(monkeypatch, layout, **kwargs)
        built.append(backend)
        return backend

    yield factory
    for backend in built:
        if backend.gate is not None:
            backend.gate.set()
        closer = threading.Thread(target=backend.drv.close, daemon=True)
        closer.start()
        closer.join(5.0)


@pytest.fixture
def feeds() -> Iterator[Callable[..., Any]]:
    """``JournalFeed`` с гарантированным ``stop`` в конце теста."""
    built: list[Any] = []

    def factory(backend: _Backend, hub: EventHub | None = None, **kwargs: Any) -> Any:
        feed = _feed_module().JournalFeed(backend.drv, hub if hub is not None else backend.drv._hub, **kwargs)
        built.append((feed, backend))
        return feed

    yield factory
    for feed, backend in built:
        if backend.gate is not None:
            backend.gate.set()
        stopper = threading.Thread(target=feed.stop, daemon=True)
        stopper.start()
        stopper.join(5.0)


def _within(call: Callable[[], Any], seconds: float) -> Any:
    """Вызов в потоке-демоне со сроком: зависание — провал теста, а не зависший прогон."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 — переброс в поток теста
            box["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"вызов не вернулся за {seconds} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _poll(feed: Any) -> int:
    return _within(feed.poll_once, 5.0)


def _wait_for(predicate: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, f"условие не наступило за {seconds} с"
        time.sleep(0.01)


def _plane(drv: BackendDriver) -> list[dict]:
    page = drv.events_page("journal", limit=500)
    assert page["success"] is True, page
    return [item["event"] for item in page["items"]]


def _threads() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name == FEED_THREAD and t.is_alive()}


# ---------------------------------------------------------------------------
# 1. Приём, курсор, формы записей
# ---------------------------------------------------------------------------


def test_only_records_after_start_are_pushed(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem", "device": "mem"}})
    backend.add("alpha", "audit", 3)
    feed = feeds(backend)

    assert _poll(feed) == 0
    assert _plane(backend.drv) == []

    backend.add("alpha", "audit")
    assert _poll(feed) == 1
    assert _plane(backend.drv) == [
        {
            "kind": "journal_record",
            "process": "writer-alpha",
            "journal": "audit",
            "seq": 4,
            "ts": 1004.0,
            "level": "info",
            "event": "event-4",
            "summary": "summary-4",
            "cursor": "alpha/audit@4",
        }
    ]
    assert _poll(feed) == 0
    assert len(_plane(backend.drv)) == 1
    assert backend.drv.events_page("all")["items"] == []

    # Второй журнал: история 0 -> новая запись -> ровно одна.
    backend.add("alpha", "device")
    assert _poll(feed) == 1
    assert [(e["journal"], e["seq"]) for e in _plane(backend.drv)] == [("audit", 4), ("device", 1)]


def test_record_missing_key_is_none(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend)
    _poll(feed)
    backend.add("alpha", "audit")
    del backend.records[("alpha", "audit")][0]["summary"]
    _poll(feed)
    assert [e["summary"] for e in _plane(backend.drv)] == [None]


def test_cursor_per_process_journal_pair(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem", "device": "mem"}, "beta": {"audit": "mem", "device": "mem"}})
    pairs = [("alpha", "audit", 1), ("alpha", "device", 2), ("beta", "audit", 3), ("beta", "device", 4)]
    for process, journal, count in pairs:
        backend.add(process, journal, count)
    feed = feeds(backend)

    _poll(feed)
    for process, journal, _ in pairs:
        assert backend.reads(process, journal) == [{"journal": journal, "limit": 100}]
    assert {t for _, command, _, t in backend.sent if command == "journal.read"} == {2.0}

    backend.sent.clear()
    _poll(feed)
    for process, journal, count in pairs:
        assert backend.reads(process, journal) == [
            {"journal": journal, "limit": 100, "after": f"{process}/{journal}@{count}"}
        ]

    backend.add("beta", "audit")
    assert _poll(feed) == 1
    backend.sent.clear()
    assert _poll(feed) == 0
    assert [d["after"] for d in backend.reads("beta", "audit")] == ["beta/audit@4"]
    assert [d["after"] for d in backend.reads("alpha", "audit")] == ["alpha/audit@1"]
    assert [d["after"] for d in backend.reads("beta", "device")] == ["beta/device@4"]


def test_history_longer_than_page_is_drained_silently(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    backend.add("alpha", "audit", 250)
    feed = feeds(backend)

    assert _poll(feed) == 0
    assert [d.get("after") for d in backend.reads()] == [None, "alpha/audit@100", "alpha/audit@200"]
    backend.add("alpha", "audit")
    assert _poll(feed) == 1
    assert [e["seq"] for e in _plane(backend.drv)] == [251]


def test_intake_over_ten_pages_continues_next_tick_without_records(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    backend.add("alpha", "audit", 1200)
    feed = feeds(backend)

    assert _poll(feed) == 0
    assert len(backend.reads()) == 10
    assert _poll(feed) == 0
    assert len(backend.reads()) == 12
    backend.add("alpha", "audit")
    assert _poll(feed) == 1


def test_ten_pages_per_tick_rest_next_tick(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend)
    _poll(feed)
    backend.add("alpha", "audit", 1200)
    backend.sent.clear()

    assert _poll(feed) == 1000
    assert len(backend.reads()) == 10
    assert _poll(feed) == 200


def test_empty_next_sends_no_after_and_intake_is_not_repeated(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    rows: list[dict] = []

    def empty_next(process: str, data: dict) -> dict:
        return _envelope(process, v=1, records=list(rows), next="", has_more=False, lost=False, dropped=0, error=None)

    backend.override[("alpha", "audit")] = empty_next
    feed = feeds(backend)
    assert _poll(feed) == 0

    rows.append({"journal": "audit", "process": "alpha", "seq": 1, "cursor": "c1"})
    backend.sent.clear()
    assert _poll(feed) == 1
    assert backend.reads() == [{"journal": "audit", "limit": 100}]


# ---------------------------------------------------------------------------
# 2. Общее хранилище
# ---------------------------------------------------------------------------


def test_shared_storage_read_by_first_process_only(make, feeds) -> None:
    # Порядок каталога намеренно не алфавитный.
    backend = make(
        {
            "zeta": {"audit": "db", "local": "mem"},
            "alpha": {"audit": "db", "local": "mem", "extra": "db"},
            "beta": {"audit": "db", "local": "mem", "extra": "db"},
        },
        shared=("db",),
    )
    feed = feeds(backend)
    _poll(feed)
    backend.add("zeta", "audit")
    assert _poll(feed) == 1

    assert backend.readers("audit") == {"zeta"}
    assert backend.readers("extra") == {"alpha"}  # первый, у кого журнал есть
    assert backend.readers("local") == {"zeta", "alpha", "beta"}
    assert [e["journal"] for e in _plane(backend.drv)] == ["audit"]


def test_shared_cursor_survives_reader_change(make, feeds) -> None:
    backend = make({"alpha": {"audit": "db"}, "beta": {"audit": "db"}}, shared=("db",))
    backend.add("alpha", "audit", 2)
    feed = feeds(backend, catalog_every=2)
    _poll(feed)  # 1: каталог, приём
    _poll(feed)  # 2
    backend.down.add("alpha")
    backend.add("beta", "audit")
    backend.sent.clear()

    assert _poll(feed) == 1  # 3: новый каталог, читает beta
    assert backend.reads("alpha") == []
    assert backend.reads("beta") == [{"journal": "audit", "limit": 100, "after": "db/audit@2"}]


# ---------------------------------------------------------------------------
# 3. lost и ошибки
# ---------------------------------------------------------------------------


def test_lost_page_emits_lost_before_records(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend)
    _poll(feed)
    backend.add("alpha", "audit", 2)
    backend.lost.add(("alpha", "audit"))

    assert _poll(feed) == 3
    events = _plane(backend.drv)
    assert events[0] == {"kind": "journal_lost", "process": "alpha", "journal": "audit"}
    assert [(e["kind"], e["seq"]) for e in events[1:]] == [("journal_record", 1), ("journal_record", 2)]


def test_lost_during_intake_is_silent(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    backend.add("alpha", "audit", 2)
    backend.lost.add(("alpha", "audit"))
    feed = feeds(backend)
    assert _poll(feed) == 0
    assert _plane(backend.drv) == []


def test_failed_read_keeps_cursor_reports_once(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem", "device": "mem"}})
    backend.add("alpha", "audit", 2)
    feed = feeds(backend)
    _poll(feed)

    def broken(process: str, data: dict) -> dict:
        return _refused(process, "journal_failed")

    backend.override[("alpha", "audit")] = broken
    backend.add("alpha", "audit")
    backend.add("alpha", "device")
    backend.sent.clear()
    assert _poll(feed) == 2  # ошибка audit + запись соседа device
    errors = [e for e in _plane(backend.drv) if e["kind"] == "journal_feed_error"]
    assert errors == [{"kind": "journal_feed_error", "process": "alpha", "journal": "audit", "error": "journal_failed"}]
    assert _poll(feed) == 0  # повторный неуспех — тишина
    assert [d["after"] for d in backend.reads("alpha", "audit")] == ["alpha/audit@2", "alpha/audit@2"]

    del backend.override[("alpha", "audit")]
    backend.sent.clear()
    assert _poll(feed) == 1
    assert [d["after"] for d in backend.reads("alpha", "audit")] == ["alpha/audit@2"]
    assert _plane(backend.drv)[-1]["seq"] == 3

    backend.override[("alpha", "audit")] = broken  # новый переход в неуспех
    assert _poll(feed) == 1
    assert _plane(backend.drv)[-1]["kind"] == "journal_feed_error"


def _page_error(process: str, data: dict) -> dict:
    return _envelope(
        process,
        v=1,
        records=[],
        next=data.get("after", ""),
        has_more=True,
        lost=False,
        dropped=0,
        error={"code": "storage_error", "detail": "OSError"},
    )


def _raises(process: str, data: dict) -> dict:
    raise RuntimeError("провод лёг")


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (_page_error, "storage_error"),
        (lambda process, data: _refused(process, "journal_not_wired"), "journal_not_wired"),
        (lambda process, data: _timeout(), "timeout"),
        (_raises, "RuntimeError"),
    ],
    ids=["page_error_code", "reason", "answer_error", "exception_class"],
)
def test_feed_error_text_and_one_command_per_tick(make, feeds, reply, expected) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend)
    _poll(feed)
    backend.override[("alpha", "audit")] = reply
    backend.sent.clear()

    assert _poll(feed) == 1
    assert _plane(backend.drv) == [
        {"kind": "journal_feed_error", "process": "alpha", "journal": "audit", "error": expected}
    ]
    assert len(backend.reads()) == 1  # чтение пары в такте кончается


def test_records_not_a_list_is_failure(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    backend.add("alpha", "audit", 2)
    feed = feeds(backend)
    _poll(feed)
    backend.override[("alpha", "audit")] = lambda process, data: _envelope(
        process, v=1, records=None, next="чужой", has_more=False, lost=False, dropped=0, error=None
    )
    assert _poll(feed) == 1
    assert [e["kind"] for e in _plane(backend.drv)] == ["journal_feed_error"]
    del backend.override[("alpha", "audit")]
    backend.sent.clear()
    _poll(feed)
    assert [d["after"] for d in backend.reads()] == ["alpha/audit@2"]


def test_failure_on_second_page_keeps_first_page_cursor(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend)
    _poll(feed)
    backend.add("alpha", "audit", 150)
    backend.override[("alpha", "audit")] = lambda process, data: (
        _timeout() if data.get("after") == "alpha/audit@100" else backend.page(process, data)
    )
    assert _poll(feed) == 101
    assert _plane(backend.drv)[-1]["kind"] == "journal_feed_error"
    del backend.override[("alpha", "audit")]
    backend.sent.clear()
    assert _poll(feed) == 50
    assert [d["after"] for d in backend.reads()] == ["alpha/audit@100"]


def test_failed_intake_reports_and_continues_without_history(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    backend.add("alpha", "audit", 3)
    backend.override[("alpha", "audit")] = lambda process, data: _timeout()
    feed = feeds(backend)

    assert _poll(feed) == 1
    assert _plane(backend.drv) == [
        {"kind": "journal_feed_error", "process": "alpha", "journal": "audit", "error": "timeout"}
    ]
    del backend.override[("alpha", "audit")]
    assert _poll(feed) == 0  # дочитывание истории — без записей
    backend.add("alpha", "audit")
    assert _poll(feed) == 1
    assert _plane(backend.drv)[-1]["seq"] == 4


# ---------------------------------------------------------------------------
# 4. Каталог
# ---------------------------------------------------------------------------


def test_missing_in_catalog_skips_and_keeps_cursor(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}, "beta": {"audit": "mem"}})
    backend.add("beta", "audit", 2)
    feed = feeds(backend, catalog_every=2)
    _poll(feed)  # 1: каталог, приём
    _poll(feed)  # 2

    backend.down.add("beta")
    backend.add("beta", "audit")
    backend.sent.clear()
    assert _poll(feed) == 0  # 3: каталог, beta в missing
    assert _poll(feed) == 0  # 4
    assert backend.reads("beta") == []
    assert _plane(backend.drv) == []  # missing событий не даёт
    assert len(backend.reads("alpha")) == 2

    backend.down.clear()
    assert _poll(feed) == 1  # 5: beta вернулась, тот же курсор
    assert [d["after"] for d in backend.reads("beta")] == ["beta/audit@2"]
    assert [e["seq"] for e in _plane(backend.drv)] == [3]


def test_journal_seen_later_read_from_start(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend, catalog_every=2)
    _poll(feed)  # 1
    _poll(feed)  # 2
    backend.layout["alpha"]["device"] = "mem"
    backend.add("alpha", "device", 3)

    assert _poll(feed) == 3  # 3: новый каталог
    assert backend.reads("alpha", "device")[0] == {"journal": "device", "limit": 100}
    assert [(e["journal"], e["seq"]) for e in _plane(backend.drv)] == [("device", 1), ("device", 2), ("device", 3)]


def test_process_first_answering_later_is_drained_without_records(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}, "beta": {"audit": "mem"}})
    backend.add("beta", "audit", 3)
    backend.down.add("beta")
    feed = feeds(backend, catalog_every=2)
    _poll(feed)  # 1
    _poll(feed)  # 2
    backend.down.clear()

    assert _poll(feed) == 0  # 3: первый успешный ответ beta — история не проигрывается
    assert len(backend.reads("beta")) == 1
    backend.add("beta", "audit")
    assert _poll(feed) == 1


@pytest.mark.parametrize(("every", "ticks", "expected"), [(3, 7, 3), (30, 31, 2)], ids=["every_3", "default_30"])
def test_catalog_period(make, feeds, every, ticks, expected) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend) if every == 30 else feeds(backend, catalog_every=every)
    for _ in range(ticks):
        _poll(feed)
    assert backend.caps_calls == expected
    asked = [(target, data) for target, command, data, _ in backend.sent if command == "journal.journals"]
    assert asked == [("alpha", {})] * expected


def test_catalog_asked_every_tick_until_first_success(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    backend.caps_mode = "raise"
    feed = feeds(backend)
    _poll(feed)
    _poll(feed)
    assert backend.reads() == []
    backend.caps_mode = "ok"
    _poll(feed)
    _poll(feed)
    assert backend.caps_calls == 3
    assert len(backend.reads()) == 2


@pytest.mark.parametrize("mode", ["refuse", "raise"])
def test_failed_catalog_keeps_previous(make, feeds, mode) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend, catalog_every=2)
    _poll(feed)  # 1
    _poll(feed)  # 2
    backend.caps_mode = mode
    backend.add("alpha", "audit")

    assert _poll(feed) == 1  # 3: свод не удался — читаем по прежнему
    assert backend.caps_calls == 2
    assert [e["kind"] for e in _plane(backend.drv)] == ["journal_record"]


# ---------------------------------------------------------------------------
# 5. Поток: start / stop
# ---------------------------------------------------------------------------


def test_constants() -> None:
    module = _feed_module()
    assert (module.POLL_INTERVAL_SEC, module.READ_LIMIT, module.READ_TIMEOUT_SEC, module.STOP_JOIN_SEC) == (
        1.0,
        100,
        2.0,
        3.0,
    )


def test_start_ticks_at_once_and_second_start_adds_no_thread(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend, interval=60.0)
    before = _threads()
    feed.start()
    feed.start()
    _wait_for(lambda: len(backend.reads()) >= 1, 3.0)
    time.sleep(0.3)

    new = _threads() - before
    assert len(new) == 1
    assert next(iter(new)).daemon is True
    assert len(backend.reads()) == 1  # следующий такт — только через interval
    _within(feed.stop, 4.0)
    _within(feed.stop, 4.0)  # идемпотентен


def test_default_interval_is_taken_at_creation(make, feeds, monkeypatch) -> None:
    monkeypatch.setattr(_feed_module(), "POLL_INTERVAL_SEC", 0.05)
    backend = make({"alpha": {"audit": "mem"}})
    feed = feeds(backend)
    feed.start()
    _wait_for(lambda: len(backend.reads()) >= 3, 3.0)


@pytest.mark.parametrize(
    ("journals", "history"),
    [(("audit", "device", "third"), 0), (("audit",), 350)],
    ids=["between_pairs", "between_pages"],
)
def test_stop_checks_flag_before_each_command(make, feeds, journals, history) -> None:
    backend = make({"alpha": {name: "mem" for name in journals}})
    if history:
        backend.add("alpha", "audit", history)
    backend.gate = threading.Event()
    feed = feeds(backend, interval=0.05)
    before = _threads()
    feed.start()
    assert backend.entered.wait(3.0), "питатель не дошёл до journal.read"
    thread = next(iter(_threads() - before))

    started = time.monotonic()
    _within(feed.stop, 5.0)
    assert time.monotonic() - started <= 4.0  # STOP_JOIN_SEC = 3.0 при зависшей команде
    backend.gate.set()
    thread.join(3.0)

    assert not thread.is_alive()
    assert len(backend.reads()) == 1


def test_plane_readable_while_read_blocks(make, feeds) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    backend.gate = threading.Event()
    feed = feeds(backend, interval=60.0)
    feed.start()
    assert backend.entered.wait(3.0), "питатель не дошёл до journal.read"
    assert _within(lambda: backend.drv.events_page("journal"), 1.0)["success"] is True
    assert _within(lambda: backend.drv.events_stats(), 1.0)["planes"]["journal"]["seq"] == 0


def test_tick_exception_is_logged_and_thread_survives(make, feeds, caplog) -> None:
    class FlakyHub(EventHub):
        failures = 1

        def push_plane(self, plane: str, view: dict) -> None:
            if self.failures:
                self.failures -= 1
                raise RuntimeError("кольцо сломалось")
            super().push_plane(plane, view)

    backend = make({"alpha": {"audit": "mem"}})
    hub = FlakyHub()
    feed = feeds(backend, hub, interval=0.05)
    with caplog.at_level(logging.ERROR):
        feed.start()
        _wait_for(lambda: len(backend.reads()) >= 2)
        backend.add("alpha", "audit")
        _wait_for(lambda: hub.failures == 0)
        backend.add("alpha", "audit")
        _wait_for(lambda: any(i["event"].get("seq") == 2 for i in hub.page("journal")["items"]))

    logged = [r for r in caplog.records if r.name == "backend_ctl.journal_feed" and r.exc_info]
    assert logged and logged[0].levelno == logging.ERROR


# ---------------------------------------------------------------------------
# 6. Драйвер: запуск и остановка
# ---------------------------------------------------------------------------


def test_events_page_journal_starts_feed_close_stops(make, monkeypatch) -> None:
    monkeypatch.setattr(_feed_module(), "POLL_INTERVAL_SEC", 0.05)
    backend = make({"alpha": {"audit": "mem"}})
    before = _threads()
    backend.drv._running = True  # единственный шов «связь есть»

    assert backend.drv.events_page("journal")["success"] is True
    backend.drv.events_page("journal")
    _wait_for(lambda: len(backend.reads()) >= 2)
    assert len(_threads() - before) == 1

    backend.add("alpha", "audit")
    _wait_for(lambda: backend.drv.events_stats()["planes"]["journal"]["seq"] == 1)

    started = time.monotonic()
    _within(backend.drv.close, 5.0)
    assert time.monotonic() - started <= 3.0
    sent = len(backend.sent)
    time.sleep(0.4)
    assert len(backend.sent) == sent
    assert _threads() - before == set()


def test_no_feed_after_close(make, monkeypatch) -> None:
    monkeypatch.setattr(_feed_module(), "POLL_INTERVAL_SEC", 0.05)
    backend = make({"alpha": {"audit": "mem"}})
    before = _threads()
    _within(backend.drv.close, 5.0)
    backend.drv._running = True  # окно гонки: вызов прошёл проверку связи, close уже отработал

    backend.drv.events_page("journal")
    time.sleep(0.3)
    assert backend.sent == []
    assert backend.caps_calls == 0
    assert _threads() - before == set()


def test_concurrent_first_calls_make_one_feed(make, monkeypatch) -> None:
    module = _feed_module()
    monkeypatch.setattr(module, "POLL_INTERVAL_SEC", 0.05)
    original = module.JournalFeed.__init__

    def slow_init(self: Any, *args: Any, **kwargs: Any) -> None:
        time.sleep(0.1)  # расширить окно «проверил — создал»
        original(self, *args, **kwargs)

    monkeypatch.setattr(module.JournalFeed, "__init__", slow_init)
    backend = make({"alpha": {"audit": "mem"}})
    before = _threads()
    backend.drv._running = True
    barrier = threading.Barrier(6)

    def first_call() -> None:
        barrier.wait(3.0)
        backend.drv.events_page("journal")

    callers = [threading.Thread(target=first_call, daemon=True) for _ in range(6)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join(5.0)

    _wait_for(lambda: len(backend.reads()) >= 1)
    assert len(_threads() - before) == 1


def test_mcp_events_page_journal_starts_feed(make, monkeypatch) -> None:
    monkeypatch.setattr(_feed_module(), "POLL_INTERVAL_SEC", 0.05)
    backend = make({"alpha": {"audit": "mem"}})
    backend.drv._running = True
    call_tool(backend.drv, "events_page", {"plane": "journal"})
    _wait_for(lambda: len(backend.reads()) >= 1)


def test_detached_driver_never_polls(make, monkeypatch) -> None:
    backend = make({"alpha": {"audit": "mem"}})
    try:
        monkeypatch.setattr(_feed_module(), "POLL_INTERVAL_SEC", 0.05)
    except ModuleNotFoundError:
        pass  # без модуля тест краснеет на ответе events_page ниже
    before = _threads()

    page = backend.drv.events_page("journal")
    assert page["success"] is True, page
    assert page["items"] == []
    time.sleep(0.4)
    assert backend.sent == []
    assert backend.caps_calls == 0
    assert _threads() - before == set()


@pytest.mark.parametrize("plane", [None, "all", "logs", "other"])
def test_other_planes_do_not_start_feed(make, plane) -> None:
    """Сторож: зелёный и до реализации."""
    backend = make({"alpha": {"audit": "mem"}})
    before = _threads()
    backend.drv._running = True
    backend.drv.events_page(plane)
    time.sleep(0.3)
    assert backend.sent == []
    assert backend.caps_calls == 0
    assert _threads() - before == set()


# ---------------------------------------------------------------------------
# 7. Плоскость в EventHub
# ---------------------------------------------------------------------------


def test_planes_literal() -> None:
    assert PLANES == ("state", "logs", "errors", "stats", "telemetry", "ui", "other", "journal")


@pytest.mark.parametrize("plane", ["nope", "all"])
def test_push_plane_unknown_plane_raises(plane) -> None:
    hub = EventHub()
    with pytest.raises(ValueError):
        hub.push_plane(plane, {"kind": "x"})
    assert hub.stats()["all"]["seq"] == 0


def test_push_plane_touches_only_its_plane() -> None:
    hub = EventHub()
    seen: list[dict] = []
    hub.subscribe(seen.append)
    hub.push_plane("journal", {"kind": "journal_lost", "process": "a", "journal": "audit"})
    hub.push_plane("journal", {"kind": "journal_lost", "process": "b", "journal": "audit"})

    page = hub.page("journal")
    assert [(i["seq"], i["event"]["process"]) for i in page["items"]] == [(1, "a"), (2, "b")]
    assert page["next_cursor"].startswith("journal:2@")
    assert hub.page("all")["items"] == []
    stats = hub.stats()
    assert stats["all"]["seq"] == 0
    assert stats["planes"]["journal"] == {"seq": 2, "size": 2, "evicted": 0}
    assert stats["planes"]["other"]["seq"] == 0
    assert seen == []


def test_push_plane_eviction_voice_once_per_episode(caplog) -> None:
    now = [100.0]
    hub = EventHub(maxlen=2, clock=lambda: now[0])

    def warnings() -> list[str]:
        return [
            r.getMessage() for r in caplog.records if r.name == "backend_ctl.events" and r.levelno == logging.WARNING
        ]

    with caplog.at_level(logging.WARNING, logger="backend_ctl.events"):
        for index in range(5):
            hub.push_plane("journal", {"n": index})
        assert len(warnings()) == 1
        assert "'journal'" in warnings()[0]
        now[0] += 31.0
        hub.push_plane("journal", {"n": 5})
        assert len(warnings()) == 2

    assert hub.page("journal")["dropped"] == 4


def test_push_plane_respects_byte_cap() -> None:
    hub = EventHub(max_bytes_per_ring=200)
    hub.push_plane("journal", {"summary": "x" * 120})
    hub.push_plane("journal", {"summary": "y" * 120})
    page = hub.page("journal")
    assert [i["seq"] for i in page["items"]] == [2]
    assert page["dropped"] == 1


def test_emit_never_fills_journal_plane() -> None:
    hub = EventHub()
    hub.emit({"command": "journal_record"})
    hub.emit({"command": "journal.record", "data": {"kind": "journal_record"}})
    page = hub.page("journal")
    assert page["success"] is True, page
    assert page["items"] == []
    assert hub.page("other")["count"] == 2


def test_journal_cursor_reset_on_process_restart() -> None:
    hub = EventHub()
    hub.push_plane("journal", {"n": 1})
    cursor = hub.page("journal")["next_cursor"]
    hub.emit(
        {
            "command": "state.changed",
            "data": {"deltas": [{"path": "processes.cam.supervisor.event", "new_value": "recovered"}]},
        }
    )
    stale = hub.page("journal", cursor=cursor)
    assert stale["reset_required"] is True
    assert stale["resume_cursor"].startswith("journal:1@")


# ---------------------------------------------------------------------------
# 8. await_condition и описание инструмента
# ---------------------------------------------------------------------------


def test_await_condition_refuses_journal_plane() -> None:
    drv = BackendDriver()
    spec = {"plane": "journal", "pattern": "*"}
    result = _within(lambda: drv.await_condition("event_matches", spec, timeout=10.0), 1.0)

    assert result["success"] is False
    assert "timed_out" not in result
    assert "events_page" in result["error"]


def test_replay_setup_condition_refuses_journal_plane() -> None:
    spec = {"plane": "journal", "pattern": "*"}
    result = setup_condition(BackendDriver(), "event_matches", spec, scan_history=True)

    assert isinstance(result, dict), result
    assert result["success"] is False
    assert "events_page" in result["error"]


def test_unknown_plane_error_does_not_offer_journal() -> None:
    """Сторож: зелёный и до реализации."""
    result = BackendDriver().await_condition("event_matches", {"plane": "nope", "pattern": "*"}, timeout=0.1)
    assert result["success"] is False
    assert "journal" not in result["error"]


def test_events_page_tool_offers_journal_plane() -> None:
    spec = build_registry()["events_page"]
    assert spec.input_schema["properties"]["plane"]["enum"] == [
        "all",
        "state",
        "logs",
        "errors",
        "stats",
        "telemetry",
        "ui",
        "other",
        "journal",
    ]
    assert "journal" in spec.description
