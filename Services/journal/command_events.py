"""Отказы команд в журнале: тело наблюдателя ``IJournal.command_observer`` и таблица маршрута.

Purpose: ``Journal.command_observer(phase, ctx)`` зовёт ``observe(journal, phase, ctx)``. Пишется только отказ
до обработчика (фаза ``refused``); ``received`` и ``finished`` в 1.0 не пишутся (contract-v1, «Отказ команды в
журнале», поправка 27). Журнал выбирается по порядку ``routes[command]`` → ``tag`` → ``default`` (contract-v1,
«Маршрут отказов команд», поправка 62); защищённый прибор (1.5a, ``contract/protection.md``, «Маршрут отказов
защищённого прибора») — ``_protected_target``. Таблицу разбирает ``build_routes``. Работает на потоке команды:
ввод-вывод — только ``record`` и строки лога, замка вокруг выбора нет.
Кто и откуда (1.3g, поправки 92, 93): ``origin`` записи — вход команды (``ctx["origin"]``: ``gui``, ``backend_ctl``,
``line``…; метки нет → ``system``), ``author`` — отправитель (``ctx["sender"]``: ``author`` сообщения, иначе его
``sender``; нет → ``""``). Оба — заявление отправителя, не проверяются; режутся до 128 знаков у каждого отказа.
Ключ серии не меняется: отказы делятся по паре «вход, отправитель».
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
# Неизвестная команда (1.3f): имя и объект приходят от кого угодно — режутся короче обычного.
_UNKNOWN_MAX = 128
# Вход и отправитель (1.3g) — заявление отправителя: режутся у каждого отказа.
_WHO_MAX = 128


@dataclass(frozen=True, slots=True)
class Routes:
    """Разобранная таблица маршрута; не меняется — ``Journal`` заменяет ссылку целиком.

    ``default`` — журнал по умолчанию или ``""``; ``routes`` — команда → журнал или ``""`` («не писать»);
    ``bad`` — сколько элементов секции выброшено; ``unknown`` — журнал неизвестных команд или ``""``
    (тогда как ``default``).
    """

    default: str
    routes: MappingProxyType[str, str]
    bad: int
    unknown: str = ""


def build_routes(raw: dict) -> Routes:
    """Разобрать секцию ``commands`` по строке (чистая функция, кроме строк лога).

    Args:
        raw: dict формы ``{"default": str, "unknown": str, "routes": {команда: журнал | "" | False}}``;
            не меняется.

    Returns:
        ``Routes``. Битый элемент выбрасывается один: ``bad`` +1 и один WARNING только с именами типов
        ключа и значения. Нет ключа ``default``, ``unknown`` или ``routes`` — не брак.
    """
    default = ""
    unknown = ""
    routes: dict[str, str] = {}
    bad = 0
    for key, value in list(raw.items()):
        if isinstance(key, str) and key == "default" and isinstance(value, str):
            default = str.__str__(value)
        elif isinstance(key, str) and key == "unknown" and isinstance(value, str):
            unknown = str.__str__(value)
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
    return Routes(default, MappingProxyType(routes), bad, unknown)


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

        У каждого отказа (1.3g): ``origin`` — вход, ``ctx["origin"]``, пусто → ``"system"``; ``author`` —
        отправитель, ``ctx["sender"]``, пусто → ``""``; оба до 128 знаков.

        ``refused_by == "unknown_command"`` (1.3f): между ``routes[command]`` и ``tag`` стоит непустой
        ``commands.unknown``. Запись — ``op`` до 128 знаков, ``subject`` пустой (объект не входит в
        ключ серии); объект (до 128) и ``name_len`` имени длиннее 128 — в ``data``.

        Защищённый прибор (1.5a): цель без маршрута — имя из ``protected_floor`` журнала → действует
        ``commands_floor[command]``, иначе она; ``routes[command]`` не читается (``_protected_target``).
    """
    if phase != "refused":
        return None
    routes: Routes = journal._routes  # одно чтение на вызов: замена таблицы целиком выбор не рвёт
    command = ctx.get("command")
    refused_by = ctx.get("refused_by")
    unknown = isinstance(command, str) and refused_by == "unknown_command"
    tag = ctx.get("tag")
    target: Any = _protected_target(journal, routes, command, tag, unknown)
    if target is None:
        target = routes.routes.get(command) if isinstance(command, str) else None
    if target == "":  # маршрут «не писать»: tag и default не смотрятся (target здесь str или None)
        journal._count_command_route_off()
        return None
    if target is None:
        if unknown and routes.unknown:
            target = routes.unknown
        elif not (tag is None or (isinstance(tag, str) and not tag)):  # без bool() от чужого объекта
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
    op = command
    # 1.3g (поправки 92, 93): вход и отправитель — у всех отказов одинаково; author не бывает "system".
    origin = (ctx.get("origin") or "system")[:_WHO_MAX]
    author = (ctx.get("sender") or "")[:_WHO_MAX]
    column = subject[:_SUBJECT_MAX] if isinstance(subject, str) else ""
    extra: dict[str, Any] = {"refused_by": refused_by}
    fields = {}
    operation = ctx.get("operation")
    device_command = isinstance(tag, str) and tag == "device_command"
    if not unknown and (isinstance(operation, dict) or device_command) and isinstance(data, dict):
        operation = operation if isinstance(operation, dict) else {}
        # Имена полей берём только из регистрации. В журнал не копируем произвольные аргументы команды.
        subject_field = operation.get("order_by")
        key_field = operation.get("key") or ("job_id" if device_command else None)
        if isinstance(subject_field, str) and subject_field:
            subject = data.get(subject_field)
            column = subject[:_SUBJECT_MAX] if isinstance(subject, str) else ""
        if isinstance(key_field, str) and key_field:
            key = data.get(key_field)
            if isinstance(key, str):
                fields["job_id"] = key[:128]
        request = data.get("correlation_id")
        if isinstance(request, str) and request:
            extra["request_id"] = request[:128]
    if unknown:
        op, column = command[:_UNKNOWN_MAX], ""
        if isinstance(subject, str) and subject:
            extra["subject"] = subject[:_UNKNOWN_MAX]
        if len(command) > _UNKNOWN_MAX:
            extra["name_len"] = len(command)
    journal.record(
        name,
        "refuse",
        op=op,
        reason_code=refused_by,
        origin=origin,
        author=author,
        subject=column,
        data=extra,
        **fields,
    )
    return None


