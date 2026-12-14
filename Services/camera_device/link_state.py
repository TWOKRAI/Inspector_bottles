"""LK1. Перевод показаний связи сеанса камеры.

Purpose:
    Интерпретировать блок link независимо от состояния захвата и команд камеры.

Public API:
    - from_camera_link — перевод состояния связи в LinkState

Stability: lite
"""

from multiprocess_framework.modules.process_module.health.link_state import LinkState, translate_link_state

__all__ = ["from_camera_link"]

_CAMERA_LINK = {
    "off": LinkState.DOWN,
    "up": LinkState.UP,
    "idle": LinkState.UP,  # Прибор ответил на пробу, хотя кадров пока нет.
    "silent": LinkState.ERROR,  # Нет пробы. Подтверждения связи нет, обрыв не доказан.
    "lost": LinkState.ERROR,
}


def from_camera_link(state: object) -> LinkState:
    """Перевести ``session.link()["state"]`. Неизвестное значение даёт ``ERROR``.

    У сеанса есть отдельное поле state с другим смыслом idle. По одному показанию
    связи нельзя определить, исчерпаны ли попытки переподключения.
    """
    return translate_link_state(state, _CAMERA_LINK)
