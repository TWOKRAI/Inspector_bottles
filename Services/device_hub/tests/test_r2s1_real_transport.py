"""R2-S1 на настоящих объектах: защёлка движения после обрыва, замеченного не тиком (находка 1 ревью стадии 5).

Purpose:
    Настоящие ``RobotDriverV2``, ``ModbusDevice``, ``ModbusSdkClient`` и pymodbus поверх TCP-сервера на
    ``127.0.0.1`` (порт от ОС) с ядром ``RobotSimCoreV2``. Подмен клиента и транспорта нет: приёмка A4 R2-S1 проверяла
    этот путь поддельным ``_Link``, который после ошибки сам отдаёт ``is_connected = False``.

    1. «Серво ВКЛ», 2 задания в очереди, сервер рвёт связь на чтении TLM операции ``get_telemetry`` (не тик),
       контроллер остаётся с ``TLM_SERVO = 1``, тик переподключается, затем 3 тика: SERVO 0 ушёл, SERVO 1 — ни разу,
       оба задания сняты, ни одного ``CVT_JOB`` роботу, защёлка стоит.
    2. Стоп оператора при переподключении и при повторном «Подключить», пока робот едет (``on_connect.servo: false``):
       ответ — не «нет связи», кадр ``STOP_REQ`` на проводе.

    Каждый вызов, способный повиснуть, — в потоке-демоне со сроком (``run``). Ожидаемые значения — литералы.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.registry.entry import DeviceEntry
from Services.modbus.tests.test_r2s1a_transport_acceptance import Call, Frame, LoopbackServer, run
from Services.robot_comm.server.sim_core_v2 import RobotSimCoreV2

_DEV = "rv2"
_CMD_SEQ = 0x1001  # блок команды: [seq, opcode, argc, args...]
_STOP_REQ = 0x1021
_TLM_PROTO_VER = 0x1040  # первое слово блока TLM: его читает любое чтение телеметрии
_TLM_ACTIVITY = 0x1043
_TLM_SERVO = 0x1049
_OP_CVT_JOB = 0x20
_OP_SERVO = 0x41
_JOB = {"x_mm": 300.0, "y_mm": 0.0, "e_capture": 0}


def _commands(frames: list[Frame], opcode: int) -> list[tuple[int, ...]]:
    """Аргументы команд ``opcode``, записанных роботу."""
    return [f.values[3:] for f in frames if f.fc == 16 and f.addr == _CMD_SEQ and f.values[1:2] == (opcode,)]


def _wait(pred: Callable[[], object], deadline_s: float, what: str) -> None:
    end = time.monotonic() + deadline_s
    while not pred():
        assert time.monotonic() < end, f"не дождались за {deadline_s} с: {what}"
        time.sleep(0.02)


class _Sim:
    """Ядро sim v2 за TCP-сервером; поток тиков ядра."""

    def __init__(self) -> None:
        self.core = RobotSimCoreV2()
        self.server = LoopbackServer(self.core)
        self.errors: list[BaseException] = []
        self.frozen = threading.Event()  # ядро не тикает: команды не исполняются, ACK не приходит
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._tick, name="r2s1-real-sim", daemon=True)
        self._thread.start()

    def _tick(self) -> None:
        last = time.perf_counter()
        while not self._stop.is_set():
            time.sleep(0.01)
            now = time.perf_counter()
            if self.frozen.is_set():
                last = now
                continue
            with self.server.store_lock:
                try:
                    self.core.tick(min(now - last, 0.1))
                except BaseException as exc:  # noqa: BLE001 — тест увидит в errors
                    self.errors.append(exc)
                    return
            last = now

    def reg(self, address: int) -> int:
        with self.server.store_lock:
            return int(self.core.regs[address])

    def close(self) -> None:
        self._stop.set()
        self._thread.join(2.0)
        self.server.close()


class _Rec:
    """``publish`` драйвера: все значения ``last_error`` по порядку."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._errors: list[str] = []

    def __call__(self, path: str, payload: Any) -> None:
        if path == f"devices.state.{_DEV}.last_error":
            with self._lock:
                self._errors.append(payload)

    def errors(self) -> list[str]:
        with self._lock:
            return list(self._errors)


