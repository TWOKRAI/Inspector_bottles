"""R2-S1: тесты рисков автора — гонки Д3, Д2 и A15.

Purpose:
    Окна, которые слепая приёмка не открывает: «ВКЛ» оператора против отложенного «ВЫКЛ» тика, защёлка посреди
    постановки и возврата в очередь, поздние ответы прошлого подключения, исходы отложенной записи. Стенд — тот же,
    что в ``test_r2s1_servo_intent_acceptance.py``; гонка задаётся крючком, а не сном; вызов, который может встать,
    идёт в daemon-потоке со сроком.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.drivers.robot_driver_v2.state import RobotState
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import (
    _BUSY,
    _IDLE,
    _JOB,
    _RETURN,
    JOB_REFUSED,
    RETURN_REFUSED,
    _busy_reconnect,
    _Rig,
)
from Services.robot_comm.core.protocol_v2 import ERR, OP, REG
from Services.robot_comm.errors import RobotNak

_JOIN_S = 10.0
_JOB_DROPPED = "задание снято: робот остановлен, включите серво"
_RETURN_DROPPED = "возврат снят: робот остановлен, включите серво"
_PARKED_REPLY = {"status": "error", "message": "робот остановлен: включите серво"}


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    scope = open_scope("r2s1haz", budget_s=6.0)
    rigs: list[_Rig] = []

    def factory(**params: Any) -> _Rig:
        rig = _Rig(scope.spawn, **params)
        rigs.append(rig)
        return rig

    try:
        yield factory
    finally:
        for rig in rigs:
            rig.link.on_read = None
            _in_thread(rig.drv.disconnect).join(_JOIN_S)
        assert list(scope.close().survivors) == []


class _Thread(threading.Thread):
    def __init__(self, target: Callable[[], Any]) -> None:
        super().__init__(daemon=True)
        self._call = target
        self.result: Any = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.result = self._call()
        except BaseException as exc:  # noqa: BLE001 — исход проверяет тест
            self.error = exc

    def value(self) -> Any:
        self.join(_JOIN_S)
        assert not self.is_alive(), "вызов не вернулся за срок"
        assert self.error is None, f"вызов бросил: {self.error!r}"
        return self.result


def _in_thread(target: Callable[[], Any]) -> _Thread:
    thread = _Thread(target)
    thread.start()
    return thread


def _on_servo_write(rig: _Rig, value: int, action: Callable[[], bool | None]) -> None:
    """Одноразовый крючок ДО записи команды SERVO ``value``. ``action`` вернул True — команда роботу не доходит."""
    original = rig.link.transaction
    armed = [True]

    def transaction(ops: list[tuple]) -> bool:
        written: dict[int, int] = {}
        for kind, address, data in ops:
            for i, word in enumerate([data] if kind == "w" else list(data)):
                written[address + i] = int(word)
        if armed[0] and written.get(REG["CMD_OPCODE"]) == OP["SERVO"] and written.get(REG["CMD_ARGS"]) == value:
            armed[0] = False
            if action():
                return True
        return original(ops)

    rig.link.transaction = transaction  # type: ignore[method-assign]


def _deferred_rig(rig: _Rig) -> int:
    """Занятое переподключение (отметка стоит), затем робот свободен. -> отметка команд до подключения."""
    since = _busy_reconnect(rig)
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    return since


# --- Д3: «ВКЛ» оператора против отложенного «ВЫКЛ» ----------------------------------------------------


def test_operator_on_between_tick_check_and_write_wins(make_rig: Callable[..., _Rig]) -> None:
    """Тик проверил отметку, но ещё не записал SERVO 0; «ВКЛ» из другого потока не должно оказаться перед ним."""
    rig = make_rig()
    since = _deferred_rig(rig)
    original = rig.drv.state.sync_cancelled
    operator: list[_Thread] = []

    def sync_cancelled() -> bool:
        if not operator:
            operator.append(_in_thread(lambda: rig.drv.call("servo", {"on": True})))
            operator[0].join(0.5)  # с замком серво «ВКЛ» стоит; без него успело бы записать до SERVO 0
        return original()

    rig.drv.state.sync_cancelled = sync_cancelled  # type: ignore[method-assign]
    _in_thread(rig.drv.tick).value()
    assert operator, "отметка не проверялась: окно не достигнуто"
    assert operator[0].value() == {"status": "ok"}
    rig.tick(3)
    assert rig.servo_values(since) == [0, 1]
    assert rig.reg("TLM_SERVO") == 1


def test_tick_does_not_wait_for_operator_servo(make_rig: Callable[..., _Rig]) -> None:
    """«ВКЛ» держит замок серво (запись идёт): тик не встаёт, пульс пишется, SERVO 0 не уходит ни тогда, ни после."""
    rig = make_rig()
    since = _deferred_rig(rig)
    writing, release = threading.Event(), threading.Event()

    def hold() -> None:
        writing.set()
        release.wait(_JOIN_S)

    _on_servo_write(rig, 1, hold)
    operator = _in_thread(lambda: rig.drv.call("servo", {"on": True}))
    assert writing.wait(_JOIN_S)
    since_log = len(rig.link.log)
    tick = _in_thread(rig.drv.tick)
    tick.join(3.0)
    blocked = tick.is_alive()
    beats = rig.heartbeats(since_log)
    release.set()
    assert not blocked, "тик встал на замке серво"
    assert beats == 1
    assert operator.value() == {"status": "ok"}
    rig.tick(3)
    assert rig.servo_values(since) == [1]


def test_deferred_off_busy_nak_is_retried_without_error(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    since = _deferred_rig(rig)
    _on_servo_write(rig, 0, lambda: rig.set_reg("TLM_ACTIVITY", _BUSY))  # занят после чтения TLM тиком
    errors = rig.drv.stats["tx_err"]
    rig.tick()
    assert rig.servo_writes(since) == [(0, False)]
    assert rig.drv.stats["tx_err"] == errors
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    rig.tick(3)
    assert rig.servo_writes(since) == [(0, False), (0, True)]


def test_deferred_off_timeout_keeps_mark_and_link(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig(res_timeout_s=0.1, longest_gap_s=0.05)
    since = _deferred_rig(rig)
    _on_servo_write(rig, 0, lambda: True)  # запись «прошла», ответа робота нет
    rig.tick()
    assert rig.drv.is_connected is True
    assert rig.servo_writes(since) == []
    rig.tick(2)
    assert rig.servo_writes(since) == [(0, True)]


def test_deferred_off_raw_oserror_loses_link(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    _deferred_rig(rig)

    def broken() -> None:
        raise OSError(10053, "сокет разорван")

    _on_servo_write(rig, 0, broken)
    snapshot = _in_thread(rig.drv.tick).value()
    assert snapshot["quality"] == "bad"
    assert rig.drv.is_connected is False


@pytest.mark.parametrize("stopper", ["request_disconnect", "request_stop"])
def test_deferred_off_is_not_written_after_stop(make_rig: Callable[..., _Rig], stopper: str) -> None:
    rig = make_rig()
    since = _deferred_rig(rig)
    if stopper == "request_stop":
        rig.drv.request_stop(time.monotonic() + 2.0)
    else:
        rig.drv.request_disconnect()
    since_log = len(rig.link.log)
    rig.tick(3)
    assert rig.heartbeats(since_log) >= 1  # тик дошёл до обмена
    assert rig.servo_writes(since) == []


# --- Д2: защёлка посреди постановки и возврата в очередь (в том числе A15) ----------------------------


def test_new_connection_during_enqueue_tlm_read_refuses_job(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)

    def reconnect() -> None:
        rig.drop_seen_by_call()
        assert rig.drv.connect() is True

    rig.link.on_read = reconnect
    assert _in_thread(lambda: rig.drv.call("enqueue_job", dict(_JOB))).value() == JOB_REFUSED
    assert rig.queues() == (0, 0)


def test_a15_latch_between_return_checks_and_append(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    original = rig.drv.state.enqueue_return

    def enqueue_return(item: tuple[float, float, float]) -> int | None:
        rig.servo(False)  # защёлка легла после ранних проверок операции
        return original(item)

    rig.drv.state.enqueue_return = enqueue_return  # type: ignore[method-assign]
    assert rig.call("return_job", _RETURN) == RETURN_REFUSED
    assert rig.queues() == (0, 0)


def test_a15_taken_return_is_not_requeued_under_latch(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    assert rig.call("return_job", _RETURN)["status"] == "ok"
    original = rig.drv.start_return

    def start_return(slot: Any, **kwargs: Any) -> dict:
        rig.servo(False)  # тик уже снял возврат из очереди
        return original(slot, **kwargs)

    rig.drv.start_return = start_return  # type: ignore[method-assign]
    since = rig.mark()
    rig.tick()
    assert rig.queues() == (0, 0)
    assert _RETURN_DROPPED in rig.leaf("last_error"), rig.leaf("last_error")
    assert rig.motion(since) == []
    assert rig.drv.returns_failed == 0


def test_taken_job_is_not_requeued_under_latch(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    assert rig.call("enqueue_job", _JOB)["status"] == "ok"
    state = rig.drv.state

    def refused_busy() -> None:
        begin = state.park_begin()  # пока задание у тика, защёлку может поставить только park
        state.park_end(begin.seq, True)
        raise RobotNak(ERR["E_BUSY"], None, "занят", None, ())

    original = rig.link.transaction

    def transaction(ops: list[tuple]) -> bool:
        words = {address: data for kind, address, data in ops if kind == "w"}
        blocks = {address: list(data) for kind, address, data in ops if kind != "w"}
        opcode = words.get(REG["CMD_OPCODE"])
        if opcode is None:
            opcode = next(
                (b[REG["CMD_OPCODE"] - a] for a, b in blocks.items() if 0 <= REG["CMD_OPCODE"] - a < len(b)), None
            )
        if opcode == OP["CVT_JOB"]:
            refused_busy()
        return original(ops)

    rig.link.transaction = transaction  # type: ignore[method-assign]
    rig.tick()
    assert rig.queues() == (0, 0)
    assert _JOB_DROPPED in rig.leaf("last_error"), rig.leaf("last_error")


def test_servo_on_started_before_drop_does_not_release_new_latch(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()

    def ack_arrives_late() -> None:
        rig.drop_seen_by_call()
        assert rig.drv.connect() is True  # новое подключение, пока «ВКЛ» не вернулось

    original = rig.drv.state.servo_on_done

    def servo_on_done(generation: int | None = None) -> bool:
        ack_arrives_late()
        return original(generation)

    rig.drv.state.servo_on_done = servo_on_done  # type: ignore[method-assign]
    assert _in_thread(lambda: rig.drv.call("servo", {"on": True})).value() == _PARKED_REPLY
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED


def test_link_reopened_inside_connect_counts_as_new(make_rig: Callable[..., _Rig]) -> None:
    """Обрыв между проверкой «подключён» на входе ``connect`` и открытием транспорта: это новое подключение."""
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    original = rig.drv.state.connect_begin

    def connect_begin() -> tuple[str, bool]:
        result = original()
        rig.link.disconnect()  # как ``_link_lost`` тика
        return result

    rig.drv.state.connect_begin = connect_begin  # type: ignore[method-assign]
    since = rig.mark()
    rig.connect()
    assert rig.servo_values(since) == [0]
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED


# --- переходы состояния ------------------------------------------------------------------------------


def _state() -> RobotState:
    return RobotState(clock=time.monotonic, queue_maxlen=4)


def _new_connection(state: RobotState, *, latch: bool, pending: bool) -> None:
    assert state.connect_begin()[0] == "go"
    state.connect_new(latch=latch, servo_off_pending=pending)
    assert state.connect_finish() is True
    state.connect_end()


_ITEM = (1.0, 2.0, 3.0, 4, None)


def test_tick_takes_nothing_while_connect_runs() -> None:
    state = _state()
    assert state.enqueue_job(_ITEM) == 1
    assert state.connect_begin()[0] == "go"
    assert state.take_next_action() == (None, None)
    state.connect_end()
    assert state.take_next_action() == (None, _ITEM)


def test_late_replies_of_previous_connection_change_nothing() -> None:
    state = _state()
    _new_connection(state, latch=True, pending=True)
    old = state.servo_off_pending()
    assert old == 1
    _new_connection(state, latch=True, pending=True)
    state.servo_off_done(old)
    assert state.servo_off_pending() == 2
    assert state.servo_on_done(old) is False
    assert state.enqueue_job(_ITEM) is None
    assert state.servo_on_done(2) is True
    assert state.servo_off_pending() is None
    assert state.enqueue_job(_ITEM) == 1


def test_disconnect_clears_deferred_mark() -> None:
    state = _state()
    _new_connection(state, latch=True, pending=True)
    state.disconnect_begin()
    assert state.servo_off_pending() is None


@pytest.mark.parametrize("connected", [True, False], ids=["parking", "no_link"])
def test_refused_servo_off_does_not_latch(connected: bool) -> None:
    state = _state()
    assert state.enqueue_job(_ITEM) == 1
    if connected:
        state.park_begin()  # занятость: идёт park
    refusal, jobs, returns = state.servo_off_admit(lambda: connected)
    assert refusal is not None
    assert (jobs, returns, state.job_queue_len()) == (0, 0, 1)
    assert state.enqueue_job(_ITEM) == 2
