"""Отказы команд в журнале: тело наблюдателя ``IJournal.command_observer``.

Purpose: ``Journal.command_observer(phase, ctx)`` зовёт ``observe(journal, phase, ctx)``. Запись отказа
команды (фаза ``refused``, журнал из ``tag``) — задача 1.3c плана
``plans/2026-11-27_journal-unified-service``; до неё тело пустое.
Stability: lite — сигнатура ``observe`` закреплена контрактом (поправка 13), тело меняет 1.3c.
"""

from __future__ import annotations

from typing import Any

__all__ = ["observe"]


def observe(journal: Any, phase: str, ctx: dict, /) -> None:
    """Обработать фазу команды для журнала процесса.

    Args:
        journal: журнал процесса (``IJournal``), которому пришла фаза.
        phase: фаза команды (``refused``, ``received``, ``finished``).
        ctx: dict наблюдателя команд (contract-v1, «Наблюдатель команд»).

    Returns:
        ``None``. До задачи 1.3c ничего не делает.
    """
    return None
