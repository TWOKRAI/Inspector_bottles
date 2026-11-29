"""Тесты рисков Task 2.15a (автор реализации): ``servo_state()`` драйвера робота v2 на границах переходов.

Purpose:
    Свойства, которые слепая приёмка (``test_servo_state.py``) не держит отдельно; каждое краснеет, если снять своё:
    (1) отложенное «серво ВЫКЛ» тика даёт ``"off"`` в том же такте (решение лида);
    (2) новое подключение после ``"ready"`` не оставляет старое значение: ни до первого тика (``servo: null`` —
        без защёлки), ни через TLM, прочитанный до нового подключения (метка);
    (3) порядок записей: читатель без замка не видит ``"ready"`` ни между какими двумя записями нового подключения
        (в том числе между ``_ready = True`` и постановкой защёлки);
    (4) повторное «Подключить» без нового подключения значение не сбрасывает.
    Стенд — из приёмки R2-S1 (``_Rig``): настоящий драйвер, клиент и ядро sim v2, подменён только транспорт. Каждый
    вызов драйвера — в daemon-потоке с дедлайном (``_Rig`` зовёт ``bounded``).

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.drivers.robot_driver_v2 import RobotState
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import _Rig
from Services.robot_comm.core.protocol_v2 import REG
from Services.robot_comm.tests.e2e_rig_v2 import bounded

_IDLE, _BUSY = 0, 1  # TLM_ACTIVITY
_CALL_S = 20.0
_NULL = {"on_connect": {"servo": None}}


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    scope = open_scope("s215a_hz", budget_s=6.0)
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
    rig = make_rig(**params)
    rig.connect()
    rig.servo(True)
    rig.tick()
    assert rig.drv.servo_state() == "ready"  # предусловие: было что забыть
    return rig


def _inside_tlm_read(rig: _Rig, action: Callable[[], Any]) -> list[tuple[int, Any]]:
    """Один раз выполнить ``action`` внутри чтения блока TLM (регистры сняты, ответ драйверу ещё не отдан).

    -> журнал ``(TLM_SERVO, который вернёт это чтение; результат action)``; пустой — чтения не было.
    """
    seen: list[tuple[int, Any]] = []
    original = rig.link.read_registers
    armed = [True]

    def read_registers(address: int, count: int = 1) -> list[int]:
        values = original(address, count)
        if armed and address <= REG["TLM_SERVO"] < address + count:
            armed.clear()
            seen.append((values[REG["TLM_SERVO"] - address], action()))
        return values

    rig.link.read_registers = read_registers
    return seen


def _spy_writes(rig: _Rig) -> list[tuple[str, Any, str | None]]:
    """После КАЖДОЙ записи атрибута состояния драйвера — снимок ``servo_state()`` читателя без замка.

    Снимок берётся в потоке писателя, пока его секция замка состояния ещё держится: так виден любой промежуток между
    двумя записями одной секции. ``servo_state()`` с замком повис бы здесь — вызовы драйвера идут под ``bounded``.
    -> журнал ``(имя атрибута, записанное значение, снимок)``.
    """
    seen: list[tuple[str, Any, str | None]] = []
    drv = rig.drv

    class _WriteSpy(RobotState):
        def __setattr__(self, name: str, value: Any) -> None:
            super().__setattr__(name, value)
            seen.append((name, value, drv.servo_state()))

    drv.state.__class__ = _WriteSpy
    return seen


# --- (1) отложенное «ВЫКЛ» тика -------------------------------------------------------------------------


def test_deferred_servo_off_is_off_in_the_same_tick(make_rig: Callable[..., _Rig]) -> None:
    """Тик прочитал TLM_SERVO = 1 и в том же такте записал отложенный SERVO 0 с ACK: ``"off"`` без второго тика."""
    rig = _ready_rig(make_rig)
    rig.drop_seen_by_tick()
    rig.set_reg("TLM_ACTIVITY", _BUSY)  # занят при переподключении: SERVO 0 откладывается
    rig.reconnect_by_tick()
    rig.tick()
    assert rig.drv.servo_state() == "locked"  # предусловие: защёлка, серво робота ещё 1
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    since = rig.mark()
    rig.tick()  # один такт: TLM_SERVO = 1 прочитан, затем отложенный SERVO 0
    assert rig.servo_writes(since) == [(0, True)]  # предусловие: запись ушла в этом такте и принята
    assert rig.reg("TLM_SERVO") == 0
    assert rig.drv.servo_state() == "off"


# --- (2) новое подключение забывает старое значение ------------------------------------------------------


@pytest.mark.parametrize("how", ["manual_connect", "tick_reconnect"])
def test_new_connect_forgets_ready_without_latch(make_rig: Callable[..., _Rig], how: str) -> None:
    """``servo: null`` — защёлки нет и SERVO не пишется: ``"off"`` до первого TLM держит только сброс серво.

    Снимок — в момент записи готовности: тик переподключения в том же такте читает первый TLM нового подключения
    (TLM_SERVO = 1 -> ``"ready"`` законно), поэтому смотреть после тика поздно.
    """
    rig = _ready_rig(make_rig, **_NULL)
    rig.drop_seen_by_tick()
    since = rig.mark()
    seen = _spy_writes(rig)
    if how == "manual_connect":
        rig.connect()
    else:
        rig.reconnect_by_tick()
    assert rig.servo_writes(since) == []  # предусловие: ПК серво не писал
    assert rig.reg("TLM_SERVO") == 1  # предусловие: серво робота всё ещё включено
    assert rig.drv.is_connected is True
    # готовность нового подключения записана один раз, и в этот миг старого "ready" уже нет
    assert [snap for name, value, snap in seen if name == "_ready" and value is True] == ["off"], seen
    if how == "manual_connect":
        assert rig.drv.servo_state() == "off"  # нового TLM ещё не было
        rig.tick()
    assert rig.drv.servo_state() == "ready"  # первый TLM нового подключения


def test_tlm_read_before_new_connect_is_dropped(make_rig: Callable[..., _Rig]) -> None:
    """TLM_SERVO = 1, прочитанный старым соединением, не ставит значение после нового подключения (метка сброса)."""
    rig = _ready_rig(make_rig)

    def reconnect() -> bool:
        rig.link.disconnect()  # обрыв, которого драйвер ещё не видел
        return rig.drv.connect()  # новое подключение: SERVO 0 и защёлка

    seen = _inside_tlm_read(rig, reconnect)
    rig.tick()
    # не-вакуумность: чтение вернуло 1, новое подключение прошло внутри него и выключило серво робота
    assert seen == [(1, True)]
    assert rig.reg("TLM_SERVO") == 0
    assert rig.drv.servo_state() == "off"


# --- (3) порядок записей нового подключения --------------------------------------------------------------


@pytest.mark.parametrize("how", ["manual_connect", "tick_reconnect"])
def test_lock_free_reader_never_sees_ready_during_new_connect(make_rig: Callable[..., _Rig], how: str) -> None:
    """После каждой записи нового подключения снимок — None или ``"off"``; ``"ready"`` не мелькает ни разу."""
    rig = _ready_rig(make_rig)
    rig.drop_seen_by_tick()
    seen = _spy_writes(rig)
    if how == "manual_connect":
        rig.connect()
    else:
        rig.reconnect_by_tick()
    snaps = [snap for _name, _value, snap in seen]
    # не-вакуумность: снимок снят сразу после записи готовности и сразу после постановки защёлки
    assert ("_ready", True, "off") in seen, seen
    assert ("_parked", True, "off") in seen, seen
    assert "ready" not in snaps, seen
    assert rig.drv.servo_state() == "off"


# --- (4) повторное «Подключить» --------------------------------------------------------------------------


@pytest.mark.parametrize("expected", ["ready", "locked"])
def test_repeated_connect_keeps_servo_state(make_rig: Callable[..., _Rig], expected: str) -> None:
    """«Подключить» на живой связи — не новое подключение: значение серво остаётся, тика между нет."""
    if expected == "ready":
        rig = _ready_rig(make_rig)
    else:
        rig = make_rig()
        rig.connect()
        rig.set_reg("TLM_SERVO", 1)  # робот сам, защёлка стоит
        rig.tick()
        assert rig.drv.servo_state() == "locked"
    since = rig.mark()
    rig.connect()
    assert rig.servo_writes(since) == []  # предусловие: повторный connect SERVO не пишет
    assert rig.drv.servo_state() == expected
