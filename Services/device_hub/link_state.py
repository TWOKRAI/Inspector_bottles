"""LK1. Перевод показаний соединения хаба.

Purpose:
    Интерпретировать поле conn одинаково для всех драйверов хаба.

Public API:
    - from_hub_conn — перевод состояния соединения в LinkState

Stability: lite
"""

from multiprocess_framework.modules.process_module.health.link_state import LinkState, translate_link_state

__all__ = ["from_hub_conn"]

_HUB_CONN = {
    "disconnected": LinkState.DOWN,
    "connecting": LinkState.CONNECTING,
    "connected": LinkState.UP,
    "error": LinkState.ERROR,
    "failed": LinkState.FAILED,
    "disconnecting": LinkState.DISCONNECTING,
}


def from_hub_conn(conn: object) -> LinkState:
    """Перевести поле ``conn`` снимка хаба. Неизвестное значение даёт ``ERROR``."""
    return translate_link_state(conn, _HUB_CONN)
