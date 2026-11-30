"""Отказы команд в журнале: тело наблюдателя ``IJournal.command_observer`` и таблица маршрута.

Purpose: ``Journal.command_observer(phase, ctx)`` зовёт ``observe(journal, phase, ctx)``. Пишется только отказ
до обработчика (фаза ``refused``); ``received`` и ``finished`` в 1.0 не пишутся (contract-v1, «Отказ команды в
журнале», поправка 27). Журнал выбирается по порядку ``routes[command]`` → ``tag`` → ``default`` (contract-v1,
«Маршрут отказов команд», поправка 62). Таблицу разбирает ``build_routes``. Работает на потоке команды:
ввод-вывод — только ``record`` и строки лога, замка вокруг выбора нет.
Stability: lite — сигнатура ``observe`` закреплена контрактом (поправка 13).
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from multiprocess_framework.modules._fallback import FallbackLogger

__all__ = ["observe"]

_log = FallbackLogger(__name__)

_SUBJECT_MAX = 256


@dataclass(frozen=True, slots=True)
class Routes:
    """Разобранная таблица маршрута; не меняется — ``Journal`` заменяет ссылку целиком.

    ``default`` — журнал по умолчанию или ``""``; ``routes`` — команда → журнал или ``""`` («не писать»);
    ``bad`` — сколько элементов секции выброшено.
    """

    default: str
    routes: MappingProxyType[str, str]
    bad: int


def build_routes(raw: dict) -> Routes:
    """Разобрать секцию ``commands`` по строке (чистая функция, кроме строк лога).

    Args:
        raw: dict формы ``{"default": str, "routes": {команда: журнал | "" | False}}``; не меняется.

    Returns:
        ``Routes``. Битый элемент выбрасывается один: ``bad`` +1 и один WARNING только с именами типов
        ключа и значения. Нет ключа ``default`` или ``routes`` — не брак.
    """
    default = ""
    routes: dict[str, str] = {}
    bad = 0
    for key, value in list(raw.items()):
        if isinstance(key, str) and key == "default" and isinstance(value, str):
            default = str.__str__(value)
        elif isinstance(key, str) and key == "routes" and isinstance(value, dict):
            for command, target in list(value.items()):
                good_key = isinstance(command, str) and str.__len__(command) > 0
                # ``is False``, не ``== False``: 0 и 0.0 — брак (YAML ``off`` и ``no`` дают именно False)
                if good_key and (isinstance(target, str) or target is False):
                    routes[str.__str__(command)] = "" if target is False else str.__str__(target)
                else:
                    bad += 1
                    _warn_dropped("commands.routes", command, target)
        else:
            bad += 1
            _warn_dropped("commands", key, value)
    return Routes(default, MappingProxyType(routes), bad)


def _warn_dropped(where: str, key: Any, value: Any) -> None:
    """``where`` — постоянная строка кода; из настройки в лог идут только имена типов."""
    _log.warning(
        "конфиг журнала: элемент %s выброшен (ключ %s, значение %s)", where, type(key).__name__, type(value).__name__
    )


def observe(journal: Any, phase: str, ctx: dict, /) -> None:
    """Обработать фазу команды для журнала процесса.

    Args:
        journal: журнал процесса (``Journal``), которому пришла фаза.
        phase: фаза команды (``refused``, ``received``, ``finished``).
        ctx: dict наблюдателя команд (contract-v1, «Наблюдатель команд»).

    Returns:
        ``None``. Фаза ``refused``: цель — ``routes[command]``, иначе ``tag`` (не ``None`` и не ``""``),
        иначе ``default``. «Не писать» растит ``command_route_off``, отсутствие цели — ``command_untagged``,
        негодная цель — ``command_route_bad`` (следующий источник не пробуется); годная включённая цель даёт
        запись ``refuse``. Остальные фазы не делают ничего.
    """
    if phase != "refused":
        return None
    routes: Routes = journal._routes  # одно чтение на вызов: замена таблицы целиком выбор не рвёт
    command = ctx.get("command")
    target: Any = routes.routes.get(command) if isinstance(command, str) else None
    if target == "":  # маршрут «не писать»: tag и default не смотрятся (target здесь str или None)
        journal._count_command_route_off()
        return None
    if target is None:
        tag = ctx.get("tag")
        if not (tag is None or (isinstance(tag, str) and not tag)):  # без bool() от чужого объекта
            target = tag
        elif routes.default:
            target = routes.default
        else:
            journal._count_command_untagged()
            return None
    # Негодная или выключенная цель: выход до сборки полей, ``record`` не зовётся.
    name = journal._command_target(target)
    if name is None:
        return None
    data = ctx.get("data")
    subject = data.get("subject") if isinstance(data, dict) else None
    refused_by = ctx.get("refused_by")
    journal.record(
        name,
        "refuse",
        op=command,
        reason_code=refused_by,
        origin=ctx.get("sender") or "system",
        subject=subject[:_SUBJECT_MAX] if isinstance(subject, str) else "",
        data={"refused_by": refused_by},
    )
    return None
