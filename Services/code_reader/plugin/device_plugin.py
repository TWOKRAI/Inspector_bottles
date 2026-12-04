"""Считыватель ID3013 на ядре `camera_device`: сеанс, связь и наблюдаемость — общие."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, ClassVar

from multiprocess_framework.modules.process_module.plugins import PluginContext, Port, register_plugin
from Services.camera_device.interface import Binding, DevicePort, RawFrame
from Services.camera_device.plugin_base import CameraDevicePlugin
from Services.code_reader.core.sdk_frame import decode_image
from Services.code_reader.plugin.sdk_plugin import _first_readable, _overlay

from .device_registers import CodeReaderDeviceRegisters


@register_plugin(
    "code_reader_device",
    category="source",
    description="Промышленный считыватель кодов Hikrobot ID3000 на ядре camera_device",
)
class CodeReaderDevicePlugin(CameraDevicePlugin):
    name = "code_reader_device"
    category = "source"
    register_class = CodeReaderDeviceRegisters
    api_factory: ClassVar[Callable[[], Any] | None] = None

    READINESS_TEXT: ClassVar[dict[str, str]] = {
        "opening": "считыватель открывается",
        "stopping": "считыватель останавливается",
        "lost": "связь со считывателем потеряна, переподключение",
        "busy": "считыватель занят",
        "not_found": "считыватель не найден",
        "error": "ошибка считывателя",
        "not_started": "считыватель не запущен",
        "unknown": "состояние считывателя неизвестно",
        "retry": ", переподключение",
    }

    outputs: list[Port] = [
        Port(name="code", dtype="str", shape="-", description="Первый читаемый код срабатывания"),
        Port(name="frame", dtype="image/gray", shape="(H, W)", description="Серый кадр uint8"),
        Port(name="overlay", dtype="dict", shape="-", description="Рамки и подписи для overlay_draw"),
    ]

    def configure(self, ctx: PluginContext) -> None:
        super().configure(ctx)
        self._reader_lock = threading.Lock()
        self._reader_counters = {"ok": 0, "no_code": 0, "bad_code": 0}
        self._overlay_error_logged = False
        for metric in self._reader_counters:
            ctx.declare_metric(metric)

    def create_port(self) -> DevicePort:
        from Services.code_reader.driver import make_port

        factory = type(self).api_factory
        return make_port(api=None if factory is None else factory())

    def bindings(self) -> dict[str, Binding]:
        from Services.code_reader.driver import BINDINGS

        return BINDINGS

    @staticmethod
    def _frame_array(raw: RawFrame):
        return decode_image(raw.extras["sdk_frame"])

    def _build_item(self, seq: int, ts: float, mono: float, raw: RawFrame, cap_ns: int) -> dict:
        item = super()._build_item(seq, ts, mono, raw, cap_ns)
        frame = raw.extras["sdk_frame"]
        code = _first_readable(frame)
        with self._reader_lock:
            self._reader_counters[frame.status.value] += 1
            counters = (
                self._reader_counters["ok"],
                self._reader_counters["no_code"],
                self._reader_counters["bad_code"],
            )
            self._reg.total_reads = counters[0]
            self._reg.no_reads = counters[1]
            self._reg.bad_reads = counters[2]
            self._reg.last_status = frame.status.value
            if code is not None:
                self._reg.last_code = code.text
            for status, value in zip(("ok", "no_code", "bad_code"), counters, strict=True):
                self._ctx.publish_metric(status, value)
        item.update(
            {
                "reader_id": self._reg.reader_id,
                "code": "" if code is None else code.text,
                "status": frame.status.value,
                "codes": [entry.to_dict() for entry in frame.codes],
                "trigger_index": frame.trigger_index,
                "frame_num": frame.frame_num,
                "no_read_num": frame.no_read_num,
                "pixel_format": "mono8",
                "overlay": self._safe_overlay(frame, counters),
            }
        )
        return item

    def _safe_overlay(self, frame, counters: tuple[int, int, int]) -> dict[str, Any]:
        try:
            return _overlay(frame, counters, self._reg.labels)
        except Exception as exc:  # noqa: BLE001 — код и кадр важнее подписей
            if not self._overlay_error_logged:
                self._overlay_error_logged = True
                self._ctx.log_error(
                    f"CodeReaderDevicePlugin[{self._reg.reader_id}]: overlay не построен "
                    f"({type(exc).__name__}); повторы не пишутся"
                )
            return {"lines": [], "points": []}

    def cmd_reset_stats(self, data: dict) -> dict:
        result = super().cmd_reset_stats(data)
        with self._reader_lock:
            for key in self._reader_counters:
                self._reader_counters[key] = 0
                self._ctx.publish_metric(key, 0)
            self._reg.last_code = self._reg.last_status = ""
            self._reg.total_reads = self._reg.no_reads = self._reg.bad_reads = 0
        return result
