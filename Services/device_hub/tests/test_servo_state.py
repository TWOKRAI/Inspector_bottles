"""Слепая приёмка Task 2.15a: драйвер робота v2 знает состояние серво — ``servo_state()``.

Purpose:
    A1–A7 задачи 2.15a. Значения ``servo_state()`` — литералы ``"ready"`` / ``"off"`` / ``"locked"`` / ``None``.
    Стенд — из приёмки R2-S1: настоящий ``RobotDriverV2`` + настоящий ``RobotClientV2`` + ядро sim v2, подменён
    только транспорт. Наблюдается публичная поверхность драйвера (``connect``, ``tick``, ``call``, ``servo_state``)
    и регистры / журнал команд sim. Гонки A5 / A6б задаются не сном, а крючком: команда оператора исполняется
    ВНУТРИ чтения блока TLM, и тест отдельно доказывает, что она там исполнилась и что вернуло само чтение.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.drivers.robot_driver import RobotDriver
from Services.device_hub.drivers.vfd_driver import VfdDriver
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.tests.conftest import FakeClock
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import (
    JOB_REFUSED,
    _move_off_home,
    _park_to_end,
    _Rig,
)
from Services.robot_comm.core.protocol_v2 import REG
from Services.robot_comm.server.sim_core import RobotSimCore
from Services.robot_comm.testing.fake_transport import FakeRobotTransport
from Services.robot_comm.tests.e2e_rig_v2 import bounded

_IDLE, _BUSY = 0, 1  # TLM_ACTIVITY
_CALL_S = 20.0
_NULL = {"on_connect": {"servo": None}}
_JOB = {"x_mm": 300.0, "y_mm": -250.0}


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    scope = open_scope("s215a", budget_s=6.0)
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


def _ready_rig(make_rig: Callable[..., _Rig], **params: Any) -> _Rig:
    """Подключённый робот, оператор включил серво, прошёл один тик. Состояние проверяет вызывающий."""
    rig = make_rig(**params)
    rig.connect()
    rig.servo(True)
    rig.tick()
    return rig


def _during_tlm_read(rig: _Rig, action: Callable[[], Any]) -> list[tuple[int, Any, int]]:
    """Один раз выполнить ``action`` внутри чтения блока TLM: регистры уже сняты, ответ драйверу ещё не отдан.

    -> журнал крючка: ``(TLM_SERVO, который вернёт это чтение; результат action; TLM_SERVO робота после action)``.
    Пустой журнал — чтения TLM не было, тест вакуумный.
    """
    seen: list[tuple[int, Any, int]] = []
    original = rig.link.read_registers
    armed = [True]

    def read_registers(address: int, count: int = 1) -> list[int]:
        values = original(address, count)
        if armed and address <= REG["TLM_SERVO"] < address + count:
            armed.clear()
            returned = values[REG["TLM_SERVO"] - address]
            result = action()
            seen.append((returned, result, rig.reg("TLM_SERVO")))
        return values

    rig.link.read_registers = read_registers
    return seen


# --- A1: подключение по умолчанию ---------------------------------------------------------------------


@pytest.mark.parametrize("servo_before", [1, 0], ids=["robot_was_on", "robot_was_off"])
def test_new_connect_default_off(make_rig: Callable[..., _Rig], servo_before: int) -> None:
    rig = make_rig()
    rig.set_reg("TLM_SERVO", servo_before)
    rig.connect()
    assert rig.drv.servo_state() == "off"
    rig.tick()
    assert rig.drv.servo_state() == "off"


# --- A2: «серво ВКЛ» ----------------------------------------------------------------------------------


def test_servo_on_then_tick_ready(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    assert rig.call("servo", {"on": True}) == {"status": "ok"}
    rig.tick()
    assert rig.drv.servo_state() == "ready"


# --- A3: защёлка стоит, серво поднял сам робот ---------------------------------------------------------


def test_tlm_on_without_pc_under_latch_locked(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.tick()
    since = rig.mark()
    rig.set_reg("TLM_SERVO", 1)  # робот сам, команды ПК нет
    rig.tick()
    assert rig.servo_writes(since) == []  # предусловие: ПК серво не писал
    assert rig.drv.servo_state() == "locked"
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED


def test_busy_robot_at_connect_locked(make_rig: Callable[..., _Rig]) -> None:
    """Боевой путь к «защёлка + TLM_SERVO = 1»: робот занят при переподключении, SERVO 0 отложен."""
    rig = _ready_rig(make_rig)
    rig.drop_seen_by_tick()
    rig.set_reg("TLM_ACTIVITY", _BUSY)  # первое подключение занятого робота не прошло бы синхронизацию параметров
    rig.reconnect_by_tick()
    rig.tick()
    assert rig.reg("TLM_SERVO") == 1  # предусловие: серво ещё не выключено
    assert rig.drv.servo_state() == "locked"


def test_locked_released_by_operator_servo_on(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.set_reg("TLM_SERVO", 1)
    rig.tick()
    assert rig.drv.servo_state() == "locked"
    assert rig.call("servo", {"on": True}) == {"status": "ok"}
    rig.tick()
    assert rig.drv.servo_state() == "ready"


# --- A4: on_connect.servo: null -----------------------------------------------------------------------


@pytest.mark.parametrize(("tlm_servo", "expected"), [(0, "off"), (1, "ready")], ids=["tlm_off", "tlm_on"])
def test_on_connect_null_follows_tlm(make_rig: Callable[..., _Rig], tlm_servo: int, expected: str) -> None:
    rig = make_rig(**_NULL)
    rig.set_reg("TLM_SERVO", tlm_servo)
    rig.connect()
    rig.tick()
    assert rig.servo_writes(0) == []  # предусловие: ПК серво не писал
    assert rig.drv.servo_state() == expected


def test_on_connect_null_state_changes_with_every_tick(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig(**_NULL)
    rig.set_reg("TLM_SERVO", 0)
    rig.connect()
    seen: list[str | None] = []
    for value in (0, 1, 0, 1):
        rig.set_reg("TLM_SERVO", value)
        rig.tick()
        seen.append(rig.drv.servo_state())
    assert seen == ["off", "ready", "off", "ready"]


def test_on_connect_true_ready(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig(on_connect={"servo": True})
    rig.set_reg("TLM_SERVO", 0)
    rig.connect()
    rig.tick()
    assert rig.drv.servo_state() == "ready"


# --- A5: «ВКЛ» исполнена, пока tick читает TLM ---------------------------------------------------------


@pytest.mark.parametrize("params", [{}, _NULL], ids=["latched_default", "servo_null"])
def test_tlm_read_before_servo_on_not_off(make_rig: Callable[..., _Rig], params: dict) -> None:
    rig = make_rig(**params)
    rig.set_reg("TLM_SERVO", 0)
    rig.connect()
    rig.tick()
    assert rig.reg("TLM_SERVO") == 0
    seen = _during_tlm_read(rig, lambda: rig.call("servo", {"on": True}))
    rig.tick()
    # доказательство не-вакуумности: чтение вернуло 0, «ВКЛ» исполнена внутри него и дошла до робота
    assert seen == [(0, {"status": "ok"}, 1)]
    assert rig.drv.servo_state() == "ready"


# --- A6: выключение -----------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["servo_off", "park_at_home", "park_from_away"])
def test_servo_off_and_park_done_off(make_rig: Callable[..., _Rig], how: str) -> None:
    rig = make_rig()
    if how == "park_from_away":
        _move_off_home(rig)
    rig.connect()
    rig.servo(True)
    rig.tick()
    assert rig.drv.servo_state() == "ready"
    if how == "servo_off":
        assert rig.call("servo", {"on": False}) == {"status": "ok"}
    else:
        result = _park_to_end(rig)  # возвращается сразу после тика, поставившего итог
        assert (result["state"], result["home"]) == ("done", "already" if how == "park_at_home" else "moved"), result
    assert rig.reg("TLM_SERVO") == 0
    assert rig.drv.servo_state() == "off"  # без следующего тика


def test_failed_servo_off_stays_locked(make_rig: Callable[..., _Rig]) -> None:
    rig = _ready_rig(make_rig)
    assert rig.drv.servo_state() == "ready"
    since = rig.mark()
    rig.set_reg("TLM_ACTIVITY", _BUSY)  # робот ответит на SERVO 0 отказом E_BUSY, связь цела
    assert rig.call("servo", {"on": False})["status"] == "error"
    assert rig.servo_writes(since) == [(0, False)]  # предусловие: запись ушла и не принята
    assert rig.drv.servo_state() == "locked"
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    rig.tick()
    assert rig.reg("TLM_SERVO") == 1
    assert rig.drv.servo_state() == "locked"
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED
    rig.set_reg("TLM_SERVO", 0)
    rig.tick()
    assert rig.drv.servo_state() == "off"


def test_refused_servo_on_stays_off(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.tick()
    rig.set_reg("TLM_ACTIVITY", _BUSY)  # робот ответит на SERVO 1 отказом
    assert rig.call("servo", {"on": True})["status"] == "error"
    assert rig.reg("TLM_SERVO") == 0
    assert rig.drv.servo_state() == "off"
    rig.tick()
    assert rig.drv.servo_state() == "off"


# --- A6б: «ВЫКЛ» исполнена, пока tick читает TLM -------------------------------------------------------


@pytest.mark.parametrize("params", [{}, _NULL], ids=["default", "servo_null"])
def test_servo_off_during_tlm_read_off(make_rig: Callable[..., _Rig], params: dict) -> None:
    rig = _ready_rig(make_rig, **params)
    assert rig.drv.servo_state() == "ready"
    seen = _during_tlm_read(rig, lambda: rig.call("servo", {"on": False}))
    rig.tick()
    # доказательство не-вакуумности: чтение вернуло 1, «ВЫКЛ» исполнена внутри него и дошла до робота
    assert seen == [(1, {"status": "ok"}, 0)]
    assert rig.drv.servo_state() == "off"


# --- A7: связи нет; виды без серво ---------------------------------------------------------------------


@pytest.mark.parametrize("how", ["never_connected", "disconnect", "drop_seen_by_tick", "drop_seen_by_call"])
def test_not_connected_none(make_rig: Callable[..., _Rig], how: str) -> None:
    if how == "never_connected":
        rig = make_rig()
    else:
        rig = _ready_rig(make_rig)
        assert rig.drv.servo_state() == "ready"  # предусловие: было что забыть
        if how == "disconnect":
            bounded(rig.drv.disconnect, _CALL_S)
        else:
            getattr(rig, how)()
    assert rig.drv.is_connected is False
    assert rig.drv.servo_state() is None


@pytest.mark.parametrize("how", ["manual_connect", "tick_reconnect"])
def test_new_connection_forgets_old_ready(make_rig: Callable[..., _Rig], how: str) -> None:
    rig = _ready_rig(make_rig)
    assert rig.drv.servo_state() == "ready"
    rig.drop_seen_by_tick()
    if how == "manual_connect":
        rig.connect()  # без тика после подключения
    else:
        rig.reconnect_by_tick()
    assert rig.drv.is_connected is True
    assert rig.drv.servo_state() == "off"


class _NoServoDriver(BaseDeviceDriver):
    """Вид без серво: берёт ``servo_state`` базы, ничего не переопределяя."""

    kind = "no_servo"


def test_base_driver_has_no_servo() -> None:
    entry = DeviceEntry(id="plain", name="plain", kind="no_servo", transport={"type": "tcp"})
    assert _NoServoDriver(entry).servo_state() is None


def test_vfd_driver_has_no_servo() -> None:
    """ПЧ подключён (мост поверх робота v1 на sim) — серво у вида всё равно нет."""
    clock = FakeClock()
    carrier = RobotDriver(
        DeviceEntry(
            id="robot_main",
            name="robot",
            kind="robot",
            transport={"type": "tcp"},
            params={"word_order": "little"},
        ),
        protocol=None,
        transport=FakeRobotTransport(RobotSimCore()),
        clock=clock.clock,
        sleep=clock.sleep,
    )
    carrier.connect()
    vfd = VfdDriver(
        DeviceEntry(
            id="vfd_belt",
            name="vfd",
            kind="vfd",
            protocol="gd20_bridge",
            transport={"type": "bridge", "bridge": "robot_main"},
            params={"freq_max_hz": 50.0, "default_freq_hz": 10.0},
        ),
        protocol=None,
        resolve_device=lambda _id: carrier,
        clock=clock.clock,
        sleep=clock.sleep,
    )
    try:
        assert vfd.connect() is True
        assert vfd.servo_state() is None
    finally:
        vfd.disconnect()
        carrier.disconnect()
