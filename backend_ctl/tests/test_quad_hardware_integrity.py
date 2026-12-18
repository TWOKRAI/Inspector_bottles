"""Opt-in real stand. Start only with the four designated devices free and safe for illumination."""

import json
import math
import os
import time
from pathlib import Path

import pytest
import yaml

from backend_ctl.harness import BackendHarness
from backend_ctl.probes.camera_stand_probe import _state_value

SERIALS = {"camera_0": "DA1689923", "camera_1": "DA1689977", "reader_1": "00DB2156580", "reader_2": "02DA9718224"}
MODULE = "backend_ctl.probes.quad_integrity_plugins"


def _recipe():
    recipe = Path(__file__).resolve().parents[2] / "multiprocess_prototype/recipes/hikvision_id3013_quad.yaml"
    quad = yaml.safe_load(recipe.read_text(encoding="utf-8"))["blueprint"]
    sources = {p["process_name"]: p for p in quad["processes"]}
    processes = []
    for name in SERIALS:
        proc = sources[name]
        sink = f"verify_{name}"
        (plugin,) = proc["plugins"]
        if name.startswith("reader"):
            plugin["code_preview_fps"] = 0
            plugin["plugin_class"] = MODULE + ".CheckedReader"
        else:
            plugin["plugin_class"] = MODULE + ".CheckedMvs"
        proc["chain_targets"] = [sink]
        # At least 200 ms at the stand rates, plus transport and reader/writer slots.
        lag = {"camera_0": 4, "camera_1": 4, "reader_1": 12, "reader_2": 5}[name]
        proc.setdefault("extras", {})["frame_ring_depth"] = lag + 4
        processes.extend(
            [
                proc,
                {
                    "process_name": sink,
                    "extras": {"overflow": "every", "chain_max_lag_items": lag, "drain_sources": [name]},
                    "plugins": [
                        {
                            "plugin_class": MODULE + ".IntegritySink",
                            "plugin_name": "quad_integrity",
                            "category": "processing",
                        }
                    ],
                },
            ]
        )
    return {"name": "quad_integrity", "processes": processes}


def _metrics(driver, name):
    plugins = _state_value(driver, f"processes.{name}.state.plugins")
    return next(iter(plugins.values()))


def test_quad_integrity_configuration():
    processes = _recipe()["processes"]
    assert len(processes) == 8
    for origin, sink in zip(processes[::2], processes[1::2], strict=True):
        assert origin["chain_targets"] == [sink["process_name"]]
        assert not origin["plugins"][0].get("code_preview_fps")
        assert sink["extras"]["drain_sources"] == [origin["process_name"]]
        assert sink["plugins"][0]["plugin_class"] == MODULE + ".IntegritySink"


def test_fingerprint_detects_pixel_and_secondary_code_changes():
    import numpy as np

    from backend_ctl.probes.quad_integrity_plugins import fingerprint

    item = {
        "seq_id": 1,
        "device_frame_num": 2,
        "capture_ns": 10,
        "camera_id": 0,
        "pixel_format": "mono8",
        "frame": np.zeros((2, 2), dtype=np.uint8),
        "reader_id": "test",
        "frame_num": 2,
        "trigger_index": 3,
        "no_read_num": 0,
        "status": "ok",
        "code": "A",
        "codes": [{"text": "A"}, {"text": "B", "corners": [[1, 1]]}],
    }
    ref = fingerprint(item)
    item["frame"][1, 1] = 1
    assert fingerprint(item) != ref
    item["frame"][1, 1] = 0
    assert fingerprint(item) == ref
    item["codes"][1]["corners"][0][1] = 0
    assert fingerprint(item) != ref


@pytest.mark.hardware
@pytest.mark.harness_smoke
@pytest.mark.skipif(
    os.getenv("CAMERA_HARDWARE") != "1" or os.getenv("QUAD_INTEGRITY") != "1",
    reason="Requires explicit CAMERA_HARDWARE=1 and QUAD_INTEGRITY=1 on the designated stand",
)
def test_quad_hardware_integrity(tmp_path, monkeypatch):
    recipe = tmp_path / "quad_integrity.yaml"
    recipe.write_text(yaml.safe_dump(_recipe()), encoding="utf-8")
    monkeypatch.setenv("QUAD_INTEGRITY_DIR", str(tmp_path))
    harness = BackendHarness(recipe=recipe, log_dir=tmp_path / "logs", run_gate=True, ready_timeout=60)
    with harness as driver:
        deadline = time.monotonic() + 40
        while not driver.run_status()["result"]["start_allowed"]:
            assert time.monotonic() < deadline, driver.run_status()
            time.sleep(0.25)
        for name, serial in SERIALS.items():
            ready = _metrics(driver, name)
            assert ready["identity"]["serial"] == serial and ready["state"] == "armed"
            assert not ready.get("captured_total")
        harness.start_run()
        for _ in range(12):
            time.sleep(5)
            assert driver.run_status()["result"]["state"] == "running", driver.run_status()
        assert driver.run_stop()["result"]["accepted"]
        deadline = time.monotonic() + 25
        while (state := driver.run_status()["result"])["state"] == "stopping":
            assert time.monotonic() < deadline, state
            time.sleep(0.1)
        assert state["state"] == "ready", state
        for name in SERIALS:
            rows = (tmp_path / f"verify_{name}.jsonl").read_text(encoding="utf-8").splitlines()
            receipts = [json.loads(row) for row in rows]
            assert receipts
            for seq, (key, valid, times) in enumerate(receipts, 1):
                assert key == [name, receipts[0][0][1], seq] and valid
                assert times[0] > 0 and times[1:] == sorted(times[1:])
            while True:
                obs = _metrics(driver, name)
                if obs.get("captured_total") == obs.get("frames") == len(rows) and obs.get("pending") == 0:
                    break
                assert time.monotonic() < deadline, name
                time.sleep(0.25)
            for k in (
                "overwritten",
                "frame_callback_errors",
                "source_skipped_total",
                "dropped",
                "incomplete",
                "lost_packets",
                "lost_frames",
                "trigger_lost",
                "trigger_missed",
                "errors",
                "param_errors_count",
            ):
                assert obs[k] == 0, (name, k, obs[k])
            if name.startswith("reader"):
                assert obs["ok"] + obs["bad_code"] + obs["no_code"] == len(rows)
            delays = sorted((times[-1] - times[1]) / 1e6 for _, _, times in receipts)
            p99 = delays[math.ceil(0.99 * len(rows)) - 1]
            print(f"{name} verified={len(rows)} p99_ms={p99:.3f} max_ms={max(delays):.3f}")
            stages = ("get_frame", "queue", "prepare", "source_check", "dispatch", "sink_check")
            for i, stage in enumerate(stages):
                values = sorted((ts[i + 1] - ts[i] if i else ts[0]) / 1e6 for _, _, ts in receipts)
                quantiles = [round(values[math.ceil(q * len(rows)) - 1], 3) for q in (0.50, 0.95, 0.99, 1)]
                print(f"{name} {stage} p50/p95/p99/max ms {quantiles}")
