"""Synthetic fixtures for the multiprocess H12 smoke test. No physical device access."""

import json
import os
import time
from pathlib import Path

from multiprocess_framework.modules.process_module.plugins import register_plugin
from Plugins.control.robot_control.plugin import RobotControlPlugin
from Services.camera_device.plugin_base import CameraDevicePlugin
from Services.camera_device.testing.fake_port import make_port

RATES = (20, 20, 57, 25)


@register_plugin("h12_sim_camera", category="source")
class SimCamera(CameraDevicePlugin):
    name = "h12_sim_camera"
    outputs = RobotControlPlugin.inputs

    def create_port(self):
        return make_port(frame_period_s=1 / RATES[self._reg.camera_id])

    def _build_item(self, *args):
        item = super()._build_item(*args)
        item["frame"] = item["frame"][:, :, None].repeat(3, axis=2)
        item["detections"] = [] if item["seq_id"] % 2 else [{"area": 900}]
        return item


class RecordingInspector(RobotControlPlugin):
    def configure(self, ctx):
        super().configure(ctx)
        path = Path(os.environ["H12_RESULTS_DIR"]) / (ctx.process_name + ".jsonl")
        self._log_path = path
        self._drop = os.getenv("H12_DROP_RESULT") == ctx.process_name
        self._stall = os.getenv("H12_STALL") == ctx.process_name

    def process(self, items):
        if self._stall and any(item.get("seq_id") == 40 for item in items):
            time.sleep(0.12)
        outputs = super().process(items)
        with self._log_path.open("a", encoding="utf-8") as stream:
            for item in outputs:
                if item.get("inspection_status") == "not_inspected":
                    print(json.dumps([None, "not_inspected"]), file=stream)
                    continue
                # Inject one lost terminal response after START, without changing its input.
                if self._drop and item["seq_id"] == 40:
                    del item["inspection_result"]
                    continue
                action = item["inspection_result"]["action"]
                print(json.dumps([item["inspection_key"], action]), file=stream)
        return outputs
