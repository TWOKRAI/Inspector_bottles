"""Purpose: Изолированная копия значений дерева и окон. Для обычных данных IPC копируются только контейнеры."""

__all__ = ["copy_value"]

from copy import deepcopy
from typing import Any

_SCALARS = frozenset((type(None), bool, int, float, str, bytes))


def copy_value(value: Any, memo: dict | None = None) -> Any:
    """Сохранить общие ссылки и циклы. Для подклассов и объектов с собственным протоколом работает deepcopy."""
    kind = type(value)
    if kind in _SCALARS:
        return value
    if memo is None:
        memo = {}
    identity = id(value)
    if identity in memo:
        return memo[identity]
    if kind is list:
        items = value.copy()
        memo[identity] = items
        for i, item in enumerate(items):
            if type(item) not in _SCALARS:
                items[i] = copy_value(item, memo)
        return items
    if kind is dict and all(type(k) in _SCALARS for k in value):
        fields = value.copy()
        memo[identity] = fields
        for key, item in fields.items():
            if type(item) not in _SCALARS:
                fields[key] = copy_value(item, memo)
        return fields
    return deepcopy(value, memo)
