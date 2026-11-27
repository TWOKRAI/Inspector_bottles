"""Сшивка журнала: фабрика шва, доступ к журналу процесса, ``NullJournal`` (design.md Д5, Д6).

Заглушка стадии INTERFACE задачи 1.1: имена и сигнатуры настоящие, поведение — в GREEN.
Строка фабрики шва ``observability.documents.factory``:
``Services.journal.wiring:make_journal_sink``.

Статического импорта ``Services.documents`` и ``Services.sql`` здесь нет: хранилища
разрешаются строкой фабрики (``resolve_factory`` фреймворка).
"""

from __future__ import annotations

from typing import Any

from .interfaces import IJournal
from .journal import Journal


def make_journal_sink(config: dict[str, Any]) -> Journal:
    """Фабрика шва: собрать журнал процесса из конфига формы Д6.

    Бросает ``ValueError`` только если ``storages`` пуст или ``default_storage`` не из
    него; исключение фабрики default-хранилища тоже выходит наружу (contract-v1.md).
    """
    raise NotImplementedError("make_journal_sink: задача 1.1, стадия GREEN")


def journal_of(services: Any) -> IJournal:
    """Журнал из services процесса: атрибут ``document_sink``.

    Нет атрибута или у объекта нет ``record`` и ``read`` → ``NullJournal``.
    """
    raise NotImplementedError("journal_of: задача 1.1, стадия GREEN")


def current_journal() -> IJournal:
    """Журнал своего процесса (его ставит ``bind_process``); до привязки — ``NullJournal``."""
    raise NotImplementedError("current_journal: задача 1.1, стадия GREEN")


def reset_current_journal() -> None:
    """Сбросить журнал процесса (для тестов): дальше ``current_journal()`` → ``NullJournal``."""
    raise NotImplementedError("reset_current_journal: задача 1.1, стадия GREEN")


class NullJournal:
    """Журнал «не сшит»: ничего не пишет, считает отказы в ``dropped``.

    Контракт методов — ``IJournal``; литералы возвратов — contract-v1.md.
    """

    def __init__(self) -> None:
        raise NotImplementedError("NullJournal: задача 1.1, стадия GREEN")

    @property
    def dropped(self) -> int:
        raise NotImplementedError("NullJournal.dropped: задача 1.1, стадия GREEN")

    def append(self, record: dict) -> bool:
        raise NotImplementedError("NullJournal.append: задача 1.1, стадия GREEN")

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        raise NotImplementedError("NullJournal.record: задача 1.1, стадия GREEN")

    def append_records(self, records: list[dict]) -> int:
        raise NotImplementedError("NullJournal.append_records: задача 1.1, стадия GREEN")

    def read(self, q: dict) -> dict:
        raise NotImplementedError("NullJournal.read: задача 1.1, стадия GREEN")

    def capabilities(self, journal: str) -> dict:
        raise NotImplementedError("NullJournal.capabilities: задача 1.1, стадия GREEN")

    def passport(self, journal: str) -> dict:
        raise NotImplementedError("NullJournal.passport: задача 1.1, стадия GREEN")

    def purge_expired(self, now: float | None = None) -> int:
        raise NotImplementedError("NullJournal.purge_expired: задача 1.1, стадия GREEN")

    def flush(self, timeout: float = 2.0) -> dict:
        raise NotImplementedError("NullJournal.flush: задача 1.1, стадия GREEN")

    def close(self, timeout: float = 2.0) -> dict:
        raise NotImplementedError("NullJournal.close: задача 1.1, стадия GREEN")

    def bind_process(self, name: str) -> None:
        raise NotImplementedError("NullJournal.bind_process: задача 1.1, стадия GREEN")

    def stats(self) -> dict:
        raise NotImplementedError("NullJournal.stats: задача 1.1, стадия GREEN")
