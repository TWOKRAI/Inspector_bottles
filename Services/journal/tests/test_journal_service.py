"""Приёмочные тесты сервиса журнала (задача 1.2a; contract-v1, «Дополнения поправки 46» и «47»).

Класс сервиса берётся только сканером. Прямого ``import Services.journal.service`` здесь нет:
второй импорт дал бы второй ``register``.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from multiprocess_framework.modules.service_module.interfaces import IService
from multiprocess_framework.modules.service_module.registry import ServiceRegistry
from multiprocess_framework.modules.service_module.scanner import discover
from Services.journal.wiring import current_journal, make_journal_sink, reset_current_journal

_CONFIG = {
    "default_storage": "m",
    "storages": {"m": {"factory": "Services.journal.memory_storage:make"}},
    "journals": {"a": {"delivery": "sync"}, "b": {"enabled": False}},
}


def _deadline(fn, timeout: float = 5.0):
    """Вызов в daemon-потоке со сроком: зависший вызов — красный тест, а не вставший прогон."""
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
def wire():
    """Сшить журнал процесса ``p1``; после теста закрыть."""
    made: list = []

    def _wire():
        journal = make_journal_sink(_CONFIG)
        made.append(journal)
        journal.bind_process("p1")
        return journal

    yield _wire
    for journal in made:
        _deadline(journal.close)


@pytest.fixture(autouse=True)
def _no_current_journal():
    reset_current_journal()
    yield
    reset_current_journal()


@contextmanager
def _scanned_entry():
    """Запись реестра ``journal``, полученная сканером; прежняя запись возвращается на место."""
    registry = ServiceRegistry()
    old = registry.get("journal")
    registry.unregister("journal")
    try:
        result = discover(Path(__file__).resolve().parents[1])
        assert result.failed == []
        assert result.loaded == ["service.py"]
        entry = registry.get("journal")
        assert entry is not None
        yield entry
    finally:
        registry.unregister("journal")
        if old is not None:
            registry.register(old)


def _status(service) -> dict:
    return _deadline(service.get_status)


def _write_three(journal) -> None:
    for name in ("a", "b", "zzz"):
        _deadline(lambda name=name: journal.record(name, "e"))


def test_registered_by_scanner():
    with _scanned_entry() as entry:
        assert entry.cls.__name__ == "JournalService"
        assert entry.meta == {"status_probe": "Services.journal.wiring:status_report"}


def test_satisfies_iservice():
    with _scanned_entry() as entry:
        assert isinstance(entry.cls(), IService) is True
        assert entry.cls.name == "journal"


def test_status_not_wired():
    with _scanned_entry() as entry:
        status = _status(entry.cls())

        assert status == {
            "name": "journal",
            "writing": False,
            "process": "",
            "boot": "",
            "config_rev": "",
            "journals": 0,
            "written": 0,
            "lost": 0,
            "summary": "не пишет: журнал процесса не сшит",
        }
        assert status["writing"] is False  # равенство словарей приняло бы и 0


def test_status_writing(wire):
    with _scanned_entry() as entry:
        journal = wire()
        service = entry.cls()
        before = _status(service)
        assert before["written"] == 0
        assert before["summary"] == "пишет: процесс «p1», записано 0, потеряно 0"

        _write_three(journal)
        stats = journal.stats()
        assert stats["boot"] != ""
        assert stats["config_rev"] != ""
        expected = {
            "name": "journal",
            "writing": True,
            "process": "p1",
            "boot": stats["boot"],
            "config_rev": stats["config_rev"],
            "journals": 2,  # объявлены a и b (b выключен); zzz записан, но не объявлен
            "written": 2,
            "lost": 0,
            "summary": "пишет: процесс «p1», записано 2, потеряно 0",
        }
        status = _status(service)
        assert status == expected
        assert status["writing"] is True

        # запись без имени журнала — отказ, он входит в journal.dropped (bad_records)
        assert _deadline(lambda: journal.append({})) is False
        assert _status(service) == {
            **expected,
            "lost": 1,
            "summary": "пишет: процесс «p1», записано 2, потеряно 1",
        }


def test_status_closed(wire):
    with _scanned_entry() as entry:
        journal = wire()
        service = entry.cls()
        _write_three(journal)
        stats = journal.stats()
        assert _status(service)["writing"] is True  # кэша нет: после close ответ обязан смениться

        _deadline(journal.close)
        expected = {
            "name": "journal",
            "writing": False,
            "process": "p1",
            "boot": stats["boot"],
            "config_rev": stats["config_rev"],
            "journals": 2,
            "written": 2,
            "lost": 0,
            "summary": "не пишет: журнал процесса «p1» закрыт",
        }
        status = _status(service)
        assert status == expected
        assert status["writing"] is False

        # start/stop всегда True и на ответ не влияют
        assert _deadline(lambda: service.start({})) is True
        assert _status(service) == expected
        assert _deadline(service.stop) is True
        assert _status(service) == expected

        # отказ записи после close виден в lost
        assert _deadline(lambda: journal.record("a", "e")) == 0
        assert _status(service)["lost"] == 1


def test_stop_keeps_writing(wire):
    with _scanned_entry() as entry:
        journal = wire()
        service = entry.cls()
        assert _deadline(lambda: service.start({})) is True

        assert _deadline(service.stop) is True

        assert _deadline(lambda: journal.record("a", "e")) > 0
        assert _status(service)["writing"] is True


def test_start_without_journal():
    with _scanned_entry() as entry:
        service = entry.cls()

        assert _deadline(lambda: service.start({})) is True

        assert _status(service)["writing"] is False
        assert current_journal().record("a", "e") == 0  # start журнал не построил
        assert _deadline(service.stop) is True


def test_status_empty_stats(wire, monkeypatch):
    """``stats()`` вернул ``{}`` (поправка 47): счётчики 0, имени процесса в строке нет, исключения нет."""
    with _scanned_entry() as entry:
        journal = wire()
        service = entry.cls()
        assert _deadline(lambda: journal.record("a", "e")) > 0  # настоящий счётчик не нулевой
        monkeypatch.setattr(journal, "stats", lambda: {})
        zeros = {
            "name": "journal",
            "process": "",
            "boot": "",
            "config_rev": "",
            "journals": 0,
            "written": 0,
            "lost": 0,
        }

        assert _status(service) == {**zeros, "writing": True, "summary": "пишет: счётчики недоступны"}

        _deadline(journal.close)
        assert _status(service) == {**zeros, "writing": False, "summary": "не пишет: журнал процесса закрыт"}
