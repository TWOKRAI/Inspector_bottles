"""Purpose: Проверить непротиворечивость ответов участников смены и поколений процессов."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["HotTopology", "hub_plugin_entry", "generations", "verify_hub", "confirmed"]


@dataclass(frozen=True)
class HotTopology:
    """Подтверждённая конфигурация для допуска на работающей линии."""

    processes: tuple[str, ...]
    devices: list[dict]
    origin: str
    routes: dict[str, str]
    previous_revision: str | None = None


def hub_plugin_entry(config: dict | None) -> dict:
    plugins = (config or {}).get("config", {}).get("plugins", ())
    hubs = [plugin for plugin in plugins if plugin.get("plugin_name") == "device_hub"]
    if len(hubs) != 1:
        raise RuntimeError("Конфигурация хаба не подтверждена")
    return hubs[0]


def generations(pm, addresses) -> dict:
    """Очередь способна пережить рестарт. Проверяем также конкретный процесс и время запуска."""
    registry = getattr(pm, "_process_registry", None)
    if registry is None:
        return {}
    result = {}
    for address in addresses:
        process = registry.get_process_by_name(address)
        if process is None or not process.is_alive():
            raise RuntimeError(f"{address}: процесс недоступен")
        result[address] = dict(
            pid=process.pid,
            started=pm._instance_started_at.get(address),
            restarts=pm._instance_restarts.get(address, 0),
        )
    return result


def verify_hub(state: dict, observed: dict, running: bool, last: str) -> str:
    """Снимки могут пропускать промежуточные фазы, но не возвращаться назад."""
    phase = observed.get("phase")
    if phase == "hold" or observed.get("running") is not running:
        raise RuntimeError(observed.get("reason") or "Участник прервал смену")
    previous = state["previous"]
    if (
        observed.get("revision") != (state["revision"] if phase == "applied" else previous)
        or sorted(observed["subjects"])
        != (state.get("next_subjects", state["subjects"]) if phase == "applied" else state["subjects"])
        or observed.get("routes") != state["hub_routes"]
    ):
        raise RuntimeError("Изменились ревизия, состав или маршруты хаба")
    order = ("preparing", "draining", "paused", "installing", "connecting", "ready", "applied")
    allowed = {
        "boundary": order[:3],
        "install": order[2:6] if running else order[:6],
        "commit": order[5:],
    }
    if phase not in allowed[state["phase"]] or (last and order.index(phase) < order.index(last)):
        raise RuntimeError(f"Противоречивая фаза хаба {last} → {phase}")
    return phase


def confirmed(value, flag: str, step: str) -> bool:
    if not flag:
        return value is True or (step == "begin" and isinstance(value, dict) and bool(value))
    if not isinstance(value, dict):
        return False
    if value.get("phase") in ("held", "inactive"):
        raise RuntimeError("Участник потерял смену")
    if value.get(flag) is not True:
        return False
    phases = dict(
        drained="draining",
        paused="paused",
        ready="rearming",
        sender_committed="rearming",
        committed="committed",
        released="committed",
    )
    if value.get("phase") != phases[flag]:
        raise RuntimeError("Противоречивая фаза участника")
    if flag in ("committed", "released"):
        _verify_commit(value, released=flag == "released")
    return True


def _verify_commit(value: dict, *, released: bool) -> None:
    if value.get("released", False) is not released:
        raise RuntimeError("Выдача открыта до общего решения")
    if (
        value.get("ready") is not True
        or value.get("committed") is not True
        or value.get("pending")
        or value.get("paused") is not False
        or value.get("drained") is not False
    ):
        raise RuntimeError("Противоречивое подтверждение границы")
