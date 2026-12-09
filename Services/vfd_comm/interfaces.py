"""Публичные контракты vfd_comm (Protocol, structural subtyping)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from Services.vfd_comm.core.datatypes import VFDStatus


@runtime_checkable
class VfdClientProtocol(Protocol):
    """Контракт клиента ПЧ — то, что видят плагины и UI."""

    @property
    def is_connected(self) -> bool:
        """Жив ли транспорт."""
        ...

    def run(self, freq_hz: float | None = None, reverse: bool = False) -> bool:
        """Запустить вращение."""
        ...

    def set_freq(self, freq_hz: float) -> bool:
        """Сменить частоту на ходу."""
        ...

    def stop(self, lock_timeout_s: float | None = None) -> bool:
        """Остановить. ``lock_timeout_s`` — срок ожидания замка транспорта (F1b); ``None`` — ждать как раньше.

        Pre: ``lock_timeout_s`` — ``None`` или срок в секундах.
        Post: ``True`` — команда стопа записана; ``False`` — запись не удалась; замок не взят за срок —
        ``ModbusBusyError``, кадров не было.
        """
        ...

    def reset_fault(self) -> bool:
        """Сбросить аварию."""
        ...

    def read_status(self) -> VFDStatus:
        """Прочитать статус как есть."""
        ...

    def poll(self) -> VFDStatus:
        """Пульс-опрос (мост): обновить зеркало и прочитать."""
        ...
