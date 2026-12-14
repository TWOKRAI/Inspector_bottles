"""Purpose: Проверить возраст единого снимка процесса через публичную команду state.get."""

from __future__ import annotations

__all__ = []

from unittest.mock import patch

import pytest

from multiprocess_framework.modules.state_store_module.core.freshness import stamp
from multiprocess_framework.modules.state_store_module.manager.state_store_manager import StateStoreManager


def _manager():
    return StateStoreManager(
        initial_state={
            "processes": {"ml": {"status": "running", "nested": {"fps": 0}, "_fresh": stamp(1, 100, "ml:1", 5)}},
            "other": {"x": 1},
        }
    )


def _get(manager, path, now=110):
    with patch("time.time", return_value=now):
        return manager.handle_state_get({"data": {"request_id": "id", "path": path, "with_age": True}})


@pytest.mark.parametrize("now,expected", [(110, "fresh"), (110.01, "stale")])
def test_stale_when_mark_stops(now, expected):
    mgr = _manager()
    reply = _get(mgr, "processes.ml.nested.fps", now)
    assert reply == {"status": "ok", "request_id": "id", "value": 0, "age_s": now - 100, "class": expected}
    root = _get(mgr, "processes.ml", now)
    assert root["value"]["nested"]["fps"] == 0
    assert (root["class"], root["age_s"]) == (expected, now - 100)


def test_constant_value_with_live_mark_is_fresh():
    mgr = _manager()
    assert _get(mgr, "processes.ml.status", 112)["class"] == "stale"
    mgr.handle_state_set({"data": {"path": "processes.ml._fresh", "value": stamp(2, 112, "ml:1", 5)}})
    reply = _get(mgr, "processes.ml.status", 114)
    assert (reply["value"], reply["class"], reply["age_s"]) == ("running", "fresh", 2)


def test_without_flag_unchanged():
    mgr = _manager()
    for flag in ({}, {"with_age": False}):
        assert mgr.handle_state_get({"path": "other.x", "request_id": "r", **flag}) == {
            "status": "ok",
            "request_id": "r",
            "value": 1,
        }
        assert mgr.handle_state_get({"path": "missing", "request_id": "r", **flag}) == {
            "status": "error",
            "request_id": "r",
            "error": "Путь не существует: 'missing'",
        }


@pytest.mark.parametrize(
    "path", ["other.x", "processes.ml.status", "processes.ml", "processes.missing.x", "processes.ml.no"]
)
def test_outside_processes_no_data(path):
    mgr = _manager()
    mgr.handle_state_delete({"path": "processes.ml._fresh"})
    assert _get(mgr, path) == {"status": "ok", "request_id": "id", "class": "no_data", "age_s": None, "value": None}


def test_read_one_image_and_detect_replaced_writer():
    mgr = _manager()
    with patch.object(mgr._store, "get", wraps=mgr._store.get) as read:
        reply = _get(mgr, "processes.ml.nested.fps")
        assert reply["class"] == "fresh" and read.call_count == 1
    mgr.handle_state_set({"path": "processes.ml._fresh", "value": stamp(1, 110, "ml:2", 5)})
    assert _get(mgr, "processes.ml.status")["class"] == "fresh"
    # Достоверное воплощение берётся на сервере. Клиент не может объявить писателя ушедшим.
    with patch("time.time", return_value=111):
        reply = mgr.handle_state_get({"path": "processes.ml.status", "with_age": True, "alive_incarnation": "ml:3"})
        assert reply["class"] == "fresh"
