"""Hikvision pull adapter over the common camera owner (MVS SDK)."""

from __future__ import annotations

import sys
import threading
import time
from uuid import uuid4

import numpy as np

from multiprocess_framework.modules.worker_module import WorkerManager

_HAS_PKG = False
try:
    from Services.camera_device.interface import DeviceIdentity, PortError, RawFrame
    from Services.camera_device.params import Step
    from Services.camera_device.session import DeviceSession
    from Services.hikvision_camera.core.converter import FrameConverter
    from Services.hikvision_camera.driver import BINDINGS, make_port
    from Services.hikvision_camera.sdk.constants import PixelType

    _PIXEL_FORMATS = {
        "mono8": (PixelType.MONO8, 1),
        "bayer_gr8": (PixelType.BAYER_GR8, 1),
        "bayer_rg8": (PixelType.BAYER_RG8, 1),
        "bayer_gb8": (PixelType.BAYER_GB8, 1),
        "bayer_bg8": (PixelType.BAYER_BG8, 1),
        "rgb8": (PixelType.RGB8, 3),
        "bgr8": (PixelType.BGR8, 3),
        "rgba8": (PixelType.RGBA8, 4),
    }

    _HAS_PKG = True
except ImportError:  # no-health: optional SDK package
    pass


class _IndexedSdk:
    """Resolve the legacy index into a stable identity within the SDK owner."""

    def __init__(self, sdk, index) -> None:
        self._sdk = sdk
        self._index = index

    def acquire(self) -> None:
        self._sdk.acquire()

    def release(self) -> None:
        self._sdk.release()

    def enum_devices(self) -> list[DeviceIdentity]:
        devices = self._sdk.enum_devices()
        index = self._index()
        return [devices[index]] if 0 <= index < len(devices) else []


