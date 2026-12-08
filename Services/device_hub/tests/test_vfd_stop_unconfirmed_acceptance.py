"""Слепая приёмка F1b: стоп ПЧ через мост не ждёт чужой обмен и не врёт об успехе. Написана ДО реализации.

Настоящие ``DeviceManager``, ``VfdDriver``, ``ModbusDevice`` и робот-носитель (v1 ``RobotDriver`` и v2
``RobotDriverV2`` с ``ExchangeLogTransport``). Подменён только SDK-клиент под ``ModbusDevice``: он умеет спать в чтении
(замок устройства занят 3,0 с), отказывать в записи mailbox ПЧ и изображать обрыв связи. Ожидания — литералы из
задания F1b. Адреса mailbox моста: 0x1200 RUN, 0x1201 DIR, 0x1202 FREQ (x100), 0x1203 RESET, 0x1204 FLAG.

Сторожа (зелёные и до реализации) названы ``test_guard_*``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.drivers.vfd_driver import VfdDriver
from Services.device_hub.manager import DeviceManager
from Services.device_hub.registry.entry import DeviceEntry
from Services.modbus.core.config import ModbusConfig
from Services.modbus.core.device import ModbusDevice
from Services.modbus.sdk.errors import ModbusConnectionError, ModbusDriverError, ModbusIOError
from Services.modbus.tests.conftest import FakeSdkClient
from Services.robot_comm.server.sim_core_v2 import RobotSimCoreV2

_VFD = "vfd_belt"
_ROBOT = "robot_main"

_T_BUSY = "ПЧ vfd_belt: стоп не подтверждён — мост занят"
_T_WRITE = "ПЧ vfd_belt: стоп не подтверждён — запись не прошла"
_T_NOLINK = "ПЧ vfd_belt: стоп не подтверждён — нет связи с мостом"
_T_RUN_REFUSED = "ПЧ vfd_belt: стоп не подтверждён — пуск отклонён"
_W_DROPPED = "ПЧ vfd_belt: незаписанный стоп снят отключением ПЧ"
_L_TICK_WRITTEN = "ПЧ vfd_belt: отложенный стоп записан"

_STOP = [(0x1200, 0), (0x1204, 1)]
_RESET = [(0x1200, 0), (0x1203, 1), (0x1204, 1)]
_RUN_20HZ = [(0x1202, 2000), (0x1201, 0), (0x1200, 1), (0x1204, 1)]

_PROBE = 0x0F00  # свободный регистр: «чужой обмен носителя», чтение которого спит
_HOLD_S = 3.0
_FAST_S = 0.5


def _unconfirmed(text: str) -> dict:
    return {"status": "error", "code": "stop_unconfirmed", "message": text, "error": text}


# --------------------------------------------------------------------------------------------------
# Стенд
# --------------------------------------------------------------------------------------------------


class _Sdk(FakeSdkClient):
    """SDK-клиент под настоящим ``ModbusDevice``. ``core`` — память робота v2 (sim), ``None`` — словарь регистров."""

    def __init__(self, core: Any = None) -> None:
        super().__init__()
        self.core = core
        self.core_lock = threading.Lock()
        self.link_down = False
        self.fail_vfd_writes = False
        self.vfd_log: list[tuple[int, int]] = []  # только дошедшие записи mailbox ПЧ
        self.hold_entered = threading.Event()
        self.hold_release = threading.Event()

    def connect(self) -> bool:
        if self.link_down:
            raise ModbusConnectionError("fake: нет связи")
        return super().connect()

    def drop_socket(self) -> None:
        self._connected = False

    def check_link(self) -> None:
        if self.link_down:
            raise ModbusConnectionError("fake: нет связи")

    def read_holding(self, address: int, count: int) -> list[int]:
        self.check_link()
        if address == _PROBE:
            self.hold_entered.set()
            self.hold_release.wait(_HOLD_S)
            return [0] * count
        if self.core is None:
            return super().read_holding(address, count)
        with self.core_lock:
            return list(self.core.read(address, count))

    def write_register(self, address: int, value: int) -> None:
        self.put(address, [value])

    def write_registers(self, address: int, values: list[int]) -> None:
        self.put(address, list(values))

    def put(self, address: int, values: list[int]) -> None:
        self.check_link()
        if 0x1200 <= address <= 0x1204:
            if self.fail_vfd_writes:
                raise ModbusIOError("fake: запись mailbox ПЧ не прошла")
            self.vfd_log.extend((address + i, v) for i, v in enumerate(values))
        if self.core is None:
            for i, v in enumerate(values):
                self.holding[address + i] = v
        else:
            with self.core_lock:
                self.core.write(address, values)


class _Rig:
    def __init__(self, manager: DeviceManager, sdk: _Sdk, device: ModbusDevice) -> None:
        self.manager = manager
        self.sdk = sdk
        self.device = device
        self.holder: threading.Thread | None = None

    @property
    def vfd(self) -> Any:
        return self.manager.get_driver(_VFD)

    # --- замок носителя ---

    def hold_lock(self) -> None:
        """Чужое чтение носителя занимает настоящий замок ``ModbusDevice`` на ``_HOLD_S`` секунд."""
        self.sdk.hold_entered.clear()
        self.sdk.hold_release.clear()
        self.holder = threading.Thread(target=self.device.read_holding, args=(_PROBE, 1), daemon=True)
        self.holder.start()
        assert self.sdk.hold_entered.wait(2.0), "чужое чтение не заняло замок"

    def release_lock(self) -> None:
        self.sdk.hold_release.set()
        if self.holder is not None:
            self.holder.join(5.0)
            assert not self.holder.is_alive(), "чужое чтение не вышло"
            self.holder = None

    # --- связь ---

    def drop_wire(self) -> None:
        """Обрыв на проводе: носитель замечает его своим чтением; клиент ПЧ остаётся."""
        self.sdk.link_down = True
        with pytest.raises(ModbusDriverError):
            self.device.read_holding(0, 1)
        assert self.vfd.is_connected is False

    def lose_link(self, how: str) -> None:
        if how == "wire_drop":
            self.drop_wire()
        else:  # носитель отключён: менеджер деградирует ПЧ (клиента у ПЧ нет)
            self.manager.disconnect(_ROBOT)
            assert self.vfd.is_connected is False

    def restore_link(self) -> None:
        self.sdk.link_down = False
        assert self.manager.connect(_ROBOT) is True

    # --- команды ---

    def call(self, op: str, args: dict | None = None) -> dict:
        return _timed(lambda: self.manager.call(_VFD, op, dict(args or {})))[0]

    def driver_call(self, op: str, args: dict | None = None) -> dict:
        """Мимо проверки связи менеджера: так ПЧ без связи зовут пауза (Д14) и хаб для ``stop`` (Д6)."""
        return _timed(lambda: self.vfd.call(op, dict(args or {})))[0]

    def pause(self, budget_s: float = 2.0) -> dict:
        return _timed(lambda: self.manager.pause_all(time.monotonic() + budget_s))[0][_VFD]

    def tick(self) -> Any:
        return _timed(self.vfd.tick)[0]

    def fail_stop(self) -> None:
        """«Стоп», чья запись не проходит; затем связь носителя восстановлена (ПЧ снова подключён)."""
        self.sdk.fail_vfd_writes = True
        self.call("stop")
        self.sdk.fail_vfd_writes = False
        assert self.device.connect() is True
        assert self.vfd.is_connected is True
        assert self.sdk.vfd_log == []


def _timed(fn: Callable[[], Any], deadline_s: float = 15.0) -> tuple[Any, float]:
    """Вызов в daemon-потоке с join по сроку -> (результат, длительность)."""
    box: dict[str, Any] = {}

    def body() -> None:
        started = time.monotonic()
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc
        box["elapsed"] = time.monotonic() - started

    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    thread.join(deadline_s)
    assert not thread.is_alive(), f"вызов не вернулся за {deadline_s} с"
    if "error" in box:
        raise box["error"]
    return box["value"], box["elapsed"]


@contextmanager
def _rig(carrier: str = "v1", *, vfd_params: dict | None = None, connect: bool = True) -> Iterator[_Rig]:
    core = RobotSimCoreV2() if carrier == "v2" else None
    sdk = _Sdk(core)
    device = ModbusDevice(ModbusConfig(host="127.0.0.1", port=1, unit_id=2), client=sdk)
    scope = open_scope("f1b-acc", budget_s=6.0)
    stop_sim = threading.Event()

    def tick_sim() -> None:
        while not stop_sim.wait(0.01):
            with sdk.core_lock:
                core.tick(0.01)

    if core is not None:
        threading.Thread(target=tick_sim, daemon=True).start()
    manager = DeviceManager(store=None, spawn=scope.spawn)
    manager.initialize()
    rig = _Rig(manager, sdk, device)
    try:
        robot = {"id": _ROBOT, "name": "Робот", "kind": "robot", "transport": {"type": "tcp"}, "params": {}}
        if carrier == "v2":
            robot["protocol"] = "delta_v2"
            manager.set_driver_options("robot", "delta_v2", transport=device)
        else:
            robot["params"] = {"word_order": "little"}
            manager.set_driver_options("robot", transport=device)
        manager.upsert(robot)
        manager.upsert(
            {
                "id": _VFD,
                "name": "ПЧ лента",
                "kind": "vfd",
                "protocol": "gd20_bridge",
                "transport": {"type": "bridge", "bridge": _ROBOT},
                "params": {"freq_max_hz": 50.0, "default_freq_hz": 10.0, **(vfd_params or {})},
            }
        )
        if connect:
            assert _timed(lambda: manager.connect(_ROBOT), 30.0)[0] is True
            assert manager.connect(_VFD) is True
            rig.vfd.desired_connected = True  # в жизни ставит супервизор плагина
        yield rig
    finally:
        sdk.hold_release.set()
        sdk.link_down = False
        sdk.fail_vfd_writes = False
        try:
            _timed(manager.shutdown, 30.0)
        finally:
            scope.close()
            stop_sim.set()


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def lines(self, level: int | None = None) -> list[str]:
        return [r.getMessage() for r in list(self.records) if level is None or r.levelno == level]


@contextmanager
def _logs() -> Iterator[_Capture]:
    handler = _Capture()
    root = logging.getLogger()
    old = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(old)


# --------------------------------------------------------------------------------------------------
# 1. Замок носителя занят 3,0 с
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("carrier", ["v1", "v2"])
def test_stop_with_carrier_lock_held_answers_fast_and_unconfirmed(carrier: str) -> None:
    with _rig(carrier) as rig:
        rig.hold_lock()

        reply, elapsed = _timed(lambda: rig.manager.call(_VFD, "stop", {}))

        assert elapsed < _FAST_S, f"стоп ждал чужой обмен {elapsed:.2f} с; ответ {reply}"
        assert reply == _unconfirmed(_T_BUSY)
        assert rig.vfd.stop_unconfirmed is True
        assert rig.vfd.stop_unconfirmed_text == _T_BUSY
        rig.release_lock()
        assert rig.sdk.vfd_log == []  # брошенный стоп сам, без такта и паузы, позже не дописывается


# --------------------------------------------------------------------------------------------------
# 2. Тексты «запись не прошла» и «нет связи с мостом»
# --------------------------------------------------------------------------------------------------


def test_stop_write_error_text_is_write_failed() -> None:
    with _rig() as rig:
        rig.sdk.fail_vfd_writes = True

        reply = rig.call("stop")

        assert reply == _unconfirmed(_T_WRITE)
        assert rig.vfd.stop_unconfirmed is True
        assert rig.vfd.stop_unconfirmed_text == _T_WRITE
        assert rig.sdk.vfd_log == []


@pytest.mark.parametrize(
    ("how", "text"),
    [
        pytest.param("wire_drop", _T_WRITE, id="client-present-dead-wire"),
        pytest.param("carrier_disconnected", _T_NOLINK, id="no-client"),
    ],
)
def test_stop_without_link_text_depends_on_client_presence(how: str, text: str) -> None:
    with _rig() as rig:
        rig.lose_link(how)

        reply = rig.driver_call("stop")

        assert reply == _unconfirmed(text)
        assert rig.sdk.vfd_log == []


# --------------------------------------------------------------------------------------------------
# 3. pause_all не подтверждается, пока стоп не записан
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("carrier", ["v1", "v2"])
def test_pause_is_error_while_lock_held_and_repeated_pause_writes_stop(carrier: str) -> None:
    with _rig(carrier) as rig:
        rig.hold_lock()

        first = rig.pause(1.0)
        assert first["status"] == "error", first
        assert _T_BUSY in first["message"], first
        second = rig.pause(1.0)
        assert second["status"] == "error", second
        assert _T_BUSY in second["message"], second
        assert rig.sdk.vfd_log == []

        rig.release_lock()
        assert rig.pause() == {"status": "ok", "op": "stop"}
        assert rig.sdk.vfd_log == _STOP
        assert rig.vfd.stop_unconfirmed is False
        assert rig.vfd.stop_unconfirmed_text is None
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"
        assert rig.sdk.vfd_log == _STOP + _RUN_20HZ


def test_tick_writes_pending_stop_with_poll_off_and_carrier_busy() -> None:
    with _rig() as rig, _logs() as logs:  # poll_interval_s не задан: фоновый poll выключен
        robot = rig.manager.get_driver(_ROBOT)
        assert robot.enqueue_job(300.0, 0.0, e_capture=0) is True
        assert robot.busy is True
        rig.fail_stop()

        result = rig.tick()

        assert rig.sdk.vfd_log == _STOP
        assert result is None
        assert _L_TICK_WRITTEN in logs.lines()
        assert rig.vfd.stop_unconfirmed is False
        assert rig.vfd.stop_unconfirmed_text is None
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"
        assert rig.sdk.vfd_log == _STOP + _RUN_20HZ
        rig.tick()  # записанный стоп повторно не пишется
        assert rig.sdk.vfd_log == _STOP + _RUN_20HZ


@pytest.mark.parametrize("carrier", ["v1", "v2"])
def test_tick_under_held_lock_does_not_block_then_writes_stop(carrier: str) -> None:
    with _rig(carrier) as rig:
        rig.hold_lock()
        paused = rig.pause(1.0)
        assert paused["status"] == "error", paused

        result, elapsed = _timed(rig.vfd.tick)

        assert elapsed < _FAST_S, f"такт ждал чужой обмен {elapsed:.2f} с"
        assert result is None
        assert rig.sdk.vfd_log == []
        assert rig.call("run", {"freq_hz": 20.0}) == _unconfirmed(_T_RUN_REFUSED)

        rig.release_lock()
        assert rig.sdk.vfd_log == []
        rig.tick()
        assert rig.sdk.vfd_log == _STOP
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"


# --------------------------------------------------------------------------------------------------
# 4. run и set_freq отклоняются, пока стоп ждёт записи
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["run", "set_freq"])
def test_run_and_set_freq_refused_while_stop_pending(op: str) -> None:
    with _rig() as rig:
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"
        rig.sdk.vfd_log.clear()
        rig.fail_stop()
        stats = rig.vfd.stats

        reply = rig.call(op, {"freq_hz": 35.0})

        assert reply == _unconfirmed(_T_RUN_REFUSED)
        assert rig.sdk.vfd_log == []
        assert rig.vfd.stats["tx_ok"] == stats["tx_ok"]
        assert rig.vfd.stats["tx_err"] == stats["tx_err"]

        rig.tick()
        assert rig.sdk.vfd_log == _STOP
        rig.sdk.vfd_log.clear()
        assert rig.call("run")["status"] == "ok"  # без частоты: память 20 Гц отклонённой командой не тронута
        assert rig.sdk.vfd_log == _RUN_20HZ


@pytest.mark.parametrize("op", ["run", "set_freq"])
def test_pending_refusal_goes_before_draw_refusal(op: str) -> None:
    with _rig() as rig:
        rig.fail_stop()
        assert rig.manager.call(_ROBOT, "set_mode", {"mode": "draw"})["status"] == "ok"

        reply = rig.call(op, {"freq_hz": 10.0})

        assert reply == _unconfirmed(_T_RUN_REFUSED)
        assert rig.sdk.vfd_log == []


# --------------------------------------------------------------------------------------------------
# 5. Прямой stop и reset_fault снимают ожидание
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("op", "frames"),
    [pytest.param("stop", _STOP, id="stop"), pytest.param("reset_fault", _RESET, id="reset_fault")],
)
def test_successful_stop_or_reset_fault_clears_pending(op: str, frames: list) -> None:
    with _rig() as rig:
        rig.fail_stop()
        assert rig.call("run", {"freq_hz": 20.0}) == _unconfirmed(_T_RUN_REFUSED)

        assert rig.call(op) == {"status": "ok"}

        assert rig.sdk.vfd_log == frames
        assert rig.vfd.stop_unconfirmed is False
        assert rig.vfd.stop_unconfirmed_text is None
        rig.tick()  # ожидание снято: такт стоп не дописывает
        assert rig.sdk.vfd_log == frames
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"
        assert rig.sdk.vfd_log == frames + _RUN_20HZ


# --------------------------------------------------------------------------------------------------
# 6. Связь пропала ДО «Стоп»
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("carrier", ["v1", "v2"])
@pytest.mark.parametrize(
    ("how", "text"),
    [
        pytest.param("wire_drop", _T_WRITE, id="wire-drop"),
        pytest.param("carrier_disconnected", _T_NOLINK, id="carrier-disconnected"),
    ],
)
def test_link_lost_before_stop_pause_errors_and_tick_writes_after_return(carrier: str, how: str, text: str) -> None:
    with _rig(carrier) as rig:
        rig.lose_link(how)

        paused = rig.pause()

        assert paused["status"] == "error", paused
        assert text in paused["message"], paused
        assert rig.driver_call("run", {"freq_hz": 20.0}) == _unconfirmed(_T_RUN_REFUSED)
        assert rig.sdk.vfd_log == []

        rig.restore_link()
        assert rig.driver_call("run", {"freq_hz": 20.0}) == _unconfirmed(_T_RUN_REFUSED)
        rig.tick()  # без клиента первый такт только переподключается (Д8)
        if not rig.sdk.vfd_log:
            rig.tick()
        assert rig.sdk.vfd_log == _STOP
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"
        assert rig.sdk.vfd_log == _STOP + _RUN_20HZ


# --------------------------------------------------------------------------------------------------
# 7. Связь пропала ПОСЛЕ неудачной попытки
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("how", "text"),
    [
        pytest.param("wire_drop", _T_WRITE, id="wire-drop"),
        pytest.param("carrier_disconnected", _T_NOLINK, id="carrier-disconnected"),
    ],
)
def test_link_lost_after_failed_stop_pause_still_errors(how: str, text: str) -> None:
    with _rig() as rig:
        rig.fail_stop()
        rig.lose_link(how)

        paused = rig.pause()

        assert paused["status"] == "error", paused
        assert text in paused["message"], paused
        assert rig.sdk.vfd_log == []


def test_pending_stop_survives_exhausted_reconnect_and_pause_errors() -> None:
    """Попытки исчерпаны ПОСЛЕ стопа: ``desired_connected`` уже False, но незаписанный стоп паузу не пропускает (Д7)."""
    with _rig(vfd_params={"max_reconnect_attempts": 1}) as rig:
        rig.fail_stop()
        rig.drop_wire()
        rig.tick()
        assert rig.vfd.desired_connected is False

        paused = rig.pause()

        assert paused == {"status": "error", "op": "stop", "message": _T_WRITE}


# --------------------------------------------------------------------------------------------------
# 8. Явное отключение ПЧ снимает незаписанный стоп
# --------------------------------------------------------------------------------------------------


def test_explicit_disconnect_drops_pending_stop_with_warning() -> None:
    with _rig() as rig:
        rig.fail_stop()

        with _logs() as logs:
            rig.vfd.desired_connected = False  # как плагин перед «Отключить» (plugin.py:863)
            rig.manager.disconnect(_VFD)

        assert logs.lines(logging.WARNING).count(_W_DROPPED) == 1, logs.lines(logging.WARNING)
        assert rig.vfd.stop_unconfirmed is False
        assert rig.vfd.stop_unconfirmed_text is None
        assert rig.pause() == {"status": "skipped", "reason": "not_connected"}
        assert rig.sdk.vfd_log == []


# --------------------------------------------------------------------------------------------------
# Решение 1 / Д5: прибор, который не хотят подключённым
# --------------------------------------------------------------------------------------------------


def test_not_desired_failed_stop_is_unconfirmed_but_leaves_no_pending_state() -> None:
    with _rig() as rig:
        rig.vfd.desired_connected = False
        rig.sdk.fail_vfd_writes = True

        reply = rig.call("stop")

        assert reply == _unconfirmed(_T_WRITE)
        assert rig.vfd.stop_unconfirmed is False
        assert rig.vfd.stop_unconfirmed_text is None
        assert rig.pause() == {"status": "skipped", "reason": "not_connected"}
        rig.sdk.fail_vfd_writes = False
        assert rig.device.connect() is True
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"
        assert rig.sdk.vfd_log == _RUN_20HZ


# --------------------------------------------------------------------------------------------------
# Сторожа: зелёные уже сейчас
# --------------------------------------------------------------------------------------------------


def test_guard_disconnected_by_operator_before_stop_is_skipped() -> None:
    with _rig() as rig:
        rig.vfd.desired_connected = False
        rig.manager.disconnect(_VFD)

        assert rig.pause() == {"status": "skipped", "reason": "not_connected"}
        assert rig.sdk.vfd_log == []


@pytest.mark.parametrize("driver_created", [False, True], ids=["no-driver", "connect-refused"])
def test_guard_never_connected_vfd_is_skipped(driver_created: bool) -> None:
    with _rig(connect=False) as rig:
        if driver_created:  # носитель не подключён: connect моста отказывает, драйвер ПЧ уже создан
            with pytest.raises(Exception, match="не подключён"):
                rig.manager.connect(_VFD)
        assert (rig.vfd is not None) is driver_created

        assert rig.pause() == {"status": "skipped", "reason": "not_connected"}
        assert rig.sdk.vfd_log == []


class _StrictTransport:
    """Прямой ПЧ: транспорт с прежней сигнатурой ``transaction(ops)``; замка нет."""

    def __init__(self) -> None:
        self.is_connected = True
        self.writes: list[list[tuple]] = []

    def transaction(self, ops: list[tuple]) -> bool:
        self.writes.append(list(ops))
        return True

    def read_registers(self, address: int, count: int = 1) -> list[int]:
        return [0] * count


def test_guard_direct_tcp_vfd_stop_calls_transport_without_new_argument() -> None:
    entry = DeviceEntry(
        id=_VFD,
        name="ПЧ лента",
        kind="vfd",
        protocol="gd20_bridge",
        transport={"type": "tcp"},
        params={"freq_max_hz": 50.0},
    )
    transport = _StrictTransport()
    driver = VfdDriver(entry, transport=transport)
    assert driver.connect() is True
    driver.desired_connected = True

    reply = _timed(lambda: driver.call("stop", {}))[0]

    assert reply == {"status": "ok"}
    assert transport.writes == [[("w", 0x1200, 0), ("w", 0x1204, 1)]]
