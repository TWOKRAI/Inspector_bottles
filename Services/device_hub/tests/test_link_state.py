"""Проверки LK1.

Purpose:
    Сохранить отличия между отключением, потерей связи и исчерпанием попыток.
"""

import pytest

from multiprocess_framework.modules.process_module.health.link_state import LinkState
from Services.device_hub.link_state import from_hub_conn

__all__ = []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("disconnected", "down"),
        ("connecting", "connecting"),
        ("connected", "up"),
        ("error", "error"),
        ("failed", "failed"),
        ("disconnecting", "disconnecting"),
    ],
)
def test_hub_conn_mapping(raw, expected):
    assert from_hub_conn(raw) is LinkState(expected)


@pytest.mark.parametrize("raw", ["up", "connected ", "zzz", None, []])
def test_foreign_or_invalid_value(raw):
    assert from_hub_conn(raw) is LinkState.ERROR
