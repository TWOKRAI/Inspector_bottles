"""Отображение связи в списке, карточке и проверке устройства.

Purpose:
    Один способ чтения публикации хаба для живой дельты и позднего открытия виджета.
    Отсутствие показания отличается от подтверждённого отключения.
"""

from typing import NamedTuple

from multiprocess_framework.modules.process_module.health.link_state import LinkState
from multiprocess_prototype.frontend.state.bindings import DELETED, GuiStateBindings, read_leaf
from Services.device_hub.link_state import from_hub_conn

__all__ = ["CONN_PATTERN", "LinkIndicator", "connection_id", "current_indicator", "indicator"]

CONN_PATTERN = "devices.state.*.conn"


class LinkIndicator(NamedTuple):
    glyph: str
    title: str
    color: str

    @property
    def label(self) -> str:
        return f"{self.glyph} {self.title}"


_MISSING = LinkIndicator("?", "нет данных", "gray")
_INDICATORS = {
    LinkState.DOWN: LinkIndicator("○", "отключено", "gray"),
    LinkState.CONNECTING: LinkIndicator("◌", "подключение…", "orange"),
    LinkState.UP: LinkIndicator("●", "связь есть", "green"),
    LinkState.ERROR: LinkIndicator("✕", "ошибка связи", "red"),
    LinkState.FAILED: LinkIndicator("✕", "попытки исчерпаны", "red"),
    LinkState.DISCONNECTING: LinkIndicator("◌", "отключение…", "orange"),
}


def connection_id(path: str) -> str | None:
    """Вернуть id только для полного узла соединения."""
    match path.split("."):
        case ["devices", "state", device_id, "conn"] if device_id:
            return device_id
    return None


def indicator(value: object) -> LinkIndicator:
    """Принять атомарный снимок, строку или удаление из GuiStateBindings."""
    raw = value.get("conn") if isinstance(value, dict) else value
    if raw is DELETED or raw is None:
        return _MISSING
    return _INDICATORS[from_hub_conn(raw)]


def current_indicator(bindings: GuiStateBindings | None, device_id: str) -> LinkIndicator:
    """При сборке списка читать только нужный лист локальной модели, без обхода дерева."""
    path = f"devices.state.{device_id}.conn"
    raw = read_leaf(bindings, f"{path}.conn")
    return indicator(read_leaf(bindings, path) if raw is None else raw)