def _protected_target(journal: Any, routes: Routes, command: Any, tag: Any, unknown: bool) -> str | None:
    """Цель отказа, когда цель без маршрута — защищённый журнал (1.5a); иначе ``None`` — порядок 1.3e.

    Цель без маршрута: у неизвестной команды — непустой ``unknown``, дальше непустой ``tag``, иначе ``default``.
    Защищённой бывает только ``str`` (проверка типа раньше ``in``: нехешируемый ``tag`` бросил бы ``TypeError``).
    Действует ``commands_floor[command]``: строка — журнал, ``""`` и ``False`` — «не писать», прочее — как нет
    элемента (тогда сама цель). ``routes[command]``, отличный от действующей цели, — непрочитанный маршрут.
    """
    protected = getattr(journal, "_protected", None)
    if not protected or not isinstance(command, str):
        return None
    if unknown and routes.unknown:
        unrouted: Any = routes.unknown
    elif not (tag is None or (isinstance(tag, str) and not tag)):
        unrouted = tag
    else:
        unrouted = routes.default
    if not (isinstance(unrouted, str) and unrouted in protected):
        return None
    floor = getattr(journal, "_commands_floor", {}).get(command)
    if isinstance(floor, str):
        effective = str.__str__(floor)
    elif floor is False:
        effective = ""
    else:
        effective = str.__str__(unrouted)
    route = routes.routes.get(command)
    if route is not None and route != effective:
        journal._note_ignored_route(command, effective)
    return effective
