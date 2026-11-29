"""Слепая приёмка R2-S1: «Отключить» и «Серво ВЫКЛ» не отменяются сами; привод включает только оператор.

Purpose:
    A1–A14 и A16 из ``plans/robot-protocol-v2/tasks/R2-S1.md`` (A15 — тесты рисков developer). Стенд — настоящий
    ``RobotDriverV2`` + настоящий ``RobotClientV2`` + настоящее ядро ``RobotSimCoreV2``; подменён только транспорт
    (``_Link``): после ошибки обмена ``is_connected = False``, как у ``ModbusDevice``. Один тест идёт по TCP
    (``E2eRig`` + настоящий ``ModbusDevice``). Наблюдается эффект: команды mailbox, записанные роботу, регистры sim,
    ответы ``call``, публикации ``last_error`` / ``park``, ``snapshot()``. Значения — литералы задачи.

Public API:
    Только тесты ``test_*``.

Stability: lite

Ожидание на коде ДО реализации (записано до первого прогона):
    RED   a1 (оба), a1 по TCP — умолчание сегодня ``servo: true``, при ``TLM_SERVO = 1`` SERVO не пишется вовсе.
    RED   a2 — защёлки после подключения нет, задание принимается.
    RED   a3 — предусловие «после A1» (``TLM_SERVO = 0``) не выполнено; сам «ВКЛ -> задание» сегодня работает.
    RED   a4 (оба) — переподключение не пишет SERVO 0 и не снимает очереди.
    RED   a5, a9_off — переподключение шлёт SERVO 1.
    RED   a6 — «ВЫКЛ» очереди не снимает.
    GREEN a7 — повторный connect SERVO не пишет (поведение сохраняется).
    RED   a8 (все) — нет защёлки и отложенного выключения.
    GREEN a9_connect — ``servo: true`` работает как раньше.
    GREEN a10 (оба) — ``servo: null`` работает как раньше.
    RED   a11 — C-38: тик открывает связь после «Отключить».
    GREEN a12 — ручной connect после «Отключить» работает.
    RED   a13 (оба) — упавший «ВЫКЛ» очереди не снимает.
    RED   a14 — защёлки по «ВЫКЛ» нет, задание принимается.
    RED   a16_not_home — park после подключения едет домой и кончается ``done``.
    GREEN a16_at_home — дома park кончается ``done``.
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.tests.conftest import FakeClock
from Services.modbus.sdk.errors import ModbusConnectionError, ModbusIOError
from Services.robot_comm.core.client_v2 import ClientV2Config, RobotClientV2
from Services.robot_comm.core.protocol_v2 import OP, REG
from Services.robot_comm.core.registers import ROBOT_UNIT_ID
from Services.robot_comm.server.sim_core_v2 import RobotSimCoreV2
from Services.robot_comm.tests.e2e_rig_v2 import E2eRig, bounded

# --- литералы задачи ----------------------------------------------------------------------------------

TEXT_PARKED = "робот остановлен: включите серво"
JOB_REFUSED = {"status": "error", "message": "робот остановлен: включите серво", "queue_len": 0}
RETURN_REFUSED = {"status": "error", "message": "робот остановлен: включите серво", "return_queue_len": 0}
JOG_REFUSED = {"status": "error", "message": "робот остановлен: включите серво"}
DROPPED_ON_CONNECT = "после подключения сняты задания: 2, возвраты: 1; включите серво"
DROPPED_ON_SERVO_OFF = "серво выключено оператором: сняты задания: 2, возвраты: 1"

# --- стенд --------------------------------------------------------------------------------------------

DEV = "r2s1"
_JOB = {"x_mm": 300.0, "y_mm": -250.0}
_RETURN = {"x_mm": 350.0, "y_mm": -150.0, "z_mm": -90.0}
_JOG_STEP = {"dx": 10, "dy": 0, "spd": 20}
_MOTION = frozenset(name for name in ("PTP_MOVE", "HOME", "JOG_STEP", "JOG_CONT", "CVT_JOB", "SC_RUN") if name in OP)
_OP_NAMES = {code: name for name, code in OP.items()}
_CALL_S = 20.0
_CONNECT_S = 30.0
_SCOPE_BUDGET_S = 6.0
_PARK_S = 30.0
_IDLE, _BUSY, _FAULT = 0, 1, 5  # TLM_ACTIVITY


class _Link:
    """Транспорт поверх ядра sim v2: пишет в журнал всё, что ушло роботу; ошибка обмена рвёт связь."""

    def __init__(self, core: RobotSimCoreV2) -> None:
        self.core = core
        self._connected = False
        self._lock = threading.RLock()
        self.log: list[tuple[str, int]] = []  # ("connect"|"read"|"write", адрес)
        self.commands: list[tuple[str, tuple[int, ...], bool]] = []  # (опкод, аргументы, ACK)
        self.lost_commands: list[str] = []  # команды, запись которых упала
        self.fail_next = False  # следующая операция падает
        self.fail_opcode: str | None = None  # падает запись команды этого опкода
        self.on_read: Callable[[], None] | None = None  # одноразовый крючок после чтения (вне замка)

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect(self) -> bool:
        self.log.append(("connect", 0))
        self._connected = True
        return True

    def disconnect(self) -> None:
        self._connected = False

    def get_status(self) -> dict[str, Any]:
        return {"state": "connected" if self._connected else "disconnected"}

    def _check(self) -> None:
        if not self._connected:
            raise ModbusConnectionError("r2s1: нет соединения")
        if self.fail_next:
            self.fail_next = False
            self._connected = False
            raise ModbusIOError("r2s1: инъекция сбоя обмена")

    def read_registers(self, address: int, count: int = 1) -> list[int]:
        with self._lock:
            self._check()
            self.log.append(("read", address))
            self.core.tick()
            values = self.core.read(address, count)
        hook, self.on_read = self.on_read, None
        if hook is not None:
            hook()
        return values

    def transaction(self, ops: list[tuple]) -> bool:
        with self._lock:
            self._check()
            written: dict[int, int] = {}
            for kind, address, value in ops:
                words = [value] if kind == "w" else list(value)
                for i, word in enumerate(words):
                    written[address + i] = int(word)
            opcode = written.get(REG["CMD_OPCODE"])
            if opcode is not None and _OP_NAMES.get(opcode) == self.fail_opcode:
                self.lost_commands.append(self.fail_opcode)
                self.fail_opcode = None
                self._connected = False
                raise ModbusIOError("r2s1: инъекция сбоя записи команды")
            for address, word in written.items():
                self.log.append(("write", address))
                self.core.write(address, [word])
            if written.get(REG["CMD_FLAG"]) == 1:
                name = _OP_NAMES.get(self.core.regs[REG["CMD_OPCODE"]], "?")
                argc = self.core.regs[REG["CMD_ARGC"]]
                args = tuple(self.core.read(REG["CMD_ARGS"], argc))
                self.core.tick()  # mailbox разобран сразу: исход команды известен
                self.commands.append((name, args, self.core.regs[REG["RES_STATUS"]] == 1))
            return True


class _HookClock(FakeClock):
    """Часы драйвера с одноразовым крючком на следующий вызов ``clock()``."""

    def __init__(self) -> None:
        super().__init__()
        self.t = 100.0
        self.hook: Callable[[], None] | None = None

    def clock(self) -> float:
        hook, self.hook = self.hook, None
        if hook is not None:
            hook()
        return self.t


def _entry(port: int = 1, **params: Any) -> DeviceEntry:
    # сторож робота выключен (метка 7 заставляет синхронизацию записать это): «занят» в sim держится сам
    base: dict[str, Any] = {
        "robot_params": {"P_WDG_TIMEOUT_MS": 0},
        "config_epoch": 7,
        "client_poll_interval_s": 0.001,
    }
    base.update(params)
    return DeviceEntry(
        id=DEV,
        name=DEV,
        kind="robot",
        protocol="delta_v2",
        transport={"type": "tcp", "host": "127.0.0.1", "port": port, "unit_id": ROBOT_UNIT_ID},
        params=base,
    )


class _Rig:
    def __init__(self, spawn: Any, **params: Any) -> None:
        self.core = RobotSimCoreV2()
        self.link = _Link(self.core)
        self.clock = _HookClock()
        self._pub_lock = threading.Lock()
        self.published: list[tuple[str, Any]] = []
        self.drv = RobotDriverV2(
            _entry(**params),
            None,
            transport=self.link,
            publish=self._publish,
            clock=self.clock.clock,
            sleep=self.clock.sleep,
            spawn=spawn,
        )

    def _publish(self, path: str, payload: Any) -> None:
        with self._pub_lock:
            self.published.append((path, copy.deepcopy(payload)))

    def leaf(self, name: str) -> list[Any]:
        with self._pub_lock:
            return [p for path, p in self.published if path == f"devices.state.{DEV}.{name}"]

    # --- действия ---

    def connect(self) -> None:
        assert bounded(self.drv.connect, _CONNECT_S) is True, f"connect: {self.leaf('last_error')}"

    def call(self, op: str, args: dict | None = None) -> dict:
        return bounded(lambda: self.drv.call(op, dict(args or {})), _CALL_S)

    def tick(self, n: int = 1) -> None:
        for _ in range(n):
            bounded(self.drv.tick, _CALL_S)

    def servo(self, on: bool) -> None:
        reply = self.call("servo", {"on": on})
        assert reply == {"status": "ok"}, f"servo on={on}: {reply}"

    def drop_seen_by_tick(self) -> None:
        self.link.fail_next = True
        self.tick()
        assert self.link.is_connected is False and self.drv.is_connected is False

    def drop_seen_by_call(self) -> None:
        self.link.fail_next = True
        assert self.call("get_telemetry")["status"] == "error"
        assert self.link.is_connected is False

    def reconnect_by_tick(self) -> None:
        self.drv.desired_connected = True  # в приложении ставит плагин
        self.clock.t += 3.0  # порог переподключения 2.0 с
        self.tick()
        assert self.drv.is_connected is True, f"тик не переподключился: {self.leaf('last_error')}"

    def queue_two_jobs_one_return(self) -> None:
        for _ in range(2):
            reply = self.call("enqueue_job", _JOB)
            assert reply["status"] == "ok", reply
        reply = self.call("return_job", _RETURN)
        assert reply["status"] == "ok", reply
        assert self.queues() == (2, 1)

    # --- наблюдение ---

    def queues(self) -> tuple[int, int]:
        snap = bounded(self.drv.snapshot, 5.0)
        return snap["queue_len"], snap["return_queued"]

    def mark(self) -> int:
        return len(self.link.commands)

    def servo_writes(self, since: int) -> list[tuple[int, bool]]:
        """(значение SERVO, ACK) всех команд SERVO, ушедших роботу после отметки."""
        return [(args[0], ack) for name, args, ack in self.link.commands[since:] if name == "SERVO"]

    def servo_values(self, since: int) -> list[int]:
        return [value for value, _ack in self.servo_writes(since)]

    def motion(self, since: int) -> list[str]:
        return [name for name, _args, _ack in self.link.commands[since:] if name in _MOTION]

    def heartbeats(self, since_log: int) -> int:
        return sum(1 for kind, address in self.link.log[since_log:] if kind == "write" and address == REG["HB_PC"])

    def reg(self, name: str) -> int:
        return self.core.regs[REG[name]]

    def set_reg(self, name: str, value: int) -> None:
        self.core.regs[REG[name]] = value

    def assert_new_job_reaches_robot(self) -> None:
        """Парная проверка: наблюдение движения живо — новое задание доходит до робота."""
        since = self.mark()
        reply = self.call("enqueue_job", _JOB)
        assert reply["status"] == "ok", reply
        self.tick()
        assert self.motion(since) == ["CVT_JOB"]


@pytest.fixture
def make_rig() -> Iterator[Callable[..., _Rig]]:
    scope = open_scope("r2s1", budget_s=_SCOPE_BUDGET_S)
    rigs: list[_Rig] = []

    def factory(**params: Any) -> _Rig:
        rig = _Rig(scope.spawn, **params)
        rigs.append(rig)
        return rig

    try:
        yield factory
    finally:
        for rig in rigs:
            rig.clock.hook = None
            rig.link.on_read = None
            try:
                bounded(rig.drv.disconnect, _CALL_S)
            except Exception:  # noqa: BLE001 — уборка не подменяет исключение теста
                pass
        report = scope.close()
        assert list(report.survivors) == [], f"выжившие потоки области теста: {list(report.survivors)}"


# --- A1–A3: первое подключение ------------------------------------------------------------------------


@pytest.mark.parametrize("params", [{}, {"on_connect": {"do": {}}}], ids=["no_on_connect", "on_connect_without_servo"])
def test_a1_first_connect_writes_servo_off_never_on(make_rig: Callable[..., _Rig], params: dict) -> None:
    rig = make_rig(**params)
    assert rig.reg("TLM_SERVO") == 1
    rig.connect()
    rig.tick(3)
    values = rig.servo_values(0)
    assert 0 in values, f"SERVO 0 не ушёл: {values}"
    assert 1 not in values, f"ушёл SERVO 1: {values}"
    assert rig.reg("TLM_SERVO") == 0


def test_a1_over_tcp_real_modbus_device() -> None:
    """Настоящие драйвер, ``ModbusDevice``, TCP и sim: после подключения серво выключено, задание отказано."""
    scope = open_scope("r2s1tcp", budget_s=_SCOPE_BUDGET_S)
    try:
        with E2eRig() as e2e:
            drv = RobotDriverV2(_entry(e2e.port), None, publish=lambda _p, _v: None, spawn=scope.spawn)
            try:
                assert e2e.read("TLM_SERVO") == [1]
                assert bounded(drv.connect, 60.0) is True
                assert e2e.read("TLM_SERVO") == [0]
                assert bounded(lambda: drv.call("enqueue_job", dict(_JOB)), _CALL_S) == JOB_REFUSED
            finally:
                bounded(drv.disconnect, _CALL_S)
    finally:
        assert list(scope.close().survivors) == []


def test_a2_after_first_connect_motion_is_refused(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    since = rig.mark()
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED
    assert rig.call("return_job", _RETURN) == RETURN_REFUSED
    assert rig.call("jog_step", _JOG_STEP) == JOG_REFUSED
    rig.tick(3)
    assert rig.motion(since) == []
    # парная проверка: после «ВКЛ» та же команда уходит и видна наблюдению
    rig.servo(True)
    assert rig.call("jog_step", _JOG_STEP)["status"] == "ok"
    assert rig.motion(since) == ["JOG_STEP"]


def test_a3_operator_servo_on_allows_jobs(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    assert rig.reg("TLM_SERVO") == 0  # состояние «после A1»
    rig.servo(True)
    assert rig.reg("TLM_SERVO") == 1
    rig.assert_new_job_reaches_robot()


# --- A4–A7 --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("drop", ["drop_seen_by_tick", "drop_seen_by_call"])
def test_a4_reconnect_turns_servo_off_and_drops_queues(make_rig: Callable[..., _Rig], drop: str) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    rig.queue_two_jobs_one_return()
    getattr(rig, drop)()
    since = rig.mark()
    rig.reconnect_by_tick()
    values = rig.servo_values(since)
    assert 0 in values, f"SERVO 0 не ушёл: {values}"
    assert 1 not in values, f"ушёл SERVO 1: {values}"
    assert DROPPED_ON_CONNECT in rig.leaf("last_error"), rig.leaf("last_error")
    rig.servo(True)
    rig.tick(5)
    assert rig.motion(since) == []
    assert rig.queues() == (0, 0)
    rig.assert_new_job_reaches_robot()


def test_a5_operator_off_survives_reconnect(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    since = rig.mark()
    rig.servo(False)
    rig.drop_seen_by_tick()
    rig.reconnect_by_tick()
    rig.tick(3)
    values = rig.servo_values(since)
    assert values[:1] == [0], f"наблюдение: «ВЫКЛ» оператора не записано: {values}"
    assert 1 not in values, f"после «ВЫКЛ» ушёл SERVO 1: {values}"
    assert rig.reg("TLM_SERVO") == 0


def test_a6_operator_off_drops_queues_and_latches(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    rig.queue_two_jobs_one_return()
    rig.servo(False)
    assert DROPPED_ON_SERVO_OFF in rig.leaf("last_error"), rig.leaf("last_error")
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED
    assert rig.queues() == (0, 0)


def test_a7_repeated_connect_keeps_servo_and_jobs(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    since, since_log = rig.mark(), len(rig.link.log)
    rig.connect()
    rig.tick(2)
    assert len(rig.link.log) > since_log  # наблюдение живо: probe читал робота
    assert rig.servo_writes(since) == []
    assert rig.reg("TLM_SERVO") == 1
    rig.assert_new_job_reaches_robot()


# --- A8: подключение к занятому роботу ----------------------------------------------------------------


def _busy_reconnect(rig: _Rig) -> int:
    """«ВКЛ», обрыв, робот занят и ``TLM_SERVO = 1``, переподключение тиком. -> отметка команд до подключения."""
    rig.connect()
    rig.servo(True)
    rig.drop_seen_by_tick()
    rig.set_reg("TLM_ACTIVITY", _BUSY)
    assert rig.reg("TLM_SERVO") == 1
    since = rig.mark()
    rig.reconnect_by_tick()
    return since


@pytest.mark.parametrize("free_state", [_IDLE, _FAULT], ids=["idle", "fault"])
def test_a8_busy_robot_servo_off_is_deferred_once(make_rig: Callable[..., _Rig], free_state: int) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    rig.drop_seen_by_tick()
    rig.set_reg("TLM_ACTIVITY", _BUSY)
    since, errors_before = rig.mark(), rig.drv.stats["tx_err"]
    rig.reconnect_by_tick()
    since_log = len(rig.link.log)
    rig.tick(3)
    assert rig.heartbeats(since_log) >= 3  # тики шли
    assert rig.servo_writes(since) == []
    assert rig.drv.stats["tx_err"] == errors_before
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED
    assert rig.call("return_job", _RETURN) == RETURN_REFUSED
    rig.set_reg("TLM_ACTIVITY", free_state)
    rig.tick(3)
    assert rig.servo_writes(since) == [(0, True)]
    assert rig.reg("TLM_SERVO") == 0
    rig.tick(3)
    assert rig.servo_writes(since) == [(0, True)]


def test_a8_repeated_connect_keeps_deferred_off(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    since = _busy_reconnect(rig)
    rig.connect()
    assert rig.servo_writes(since) == []
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    rig.tick(4)
    assert rig.servo_writes(since) == [(0, True)]


def test_a8_operator_on_while_busy_refused_and_off_stays(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    _busy_reconnect(rig)
    assert rig.call("servo", {"on": True})["status"] == "error"
    since = rig.mark()
    rig.tick(2)
    assert rig.servo_writes(since) == []
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    rig.tick(4)
    assert rig.servo_writes(since) == [(0, True)]


def test_a8_operator_on_before_tick_wins(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    _busy_reconnect(rig)
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED  # предусловие: защёлка нового подключения стоит
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    rig.servo(True)
    since, since_log = rig.mark(), len(rig.link.log)
    rig.tick(4)
    assert rig.heartbeats(since_log) >= 4  # тики шли
    assert rig.servo_writes(since) == []
    assert rig.reg("TLM_SERVO") == 1


@pytest.mark.parametrize("servo_at_connect", [1, 0], ids=["servo_on_at_connect", "servo_off_at_connect"])
def test_a8_old_deferred_mark_does_not_fire(make_rig: Callable[..., _Rig], servo_at_connect: int) -> None:
    rig = make_rig()
    _busy_reconnect(rig)
    assert rig.call("enqueue_job", _JOB) == JOB_REFUSED  # предусловие: отметка стоит
    rig.drop_seen_by_call()
    rig.set_reg("TLM_ACTIVITY", _IDLE)
    rig.set_reg("TLM_SERVO", servo_at_connect)
    rig.connect()  # новое подключение к свободному роботу
    rig.set_reg("TLM_SERVO", 1)  # без операции servo, до первого тика
    since, since_log = rig.mark(), len(rig.link.log)
    rig.drv.desired_connected = True
    rig.tick(4)
    assert rig.heartbeats(since_log) >= 4  # тики шли
    assert rig.servo_writes(since) == []
    assert rig.reg("TLM_SERVO") == 1


# --- A9, A10: явные on_connect.servo ------------------------------------------------------------------


def test_a9_servo_true_enables_on_connect(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig(on_connect={"servo": True})
    rig.set_reg("TLM_SERVO", 0)
    rig.connect()
    assert rig.servo_writes(0) == [(1, True)]
    assert rig.reg("TLM_SERVO") == 1
    rig.assert_new_job_reaches_robot()


def test_a9_servo_true_operator_off_survives_reconnect(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig(on_connect={"servo": True})
    rig.connect()
    since = rig.mark()
    rig.servo(False)
    rig.drop_seen_by_tick()
    rig.reconnect_by_tick()
    rig.tick(3)
    values = rig.servo_values(since)
    assert values[:1] == [0], f"наблюдение: «ВЫКЛ» оператора не записано: {values}"
    assert 1 not in values, f"после «ВЫКЛ» ушёл SERVO 1: {values}"
    assert rig.reg("TLM_SERVO") == 0


@pytest.mark.parametrize("servo_before", [0, 1])
def test_a10_servo_null_writes_nothing_and_accepts_jobs(make_rig: Callable[..., _Rig], servo_before: int) -> None:
    rig = make_rig(on_connect={"servo": None})
    rig.set_reg("TLM_SERVO", servo_before)
    rig.connect()
    assert "PARAM_SET" in [name for name, _a, _k in rig.link.commands]  # наблюдение живо
    assert rig.servo_writes(0) == []
    assert rig.reg("TLM_SERVO") == servo_before
    assert rig.call("enqueue_job", _JOB) == {"status": "ok", "queue_len": 1}


# --- A11, A12: «Отключить» ----------------------------------------------------------------------------


def _operator_disconnect(rig: _Rig) -> None:
    rig.drv.request_disconnect()
    rig.drv.disconnect()


def test_a11_tick_does_not_connect_after_disconnect(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig(on_connect={"do": {"1": True}})
    rig.connect()
    rig.drop_seen_by_tick()
    rig.set_reg("TLM_SERVO", 1)
    rig.set_reg("TLM_DO_MASK", 0)
    rig.drv.desired_connected = True
    rig.clock.t += 3.0
    marks: list[tuple[int, int]] = []

    def between_check_and_connect() -> None:
        bounded(lambda: _operator_disconnect(rig), _CALL_S)
        marks.append((len(rig.link.log), rig.mark()))

    rig.clock.hook = between_check_and_connect
    rig.tick()
    assert len(marks) == 1, "крючок часов не сработал: окно не достигнуто"
    since_log, since = marks[0]
    assert rig.link.log[since_log:] == [], "после «Отключить» тик трогал связь"
    assert rig.link.commands[since:] == []
    assert rig.drv.is_connected is False
    assert rig.link.is_connected is False
    # парная проверка: то же наблюдение видит открытие связи, чтения, SERVO и DO при обычном подключении
    rig.connect()
    kinds = {kind for kind, _address in rig.link.log[since_log:]}
    assert kinds == {"connect", "read", "write"}
    names = [name for name, _args, _ack in rig.link.commands[since:]]
    assert "SERVO" in names and "DO_SET" in names, names


def test_a12_manual_connect_after_disconnect(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    bounded(lambda: _operator_disconnect(rig), _CALL_S)
    assert rig.drv.is_connected is False
    since_log = len(rig.link.log)
    rig.connect()
    assert rig.drv.is_connected is True
    assert ("connect", 0) in rig.link.log[since_log:]


# --- A13, A14 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", ["nak", "link"])
def test_a13_failed_servo_off_still_latches(make_rig: Callable[..., _Rig], failure: str) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    rig.queue_two_jobs_one_return()
    since = rig.mark()
    if failure == "nak":
        rig.set_reg("TLM_ACTIVITY", _BUSY)  # робот ответит E_BUSY
    else:
        rig.link.fail_opcode = "SERVO"
    reply = rig.call("servo", {"on": False})
    assert reply["status"] == "error", reply
    if failure == "nak":
        assert rig.servo_writes(since) == [(0, False)]
        rig.set_reg("TLM_ACTIVITY", _IDLE)
        assert rig.call("enqueue_job", _JOB) == JOB_REFUSED
    else:
        assert rig.link.lost_commands == ["SERVO"]
        assert rig.call("enqueue_job", _JOB)["status"] == "error"
    assert rig.queues() == (0, 0)
    assert DROPPED_ON_SERVO_OFF in rig.leaf("last_error"), rig.leaf("last_error")


def test_a14_latch_during_enqueue_tlm_read(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    rig.servo(True)
    off_replies: list[dict] = []
    rig.link.on_read = lambda: off_replies.append(rig.call("servo", {"on": False}))
    reply = rig.call("enqueue_job", _JOB)  # без e_capture: читает TLM
    assert off_replies == [{"status": "ok"}], f"«ВЫКЛ» внутри чтения TLM не отработал: {off_replies}"
    assert reply["status"] == "error", reply
    assert reply["message"] == TEXT_PARKED
    since = rig.mark()
    rig.servo(True)
    rig.tick(5)
    assert rig.motion(since) == []
    rig.assert_new_job_reaches_robot()


# --- A16: park при защёлке ----------------------------------------------------------------------------


def _move_off_home(rig: _Rig) -> None:
    """Увести робота из дома до подключения драйвера — отдельным клиентом над тем же ядром sim."""
    link = _Link(rig.core)
    link.connect()
    client = RobotClientV2(link, ClientV2Config.from_dict({"poll_interval_s": 0.001}))
    x_before = rig.reg("TLM_X")
    bounded(client.probe, _CALL_S)
    result = bounded(lambda: client.jog_step(80.0, 0.0, 0.0, 0.0, 50), _CALL_S)
    bounded(lambda: client.wait_done(result.seq), _CALL_S)
    assert rig.reg("TLM_X") == x_before + 800  # +80 мм в шагах провода 0.1 мм


def _park_to_end(rig: _Rig) -> dict:
    reply = rig.call("park")
    assert reply.get("status") == "ok" and reply.get("accepted") is True, f"park не принят: {reply}"
    seq = reply["seq"]
    end = time.monotonic() + _PARK_S
    while time.monotonic() < end:
        rig.tick()
        done = [v for v in rig.leaf("park") if v["seq"] == seq and v["state"] in ("done", "failed")]
        if done:
            return done[-1]
        time.sleep(0.005)
    raise AssertionError(f"park не дошёл до итога за {_PARK_S} с: {rig.leaf('park')[-1:]}")


def test_a16_park_under_latch_away_from_home_fails_without_motion(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    _move_off_home(rig)
    rig.connect()
    pose_before = (rig.reg("TLM_X"), rig.reg("TLM_Y"))
    since = rig.mark()
    result = _park_to_end(rig)
    assert (result["state"], result["reason"]) == ("failed", TEXT_PARKED), result
    rig.tick(3)
    assert rig.motion(since) == []
    assert (rig.reg("TLM_X"), rig.reg("TLM_Y")) == pose_before
    # парная проверка: после «ВКЛ» ход домой запускается и виден наблюдению
    rig.servo(True)
    assert _park_to_end(rig)["state"] == "done"
    assert rig.motion(since) != []


def test_a16_park_under_latch_at_home_is_done(make_rig: Callable[..., _Rig]) -> None:
    rig = make_rig()
    rig.connect()
    since = rig.mark()
    result = _park_to_end(rig)
    assert result["state"] == "done", result
    assert rig.motion(since) == []
