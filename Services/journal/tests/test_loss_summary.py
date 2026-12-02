"""Приёмка задачи 1.5j (слепой RED): сводка потерь журнала (Р6–Р9).

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.5j.md`` и ``contract/diagnostics.md``,
разделы «Сводка потерь (задача 1.5j)», «Литералы тестов 1.5j», «Несобранное хранилище и политика».
Написано до реализации. Все ожидаемые значения — литералы контракта.
"""

from __future__ import annotations

import functools
import threading
import time
from typing import Any

import pytest

from multiprocess_framework.modules.channel_routing_module.observability.batch_drain import BatchDrainWorker
from multiprocess_framework.modules.process_module.managers import observability_wiring
from Services.journal import current_journal, journal as journal_module, make_journal_sink
from Services.journal.memory_storage import MemoryStorage
from Services.journal.wiring import NullJournal, reset_current_journal, status_report

_BLOCKING_FACTORY = f"{__name__}:make_blocking"
_GARBAGE = b"this is not a sqlite database " * 200


@pytest.fixture(autouse=True)
def _fresh_current_journal(tmp_path, monkeypatch):
    """Сброс журнала процесса до и после; пустой cwd — ``data/`` репозитория не достать."""
    monkeypatch.chdir(tmp_path)
    reset_current_journal()
    yield
    reset_current_journal()


