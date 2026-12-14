"""Проверки LK1.

Purpose:
    Проверить общий словарь и правило для неизвестного показания без зависимости от сервисов.
"""

import pytest

from multiprocess_framework.modules.process_module.health.link_state import LinkState, translate_link_state

__all__ = []


def test_link_states_exact():
    assert [s.value for s in LinkState] == ["down", "connecting", "up", "error", "failed", "disconnecting"]
    assert all(type(s.value) is str and str(s) == s.value for s in LinkState)


def test_source_defines_meaning():
    assert translate_link_state("ready", {"ready": LinkState.UP}) is LinkState.UP
    assert translate_link_state("ready", {}) is LinkState.ERROR


@pytest.mark.parametrize("raw", ["", "zzz", "READY", " ready ", None, [], {}])
def test_unknown_is_error(raw):
    assert translate_link_state(raw, {"ready": LinkState.UP}) is LinkState.ERROR


def test_link_codes_in_framework_dictionary():
    from multiprocess_framework.modules.process_module.health import FRAMEWORK_CODES

    assert {code for code in FRAMEWORK_CODES if code.startswith("link.")} == {
        "link.down",
        "link.error",
        "link.failed",
        "link.stale",
    }
