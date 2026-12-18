"""Hardware-only quad probe. No actuator, image files or code text in the report."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from multiprocess_framework.modules.process_module.plugins import ProcessModulePlugin
from Services.code_reader.plugin.device_plugin import CodeReaderDevicePlugin
from Services.hikvision_camera.plugin.plugin import HikvisionCameraPlugin


def fingerprint(item: dict) -> str:
    """Compare the prepared pixels and the complete read result before and after IPC."""
    frame = item["frame"]
    fields = ("seq_id", "device_frame_num", "capture_ns", "camera_id", "pixel_format")
    if "reader_id" in item:
        fields += ("reader_id", "frame_num", "trigger_index", "no_read_num", "status", "code", "codes")
    meta = [frame.shape, frame.dtype.str, *(item[key] for key in fields)]
    digest = hashlib.sha256(json.dumps(meta, sort_keys=True).encode())
    digest.update(frame)
    return digest.hexdigest()


class _CheckedSource:
    def _on_timing(self, name, seconds):
        super()._on_timing(name, seconds)
        if name == "get_frame":
            self._last_get_ns = round(seconds * 1e9)

    def _on_frame(self, raw):
        # Both callbacks are on the owner thread. Carry the time with its frame across the queue.
        raw.extras["probe_get_ns"] = self._last_get_ns
        super()._on_frame(raw)

    def _build_item(self, seq, ts, mono, raw, cap_ns):
        start = time.perf_counter_ns()
        item = super()._build_item(seq, ts, mono, raw, cap_ns)
        prepared = time.perf_counter_ns()
        sdk = raw.extras.get("sdk_frame")
        if sdk is not None and (
            item["codes"] != [entry.to_dict() for entry in sdk.codes]
            or item["status"] != sdk.status.value
            or item["frame_num"] != sdk.frame_num
            or item["trigger_index"] != sdk.trigger_index
            or item["no_read_num"] != sdk.no_read_num
        ):
            raise ValueError("SDK result mismatch")
        item["probe_digest"] = fingerprint(item)
        item["probe_times"] = [raw.extras["probe_get_ns"], cap_ns, start, prepared, time.perf_counter_ns()]
        return item


class CheckedMvs(_CheckedSource, HikvisionCameraPlugin):
    pass


class CheckedReader(_CheckedSource, CodeReaderDevicePlugin):
    pass


class IntegritySink(ProcessModulePlugin):
    name = "quad_integrity"
    category = "processing"

    def configure(self, ctx):
        self._out = (Path(os.environ["QUAD_INTEGRITY_DIR"]) / (ctx.process_name + ".jsonl")).open(
            "x", encoding="utf-8", buffering=1
        )

    def process(self, items):
        for item in items:
            received = time.perf_counter_ns()
            valid = fingerprint(item) == item["probe_digest"]
            item["inspection_result"] = valid
            times = [*item["probe_times"], received, time.perf_counter_ns()]
            print(json.dumps([item["inspection_key"], valid, times]), file=self._out)
        return items

    @staticmethod
    def confirms_inspection(item):
        return item.get("inspection_result") is True

    def shutdown(self, ctx):
        self._out.close()
