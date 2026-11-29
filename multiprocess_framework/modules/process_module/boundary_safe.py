"""Приведение значения к виду, пригодному для отправки через IPC («Dict at Boundary»).

Листовой модуль: ничего из ``process_module`` не импортирует, поэтому его берут и
команды, и проводка наблюдаемости без цикла импорта между ними.
"""

from __future__ import annotations

from typing import Any

#: Что разрешено уехать через IPC как есть. Всё остальное — в ``repr``.
_BOUNDARY_SCALARS = (str, int, float, bool, type(None))

#: Насколько глубоко разбирать вложенность записи. Глубже — ``repr``: лог-запись
#: не дерево, а плоский словарь с одним уровнем ``extra``, и неограниченная
#: рекурсия по чужим данным дороже пользы.
_BOUNDARY_MAX_DEPTH = 4


def _boundary_safe(value: Any, depth: int = 0, max_depth: int = _BOUNDARY_MAX_DEPTH) -> Any:
    """Привести значение к сериализуемому виду перед отправкой через IPC.

    Находка ревью 2.9, воспроизведена: ``logger.sink.tail`` отдавал сырой
    ``extra`` записи, и ОДНА запись с несериализуемым объектом
    (``logger.info(..., lock=threading.Lock())``) роняла pickle всего ответа —
    ``TypeError: cannot pickle '_thread.lock' object``. Оператор при этом видел
    отказ транспорта, далеко от причины, и терял весь хвост, а не одно поле.

    Публичный API логирования принимать объекты в ``extra`` не запрещает, и
    запрещать поздно — значит чинить на границе, где правило и живёт («Dict at
    Boundary»). Незнакомое значение заменяется на ``repr``: для разбора инцидента
    строка полезнее отсутствующего ответа.
    """
    if isinstance(value, _BOUNDARY_SCALARS):
        return value
    if depth >= max_depth:
        return repr(value)
    if isinstance(value, dict):
        return {str(key): _boundary_safe(item, depth + 1, max_depth) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_boundary_safe(item, depth + 1, max_depth) for item in value]
    return repr(value)
