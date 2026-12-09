"""F1b, Д1: ``ModbusDevice.transaction(lock_timeout_s=...)`` — срок ожидания замка устройства.

Замок держит настоящий ``ModbusDevice`` (чужое чтение спит в SDK-клиенте). Двойника замка нет.
"""

from __future__ import annotations

import threading
import time

from Services.modbus.core.config import ModbusConfig
from Services.modbus.core.device import ModbusDevice
from Services.modbus.sdk.errors import ModbusBusyError, ModbusDriverError
from Services.modbus.tests.conftest import FakeSdkClient

_PROBE = 0x0F00
_HOLD_S = 2.0


class _SleepingSdk(FakeSdkClient):
    """Чтение ``_PROBE`` спит, пока не отпустят событие (замок устройства занят чужим обменом)."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def read_holding(self, address: int, count: int) -> list[int]:
        if address == _PROBE:
            self.entered.set()
            self.release.wait(_HOLD_S)
            return [0] * count
        return super().read_holding(address, count)


def _device() -> tuple[ModbusDevice, _SleepingSdk, list[str], list[dict]]:
    sdk = _SleepingSdk()
    errors: list[str] = []
    statuses: list[dict] = []
    dev = ModbusDevice(
        ModbusConfig(host="127.0.0.1", port=1, unit_id=1),
        client=sdk,
        on_error=errors.append,
        on_status=statuses.append,
    )
    assert dev.connect() is True
    return dev, sdk, errors, statuses


def _hold(dev: ModbusDevice, sdk: _SleepingSdk) -> threading.Thread:
    holder = threading.Thread(target=dev.read_holding, args=(_PROBE, 1), daemon=True)
    holder.start()
    assert sdk.entered.wait(2.0)
    return holder


def test_busy_raises_without_side_effects() -> None:
    dev, sdk, errors, statuses = _device()
    session = dev.session
    writes_before = dev.get_status()["writes_ok"], dev.get_status()["writes_err"]
    statuses.clear()
    holder = _hold(dev, sdk)
    started = time.monotonic()
    raised: list[BaseException] = []

    def attempt() -> None:
        try:
            dev.transaction([("w", 0x1200, 0), ("w", 0x1204, 1)], lock_timeout_s=0.1)
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            raised.append(exc)

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(1.5)
    elapsed = time.monotonic() - started
    sdk.release.set()
    holder.join(3.0)

    assert not worker.is_alive()
    assert len(raised) == 1 and isinstance(raised[0], ModbusBusyError)
    assert isinstance(raised[0], ModbusDriverError)
    assert elapsed < 1.0
    # ни одного кадра записи, ни ошибки, ни смены сеанса
    assert [c for c in sdk.calls if c[0] in ("write_register", "write_registers")] == []
    assert errors == []
    assert dev.session == session
    assert (dev.get_status()["writes_ok"], dev.get_status()["writes_err"]) == writes_before
    assert dev.state.name == "CONNECTED"


def test_free_lock_writes_and_releases() -> None:
    dev, sdk, _errors, _statuses = _device()

    assert dev.transaction([("w", 0x1200, 0), ("w", 0x1204, 1)], lock_timeout_s=0.1) is True

    assert sdk.holding[0x1200] == 0 and sdk.holding[0x1204] == 1
    # замок отпущен: чужой поток берёт его сразу
    taken: list[bool] = []

    def other() -> None:
        taken.append(dev._lock.acquire(timeout=0.5))  # noqa: SLF001 — проверка отпускания замка
        if taken[0]:
            dev._lock.release()  # noqa: SLF001

    t = threading.Thread(target=other, daemon=True)
    t.start()
    t.join(2.0)
    assert taken == [True]


def test_error_inside_series_still_releases_lock() -> None:
    dev, sdk, errors, _statuses = _device()
    sdk.fail_next_op = True

    try:
        dev.transaction([("w", 0x1200, 0)], lock_timeout_s=0.1)
    except ModbusDriverError:
        pass
    else:  # pragma: no cover
        raise AssertionError("ожидалась ошибка записи")

    assert len(errors) == 1
    assert dev.transaction([("w", 0x1200, 0)], lock_timeout_s=0.1) is True


def test_none_waits_for_lock_as_before() -> None:
    dev, sdk, _errors, _statuses = _device()
    holder = _hold(dev, sdk)
    result: list[bool] = []
    worker = threading.Thread(
        target=lambda: result.append(dev.transaction([("w", 0x1200, 0)])),
        daemon=True,
    )
    worker.start()
    worker.join(0.3)
    assert worker.is_alive(), "без срока вызов обязан ждать замок"
    sdk.release.set()
    holder.join(3.0)
    worker.join(3.0)
    assert result == [True]