class HikvisionBackend:
    """Legacy latest-frame pull API. Only DeviceSession performs capture and port I/O."""

    _OPEN_RETRIES = 3
    _RETRY_DELAY = 0.3
    _COMMAND_TIMEOUT = 2.0
    _OPEN_TIMEOUT = 10.0
    _LINK_SILENCE_S = 3.0

    def __init__(
        self,
        camera_index: int = 0,
        target_width: int = 1920,
        target_height: int = 1080,
        *,
        timeout_ms: int = 1000,
        workers=None,
        consumers_ready=None,
        run_event=None,
        process_paused=None,
    ) -> None:
        if sys.platform != "win32" and not sys.platform.startswith("linux"):
            raise RuntimeError("HikvisionBackend требует MVS для Windows или Linux")
        if not _HAS_PKG:
            raise ImportError("Пакет Services.hikvision_camera недоступен")

        self._camera_index = camera_index
        self._target_width = target_width
        self._target_height = target_height
        self._timeout_ms = timeout_ms
        self._consumers_ready = consumers_ready
        self._run_event = run_event
        self._process_paused = process_paused or (lambda: False)
        self._running = False
        self._pulling = consumers_ready is None
        self._opened_once = False
        self._lifecycle = threading.RLock()
        self._frames = threading.Condition()
        self._latest: RawFrame | None = None
        self._port = make_port()
        self._actual = (None, {})
        self._owns_workers = workers is None
        self._workers = workers if workers is not None else WorkerManager("camera_service_hikvision")
        self._session = DeviceSession(
            self._port,
            _IndexedSdk(self._port.sdk, lambda: self._camera_index),
            timeout_ms=timeout_ms,
            watchdog_s=max(5.0, timeout_ms / 1000 + 1.0),
            workers=self._workers,
            worker_prefix=f"camera_service_hikvision_{uuid4().hex}",
            on_frame=self._on_frame,
            on_state=self._on_state,
            on_link=self._on_link,
            run=(
                Step("packet_size", BINDINGS["packet_size"], 0),
                Step("trigger_mode", BINDINGS["trigger_mode"], "Off"),
                Step("frame_rate_enable", BINDINGS["frame_rate_enable"], True),
            ),
            reconnect=True,
            reconnect_interval_s=self._RETRY_DELAY,
            link_silence_s=self._LINK_SILENCE_S,
            can_open=self._can_open,
            can_capture=self._can_capture,
        )

    @property
    def state(self) -> str:
        return self._session.state

    def _can_open(self) -> bool:
        return self._consumers_ready is None or self._consumers_ready.is_set()

    def _can_capture(self) -> bool:
        return (
            self._running
            and self._pulling
            and self._can_open()
            and not self._process_paused()
            and (self._run_event is None or self._run_event.is_set())
        )

    def _on_frame(self, frame: RawFrame) -> None:
        with self._frames:
            if self._can_capture():
                self._latest = frame
                self._frames.notify_all()

    def _on_state(self, old: str, new: str) -> None:
        if new in ("armed", "grabbing"):
            self._opened_once = True
        with self._frames:
            if new != "grabbing":
                self._latest = None
            self._frames.notify_all()

    def _on_link(self) -> None:
        # Keep the three-attempt initial-open contract. The common owner performs
        # retries in its thread; stopping from a callback never joins itself.
        if not self._opened_once and self._session.link()["attempts"] >= self._OPEN_RETRIES:
            self._running = False
            self._session.stop()
        with self._frames:
            self._frames.notify_all()

    def _wait_opened(self) -> bool:
        deadline = time.monotonic() + self._OPEN_TIMEOUT
        with self._frames:
            while self._session.device_held and self.state not in ("armed", "grabbing"):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._frames.wait(min(remaining, 0.05))
        return self.state in ("armed", "grabbing")

    def _begin(self, *, deferred: bool) -> bool:
        if self._session.device_held and self.state in ("stopping", "closed"):
            return False
        if not self._session.device_held:
            self._opened_once = False
            if not self._session.start(deferred=True):
                return False
        return deferred or self._wait_opened()

    def start(self) -> None:
        """Start the owner without blocking Inspector startup on SDK readiness."""
        with self._lifecycle:
            self._running = True
            if not self._begin(deferred=self._consumers_ready is not None):
                self._running = False
                self._session.stop()

    def stop(self) -> None:
        """Stop grabbing, keeping the open device and its owner."""
        with self._lifecycle:
            self._running = False
            self._pulling = self._consumers_ready is None
            with self._frames:
                self._latest = None
                self._frames.notify_all()
                if self.state == "grabbing":
                    self._frames.wait_for(
                        lambda: self.state != "grabbing",
                        timeout=self._COMMAND_TIMEOUT + self._timeout_ms / 1000,
                    )
            if self.state == "opening" or self._session.reconnecting:
                self._session.stop()

    def close(self) -> None:
        """Release handles on the owner thread."""
        with self._lifecycle:
            self._running = False
            self._pulling = self._consumers_ready is None
            with self._frames:
                self._latest = None
                self._frames.notify_all()
            self._session.stop()
            if self._session.device_held:
                # Do not let a caller replace the backend while the old SDK
                # owner is still inside a blocking vendor call.
                raise RuntimeError("Владелец камеры не подтвердил закрытие")
            if self._owns_workers:
                self._workers.stop_all_workers(2.0)

    def capture_frame(self) -> np.ndarray | None:
        """Return the latest owned raw frame, converted outside the SDK thread."""
        if not self._running:
            return None
        self._pulling = True
        if not self._can_capture():
            return None
        with self._frames:
            self._frames.wait_for(
                lambda: self._latest is not None or not self._can_capture() or not self._session.device_held,
                timeout=self._timeout_ms / 1000,
            )
            raw, self._latest = self._latest, None
        if raw is None or not self._can_capture():
            return None
        pixel = _PIXEL_FORMATS.get(raw.pixel_format)
        if pixel is None:
            return None
        pixel_type, channels = pixel
        if len(raw.data) != raw.height * raw.width * channels:
            return None
        shape = (raw.height, raw.width) if channels == 1 else (raw.height, raw.width, channels)
        bgr = FrameConverter.to_bgr(np.frombuffer(raw.data, dtype=np.uint8).reshape(shape), pixel_type)
        return None if bgr is None else FrameConverter.resize(bgr, self._target_width, self._target_height)

    def _enum_devices(self) -> tuple[bool, object]:
        if not self._can_open():
            return False, "Инспектор ещё не готов"
        sdk = self._port.sdk
        enumerate_info = getattr(sdk, "enum_device_info", None)
        if not callable(enumerate_info):

            def enumerate_info():
                return [self._enum_entry(i, dev) for i, dev in enumerate(sdk.enum_devices())]

        if self._session.device_held:
            return self._session.call(enumerate_info, self._COMMAND_TIMEOUT, while_reconnecting=True)
        # Common DeviceSession contract: with no owner, enumeration may acquire
        # its own SDK reference. The lifecycle lock excludes simultaneous start.
        sdk.acquire()
        try:
            return True, enumerate_info()
        finally:
            sdk.release()

    @staticmethod
    def _enum_entry(index: int, dev: DeviceIdentity) -> dict:
        return {
            "index": index,
            "device_type": "GigE" if dev.kind == "ip" else "Unknown",
            "model_name": dev.name,
            "user_name": "",
            "serial": dev.value,
            "serial_number": dev.value if dev.kind == "serial" else "",
            "display_name": f"{dev.name} ({dev.value})",
            "source": "hikvision",
        }

    def _open(self, index: int) -> bool:
        if not self._can_open():
            return False
        if self._camera_index != index:
            self.close()
            if self._session.device_held:
                return False
            self._camera_index = index
        return self._begin(deferred=False)

    def _get_parameters(self) -> dict:
        values = {name: self._port.get_param(BINDINGS[name]) for name in ("frame_rate", "exposure_time", "gain")}
        self._actual = (self._port.device_info, values)
        return values

    def _set_parameters(self, values: dict) -> None:
        self._actual = (None, {})
        self._port.set_param(BINDINGS["frame_rate_enable"], True)
        self._port.set_param(BINDINGS["exposure_auto"], "Off")
        for name in ("exposure_time", "gain", "frame_rate"):
            self._port.set_param(BINDINGS[name], values[name])
        self._get_parameters()

    def owner_snapshot(self, *, refresh_actual: bool = False) -> dict | None:
        """Scalar mirror; actual parameters can only be refreshed through the owner."""
        session = self._session
        info = self._port.device_info
        if (
            refresh_actual
            and info is not None
            and self._actual[0] is not info
            and session.state in ("armed", "grabbing")
            and self._can_open()
        ):
            session.call(self._get_parameters, self._COMMAND_TIMEOUT)
        # A concurrent reopen may change device identity while the snapshot is
        # being assembled. Publish neither a torn row nor old parameters.
        state, held, ident, info = session.state, session.device_held, session.device, self._port.device_info
        params = session.params
        status = session.params_status
        errors = session.param_errors
        actual_info, actual = self._actual
        if actual_info is info and info is not None:
            params.update(actual)
        if (state, held, ident) != (
            session.state,
            session.device_held,
            session.device,
        ) or info is not self._port.device_info:
            return None
        if state == "opening" and info is None:
            ident, params, status, errors = None, {}, {}, {}
        profile = {"opening": "run", "armed": "run", "grabbing": "run", "stopping": "rest", "closed": "rest"}
        return {
            "device": None if ident is None else {"kind": ident.kind, "value": ident.value, "name": ident.name},
            "device_held": held,
            "state": state,
            "profile": profile.get(state) if ident is not None else None,
            "params": params,
            "params_status": status,
            "param_errors": errors,
            "driver": "mvs",
            "ts": time.time(),
        }

    def handle_command(self, cmd: str, data: dict) -> dict | None:
        """Legacy command names and response shape; owner executes hardware calls."""
        with self._lifecycle:
            try:
                if cmd == "enum_devices":
                    ok, result = self._enum_devices()
                    if not ok:
                        return {"status": "error", "error": str(result)}
                    return {"status": "ok", "devices": result}
                if cmd == "open":
                    ok = self._open(int(data.get("camera_index", self._camera_index)))
                    return {"status": "ok" if ok else "error"}
                if cmd == "close":
                    self.close()
                    return {"status": "error" if self._session.device_held else "ok"}
                if cmd == "start_grabbing":
                    if not self._can_open():
                        return {"status": "error", "error": "Инспектор ещё не готов"}
                    self.start()
                    return {"status": "ok" if self._running else "error"}
                if cmd == "stop_grabbing":
                    self.stop()
                    return {"status": "error" if self.state == "grabbing" else "ok"}
                if cmd == "get_parameters":
                    ok, result = self._session.call(self._get_parameters, self._COMMAND_TIMEOUT)
                    return {"status": "ok", **result} if ok else {"status": "error", "error": str(result)}
                if cmd == "set_parameters":
                    values = {name: float(data[name]) for name in ("frame_rate", "exposure_time", "gain")}
                    ok, result = self._session.call(lambda: self._set_parameters(values), self._COMMAND_TIMEOUT)
                    return {"status": "ok"} if ok else {"status": "error", "error": str(result)}
            except (PortError, RuntimeError, TypeError, ValueError, KeyError) as exc:
                return {"status": "error", "error": str(exc)}
            return None