@contextmanager
def _rig(params: dict | None = None) -> Iterator[tuple[_Sim, RobotDriverV2, _Rec]]:
    """Драйвер с параметрами по умолчанию (``on_connect.servo: false``); транспорт строит сам драйвер."""
    sim = _Sim()
    scope = open_scope("r2s1-real", budget_s=6.0)
    rec = _Rec()
    entry = DeviceEntry(
        id=_DEV,
        name=_DEV,
        kind="robot",
        protocol="delta_v2",
        transport={
            "type": "tcp",
            "host": "127.0.0.1",
            "port": sim.server.port,
            "unit_id": 2,
            "timeout_sec": 4.0,
            "retries": 1,
        },
        params=dict(params or {}),
    )
    drv = RobotDriverV2(entry, None, publish=rec, spawn=scope.spawn)
    try:
        assert run(drv.connect, 60.0) is True
        drv.desired_connected = True  # в приложении его ставит плагин
        yield sim, drv, rec
        assert sim.errors == [], f"ядро sim упало: {sim.errors}"
    finally:
        Call(drv.disconnect)._thread.join(20.0)
        scope.close()
        sim.close()


def _call(drv: RobotDriverV2, op: str, args: dict | None = None) -> dict:
    return run(lambda: drv.call(op, dict(args or {})), 30.0)


def _reconnect(drv: RobotDriverV2) -> None:
    end = time.monotonic() + 20.0
    while not drv.is_connected:
        assert time.monotonic() < end, "драйвер не переподключился за 20 с"
        run(lambda: drv.tick(None), 20.0)
        time.sleep(0.2)


def _drop_on_get_telemetry(sim: _Sim, drv: RobotDriverV2, kind: str) -> dict:
    """Сервер рвёт связь на чтении TLM операции ``get_telemetry`` (путь не тика). Возврат: ответ операции."""
    rule = sim.server.on_next(lambda f: f.addr == _TLM_PROTO_VER, kind)
    reply = _call(drv, "get_telemetry")
    assert rule.entered.is_set(), "чтение TLM не дошло до сервера"
    return reply


@pytest.mark.parametrize("kind", ["fin", "rst"])
def test_drop_seen_by_operation_latches_and_queued_jobs_never_reach_robot(kind: str) -> None:
    with _rig() as (sim, drv, rec):
        assert _call(drv, "servo", {"on": True}) == {"status": "ok"}
        _wait(lambda: sim.reg(_TLM_SERVO) == 1, 5.0, "TLM_SERVO = 1 после «ВКЛ»")
        assert _call(drv, "enqueue_job", _JOB) == {"status": "ok", "queue_len": 1}
        assert _call(drv, "enqueue_job", _JOB) == {"status": "ok", "queue_len": 2}
        accepted_before = sim.server.accepted

        reply = _drop_on_get_telemetry(sim, drv, kind)
        assert reply["status"] == "error", reply
        assert sim.reg(_TLM_SERVO) == 1  # контроллер вернулся с включённым серво
        mark = sim.server.mark()

        _reconnect(drv)
        for _ in range(3):
            run(lambda: drv.tick(None), 20.0)
            time.sleep(0.1)

        frames = sim.server.frames(mark)
        assert sim.server.accepted == accepted_before + 1  # ровно одно новое TCP-соединение
        assert _commands(frames, _OP_SERVO) == [(0,)]  # SERVO 0 один раз, SERVO 1 — ни разу
        assert _commands(frames, _OP_CVT_JOB) == []
        assert sim.reg(_TLM_SERVO) == 0
        assert "после подключения сняты задания: 2, возвраты: 0; включите серво" in rec.errors()
        assert _call(drv, "enqueue_job", _JOB) == {
            "status": "error",
            "message": "робот остановлен: включите серво",
            "queue_len": 0,
        }
        # после «ВКЛ» снятые задания не исполняются
        assert _call(drv, "servo", {"on": True}) == {"status": "ok"}
        for _ in range(3):
            run(lambda: drv.tick(None), 20.0)
            time.sleep(0.1)
        assert _commands(sim.server.frames(mark), _OP_CVT_JOB) == []


def _stop_frames(sim: _Sim, mark: int) -> list[Frame]:
    return [f for f in sim.server.frames(mark) if f.fc in (6, 16) and f.addr == _STOP_REQ]


@pytest.mark.parametrize("kind", ["fin", "rst"])
@pytest.mark.parametrize("how", ["request_stop", "disconnect"])
def test_stop_after_drop_with_default_servo_writes_one_stop_req(how: str, kind: str) -> None:
    """Гарантия R2-S1a A13 при умолчании ``servo: false``: защёлка стоп после обрыва не прячет."""
    with _rig() as (sim, drv, _rec):
        _drop_on_get_telemetry(sim, drv, kind)
        mark = sim.server.mark()
        if how == "request_stop":
            run(lambda: drv.request_stop(time.monotonic() + 20.0), 30.0)
        else:
            run(drv.disconnect, 30.0)
        time.sleep(0.5)
        assert len(_stop_frames(sim, mark)) == 1


