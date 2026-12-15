"""devices_sync — извлечение и инжект устройств рецепта в процесс devices.

Р11 плана device-hub: секция ``devices:`` в рецепте — top-level (sibling ``blueprint:``).
``unwrap_recipe`` выбрасывает её, поэтому извлечение обязано идти от raw-yaml ДО unwrap.

Два пути доставки:
  (a) Boot: ``extract_recipe_devices(raw)`` -> inject в конфиг плагина device_hub
      merged-топологии (``inject_recipe_devices``).
  (b) Смена в паузе: GUI передаёт полный рецепт PM. После успешной топологии
      PM согласует ``device_sync_set`` с хабом и подтверждает применённую ревизию.

Refs: plans/device-hub.md Фаза 3, Р11
"""

from __future__ import annotations

import copy

from multiprocess_framework.modules.logger_module import get_std_logger
from typing import Any

logger = get_std_logger(__name__)


def extract_recipe_devices(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Извлечь top-level ``devices:`` из raw-yaml рецепта ДО unwrap.

    Валидация: элемент — dict с обязательными полями ``id`` и ``kind``.
    Битые записи — пропуск с warning.

    Args:
        raw: raw-dict рецепта (из yaml.safe_load, до unwrap_recipe).

    Returns:
        Список валидных device-dict'ов (может быть пуст).
    """
    devices_raw = raw.get("devices")
    if devices_raw is None:
        return []
    if not isinstance(devices_raw, list):
        # Голос, а не тихий возврат: у битых ЭЛЕМЕНТОВ списка warning есть, а у
        # битой самой секции не было — правдоподобная опечатка автора рецепта
        # (`devices:` мапой вместо списка) означала «устройства просто не
        # приехали», и в логе не оставалось ни строки. Найдено ревью S-25.
        logger.warning(
            "devices_sync: секция devices рецепта — %s, а не список; устройства не извлечены",
            type(devices_raw).__name__,
        )
        return []

    result: list[dict[str, Any]] = []
    for i, entry in enumerate(devices_raw):
        if not isinstance(entry, dict):
            logger.warning("devices_sync: devices[%d] не является dict — пропущен", i)
            continue
        if "id" not in entry or "kind" not in entry:
            logger.warning("devices_sync: devices[%d] без id/kind — пропущен: %s", i, entry)
            continue
        result.append(entry)

    return result


def inject_recipe_devices(
    merged_topology: dict[str, Any],
    recipe_devices: list[dict[str, Any]],
    recipe_name: str = "",
    *,
    device_kinds=None,
) -> dict[str, Any]:
    """Инжектировать recipe_devices в конфиг плагина device_hub merged-топологии.

    Ищет процесс ``devices`` -> плагин ``device_hub`` -> добавляет в его конфиг
    ``recipe_devices: [...]`` и ``recipe_origin: "recipe:<name>"``.

    Мутирует копию merged_topology (НЕ оригинал).

    Args:
        merged_topology: merged-топология (после merge_topologies).
        recipe_devices:  список device-dict'ов из extract_recipe_devices.
        recipe_name:     имя рецепта (для origin).

    Returns:
        Обновлённая merged-топология с recipe_devices в конфиге device_hub.
    """
    if not recipe_devices:
        return merged_topology

    result = copy.deepcopy(merged_topology)
    processes = result.get("processes", [])
    routes = _resolve_operation_routes({"devices": recipe_devices}, result, device_kinds)
    for layout, sender, binding in routes:
        for plugin in (layout, sender):
            plugin.setdefault("config", {}).update(device_id=binding["subject"], operation_route=dict(binding))

    for proc in processes:
        for plugin_cfg in proc.get("plugins", []):
            pname = plugin_cfg.get("plugin_name", "")
            if pname == "device_hub":
                plugin_cfg["recipe_devices"] = recipe_devices
                if routes:
                    plugin_cfg.setdefault("config", {})["operation_routes"] = [binding for _, _, binding in routes]
                if recipe_name:
                    plugin_cfg["recipe_origin"] = f"recipe:{recipe_name}"
                logger.info(
                    "devices_sync: injected %d recipe_devices в device_hub (recipe=%s)",
                    len(recipe_devices),
                    recipe_name,
                )
                return result

    logger.warning("devices_sync: процесс devices / плагин device_hub не найден в merged-топологии")
    return result


def validate_operation_routes(
    raw: dict[str, Any], effective: dict[str, Any] | None = None, *, device_kinds=None
) -> None:
    _resolve_operation_routes(raw, effective, device_kinds)


def _resolve_operation_routes(raw, effective, device_kinds) -> list[tuple[dict, dict, dict]]:
    """Проверка полного рецепта до применения. Профиль выбирается связью производителя и получателя."""
    from .save import RecipeValidationError

    def reject(message: str, path="devices") -> None:
        raise RecipeValidationError([f"{path}: {message}"], path=path)

    topology = effective if effective is not None else raw.get("blueprint", raw)
    if not isinstance(topology, dict):
        return []
    processes = topology.get("processes") or []
    plugins = [
        (proc, plugin)
        for proc in processes
        if isinstance(proc, dict)
        for plugin in (proc.get("plugins") or [])
        if isinstance(plugin, dict)
    ]
    producers = [(proc, pl) for proc, pl in plugins if pl.get("plugin_name") == "word_layout"]
    receivers = [(proc, pl) for proc, pl in plugins if pl.get("plugin_name") == "robot_io"]
    if not producers:
        return []
    hubs = [(proc, pl) for proc, pl in plugins if pl.get("plugin_name") == "device_hub"]
    # При горячей активации используется сам рецепт, без дополнений из фундамента.
    if len(hubs) != 1:
        reject("нужен один получатель device_hub")
    hub_process, hub = hubs[0]
    for _, participant in [*producers, *receivers, *hubs]:
        _check_route_readiness(participant, reject)
    nested = hub.get("config", {})
    if not isinstance(nested, dict):
        reject("device_hub.config должен быть словарём")
    for field in ("recipe_devices", "recipe_origin"):
        if field in nested or field in hub:
            reject(f"device_hub.{field} задаётся только при сборке рецепта")

    entries = raw.get("devices")
    if not isinstance(entries, list):
        reject("нет списка устройств")
    by_id = {}
    for index, entry in enumerate(entries):
        key = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(key, str) or not key or key.strip() != key or key in by_id:
            reject(f"некорректный или повторный id {key!r}", f"devices[{index}].id")
        by_id[key] = index, entry

    from Services.device_hub.kinds import DEFAULT_KINDS, validate_operation_bindings

    kinds = DEFAULT_KINDS if device_kinds is None else device_kinds
    routes = []
    for proc, layout in producers:
        local = [pl for p, pl in receivers if p is proc]
        if len(local) != 1:
            reject("неоднозначная связь word_layout и robot_io")
        sender = local[0]
        if proc["plugins"].index(layout) >= proc["plugins"].index(sender):
            reject("word_layout должен предшествовать robot_io")
        binding = _layout_route(proc, layout, sender, hub_process, by_id, kinds, reject)
        routes.append((layout, sender, binding))
    try:
        validate_operation_bindings(binding for _, _, binding in routes)
    except ValueError as exc:
        reject(str(exc))
    return routes


def _check_route_readiness(plugin, reject):
    """Отказ участника линии должен немедленно поступать в монитор PM."""
    from multiprocess_framework.modules.process_module.health.readiness_policy import parse_policy
    from multiprocess_framework.modules.process_module.health.schema import READINESS_BLOCKING_SEVERITIES

    for config in (plugin, plugin.get("config")):
        if not isinstance(config, dict) or "readiness" not in config:
            continue
        policy = parse_policy(config["readiness"])
        if (
            isinstance(policy, str)
            or policy.hold_s
            or any(
                (before == "failure" and after != "failure")
                or (before in READINESS_BLOCKING_SEVERITIES and after not in READINESS_BLOCKING_SEVERITIES)
                for before, after in policy.remap
            )
        ):
            reject(f"{plugin['plugin_name']}.readiness: запрещено отложить или смягчить отказ участника линии")


def _layout_endpoints(layout, sender, reject):
    def settings(plugin):
        nested = plugin.get("config", {})
        if not isinstance(nested, dict):
            reject(f"{plugin['plugin_name']}.config должен быть словарём")
        return {**plugin, **nested}

    config = settings(sender)
    owner = settings(layout)
    target = config.get("device_id")
    if not isinstance(target, str) or not target or target.strip() != target or any(c in target for c in ".*"):
        reject("нет однозначного device_id")
    if owner.get("device_id", target) != target:
        reject(f"word_layout.config.device_id не совпадает с robot_io.config.device_id ({target!r})")
    # Служебный порт фронта возврата закреплён за обоими плагинами.
    ports = {"return_intent"}
    for output, source, default in (
        ("job_key", "job_source", "robot_job"),
        ("return_jobs_key", "return_jobs_source", "robot_return_jobs"),
    ):
        port = owner.get(output, default)
        if type(port) is not str or not port.strip() or port in ports or port != config.get(source, default):
            reject(f"word_layout.config.{output} не совпадает с robot_io.config.{source}")
        ports.add(port)
    return target, config.get("target_process", "devices")


def _layout_route(proc, layout, sender, hub_process, by_id, kinds, reject):
    """Проверить поля и команды конкретного прикладного маршрута раскладки."""
    from multiprocess_framework.modules.process_module.health.actions import check_action
    from Services.device_hub.kinds import command_sources
    from Services.device_hub.operation_models import EnqueueJob, ReturnJob
    from Services.device_hub.spi import command_table

    target, address = _layout_endpoints(layout, sender, reject)
    process = proc.get("process_name")
    if not isinstance(process, str) or not process or any(c in process for c in ".*"):
        reject("нет однозначного адреса процесса word_layout")
    if type(address) is not str or not address.strip() or hub_process.get("process_name") != address:
        reject("не совпадает адрес процесса device_hub")
    if target not in by_id:
        reject(f"нет устройства {target!r}")

    index, entry = by_id[target]
    protocol = entry.get("protocol")
    kind = next((k for k in kinds if k.kind == entry.get("kind")), None)
    if kind is None:
        reject(f"{target}: неизвестный вид", f"devices[{index}].kind")
    profile = f"devices[{index}].protocol"
    if not isinstance(protocol, str) or protocol not in kind.drivers:
        reject(f"{target}: нет явного профиля {protocol!r}", profile)
    driver = kind.driver_class(protocol)
    specs = {spec.name: spec for spec in driver.OP_SPECS}
    for op, model in (("enqueue_job", EnqueueJob), ("return_job", ReturnJob)):
        if (
            op not in driver.ASYNC_OPS
            or op not in specs
            or specs[op].result_key != "job_id"
            or specs[op].argument_type() is not model
            or kind.prefix != "robot"
        ):
            reject(f"{target}: нет контракта результата {op}", profile)
    if "stop" not in specs or not specs["stop"].preempts:
        reject(f"{target}: нет команды остановки с вытеснением")
    prefix = f"processes.{process}.state"
    try:
        commands = command_table(command_sources([kind]))
        for op in ("enqueue_job", "return_job"):
            errors = check_action({"command": f"{kind.prefix}_{op}", "args": {"device_id": target}}, commands)
            if errors:
                raise ValueError(", ".join(errors))
        return kind.operation_route(
            target,
            protocol,
            sender=process,
            owner=f"{prefix}.word_layout.owner",
            transfer=f"{prefix}.robot_io.job_outcomes",
        )
    except ValueError as exc:
        reject(str(exc))
