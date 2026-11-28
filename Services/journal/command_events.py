"""Отказы команд в журнале: тело наблюдателя ``IJournal.command_observer``.

Purpose: ``Journal.command_observer(phase, ctx)`` зовёт ``observe(journal, phase, ctx)``. Пишется только отказ
до обработчика (фаза ``refused``) в журнал из ``tag``; ``received`` и ``finished`` в 1.0 не пишутся
(contract-v1, «Отказ команды в журнале», поправка 27). Работает на потоке команды: ввод-вывод — только
``record``.
Stability: lite — сигнатура ``observe`` закреплена контрактом (поправка 13).
"""

from __future__ import annotations

from typing import Any

__all__ = ["observe"]

_SUBJECT_MAX = 256


def observe(journal: Any, phase: str, ctx: dict, /) -> None:
    """Обработать фазу команды для журнала процесса.

    Args:
        journal: журнал процесса (``IJournal``), которому пришла фаза.
        phase: фаза команды (``refused``, ``received``, ``finished``).
        ctx: dict наблюдателя команд (contract-v1, «Наблюдатель команд»).

    Returns:
        ``None``. Фаза ``refused`` с непустым ``tag`` включённого журнала даёт запись ``refuse``; пустой
        ``tag`` растит ``command_untagged``; остальное не делает ничего. Нестроковый и необъявленный
        ``tag`` разбирает ``record`` (счётчики ``bad_records`` и ``unknown_journal_writes``).
    """
    if phase != "refused":
        return None
    tag = ctx.get("tag")
    if tag is None or (isinstance(tag, str) and not tag):  # без bool() от чужого объекта
        journal._count_command_untagged()
        return None
    # Выключенный журнал: выход до сборки полей. Паспорт не получен ({}) — решает ``record``.
    if isinstance(tag, str) and not journal.passport(tag).get("enabled", True):
        return None
    data = ctx.get("data")
    subject = data.get("subject") if isinstance(data, dict) else None
    refused_by = ctx.get("refused_by")
    journal.record(
        tag,
        "refuse",
        op=ctx.get("command"),
        reason_code=refused_by,
        origin=ctx.get("sender") or "system",
        subject=subject[:_SUBJECT_MAX] if isinstance(subject, str) else "",
        data={"refused_by": refused_by},
    )
    return None
