"""Порт `mvcr` для общего ядра `camera_device`: тонкий адаптер над MvCodeReader SDK."""

from __future__ import annotations

import threading
from typing import Any

from multiprocess_framework.modules.logger_module import get_std_logger
from Services.camera_device.interface import (
    Binding,
    DeviceIdentity,
    DeviceInfo,
    ErrorKind,
    ParamInfo,
    PortError,
    RawFrame,
    select_device,
)
from Services.camera_device.ownership import DeviceClaim
from Services.code_reader.core.device_access import ReaderAccess
from Services.code_reader.core.sdk_frame import frame_from_raw
from Services.code_reader.sdk.api import MvCodeReaderApi
from Services.code_reader.sdk.errors import E_ACCESS_DENIED, E_GC_ACCESS, E_GC_RANGE, E_NODATA, SdkError

logger = get_std_logger(__name__, fallback_name="code_reader.driver")

CAPABILITIES = frozenset({"read_back"})
BINDINGS: dict[str, Binding] = {
    "trigger_mode": Binding("genicam", "TriggerMode", "enum"),
    "trigger_source": Binding("genicam", "TriggerSource", "enum"),
    "trigger_period_ms": Binding("genicam", "TriggerSelfTriggerPeriod", "int"),
}

_KIND_BY_CODE: dict[int, ErrorKind] = {
    E_ACCESS_DENIED: "busy",
    E_GC_RANGE: "range",
    E_GC_ACCESS: "access",
    E_NODATA: "timeout",
    0x80020206: "network",
}
_ENUM_NAMES: dict[str, dict[int, str]] = {
    "TriggerMode": {0: "Off", 1: "On"},
    "TriggerSource": {0: "Line0", 7: "SelfTrigger", 9: "SelfTrigger"},
}


def _err(exc: SdkError, where: str) -> PortError:
    return PortError(_KIND_BY_CODE.get(exc.code, "other"), where, exc.code)


class MvcrSdk:
    """Счётчик ссылок и перечисление приборов одного MvCodeReaderApi."""

    def __init__(self, api: Any) -> None:
        self._api = api
        self._lock = threading.Lock()
        self.refs = 0

    def acquire(self) -> None:
        with self._lock:
            self.refs += 1

    def release(self) -> None:
        with self._lock:
            if self.refs <= 0:
                raise RuntimeError("release without acquire")
            self.refs -= 1

    def enum_devices(self) -> list[DeviceIdentity]:
        try:
            entries = self._api.enum_devices()
        except SdkError as exc:
            raise _err(exc, "enum_devices") from exc
        return [DeviceIdentity("ip", entry.ip, entry.model) for entry in entries]


