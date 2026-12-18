"""Synthetic BGR8 throughput fixture. No SDK, GUI or physical output."""

import json
import os
import time
from pathlib import Path

import numpy as np

from backend_ctl.probes.inspection_drain_plugins import SimCamera
from Plugins.control.robot_control.plugin import RobotControlPlugin
from Services.camera_device.testing.fake_port import make_port

HEIGHT, WIDTH = 1080, 1440
FRAME_BYTES = HEIGHT * WIDTH * 3


def _pattern(camera_id, seq):
    return (camera_id + 1) << 24 | seq


class ScaleCamera(SimCamera):
    def create_port(self):
        self._reject_every = int(os.environ["H12_REJECT_EVERY"])
        return make_port(frame_period_s=1 / int(os.environ["H12_SCALE_FPS"]), fixed_cadence=True)

    def _build_item(self, seq, ts, mono, raw, cap_ns):
        item = self._frame_metadata(seq, ts, mono, raw, cap_ns)
        words = np.full(FRAME_BYTES // 4, _pattern(item["camera_id"], seq), dtype=np.uint32)
        item.update(
            frame=words.view(np.uint8).reshape(HEIGHT, WIDTH, 3),
            width=WIDTH,
            height=HEIGHT,
            pixel_format="bgr8",
            source_format="bgr8",
            detections=[] if seq % self._reject_every else [{"area": 900}],
            prepared_ns=time.perf_counter_ns(),
        )
        return item


def valid_pixels(frame, camera_id, seq):
    if frame.shape != (HEIGHT, WIDTH, 3) or frame.dtype != np.uint8:
        return False
    words = frame.reshape(-1).view(np.uint32)
    return bool(words.min() == words.max() == _pattern(camera_id, seq))


class ScaleInspector(RobotControlPlugin):
    def configure(self, ctx):
        super().configure(ctx)
        self._id = int(ctx.process_name.split("_")[-1])
        self._out = (Path(os.environ["H12_RESULTS_DIR"]) / (ctx.process_name + ".jsonl")).open(
            "x", encoding="utf-8", buffering=1
        )
        self._committed = (Path(os.environ["H12_RESULTS_DIR"]) / (ctx.process_name + ".ack")).open(
            "x", encoding="utf-8", buffering=1
        )

    def process(self, items):
        if any("frame" not in item for item in items):
            return super().process(items)
        if len(items) != 1:
            raise ValueError("Per-frame timing requires one frame per inspector call")
        received = time.perf_counter_ns()
        for item in items:
            if not valid_pixels(item["frame"], self._id, item["inspection_key"][2]):
                raise ValueError("Corrupt or misrouted payload")
        checked = time.perf_counter_ns()
        self._write_ns = 0
        outputs = super().process(items)
        done = time.perf_counter_ns()
        for item in outputs:
            result = item["inspection_result"]
            if result["action"] == "reject":
                flag = "verdict_pending" if os.environ.get("H12_BUFFER", "1") == "1" else "verdict_confirmed"
                if result.get(flag) is not True:
                    raise ValueError("Unexpected verdict delivery mode")
            stamps = [item["capture_ns"], item["prepared_ns"], received, checked, done]
            row = [item["inspection_key"], item["inspection_result"]["action"], stamps, self._write_ns]
            print(json.dumps(row), file=self._out)
        return outputs

    def _write_verdict(self, item, defects):
        start = time.perf_counter_ns()
        committed = super()._write_verdict(item, defects)
        self._write_ns += time.perf_counter_ns() - start
        return committed

    def _commit_verdict(self, summary, fields):
        begin = time.perf_counter_ns()
        written = super()._commit_verdict(summary, fields)
        if written:
            print(json.dumps([fields["inspection_key"], begin, time.perf_counter_ns()]), file=self._committed)
        return written

    def shutdown(self, ctx):
        super().shutdown(ctx)
        self._out.close()
        self._committed.close()
