"""Слепая приёмка R215 Д6 «Домой» в «Работает»: C13-C18 из ``plans/2026-10-27_system-run-state/tasks/2.15c.md``.

Purpose:
    При ``servo_off_on_stop: false`` после park («Домой») плагин в ``RUNNING`` даёт в ``readiness()`` причину
    «движение заблокировано»; вне ``RUNNING`` и во время ``pause()`` молчит; «Серво ВКЛ» и «Стоп» -> «Пуск» её
    снимают. Обвязка — ``test_resume_run_start.py``: настоящие ``DeviceHubPlugin`` и драйверы, транспорты в памяти,
    стенд стартует в ``PAUSED``, ``plugin.state`` ставит сам тест. Тексты и степени — литералы задачи.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.plugins import PluginState

from Plugins.hub.device_hub.tests import test_resume_run_start as stand
from Plugins.hub.device_hub.tests.test_readiness_pause_v2 import bounded
from Plugins.hub.device_hub.tests.test_resume_run_start import _V1, _VFD, _v2

make_hub = stand.make_hub  # фикстура обвязки 2.15c

_DEV = "robot_main"
_PARK_S = 30.0
_JOB = {"x_mm": 300.0, "y_mm": -250.0}

# литералы задачи
_L = "robot_main: движение заблокировано — нажмите «Серво ВКЛ» на вкладке «Пульт»"
_LOCKED_OUT_OF_SPEC = [{"severity": "out_of_spec", "code": "servo.locked", "subject": "robot_main", "reason": _L}]
_LOCKED_FAILURE = [{"severity": "failure", "code": "servo.locked", "subject": "robot_main", "reason": _L}]
_OFF_OUT_OF_SPEC = [
    {
        "severity": "out_of_spec",
        "code": "servo.off",
        "subject": "robot_main",
        "reason": "robot_main: серво выключено — нажмите «Серво ВКЛ» на вкладке «Пульт»",
    }
]
_JOB_REFUSED = {"status": "error", "message": "робот остановлен: включите серво", "queue_len": 0}


def _robot(*, running_key: str, keep: bool = True) -> dict:
    entry = _v2(_DEV, keep=keep)
    entry["params"]["servo_off_running"] = running_key
    return entry


def _home_in_running(make: Callable[..., Any], running_key: str) -> Any:
    """C13: плагин ``RUNNING``, «Серво ВКЛ», «Домой» (``robot_park``) -> ``done``, серво оставлено."""
    hub = make(_robot(running_key=running_key))
    hub.plugin.state = PluginState.RUNNING
    hub.park_keeping_servo(_DEV)
    return hub


def _readiness(hub: Any) -> list[dict]:
    return bounded(lambda: hub.plugin.readiness(hub.ctx))


# --- C13, C14: причина в работе, степень по ключу -------------------------------------------------------


def test_home_running_warning_key_out_of_spec(make_hub: Callable[..., Any]) -> None:
    hub = _home_in_running(make_hub, "warning")
    assert _readiness(hub) == _LOCKED_OUT_OF_SPEC
    assert hub.cmd("robot_enqueue_job", _DEV, **_JOB) == _JOB_REFUSED


def test_home_running_stop_key_failure(make_hub: Callable[..., Any]) -> None:
    hub = _home_in_running(make_hub, "stop")
    assert _readiness(hub) == _LOCKED_FAILURE


# --- C15: «Серво ВКЛ» снимает причину -------------------------------------------------------------------


def test_servo_on_clears_reason_and_job_reaches_robot(make_hub: Callable[..., Any]) -> None:
    hub = _home_in_running(make_hub, "warning")
    assert _readiness(hub) == _LOCKED_OUT_OF_SPEC
    assert hub.cmd("robot_servo", _DEV, on=True) == {"status": "ok"}
    assert _readiness(hub) == []
    hub.assert_job_reaches_robot(_DEV)  # ответ "ok", после такта движения ровно ["CVT_JOB"]


# --- C16: вне работы и во время pause() — молчит --------------------------------------------------------


def test_keep_latch_silent_when_paused_or_pausing(
    make_hub: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _home_in_running(make_hub, "warning")
    assert _readiness(hub) == _LOCKED_OUT_OF_SPEC

    hub.plugin.state = PluginState.PAUSED
    assert _readiness(hub) == []

    hub.plugin.state = PluginState.RUNNING
    entered, release = threading.Event(), threading.Event()

    def blocked_pause_all(deadline: float, *args: Any, **kwargs: Any) -> dict:
        entered.set()
        release.wait(30.0)
        return {}

    monkeypatch.setattr(hub.plugin._manager, "pause_all", blocked_pause_all)
    errors: list[BaseException] = []

    def run_pause() -> None:
        try:
            hub.plugin.pause(hub.ctx)
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            errors.append(exc)

    thread = threading.Thread(target=run_pause, daemon=True, name="r215-pause")
    thread.start()
    try:
        assert entered.wait(5.0), "pause не дошёл до pause_all"
        assert hub.plugin.state == PluginState.RUNNING
        during = _readiness(hub)
    finally:
        release.set()
        thread.join(5.0)
    assert not thread.is_alive(), "pause не вернулся"
    assert errors == []
    assert during == []


# --- C17: «Стоп» -> «Пуск» после «Домой» ----------------------------------------------------------------


def test_stop_start_after_home_releases(make_hub: Callable[..., Any]) -> None:
    hub = _home_in_running(make_hub, "warning")
    assert _readiness(hub) == _LOCKED_OUT_OF_SPEC

    bounded(lambda: hub.plugin.pause(hub.ctx))
    hub.plugin.state = PluginState.PAUSED
    assert _readiness(hub) == []

    before = hub.written()
    commands = len(hub.links[_DEV].commands)
    bounded(lambda: hub.plugin.resume(hub.ctx))
    hub.plugin.state = PluginState.RUNNING
    assert _readiness(hub) == []
    assert hub.written() == before
    assert len(hub.links[_DEV].commands) == commands
    hub.assert_job_reaches_robot(_DEV)


# --- C18: сторож — v1, ПЧ и park без servo_off_on_stop --------------------------------------------------


def test_v1_vfd_and_default_park_unchanged(make_hub: Callable[..., Any]) -> None:
    hub = make_hub(_V1, _VFD, _robot(running_key="warning", keep=False))
    assert hub.cmd("robot_servo", _DEV, on=True)["status"] == "ok"
    hub.tick(_DEV)
    hub.plugin.state = PluginState.RUNNING
    assert _readiness(hub) == []  # v1 и ПЧ причин не дают, v2 с включённым серво тоже

    assert hub.cmd("robot_park", _DEV)["status"] == "ok"
    end = time.monotonic() + _PARK_S
    while not hub.park_terminals(_DEV):
        assert time.monotonic() < end, f"park не дошёл до итога за {_PARK_S} с"
        hub.tick(_DEV)
    result = hub.park_terminals(_DEV)[-1]
    assert (result["state"], result["servo"]) == ("done", False), result
    hub.tick(_DEV)
    assert _readiness(hub) == _OFF_OUT_OF_SPEC
