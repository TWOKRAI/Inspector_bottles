"""Взаимное исключение для портов одного пользователя на хосте, вне горячего пути."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from filelock import FileLock, Timeout

from .interface import DeviceInfo, PortError


class DeviceClaim:
    """Удерживать системную блокировку от выбора найденного прибора до закрытия handle.

    Имя строится по результату перечисления, поэтому serial, IP и индекс одного
    прибора сходятся к одной блокировке. Существование файла не означает занятость.
    """

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory
        self._lock: FileLock | None = None

    def acquire(self, device: DeviceInfo) -> None:
        if self._lock is not None:
            raise PortError("busy", "owner_claim")
        serial = device.serial.strip().casefold()
        if serial:
            key = "serial:" + serial
        elif device.ip:
            key = "ip:" + device.ip
        elif device.mac:
            key = "mac:" + device.mac.casefold()
        else:
            raise PortError("not_found", "owner_identity")
        try:
            root = self._directory or Path.home() / ".inspector" / "camera-locks"
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = root / (sha256(key.encode()).hexdigest() + ".lock")
            lock = FileLock(path, thread_local=False, mode=0o600)
            lock.acquire(timeout=0)
        except Timeout as exc:
            raise PortError("busy", "owner_claim") from exc
        except OSError as exc:
            raise PortError("other", "owner_claim") from exc
        self._lock = lock

    def release(self) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None
