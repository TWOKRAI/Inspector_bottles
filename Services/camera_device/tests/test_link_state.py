"""Проверки LK1.

Purpose:
    Отличать ответ на пробу от отсутствия подтверждения и потери связи.
"""

import pytest

from multiprocess_framework.modules.process_module.health.link_state import LinkState
from Services.camera_device.link_state import from_camera_link

__all__ = []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("off", "down"), ("up", "up"), ("idle", "up"), ("silent", "error"), ("lost", "error")],
)
def test_camera_mapping(raw, expected):
    assert from_camera_link(raw) is LinkState(expected)


@pytest.mark.parametrize("raw", ["connected", "grabbing", "zzz", None, []])
def test_foreign_or_invalid_value(raw):
    assert from_camera_link(raw) is LinkState.ERROR