def _move(drv: RobotDriverV2, sim: _Sim) -> None:
    """Робот едет: jog_step на 40 мм — прошивка занята, поток драйвера при этом не живёт."""
    assert _call(drv, "servo", {"on": True}) == {"status": "ok"}
    assert _call(drv, "jog_step", {"dx": 40.0, "dy": 0.0, "spd": 5})["status"] == "ok"
    _wait(lambda: sim.reg(_TLM_ACTIVITY) != 0, 5.0, "робот sim едет")


@pytest.mark.parametrize("kind", ["fin", "rst"])
def test_operator_stop_during_reconnect_while_robot_moves_is_not_refused(kind: str) -> None:
    """Стоп посреди переподключения тиком: проба держится сервером, стоп ждёт замок устройства и уходит."""
    with _rig() as (sim, drv, _rec):
        _move(drv, sim)
        _drop_on_get_telemetry(sim, drv, kind)
        held = sim.server.on_next(lambda f: f.fc in (3, 4), "ok", hold=True)  # первое чтение нового соединения
        ticking = Call(lambda: _reconnect(drv))
        assert held.entered.wait(15.0), "переподключение не дошло до сервера"
        mark = sim.server.mark()
        stopping = Call(lambda: drv.call("stop", {"level": "HARD"}))
        time.sleep(0.5)
        held.release.set()
        reply = stopping.result(30.0)
        ticking.join(30.0)
        assert reply["status"] == "ok", reply
        assert len(_stop_frames(sim, mark)) >= 1


def test_operator_stop_after_repeated_connect_while_robot_moves_is_not_refused() -> None:
    """Повторное «Подключить» при подключённом драйвере, пока робот едет: стоп после него и во время него уходит."""
    with _rig() as (sim, drv, _rec):
        _move(drv, sim)
        before_connect = sim.server.mark()
        held = sim.server.on_next(lambda f: f.fc in (3, 4), "ok", hold=True)
        connecting = Call(drv.connect)
        assert held.entered.wait(15.0), "повторное подключение не дошло до сервера"
        mark = sim.server.mark()
        during = Call(lambda: drv.call("stop", {"level": "SOFT"}))
        time.sleep(0.5)
        held.release.set()
        assert during.result(30.0)["status"] == "ok"
        assert connecting.result(60.0) is True
        assert len(_stop_frames(sim, mark)) >= 1
        mark = sim.server.mark()
        after = _call(drv, "stop", {"level": "HARD"})
        assert after["status"] == "ok", after
        assert len(_stop_frames(sim, mark)) == 1
        # повторное «Подключить» привод не трогает (Д4)
        assert _commands(sim.server.frames(before_connect), _OP_SERVO) == []


@pytest.mark.parametrize("command", ["robot_stop", "robot_abort"])
def test_repeated_device_connect_while_moving_succeeds_without_servo_and_stop_writes_once(
    tmp_path: Any, command: str
) -> None:
    """Через плагин хаба (стенд R2-S1d): ``servo: false``, робот едет, повторный ``device_connect`` удаётся без SERVO;
    затем ``robot_stop`` / ``robot_abort`` отвечают ``ok`` и пишут ровно один ``STOP_REQ`` уровня HARD (2)."""
    from Services.device_hub.tests.test_r2s1d_stop_gate_acceptance import (
        _PRESS,
        _PROBE_PARAM_ADDR,
        _connected,
        _levels,
        _moving,
        _start_motion,
    )

    with _connected(tmp_path, params={"on_connect": {"servo": False}}) as (hub, sim):
        assert hub.command("robot_servo", on=True) == {"status": "ok"}
        _start_motion(hub, sim)
        mark = sim.server.mark()
        errors_mark = hub.pub.mark()
        assert hub.command("device_connect")["status"] == "ok"
        _wait(
            lambda: any(f.addr == _PROBE_PARAM_ADDR for f in sim.server.frames(mark)), 10.0, "проба повторного connect"
        )
        _wait(lambda: hub.driver().is_connected, 10.0, "повторный connect кончился")
        time.sleep(0.3)
        assert hub.connect_failures(errors_mark) == 0
        assert hub.driver().is_connected is True
        assert _commands(sim.server.frames(mark), _OP_SERVO) == []
        assert _moving(sim), "предпосылка: робот ещё едет"
        mark = sim.server.mark()
        reply = hub.command(command, **_PRESS[command])
        assert reply["status"] == "ok", reply
        time.sleep(0.3)
        assert _levels(sim.server.frames(mark)) == [2]


