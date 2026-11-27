"""Журнал процесса ``Journal`` — реализация ``IJournal`` (design.md Д3, Д4, Д8).

Заглушка стадии INTERFACE задачи 1.1: имена и сигнатуры настоящие, поведение — в GREEN.
Собирается фабрикой ``Services.journal.wiring.make_journal_sink``.
"""

from __future__ import annotations

from typing import Any

from .interfaces import IJournalStorage, JournalSinkConfig


class Journal:
    """Журнал процесса: доставка ``sync`` / ``queued``, чтение, уборка, статистика.

    Контракт методов — ``Services.journal.interfaces.IJournal``. Конструктор внутренний:
    объект собирает ``make_journal_sink(config)``.
    """

    def __init__(self, config: JournalSinkConfig, storages: dict[str, IJournalStorage]) -> None:
        raise NotImplementedError("Journal: задача 1.1, стадия GREEN")

    @property
    def dropped(self) -> int:
        raise NotImplementedError("Journal.dropped: задача 1.1, стадия GREEN")

    def append(self, record: dict) -> bool:
        raise NotImplementedError("Journal.append: задача 1.1, стадия GREEN")

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        raise NotImplementedError("Journal.record: задача 1.1, стадия GREEN")

    def append_records(self, records: list[dict]) -> int:
        raise NotImplementedError("Journal.append_records: задача 1.1a")

    def read(self, q: dict) -> dict:
        raise NotImplementedError("Journal.read: задача 1.1, стадия GREEN")

    def capabilities(self, journal: str) -> dict:
        raise NotImplementedError("Journal.capabilities: задача 1.1, стадия GREEN")

    def passport(self, journal: str) -> dict:
        raise NotImplementedError("Journal.passport: задача 1.1, стадия GREEN")

    def purge_expired(self, now: float | None = None) -> int:
        raise NotImplementedError("Journal.purge_expired: задача 1.1, стадия GREEN")

    def flush(self, timeout: float = 2.0) -> dict:
        raise NotImplementedError("Journal.flush: задача 1.1, стадия GREEN")

    def close(self, timeout: float = 2.0) -> dict:
        raise NotImplementedError("Journal.close: задача 1.1, стадия GREEN")

    def bind_process(self, name: str) -> None:
        raise NotImplementedError("Journal.bind_process: задача 1.1, стадия GREEN")

    def stats(self) -> dict:
        raise NotImplementedError("Journal.stats: задача 1.1, стадия GREEN")