def _bounded(fn, timeout: float = 15.0):
    """Вызов в daemon-потоке с дедлайном: зависание — красный тест, а не вечный прогон."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


# -- стенд Р6: хранилище-обёртка, чья запись ждёт Event --------------------------


class _BlockingStorage:
    """Обёртка ``MemoryStorage``: ``write_batch`` ждёт ``release`` и пишет в своё."""

    def __init__(self, *, close_inner: bool) -> None:
        self._inner = MemoryStorage()
        self._close_inner = close_inner
        self.entered = threading.Event()
        self.release = threading.Event()
        self.sizes: list[int] = []

    def write_batch(self, records: list[dict]) -> int:
        self.sizes.append(len(records))
        self.entered.set()
        self.release.wait(30.0)
        return self._inner.write_batch(records)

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
        if self._close_inner:  # контрольное плечо: после close запись в MemoryStorage бросает
            self._inner.close()


_BUILT: list[_BlockingStorage] = []


def make_blocking(config: dict) -> _BlockingStorage:
    storage = _BlockingStorage(close_inner=bool(config.get("close_inner")))
    _BUILT.append(storage)
    return storage


def _verdict(journal) -> dict:
    """Счётчики журнала ``verdict`` из ``stats()`` — только поля, названные в Р6."""
    row = _bounded(journal.stats)["journals"]["verdict"]
    return {key: row.get(key) for key in ("accepted", "written", "lost_sink", "inflight_on_close")}


def _wait_for(journal, expected: dict, timeout: float = 5.0) -> dict:
    """Ждать, пока поздний ответ хранилища дойдёт до счётчиков; вернуть последнее прочитанное."""
    deadline = time.monotonic() + timeout
    seen = _verdict(journal)
    while seen != expected and time.monotonic() < deadline:
        time.sleep(0.02)
        seen = _verdict(journal)
    return seen


def _stuck_journal(*, close_inner: bool):
    """Журнал с 50 queued-записями, которые хранилище держит; вернуть (журнал, хранилище)."""
    journal = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": _BLOCKING_FACTORY, "config": {"close_inner": close_inner}}},
            "journals": {"verdict": {"delivery": "queued", "queue": 1000}},
        }
    )
    storage = _BUILT[-1]
    journal.bind_process("p1")
    for _ in range(50):
        assert journal.record("verdict", "x") > 0
    _bounded(lambda: journal.flush(0))
    assert storage.entered.wait(5.0), "хранилище не вошло в write_batch за 5 с"
    assert storage.sizes == [50], "стенд: ждали одну пачку в 50 записей"
    return journal, storage


def test_close_deadline_counts_in_flight_separately(monkeypatch):
    """Р6: close по сроку при держащем хранилище — «в полёте», не «потеряно»; поздний ответ переносит записи."""
    # Такт дренажа 5 с вместо 0,1 с: будит только flush(0), пачка из 50 не делится от случайного такта.
    monkeypatch.setattr(journal_module, "BatchDrainWorker", functools.partial(BatchDrainWorker, flush_interval_sec=5.0))

    journal, storage = _stuck_journal(close_inner=False)
    try:
        outcome = _bounded(lambda: journal.close(2.0))

        assert outcome == {"written": 0, "lost": 0, "pending": 50}
        assert _verdict(journal) == {"accepted": 50, "written": 0, "lost_sink": 0, "inflight_on_close": 50}
        assert journal.dropped == 0
        assert _bounded(status_report)["summary"] == "не пишет: журнал процесса «p1» закрыт; в полёте на закрытии 50"

        storage.release.set()
        late = {"accepted": 50, "written": 50, "lost_sink": 0, "inflight_on_close": 0}
        assert _wait_for(journal, late) == late
    finally:
        storage.release.set()

    # Контроль: close обёртки закрывает MemoryStorage — поздний ответ это отказ, записи уходят в lost_sink.
    reset_current_journal()
    journal, storage = _stuck_journal(close_inner=True)
    try:
        _bounded(lambda: journal.close(2.0))
        storage.release.set()
        failed = {"accepted": 50, "written": 0, "lost_sink": 50, "inflight_on_close": 0}
        assert _wait_for(journal, failed) == failed
    finally:
        storage.release.set()


# -- стенд Р7: процесс с объявленной, но не собранной плоскостью -------------------


class _WiringSvc:
    """Дублёр процесса для сшивки (копия стенда ``test_journal_seam.py`` с конфигом «Несобранное хранилище»)."""

    def __init__(self, db_path) -> None:
        self.name = "camera_proc"
        self.warnings: list[str] = []
        self._data = {
            "observability_app": {
                "documents": {
                    "factory": "Services.journal.wiring:make_journal_sink",
                    "config": {
                        "default_storage": "main",
                        "storages": {
                            "main": {
                                "factory": "Services.documents.wiring:make_journal_storage",
                                "config": {"db_path": str(db_path)},
                            }
                        },
                        "journals": {"verdict": {"delivery": "sync"}},
                    },
                }
            }
        }

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        self.warnings.append(str(message))

    def _log_info(self, message: str, **kwargs: Any) -> None:
        return None


def _documents(svc) -> dict:
    return _bounded(lambda: observability_wiring.document_plane_report(svc))["documents"]


def _write_verdicts(count: int) -> list[int]:
    return _bounded(lambda: [current_journal().record("verdict", "x") for _ in range(count)])


def test_null_journal_writes_reach_plane_and_status(tmp_path):
    """Р7: записи в несобранный журнал видны в отчёте плоскости и в ``status_report()``."""
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(_GARBAGE)
    broken = _WiringSvc(garbage)
    healthy = _WiringSvc(tmp_path / "good.db")
    try:
        assert _bounded(lambda: observability_wiring.wire_document_sink(broken)) is None

        _write_verdicts(5)

        assert _documents(broken)["without_sink"] == 5
        assert _documents(broken)["sink_error"]["class"] == "DatabaseError"
        report = _bounded(status_report)
        assert report["lost"] == 5
        assert report["summary"] == "не пишет: журнал процесса не сшит, потеряно 5"

        # Записи ДО сшивки второго процесса: после сброса считаются заново и остаются видны после сшивки.
        reset_current_journal()
        _write_verdicts(5)
        assert _bounded(lambda: observability_wiring.wire_document_sink(healthy)) is not None

        assert _bounded(status_report)["lost"] == 5
        assert _documents(healthy)["without_sink"] == 5

        assert all(written > 0 for written in _write_verdicts(5)), "стенд: записи после сшивки не приняты журналом"

        assert _bounded(status_report)["lost"] == 5
        assert _documents(healthy)["without_sink"] == 5
    finally:
        _bounded(lambda: observability_wiring.unwire_document_sink(healthy))
        _bounded(lambda: observability_wiring.unwire_document_sink(broken))


def test_reset_current_journal_zeroes_null_count():
    """Р8: сброс обнуляет счёт несшитого журнала; свой ``NullJournal()`` без ``on_drop`` в статус не идёт."""
    for _ in range(2):
        current_journal().record("a", "e")
    assert _bounded(status_report)["lost"] == 2

    reset_current_journal()

    report = _bounded(status_report)
    assert report["lost"] == 0
    assert report["summary"] == "не пишет: журнал процесса не сшит"

    own = NullJournal()
    for _ in range(3):
        own.record("a", "e")
    assert own.dropped == 3
    assert _bounded(status_report)["lost"] == 0


def test_undeclared_rejections_in_status_lost():
    """Р9: отказы необъявленному имени входят в ``lost`` статуса, но не в ``Journal.dropped``."""
    journal = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "undeclared": "reject",
            "journals": {"verdict": {"delivery": "sync"}},
        }
    )
    try:
        journal.bind_process("p1")
        for _ in range(2):
            journal.record("verdict", "x")
        for _ in range(3):
            journal.record("verdcit", "x")

        assert journal.stats()["undeclared_rejected"] == 3
        assert journal.dropped == 0
        report = _bounded(status_report)
        assert report["written"] == 2
        assert report["lost"] == 3
        assert report["summary"] == "пишет: процесс «p1», записано 2, потеряно 3"
    finally:
        _bounded(journal.close)