class MvcrPort:
    """`DevicePort` одного считывателя; вызовы принадлежат потоку-владельцу сеанса."""

    def __init__(self, api: Any, *, claim: DeviceClaim | None = None) -> None:
        self._api = api
        self._access = ReaderAccess(api, claim)
        self.sdk = MvcrSdk(api)
        self.capabilities: frozenset[str] = CAPABILITIES
        self.device_info: DeviceInfo | None = None
        self._handle: Any = None
        self._state = "closed"

    def _require_opened(self, where: str) -> None:
        if self._state == "closed":
            raise PortError("closed", where)

    def open(self, ident: DeviceIdentity) -> None:
        if self._state != "closed":
            raise PortError("other", "open")
        try:
            entries = self._api.enum_devices()
        except SdkError as exc:
            raise _err(exc, "open") from exc
        infos = [DeviceInfo(entry.serial, entry.model, entry.ip) for entry in entries]
        if ident is None:
            if not entries:
                raise PortError("not_found", "open")
            index = 0
            info = infos[0]
        else:
            index, info = select_device(ident, infos)
        try:
            self._handle = self._access.open(entries[index])
        except SdkError as exc:
            raise _err(exc, "open") from exc
        self.device_info = info
        self._state = "opened"

    def get_param(self, b: Binding) -> object:
        self._require_opened("get_param")
        try:
            if b.vtype == "enum":
                value = self._api.get_enum(self._handle, b.key)["cur"]
                return _ENUM_NAMES.get(b.key, {}).get(value, value)
            if b.vtype == "int":
                return int(self._api.get_int(self._handle, b.key)["cur"])
            if b.vtype == "float":
                return float(self._api.get_float(self._handle, b.key)["cur"])
            if b.vtype == "bool":
                return bool(self._api.get_bool(self._handle, b.key))
        except SdkError as exc:
            raise _err(exc, "get_param") from exc
        raise PortError("other", "get_param")

    def set_param(self, b: Binding, value: object) -> None:
        self._require_opened("set_param")
        try:
            if b.vtype == "enum":
                if isinstance(value, str):
                    self._api.set_enum_str(self._handle, b.key, value)
                else:
                    self._api.set_enum(self._handle, b.key, int(value))  # type: ignore[call-overload]
            elif b.vtype == "int":
                self._api.set_int(self._handle, b.key, int(value))  # type: ignore[call-overload]
            elif b.vtype == "float":
                self._api.set_float(self._handle, b.key, float(value))  # type: ignore[arg-type]
            elif b.vtype == "bool":
                self._api.set_bool(self._handle, b.key, bool(value))
            else:
                raise PortError("other", "set_param")
        except SdkError as exc:
            raise _err(exc, "set_param") from exc

    def describe_param(self, b: Binding) -> ParamInfo | None:
        self._require_opened("describe_param")
        return None

    def execute(self, b: Binding) -> None:
        self._require_opened("execute")
        raise PortError("access", "execute")

    def start_grabbing(self) -> None:
        self._require_opened("start_grabbing")
        if self._state == "grabbing":
            return
        try:
            self._api.start_grabbing(self._handle)
        except SdkError as exc:
            raise _err(exc, "start_grabbing") from exc
        self._state = "grabbing"

    def get_frame(self, timeout_ms: int) -> RawFrame | None:
        if self._state != "grabbing":
            raise PortError("closed", "get_frame")
        try:
            raw = self._api.get_frame(self._handle, timeout_ms)
        except SdkError as exc:
            raise _err(exc, "get_frame") from exc
        if raw is None:
            return None
        frame = frame_from_raw(raw)
        return RawFrame(
            data=frame.image if isinstance(frame.image, bytearray) else bytearray(frame.image),
            width=frame.width,
            height=frame.height,
            pixel_format=frame.pixel_format,
            frame_num=frame.frame_num,
            trigger_index=frame.trigger_index,
            extras={"sdk_frame": frame},
        )

    def stop_grabbing_checked(self) -> None:
        """Перевести порт в opened только после подтверждения SDK."""
        if self._state != "grabbing":
            return
        try:
            self._api.stop_grabbing(self._handle)
        except SdkError as exc:
            raise _err(exc, "stop_grabbing") from exc
        except Exception as exc:  # noqa: BLE001 — ошибка вызова SDK, состояние захвата неизвестно
            raise PortError("other", "stop_grabbing") from exc
        self._state = "opened"

    def stop_grabbing(self) -> None:
        """Остановить захват при освобождении устройства, даже если SDK отказал."""
        try:
            self.stop_grabbing_checked()
        except PortError as exc:
            logger.warning("StopGrabbing: %s", exc)
            self._state = "opened"

    def close(self) -> None:
        self.stop_grabbing()
        handle, self._handle = self._handle, None
        self._state = "closed"
        self.device_info = None
        if handle is None:
            return
        try:
            self._access.close(handle)
        except SdkError as exc:
            logger.warning("CloseDevice: %s", _err(exc, "close"))
        except Exception:  # noqa: BLE001 — API уже предпринял освобождение handle в finally
            logger.warning("CloseDevice: ошибка вызова SDK", exc_info=True)


def make_port(api: Any = None) -> MvcrPort:
    """Свежий порт `mvcr`; настоящий SDK создаётся лениво при первом обращении к DLL."""
    return MvcrPort(MvCodeReaderApi() if api is None else api)
