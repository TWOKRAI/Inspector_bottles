"""Тесты рисков Task 2.15c (автор реализации): защёлка park «серво оставлено» и читатель серво без замка.

Purpose:
    Свойства, которые слепая приёмка (``test_park_keep_servo.py``) не держит отдельно; каждое краснеет, если снять своё:
    (1) C10 и ``null``: park с SERVO 0 (нет ключа, ``servo_off_on_stop: null``) — защёлку START не снимает, даже
        если робот сам поднял TLM_SERVO = 1; ``null`` — без WARNING;
    (2) порядок записей: ``park_end`` пишет вид защёлки раньше самой защёлки, снятие (``on_run_start``) — защёлку раньше
        вида; читатель без замка после любой записи видит ``"ready"``, не ``"locked"``;
    (3) порядок чтения ``servo_view``: защёлка раньше вида; снятие между чтениями (START, «ВКЛ» оператора) — снимок
        ``"ready"`` (повторное чтение защёлки), «ВЫКЛ» оператора между чтениями — не ``"ready"``;
    (4) повторный ``on_run_start`` — ``released: False``, записей роботу нет;
    (5) R215 Д6, порядок чтения ``park_keep_latched`` (``park_keep_view``): защёлка раньше вида; «ВЫКЛ» оператора между
        чтениями — ``False`` (защёлка стала строгой), снятие между чтениями — ``False`` (нет ложного «заблокировано»);
    (6) C19 (ревью ветки): START без связи не снимает — после обрыва, замеченного тактом (``on_connect`` с серво
        ``true`` и ``null``), при упавшем транспорте и ``_ready`` ещё True, и на уровне состояния без ``_ready``.
    Стенд — из приёмки R2-S1 (``_Rig``): настоящий драйвер, клиент и ядро sim v2, подменён только транспорт. Каждый
    вызов драйвера — в daemon-потоке с дедлайном (``_Rig`` зовёт ``bounded``).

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

from Services.device_hub.drivers.robot_driver_v2 import RobotState
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import _park_to_end, _Rig
from Services.device_hub.tests.test_servo_state_hazards import _spy_writes
from Services.robot_comm.tests.e2e_rig_v2 import bounded

_CALL_S = 20.0
_JOB = {"x_mm": 300.0, "y_mm": -250.0}
_KEEP: dict[str, Any] = {"servo_off_on_stop": False}
_LOGGER = "mpf.Services.device_hub.drivers.base"
_LATCH_FIELDS = ("_parked", "_parked_keep")

# литералы задачи
_JOB_REFUSED = {"status": "error", "message": "робот остановлен: включите серво", "queue_len": 0}
_RELEASED = {"status": "ok", "released": True}
_NOT_RELEASED = {"status": "ok", "released": False}


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    scope = open_scope("s215c_hz", budget_s=6.0)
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


def _armed(make_rig: Callable[..., _Rig], **params: Any) -> _Rig:
    """Подключённый робот, оператор включил серво, прошёл один тик (дома)."""
    rig = make_rig(**params)
    rig.connect()
    rig.servo(True)
    rig.tick()
    assert rig.reg("TLM_SERVO") == 1 and rig.drv.servo_state() == "ready"  # предусловие
    return rig


def _parked_keep(make_rig: Callable[..., _Rig]) -> _Rig:
    rig = _armed(make_rig, **_KEEP)
    result = _park_to_end(rig)
    assert (result["state"], result["servo"]) == ("done", True), result
    assert rig.drv.servo_state() == "ready"
    return rig


def _run_start(rig: _Rig) -> Any:
    return bounded(rig.drv.on_run_start, _CALL_S)


def _inside_servo_view(rig: _Rig, first: frozenset[str], action: Callable[[], Any]) -> list[Any]:
    """Один раз выполнить ``action`` ВНУТРИ ``servo_view``: сразу после первого чтения поля из ``first``.

    Крючок — на самом чтении атрибута (шпион по записям разорванное чтение не видит). -> журнал результатов action.
    """
    log: list[Any] = []
    armed = [True]

    class _ReadHook(RobotState):
        def __getattribute__(self, name: str) -> Any:
            value = super().__getattribute__(name)
            if armed and name in first:
                armed.clear()
                log.append(action())
            return value

    rig.drv.state.__class__ = _ReadHook
    return log


def _latch_snaps(seen: list[tuple[str, Any, str | None]]) -> list[tuple[str, Any, str | None]]:
    return [entry for entry in seen if entry[0] in _LATCH_FIELDS]


# --- (1) C10 и null: park с SERVO 0 START не снимает ---------------------------------------------------


@pytest.mark.parametrize("params", [{}, {"servo_off_on_stop": None}], ids=["no_key", "null"])
def test_c10_default_park_then_robot_servo_on_not_released(
    make_rig: Callable[..., _Rig], caplog: pytest.LogCaptureFixture, params: dict
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    rig = _armed(make_rig, **params)
    since = rig.mark()
    result = _park_to_end(rig)
    assert (result["state"], result["servo"]) == ("done", False), result
    assert rig.servo_values(since) == [0]
    rig.set_reg("TLM_SERVO", 1)  # робот сам поднял серво
    rig.tick()
    assert rig.drv.servo_state() == "locked"  # не-вакуумность: серво 1 по TLM, защёлка стоит
    since = rig.mark()
    assert _run_start(rig) == _NOT_RELEASED
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED
    rig.tick(3)
    assert rig.motion(since) == []
    assert rig.servo_writes(since) == []
    assert [r.getMessage() for r in caplog.records if "servo_off_on_stop" in r.getMessage()] == []


# --- (2) порядок записей ---------------------------------------------------------------------------------


def test_keep_park_writes_kind_before_latch(make_rig: Callable[..., _Rig]) -> None:
    """Итог park «серво оставлено»: после каждой записи защёлки и её вида снимок — ``"ready"``."""
    rig = _armed(make_rig, **_KEEP)
    seen = _spy_writes(rig)
    result = _park_to_end(rig)
    assert (result["state"], result["servo"]) == ("done", True), result
    snaps = _latch_snaps(seen)
    # не-вакуумность: обе записи итога park пойманы
    assert ("_parked_keep", True, "ready") in snaps, snaps
    assert ("_parked", True, "ready") in snaps, snaps
    assert [snap for _name, _value, snap in snaps] == ["ready"] * len(snaps), snaps


def test_release_writes_latch_before_kind_and_is_once(make_rig: Callable[..., _Rig]) -> None:
    """START: после каждой записи снятия снимок — ``"ready"``; второй START ничего не меняет и роботу не пишет."""
    rig = _parked_keep(make_rig)
    seen = _spy_writes(rig)
    log_mark = len(rig.link.log)
    assert _run_start(rig) == _RELEASED
    snaps = _latch_snaps(seen)
    assert ("_parked", False, "ready") in snaps, snaps
    assert ("_parked_keep", False, "ready") in snaps, snaps
    assert [snap for _name, _value, snap in snaps] == ["ready"] * len(snaps), snaps
    assert _run_start(rig) == _NOT_RELEASED
    assert [entry for entry in rig.link.log[log_mark:] if entry[0] == "write"] == []
    rig.assert_new_job_reaches_robot()


# --- (3) порядок чтения servo_view -----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["run_start", "operator_on"])
def test_unlatch_between_reads_is_ready(make_rig: Callable[..., _Rig], how: str) -> None:
    """Снятие защёлки между чтением защёлки и чтением её вида: снимок ``"ready"``, не ложное ``"locked"``."""
    rig = _parked_keep(make_rig)

    def unlatch() -> Any:
        if how == "run_start":
            return rig.drv.on_run_start()
        return rig.drv.call("servo", {"on": True})

    log = _inside_servo_view(rig, frozenset({"_parked"}), unlatch)
    interrupted = bounded(rig.drv.servo_state, _CALL_S)
    assert log == [_RELEASED if how == "run_start" else {"status": "ok"}]  # не-вакуумность: снятие внутри снимка
    assert interrupted == "ready"
    rig.assert_new_job_reaches_robot()


def test_operator_off_between_reads_is_not_ready(make_rig: Callable[..., _Rig]) -> None:
    """После первого чтения — «ВЫКЛ» оператора, TLM_SERVO = 1 извне и такт: защёлка уже не вида keep — ``"locked"``."""
    rig = _parked_keep(make_rig)

    def off_then_robot_on() -> dict:
        reply = rig.drv.call("servo", {"on": False})
        rig.set_reg("TLM_SERVO", 1)
        rig.drv.tick()
        return reply

    log = _inside_servo_view(rig, frozenset({"_servo_tlm"}), off_then_robot_on)
    interrupted = bounded(rig.drv.servo_state, _CALL_S)
    assert log == [{"status": "ok"}]
    assert interrupted == "locked"
    assert rig.drv.servo_state() == "locked"
    assert _run_start(rig) == _NOT_RELEASED


def test_keep_park_finish_between_reads_is_ready(make_rig: Callable[..., _Rig]) -> None:
    """Итог park «серво оставлено» между чтениями защёлки и вида: защёлка читается первой — снимок ``"ready"``."""
    rig = _armed(make_rig, **_KEEP)
    reply = rig.call("park")
    assert reply.get("status") == "ok" and reply.get("accepted") is True, reply
    seq = reply["seq"]

    def finish_park() -> list[dict]:
        rig.drv.tick()  # дома: простой -> дом -> серво за один такт
        return [v for v in rig.leaf("park") if v["seq"] == seq and v["state"] in ("done", "failed")]

    log = _inside_servo_view(rig, frozenset(_LATCH_FIELDS), finish_park)
    interrupted = bounded(rig.drv.servo_state, _CALL_S)
    assert len(log) == 1 and [(v["state"], v["servo"]) for v in log[0]] == [("done", True)], log
    assert interrupted == "ready"
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED  # защёлка стоит: снимок не обошёл её


# --- (5) порядок чтения park_keep_latched (R215 Д6) --------------------------------------------------------


def test_operator_off_between_keep_reads_is_not_keep(make_rig: Callable[..., _Rig]) -> None:
    """«ВЫКЛ» оператора между двумя чтениями ``park_keep_latched``: защёлка стала строгой — снимок ``False``.

    Защёлка читается первой, её вид — после: «ВЫКЛ» пишет вид раньше защёлки, второе чтение видит новый вид. Обратный
    порядок чтения отдал бы старый вид (``True``: «START снимет»), а START такую защёлку уже не снимает (C11).
    """
    rig = _parked_keep(make_rig)
    assert bounded(rig.drv.park_keep_latched, _CALL_S) is True  # не-вакуумность: мягкая защёлка стоит

    log = _inside_servo_view(rig, frozenset(_LATCH_FIELDS), lambda: rig.drv.call("servo", {"on": False}))
    interrupted = bounded(rig.drv.park_keep_latched, _CALL_S)
    assert log == [{"status": "ok"}]  # не-вакуумность: «ВЫКЛ» прошло внутри снимка
    assert interrupted is False
    assert rig.drv.park_keep_latched() is False
    rig.set_reg("TLM_SERVO", 1)  # робот сам поднял серво: защёлка всё равно строгая
    rig.tick()
    assert rig.drv.servo_state() == "locked"
    assert _run_start(rig) == _NOT_RELEASED


@pytest.mark.parametrize("how", ["run_start", "operator_on"])
def test_unlatch_between_keep_reads_is_not_keep(make_rig: Callable[..., _Rig], how: str) -> None:
    """Снятие мягкой защёлки между двумя чтениями ``park_keep_latched``: снимок ``False``, не ложное «заблокировано».

    Хаб зовёт ``park_keep_latched`` после ``servo_state() == "ready"``: ``True`` здесь дало бы причину «движение
    заблокировано» после START / «серво ВКЛ», хотя задание уже доходит до робота.
    """
    rig = _parked_keep(make_rig)

    def unlatch() -> Any:
        if how == "run_start":
            return rig.drv.on_run_start()
        return rig.drv.call("servo", {"on": True})

    log = _inside_servo_view(rig, frozenset(_LATCH_FIELDS), unlatch)
    interrupted = bounded(rig.drv.park_keep_latched, _CALL_S)
    assert log == [_RELEASED if how == "run_start" else {"status": "ok"}]  # не-вакуумность: снятие внутри снимка
    assert interrupted is False
    rig.assert_new_job_reaches_robot()


# --- (6) C19 (ревью ветки): START без связи защёлку не снимает -----------------------------------------------


@pytest.mark.parametrize("on_connect", [{"servo": True}, {"servo": None}], ids=["servo_true", "servo_null"])
def test_c19_start_while_link_down_keeps_latch_over_reconnect(make_rig: Callable[..., _Rig], on_connect: dict) -> None:
    """Обрыв, замеченный тактом -> START: ``released: False``; после переподключения задание отказано, роботу 0."""
    rig = _armed(make_rig, **_KEEP, on_connect=on_connect)
    result = _park_to_end(rig)
    assert (result["state"], result["servo"]) == ("done", True), result
    assert rig.drv.park_keep_latched() is True  # не-вакуумность: мягкая защёлка, последний TLM_SERVO = 1
    rig.drop_seen_by_tick()
    assert _run_start(rig) == _NOT_RELEASED
    rig.set_reg("TLM_SERVO", 0)  # робот без связи потерял серво: старый TLM = 1 — уже ложь
    rig.reconnect_by_tick()
    rig.tick()
    since = rig.mark()
    assert rig.call("enqueue_job", _JOB) == _JOB_REFUSED
    rig.tick(2)
    assert rig.motion(since) == []


def test_c19_transport_lost_while_ready_start_not_released(make_rig: Callable[..., _Rig]) -> None:
    """Транспорт упал, такт не заметил (``_ready`` ещё True): START не снимает; связь вернулась — снимает.

    Держит проверку ``is_connected`` в ``on_run_start``: одной проверки ``_ready`` в состоянии здесь мало.
    """
    rig = _parked_keep(make_rig)
    rig.link._connected = False  # поле транспорта-двойника, не драйвера: обрыв без такта
    assert rig.drv.state.ready is True and rig.drv.is_connected is False  # не-вакуумность: окно «_ready, связи нет»
    assert _run_start(rig) == _NOT_RELEASED
    assert rig.drv.park_keep_latched() is True
    rig.link._connected = True
    assert _run_start(rig) == _RELEASED


def test_c19_state_release_needs_ready() -> None:
    """Уровень состояния (без драйвера): мягкая защёлка, серво 1, но ``_ready`` ложно -> ``False``, защёлка цела."""
    st = RobotState(clock=lambda: 0.0, queue_maxlen=16)
    st.set_ready(True)
    assert st.servo_on_done() is True  # серво 1 по своей записи, защёлки нет
    begin = st.park_begin()
    assert st.park_end(begin.seq, True, keep=True) == (True, 0, 0)
    assert st.park_keep_view() is True  # не-вакуумность: мягкая защёлка
    st.set_ready(False)
    assert st.release_park_keep() is False
    assert st.park_keep_view() is True
    st.set_ready(True)
    assert st.release_park_keep() is True
    assert st.park_keep_view() is False
