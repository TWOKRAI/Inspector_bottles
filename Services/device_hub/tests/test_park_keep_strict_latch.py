"""Слепая приёмка R215 Д2 «Строгая защёлка»: C11, C12 из ``plans/2026-10-27_system-run-state/tasks/2.15c.md``.

Purpose:
    Park с ``servo_off_on_stop: false`` поверх защёлки от «Серво ВЫКЛ» или переподключения не превращает её в
    снимаемую по START (C11); два таких park подряд защёлку оставляют снимаемой (C12, сторож). Настоящий
    ``RobotDriverV2`` + ``RobotClientV2`` + ядро sim v2; подменён только транспорт (стенд приёмки R2-S1). Общее
    предусловие: ``params.on_connect`` не задан; после подключения «Серво ВКЛ» и один такт. Ожидаемые значения —
    литералы задачи. Приватные поля драйвера не читаются.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.tests.test_park_keep_servo import _reconnect
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import _park_to_end, _Rig
from Services.robot_comm.tests.e2e_rig_v2 import bounded

_CALL_S = 20.0
_JOB = {"x_mm": 300.0, "y_mm": -250.0}

# литералы задачи
_JOB_REFUSED = {"status": "error", "message": "робот остановлен: включите серво", "queue_len": 0}
_RELEASED = {"status": "ok", "released": True}
_NOT_RELEASED = {"status": "ok", "released": False}


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    scope = open_scope("r215strict", budget_s=6.0)
    rigs: list[_Rig] = []

    def factory(**params: object) -> _Rig:
        rig = _Rig(scope.spawn, **params)
        rigs.append(rig)
        return rig

    try:
        yield factory
    finally:
        for rig in rigs:
            try:
                bounded(rig.drv.disconnect, _CALL_S)
            except Exception:  # noqa: BLE001 — уборка не подменяет исключение теста
                pass
        report = scope.close()
        assert list(report.survivors) == [], f"выжившие потоки области теста: {list(report.survivors)}"


def _first_keep_park(make_rig: Callable[..., _Rig]) -> _Rig:
    """Общее предусловие C11/C12 и первый park с «оставить серво» (``done``)."""
    rig = make_rig(servo_off_on_stop=False)
    rig.connect()
    rig.servo(True)
    rig.tick()
    assert rig.reg("TLM_SERVO") == 1 and rig.drv.servo_state() == "ready"
    first = _park_to_end(rig)
    assert (first["state"], first["servo"]) == ("done", True), first
    return rig


def _second_park_at_home(rig: _Rig) -> None:
    """Второй park с робота ДОМА (иначе под защёлкой он ``failed`` и защёлку не переписывает)."""
    second = _park_to_end(rig)
    assert (second["state"], second["home"]) == ("done", "already"), second


def _assert_start_does_not_release(rig: _Rig) -> None:
    """Извне ``TLM_SERVO = 1`` и такт; START защёлку не снимает (C11)."""
    rig.set_reg("TLM_SERVO", 1)
    rig.tick()
    since = rig.mark()
    assert bounded(rig.drv.on_run_start, _CALL_S) == _NOT_RELEASED
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED
    assert rig.drv.servo_state() == "locked"
    rig.tick(3)
    assert rig.motion(since) == []


# --- C11 ------------------------------------------------------------------------------------------------


def test_keep_over_servo_off_latch_not_released_by_start(make_rig: Callable[..., _Rig]) -> None:
    rig = _first_keep_park(make_rig)
    rig.servo(False)
    rig.tick()
    assert rig.reg("TLM_SERVO") == 0
    _second_park_at_home(rig)
    _assert_start_does_not_release(rig)


def test_keep_over_reconnect_latch_not_released_by_start(make_rig: Callable[..., _Rig]) -> None:
    rig = _first_keep_park(make_rig)
    _reconnect(rig)  # обрыв, новое подключение пишет SERVO 0 (R2-S1), такт
    assert rig.reg("TLM_SERVO") == 0
    _second_park_at_home(rig)
    _assert_start_does_not_release(rig)


# --- C12: сторож ----------------------------------------------------------------------------------------


def test_two_keep_parks_released_by_start(make_rig: Callable[..., _Rig]) -> None:
    rig = _first_keep_park(make_rig)
    _second_park_at_home(rig)  # между park нет ни on_run_start, ни servo, ни обрыва
    assert bounded(rig.drv.on_run_start, _CALL_S) == _RELEASED
    rig.assert_new_job_reaches_robot()
