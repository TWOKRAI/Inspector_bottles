"""Слепая приёмка Task 2.15c, уровень драйвера: ``params.servo_off_on_stop`` и снятие защёлки park.

Purpose:
    C1-C7 задачи 2.15c на настоящих ``RobotDriverV2`` + ``RobotClientV2`` + ядре sim v2; подменён только транспорт
    (стенд приёмки R2-S1). Наблюдается: команды SERVO / CVT_JOB, записанные роботу; регистр ``TLM_SERVO``; терминал
    ``devices.state.<id>.park``; ответы ``call`` и ``on_run_start``; ``servo_state()``; WARNING в логе. Ожидаемые
    значения — литералы задачи. Приватные поля драйвера не читаются.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import _move_off_home, _park_to_end, _Rig
from Services.robot_comm.tests.e2e_rig_v2 import bounded

_CALL_S = 20.0
_IDLE, _BUSY = 0, 1  # TLM_ACTIVITY
_JOB = {"x_mm": 300.0, "y_mm": -250.0}
_KEEP: dict[str, Any] = {"servo_off_on_stop": False}
_LOGGER = "mpf.Services.device_hub.drivers.base"

# литералы задачи
_JOB_REFUSED = {"status": "error", "message": "робот остановлен: включите серво", "queue_len": 0}
_RELEASED = {"status": "ok", "released": True}
_NOT_RELEASED = {"status": "ok", "released": False}
_BAD_KEY_WARNING = "робот 'r2s1': params.servo_off_on_stop негоден — серво после park выключается"


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    scope = open_scope("s215c", budget_s=6.0)
    rigs: list[_Rig] = []

    def factory(**params: Any) -> _Rig:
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


def _armed(make_rig: Callable[..., _Rig], *, away: bool = False, **params: Any) -> _Rig:
    """Подключённый робот, оператор включил серво, прошёл один тик."""
    rig = make_rig(**params)
    if away:
        _move_off_home(rig)
    rig.connect()
    rig.servo(True)
    rig.tick()
    assert rig.reg("TLM_SERVO") == 1 and rig.drv.servo_state() == "ready"
    return rig


def _parked_keep(make_rig: Callable[..., _Rig]) -> _Rig:
    """Состояние «после C2»: park с ``servo_off_on_stop: false`` прошёл, серво осталось включено."""
    rig = _armed(make_rig, **_KEEP)
    result = _park_to_end(rig)
    assert (result["state"], result["servo"]) == ("done", True), result
    assert rig.reg("TLM_SERVO") == 1
    return rig


def _run_start(rig: _Rig) -> Any:
    return bounded(rig.drv.on_run_start, _CALL_S)


def _key_records(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [(r.levelname, r.getMessage()) for r in caplog.records if "servo_off_on_stop" in r.getMessage()]


# --- C1: без ключа — как сегодня (сторож) -------------------------------------------------------------


@pytest.mark.parametrize("away", [False, True], ids=["at_home", "from_away"])
@pytest.mark.parametrize("params", [{}, {"servo_off_on_stop": True}], ids=["no_key", "true"])
def test_default_park_writes_servo_off_once(
    make_rig: Callable[..., _Rig], caplog: pytest.LogCaptureFixture, params: dict, away: bool
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    rig = _armed(make_rig, away=away, **params)
    since = rig.mark()
    result = _park_to_end(rig)
    rig.tick(3)
    assert (result["state"], result["home"]) == ("done", "moved" if away else "already"), result
    assert result["servo"] is False
    assert rig.servo_values(since) == [0]
    assert rig.reg("TLM_SERVO") == 0
    assert rig.drv.servo_state() == "off"
    assert _key_records(caplog) == []


# --- C2: ключ false -----------------------------------------------------------------------------------


@pytest.mark.parametrize("away", [False, True], ids=["at_home", "from_away"])
def test_keep_no_servo_write_terminal_true(
    make_rig: Callable[..., _Rig], caplog: pytest.LogCaptureFixture, away: bool
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    rig = _armed(make_rig, away=away, **_KEEP)
    since = rig.mark()
    result = _park_to_end(rig)
    assert (result["state"], result["home"]) == ("done", "moved" if away else "already"), result
    assert result["servo"] is True, result
    assert rig.drv.servo_state() == "ready"  # сразу после итога, без следующего тика
    rig.tick(3)
    assert rig.servo_writes(since) == []
    assert rig.reg("TLM_SERVO") == 1
    assert rig.drv.servo_state() == "ready"
    assert _key_records(caplog) == []  # настоящий bool — не «негоден»


# --- C3 + C4 (драйвер): защёлка держится до on_run_start ----------------------------------------------


def test_keep_jobs_refused_until_release(make_rig: Callable[..., _Rig]) -> None:
    rig = _parked_keep(make_rig)
    since = rig.mark()
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED
    rig.tick(3)
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED  # тики защёлку не снимают
    assert rig.motion(since) == []
    assert rig.queues() == (0, 0)

    log_mark = len(rig.link.log)
    assert _run_start(rig) == _RELEASED
    assert [entry for entry in rig.link.log[log_mark:] if entry[0] == "write"] == []
    assert rig.servo_writes(since) == []
    rig.assert_new_job_reaches_robot()


# --- C5: серво пропало после park ---------------------------------------------------------------------


def test_keep_release_needs_tlm_servo_on(make_rig: Callable[..., _Rig]) -> None:
    rig = _parked_keep(make_rig)
    rig.set_reg("TLM_SERVO", 0)
    rig.tick()
    assert rig.drv.servo_state() == "off"
    since = rig.mark()
    assert _run_start(rig) == _NOT_RELEASED
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED
    rig.tick(3)
    assert rig.motion(since) == []
    assert rig.servo_writes(since) == []


# --- C6: обрыв с новым подключением и «ВЫКЛ» оператора -------------------------------------------------


def _reconnect(rig: _Rig) -> None:
    rig.drop_seen_by_tick()
    since = rig.mark()
    rig.reconnect_by_tick()
    assert 0 in rig.servo_values(since), rig.servo_values(since)  # R2-S1
    rig.tick()


def _reconnect_busy(rig: _Rig) -> None:
    """Робот занят при переподключении: SERVO 0 отложен, TLM_SERVO остаётся 1."""
    rig.drop_seen_by_tick()
    rig.set_reg("TLM_ACTIVITY", _BUSY)
    rig.reconnect_by_tick()
    rig.tick()
    assert rig.reg("TLM_SERVO") == 1


def _operator_off(rig: _Rig) -> None:
    rig.servo(False)
    rig.tick()


@pytest.mark.parametrize(
    ("drop_latch", "servo_raised_again"),
    [
        (_reconnect, False),
        (_reconnect, True),
        (_reconnect_busy, False),
        (_operator_off, False),
        (_operator_off, True),
    ],
    ids=["reconnect", "reconnect_then_tlm_on", "reconnect_busy", "operator_off", "operator_off_then_tlm_on"],
)
def test_reconnect_or_operator_off_not_released(
    make_rig: Callable[..., _Rig], drop_latch: Callable[[_Rig], None], servo_raised_again: bool
) -> None:
    rig = _parked_keep(make_rig)
    drop_latch(rig)
    if servo_raised_again:  # серво поднял сам робот: TLM_SERVO = 1 один не повод снимать защёлку
        rig.set_reg("TLM_SERVO", 1)
        rig.tick()
        assert rig.drv.servo_state() == "locked"
    since = rig.mark()
    assert _run_start(rig) == _NOT_RELEASED
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED
    assert rig.servo_writes(since) == []
    if servo_raised_again:
        assert rig.drv.servo_state() == "locked"


# --- C7: негодное значение ключа ----------------------------------------------------------------------


@pytest.mark.parametrize("value", ["no", "false", 0], ids=["str_no", "str_false", "int_zero"])
def test_bad_param_warning_and_servo_off(
    make_rig: Callable[..., _Rig], caplog: pytest.LogCaptureFixture, value: Any
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    rig = _armed(make_rig, servo_off_on_stop=value)
    since = rig.mark()
    result = _park_to_end(rig)
    rig.tick(3)
    assert (result["state"], result["servo"]) == ("done", False), result
    assert rig.servo_values(since) == [0]
    assert rig.reg("TLM_SERVO") == 0
    assert _key_records(caplog) == [("WARNING", _BAD_KEY_WARNING)]