def test_servo_on_during_reconnect_answers_not_connected_without_waiting_servo_lock() -> None:
    """Ревью a45c84682, 1: «ВКЛ», нажатое, пока переподключение держит замок серво (сервер держит SERVO 0 участка
    connect), отвечает «нет связи с роботом» за 1 с, а не после конца действий при подключении."""
    with _rig() as (sim, drv, _rec):
        assert _call(drv, "servo", {"on": True}) == {"status": "ok"}
        _wait(lambda: sim.reg(_TLM_SERVO) == 1, 5.0, "TLM_SERVO = 1 после «ВКЛ»")
        _drop_on_get_telemetry(sim, drv, "fin")
        held = sim.server.on_next(
            lambda f: f.fc == 16 and f.addr == _CMD_SEQ and f.values[1:2] == (_OP_SERVO,), "ok", hold=True
        )
        ticking = Call(lambda: _reconnect(drv))
        try:
            assert held.entered.wait(15.0), "SERVO 0 переподключения не дошёл до сервера"
            pressed = Call(lambda: drv.call("servo", {"on": True}))
            pressed._thread.join(1.0)
            answered_in_time = not pressed.alive()
        finally:
            held.release.set()
        ticking.join(30.0)
        assert answered_in_time, "«ВКЛ» ждало замок серво участка connect дольше 1 с"
        assert pressed.result(30.0) == {"status": "error", "message": "нет связи с роботом"}


@pytest.mark.parametrize("kind", ["fin", "rst"])
def test_servo_on_admitted_before_drop_answers_stale_text(kind: str) -> None:
    """Ревью a45c84682, 3: запись «ВКЛ», отклонённая сверкой сеанса R2-S1a, отвечает текстом ADR-DH-017."""
    from Services.device_hub.tests.test_r2s1a_link_drop_acceptance import _v2

    with _v2() as rig:
        rig.wait_robot_idle()
        mark, pending = rig.admitted_then_drop(lambda: rig.drv.call("servo", {"on": True}), kind)
        assert pending.result(30.0) == {
            "status": "error",
            "message": "связь с роботом прерывалась: включите серво ещё раз",
        }
        assert _commands(rig.srv.frames(mark), _OP_SERVO) == []


_OP_DO_SET = 0x42
_TLM_DO_MASK = 0x104B


def test_repeated_device_connect_on_idle_robot_keeps_drive_on(tmp_path: Any) -> None:
    """Д4 через плагин хаба, робот стоит: ``servo: false``, «ВКЛ», повторный ``device_connect`` не пишет SERVO и ничего
    не откладывает — после 1 с тиков серво включено (матрица N3: при едущем роботе снятая Д4 не видна — отложенное
    «ВЫКЛ» повторного подключения отбрасывается, на проводе ничего; виден только этот случай)."""
    from Services.device_hub.tests.test_r2s1d_stop_gate_acceptance import _PROBE_PARAM_ADDR, _connected

    with _connected(tmp_path, params={"on_connect": {"servo": False}}) as (hub, sim):
        assert hub.command("robot_servo", on=True) == {"status": "ok"}
        _wait(lambda: sim.core.regs[_TLM_SERVO] == 1, 5.0, "TLM_SERVO = 1 после «ВКЛ»")
        mark = sim.server.mark()
        errors_mark = hub.pub.mark()
        assert hub.command("device_connect")["status"] == "ok"
        _wait(
            lambda: any(f.addr == _PROBE_PARAM_ADDR for f in sim.server.frames(mark)), 10.0, "проба повторного connect"
        )
        _wait(lambda: hub.driver().is_connected, 10.0, "повторный connect кончился")
        time.sleep(1.0)  # тики хаба (0,1 с): отложенного «ВЫКЛ» нет
        assert hub.connect_failures(errors_mark) == 0
        assert _commands(sim.server.frames(mark), _OP_SERVO) == []
        assert sim.core.regs[_TLM_SERVO] == 1


