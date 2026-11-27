"""Хранилище журнала в памяти ``MemoryStorage`` — реализация ``IJournalStorage``.

Заглушка стадии INTERFACE задачи 1.1: имена и сигнатуры настоящие, поведение — в GREEN.
Строка фабрики для конфига: ``Services.journal.memory_storage:make``.
Объём 1.1 и способности — ``contract-v1.md``, раздел «Хранилище в памяти».
"""

from __future__ import annotations

from typing import Any


class MemoryStorage:
    """Хранилище в памяти своего процесса; контракт — ``IJournalStorage``.

    ``epoch`` — uuid экземпляра; ``pos`` — сквозной счётчик, уборка его не сбрасывает.
    """

    def __init__(self) -> None:
        raise NotImplementedError("MemoryStorage: задача 1.1, стадия GREEN")

    def write_batch(self, records: list[dict]) -> int:
        raise NotImplementedError("MemoryStorage.write_batch: задача 1.1, стадия GREEN")

    def read(self, q: dict) -> dict:
        raise NotImplementedError("MemoryStorage.read: задача 1.1, стадия GREEN")

    def capabilities(self) -> dict:
        raise NotImplementedError("MemoryStorage.capabilities: задача 1.1, стадия GREEN")

    def purge(
        self,
        journal: str,
        *,
        older_than_ts: float | None = None,
        keep_last: int | None = None,
    ) -> int:
        raise NotImplementedError("MemoryStorage.purge: задача 1.1, стадия GREEN")

    def close(self) -> None:
        raise NotImplementedError("MemoryStorage.close: задача 1.1, стадия GREEN")


def make(config: dict[str, Any]) -> MemoryStorage:
    """Фабрика хранилища: ``storages.<имя> = {"factory": "...memory_storage:make", "config": {...}}``."""
    raise NotImplementedError("memory_storage.make: задача 1.1, стадия GREEN")
