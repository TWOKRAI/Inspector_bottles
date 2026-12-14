"""Общий словарь связи LK1. На границу процесса передаётся строка ``state.value``.

Purpose:
    Определить значения связи и единое правило для неизвестного показания.

Public API:
    - LinkState — состояние связи
    - translate_link_state — перевод по словарю владельца источника

Stability: lite
"""

from collections.abc import Mapping
from enum import StrEnum

__all__ = ["LinkState", "translate_link_state"]


class LinkState(StrEnum):
    """Факт связи, независимый от желания подключиться и допуска к работе."""

    DOWN = "down"
    CONNECTING = "connecting"
    UP = "up"
    ERROR = "error"
    FAILED = "failed"
    DISCONNECTING = "disconnecting"


def translate_link_state(value: object, mapping: Mapping[str, LinkState]) -> LinkState:
    """Вернуть состояние из таблицы источника. Негодное или неизвестное показание даёт ERROR."""
    if type(value) is not str:
        return LinkState.ERROR
    return mapping.get(value, LinkState.ERROR)