@pytest.mark.parametrize(
    ("op", "args"), [("stop", {"level": "HARD"}), ("abort", {"mode": 2})], ids=["robot_stop", "robot_abort"]
)
def test_operator_stop_reaches_wire_while_connect_holds_servo_lock(op: str, args: dict) -> None:
    """Матрица N5: участок ``connect`` держит замок серво (SERVO 0 переподключения ждёт ACK: ядро sim заморожено на
    этой записи), стоп оператора доходит до провода не позже 1,0 с от нажатия и раньше 1,9 с от записи SERVO 0.

    Вторая граница — ревью раунд 2: SERVO 0 без ACK истекает через ``res_timeout_s`` (2,0 с), и замок отпускается сам;
    стоп, ждавший замок, пришёл бы не раньше этого срока."""
    at: dict[str, float] = {}

    def freeze_on_servo_write(f: Frame) -> bool:
        if f.fc == 16 and f.addr == _CMD_SEQ and f.values[1:2] == (_OP_SERVO,):
            at["servo"] = time.monotonic()
            sim.frozen.set()  # до записи в регистры: ядро команду не увидит, ACK не придёт
            return True
        return False

    def note_stop_frame(f: Frame) -> bool:
        if f.fc in (6, 16) and f.addr == _STOP_REQ:
            at["stop"] = time.monotonic()
            return True
        return False

    with _rig() as (sim, drv, _rec):
        assert _call(drv, "servo", {"on": True}) == {"status": "ok"}
        _wait(lambda: sim.reg(_TLM_SERVO) == 1, 5.0, "TLM_SERVO = 1 после «ВКЛ»")
        _drop_on_get_telemetry(sim, drv, "fin")
        rule = sim.server.on_next(freeze_on_servo_write, "ok")
        ticking = Call(lambda: _reconnect(drv))
        try:
            assert rule.entered.wait(15.0), "SERVO 0 переподключения не дошёл до сервера"
            time.sleep(0.1)  # connect ждёт ACK под замком серво
            mark = sim.server.mark()
            stop_rule = sim.server.on_next(note_stop_frame, "ok")
            pressed = Call(lambda: drv.call(op, dict(args)))
            _wait(lambda: _stop_frames(sim, mark) != [], 1.0, "STOP_REQ на проводе")
        finally:
            sim.frozen.clear()
        assert stop_rule.entered.is_set()
        assert at["stop"] - at["servo"] < 1.9, f"STOP_REQ через {at['stop'] - at['servo']:.2f} с после SERVO 0"
        assert pressed.result(30.0)["status"] == "ok"
        ticking.join(30.0)


def test_connect_waiting_servo_lock_writes_nothing_on_newer_session() -> None:
    """Ревью a45c84682, 4 (матрица R4): ручной ``connect`` прошёл пробу и ждёт замок серво; за это время связь
    снята и поднята заново (новый сеанс транспорта). DO_SET этого ``connect`` на новом соединении не уходит, connect
    отвечает неудачей именно по смене сеанса (``SessionChanged``), а не по снятой связи.

    Ревью раунд 2: вместо фиксированной паузы — ждём последнее чтение синхронизации (``PMIR_DICT`` после
    ``TLM_CFG_EPOCH``; метка совпала, записей нет): дальше ``connect`` берёт сеанс и ждёт замок."""
    from Services.robot_comm.core.protocol_v2 import REG

    def sync_done() -> bool:
        frames = sim.server.frames(mark)
        reads = [i for i, f in enumerate(frames) if f.fc in (3, 4)]
        epoch = next((i for i in reads if frames[i].addr == REG["TLM_CFG_EPOCH"]), None)
        return epoch is not None and any(frames[i].addr == REG["PMIR_DICT"] for i in reads if i > epoch)

    with _rig({"on_connect": {"servo": None, "do": {"1": True}}}) as (sim, drv, rec):
        with sim.server.store_lock:
            sim.core.regs[_TLM_DO_MASK] &= ~1  # DO1 снят: повторный connect пишет DO_SET
        drv._servo_lock.acquire()
        try:
            mark = sim.server.mark()
            connecting = Call(drv.connect)
            _wait(sync_done, 15.0, "последнее чтение синхронизации connect")
            time.sleep(0.3)  # ответ дошёл, connect взял сеанс и ждёт замок серво
            assert connecting.alive(), "connect кончился, не дождавшись замка серво"
            run(drv.transport.disconnect, 10.0)
            assert run(drv.transport.connect, 10.0) is True
            changed = sim.server.mark()
        finally:
            drv._servo_lock.release()
        assert connecting.result(30.0) is False
        assert _commands(sim.server.frames(changed), _OP_DO_SET) == []
        assert any("SessionChanged" in e for e in rec.errors()), rec.errors()
