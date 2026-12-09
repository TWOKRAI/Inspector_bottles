"""F1b (тесты исполнителя): стоп ПЧ через мост — срок на замок, честное «стоп не подтверждён», отложенная запись.

Замок держит НАСТОЯЩИЙ ``ModbusDevice`` с фейковым SDK-клиентом (стенд слепой приёмки ``_rig``), драйвер и менеджер
настоящие. Единственное исключение — ``test_newer_request_wins_over_older_write_outcome``: на настоящем замке новый
стоп не обгонит старый, поэтому там двойник транспорта на событиях БЕЗ собственного замка (REDS 6).

Тексты и кадры — литералы из задания F1b (не выводятся из кода).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from Services.device_hub.drivers.vfd_driver import VfdDriver
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.tests.test_vfd_stop_unconfirmed_acceptance import _rig, _timed
from Services.modbus.sdk.errors import ModbusBusyError

_STOP = [(0x1200, 0), (0x1204, 1)]
_RESET = [(0x1200, 0), (0x1203, 1), (0x1204, 1)]
_RUN_20HZ = [(0x1202, 2000), (0x1201, 0), (0x1200, 1), (0x1204, 1)]

_T_BUSY = "ПЧ vfd_belt: стоп не подтверждён — мост занят"
_T_WRITE = "ПЧ vfd_belt: стоп не подтверждён — запись не прошла"
_T_NOLINK = "ПЧ vfd_belt: стоп не подтверждён — нет связи с мостом"
_T_REFUSED = "ПЧ vfd_belt: стоп не подтверждён — пуск отклонён"
_W_DROPPED = "ПЧ vfd_belt: незаписанный стоп снят отключением ПЧ"


def _unconfirmed(text: str) -> dict:
    return {"status": "error", "code": "stop_unconfirmed", "message": text, "error": text}


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.items: list[tuple[int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.items.append((record.levelno, record.getMessage()))


@contextmanager
def _captured() -> Iterator[_Lines]:
    handler = _Lines()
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
# REDS 1-5, 7, 8, 12, 13: настоящий замок носителя
# --------------------------------------------------------------------------------------------------


def test_stop_answers_fast_unconfirmed() -> None:
    with _rig() as rig:
        rig.hold_lock()

        reply, elapsed = _timed(lambda: rig.manager.call("vfd_belt", "stop", {}))

        assert elapsed < 0.5, f"стоп ждал замок {elapsed:.2f} с"
        assert reply == _unconfirmed(_T_BUSY)
        rig.release_lock()


def test_tick_writes_pending_stop_with_poll_off_and_carrier_busy() -> None:
    with _rig() as rig:
        rig.hold_lock()
        assert rig.call("stop") == _unconfirmed(_T_BUSY)
        rig.release_lock()
        robot = rig.manager.get_driver("robot_main")
        assert robot.enqueue_job(300.0, 0.0, e_capture=0) is True
        assert robot.busy is True  # носитель занят, poll_interval_s не задан: прежние выходы такта закрыли бы запись

        with _captured() as logs:
            result = rig.tick()

        assert result is None
        assert rig.sdk.vfd_log == _STOP  # первая запись ПЧ после освобождения замка — стоп
        assert (logging.INFO, "ПЧ vfd_belt: отложенный стоп записан") in logs.items
        assert rig.vfd.stop_unconfirmed is False


@pytest.mark.parametrize("op", ["run", "set_freq"])
def test_run_and_set_freq_refused_while_pending(op: str) -> None:
    with _rig() as rig:
        rig.fail_stop()
        before = dict(rig.vfd.stats)

        reply = rig.call(op, {"freq_hz": 25.0})

        assert reply == _unconfirmed(_T_REFUSED)
        assert rig.sdk.vfd_log == []
        assert rig.vfd.stats["tx_ok"] == before["tx_ok"]
        assert rig.vfd.stats["tx_err"] == before["tx_err"]


@pytest.mark.parametrize(
    ("op", "frames"),
    [pytest.param("stop", _STOP, id="stop"), pytest.param("reset_fault", _RESET, id="reset_fault")],
)
def test_direct_stop_and_reset_fault_clear_pending(op: str, frames: list) -> None:
    with _rig() as rig:
        rig.fail_stop()

        assert rig.call(op) == {"status": "ok"}

        assert rig.sdk.vfd_log == frames
        assert rig.vfd.stop_unconfirmed is False
        assert rig.vfd.stop_unconfirmed_text is None
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"
        assert rig.sdk.vfd_log == frames + _RUN_20HZ


def test_pause_all_reports_error_while_pending_and_link_down() -> None:
    with _rig() as rig:
        rig.fail_stop()
        rig.lose_link("carrier_disconnected")  # клиента у ПЧ нет, он не подключён
        rig.vfd.desired_connected = False  # ветка Д14 не берёт прибор: остаётся Д7 (флаг ждёт записи)

        paused = rig.pause()

        assert paused == {"status": "error", "op": "stop", "message": _T_WRITE}  # ветка Д7, текст — причина флага
        assert rig.sdk.vfd_log == []


def test_not_desired_stop_is_unconfirmed_but_pause_skips() -> None:
    with _rig() as rig:
        rig.vfd.desired_connected = False
        rig.sdk.fail_vfd_writes = True

        reply = rig.call("stop")

        assert reply == _unconfirmed(_T_WRITE)
        assert rig.vfd.stop_write_pending is False
        assert rig.vfd.stop_unconfirmed is False
        assert rig.vfd.stop_unconfirmed_text is None
        assert rig.pause() == {"status": "skipped", "reason": "not_connected"}
        # run не отклонён по флагу: отказ мог дать только провод (записи по-прежнему падают)
        rig.sdk.fail_vfd_writes = False
        assert rig.device.connect() is True  # провод вернулся: сеанс после сбоя записи новый
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"


def test_unconfirmed_text_write_failed_and_no_client() -> None:
    with _rig() as rig:
        rig.sdk.fail_vfd_writes = True
        assert rig.call("stop") == _unconfirmed(_T_WRITE)
        rig.sdk.fail_vfd_writes = False
        rig.lose_link("carrier_disconnected")  # клиент отпущен менеджером

        assert rig.driver_call("stop") == _unconfirmed(_T_NOLINK)
        assert rig.vfd.stop_unconfirmed_text == _T_NOLINK


@pytest.mark.parametrize(
    ("how", "text"),
    [pytest.param("wire_drop", _T_WRITE, id="wire"), pytest.param("carrier_disconnected", _T_NOLINK, id="no-client")],
)
def test_pause_attempts_stop_when_link_lost_before(how: str, text: str) -> None:
    with _rig() as rig:
        rig.lose_link(how)  # стоп ещё не пытались

        paused = rig.pause()

        assert paused["status"] == "error", paused
        assert text in paused["message"], paused
        assert rig.driver_call("run", {"freq_hz": 20.0}) == _unconfirmed(_T_REFUSED)

        rig.restore_link()
        for _ in range(3):  # без клиента первый такт только переподключает
            rig.tick()
            if rig.sdk.vfd_log:
                break
        assert rig.sdk.vfd_log == _STOP
        assert rig.call("run", {"freq_hz": 20.0})["status"] == "ok"


def test_explicit_disconnect_drops_pending_stop() -> None:
    with _rig() as rig:
        rig.fail_stop()

        with _captured() as logs:
            rig.vfd.desired_connected = False  # плагин ставит намерение РАНЬШЕ disconnect (plugin.py:861-864)
            rig.manager.disconnect("vfd_belt")

        warnings = [text for level, text in logs.items if level == logging.WARNING]
        assert warnings.count(_W_DROPPED) == 1, warnings
        assert rig.pause() == {"status": "skipped", "reason": "not_connected"}


# --------------------------------------------------------------------------------------------------
# REDS 6: номер запроса (Д10) — двойник на событиях без собственного замка
# --------------------------------------------------------------------------------------------------


class _GateTransport:
    """Двойник транспорта моста БЕЗ замка: вызов номер ``k`` ждёт ``gates[k]`` и отвечает ``outcomes[k]``."""

    is_connected = True

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = outcomes
        self.gates = [threading.Event() for _ in outcomes]
        self.entered = [threading.Event() for _ in outcomes]
        self.guard = threading.Lock()
        self.count = 0

    def transaction(self, ops: list[tuple], *, lock_timeout_s: float | None = None) -> bool:
        with self.guard:
            index = self.count
            self.count += 1
        self.entered[index].set()
        assert self.gates[index].wait(5.0), "ворота не открыли"
        outcome = self.outcomes[index]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def read_registers(self, address: int, count: int = 1) -> list[int]:
        return [0] * count


def _gated_driver(outcomes: list[Any]) -> tuple[VfdDriver, _GateTransport]:
    entry = DeviceEntry(
        id="vfd_belt",
        name="ПЧ лента",
        kind="vfd",
        protocol="gd20_bridge",
        transport={"type": "bridge", "bridge": "robot_main"},
        params={"freq_max_hz": 50.0},
    )
    transport = _GateTransport(outcomes)
    driver = VfdDriver(entry, transport=transport)
    assert driver.connect() is True
    driver.desired_connected = True
    return driver, transport


def _older_in_flight(driver: VfdDriver, transport: _GateTransport) -> threading.Thread:
    """Запускает первый ``stop`` и ждёт, пока он войдёт в транспорт (исход ещё не вернулся)."""
    thread = threading.Thread(target=lambda: driver.call("stop", {}), daemon=True)
    thread.start()
    assert transport.entered[0].wait(3.0)
    return thread


def _newer_stop(driver: VfdDriver, transport: _GateTransport) -> dict:
    """Второй ``stop`` при висящем первом: обязан дойти до транспорта (ворота 1 открыты) и вернуться быстро.

    Замок состояния, удержанный на время обмена, не пустил бы его в транспорт: ``entered[1]`` не выставился бы.
    """
    box: dict[str, dict] = {}
    thread = threading.Thread(target=lambda: box.update(reply=driver.call("stop", {})), daemon=True)
    thread.start()
    assert transport.entered[1].wait(1.0), "новый стоп не дошёл до транспорта: замок состояния держится во время обмена"
    thread.join(1.0)
    assert not thread.is_alive(), "новый стоп не вернулся за 1 с"
    return box["reply"]


def test_newer_request_wins_over_older_write_outcome() -> None:
    # Сторона 1: старый ОТКАЗ приходит после нового УСПЕХА — флаг не ставится
    driver, transport = _gated_driver([ModbusBusyError("занят"), True])
    older = _older_in_flight(driver, transport)
    transport.gates[1].set()
    assert _newer_stop(driver, transport) == {"status": "ok"}
    transport.gates[0].set()
    older.join(3.0)
    assert not older.is_alive()
    assert driver.stop_unconfirmed is False
    assert driver.stop_write_pending is False

    # Сторона 2: старый УСПЕХ приходит после нового ОТКАЗА — флаг нового запроса остаётся
    driver, transport = _gated_driver([True, ModbusBusyError("занят")])
    older = _older_in_flight(driver, transport)
    transport.gates[1].set()
    reply = _newer_stop(driver, transport)
    assert reply == _unconfirmed(_T_BUSY)
    transport.gates[0].set()
    older.join(3.0)
    assert not older.is_alive()
    assert driver.stop_unconfirmed is True
    assert driver.stop_unconfirmed_text == _T_BUSY
    assert driver.call("run", {"freq_hz": 20.0}) == _unconfirmed(_T_REFUSED)


def test_state_lock_not_held_during_exchange() -> None:
    """Пока запись стопа висит в транспорте, второй стоп доходит до транспорта (замок состояния не держится)."""
    driver, transport = _gated_driver([True, True])
    older = _older_in_flight(driver, transport)
    transport.gates[1].set()

    assert _newer_stop(driver, transport) == {"status": "ok"}
    assert transport.entered[0].is_set() and not transport.gates[0].is_set()  # первый всё ещё висит

    transport.gates[0].set()
    older.join(3.0)
    assert not older.is_alive()


def test_guard_tcp_vfd_stop_passes_no_timeout() -> None:
    """Сторож: прямой ПЧ зовёт транспорт без нового аргумента, а ``stop_without_link`` у него ложно."""
    calls: list[dict] = []

    class _Strict:
        is_connected = True

        def transaction(self, ops: list[tuple]) -> bool:  # прежняя сигнатура: новый аргумент дал бы TypeError
            calls.append({"ops": list(ops)})
            return True

        def read_registers(self, address: int, count: int = 1) -> list[int]:
            return [0] * count

    entry = DeviceEntry(
        id="vfd_belt", name="ПЧ", kind="vfd", protocol="gd20_bridge", transport={"type": "tcp"}, params={}
    )
    driver = VfdDriver(entry, transport=_Strict())
    assert driver.connect() is True
    driver.desired_connected = True

    assert driver.call("stop", {}) == {"status": "ok"}
    assert len(calls) == 1
    assert driver.stop_without_link is False
