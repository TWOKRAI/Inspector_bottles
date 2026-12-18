"""Bad upstream processing must never be treated as an empty detections list."""

import time

import numpy as np
import pytest

from Plugins.control.robot_control.plugin import RobotControlPlugin

from .test_t47d4_marker_policy import _defect_item, _plugin


@pytest.mark.parametrize(
    ("fields", "origin"),
    [
        ({"paused_by": "detector", "detections": []}, "paused_by"),
        ({"inspection_status": "suspect", "detections": []}, "suspect"),
        ({"inspection_status": "not_inspected", "detections": []}, "not_inspected"),
        ({"inspection_status": "not_inspected", "overflow_marker": True, "detections": []}, "not_inspected"),
        ({}, "missing_detections"),
        ({"detections": None}, "invalid_detections"),
        ({"detections": ""}, "invalid_detections"),
        ({"detections": [[]]}, "invalid_detections"),
        ({"detections": [{}]}, "invalid_detections"),
        ({"detections": [{"area": None}]}, "invalid_detections"),
        ({"detections": [{"area": False}]}, "invalid_detections"),
        ({"detections": [{"area": "500"}]}, "invalid_detections"),
        ({"detections": [{"area": -1}]}, "invalid_detections"),
        ({"detections": [{"area": float("nan")}]}, "invalid_detections"),
        ({"detections": [{"area": float("inf")}]}, "invalid_detections"),
    ],
)
@pytest.mark.parametrize("policy", ["reject", "pass"])
def test_uninspected_frame_is_one_unit_and_preserves_metadata(fields, origin, policy):
    p, ctx = _plugin({"not_inspected_action": policy})
    frame = np.zeros((8, 8, 3), dtype=np.uint8)
    item = {
        "frame": frame,
        "camera_id": 3,
        "device_id": "serial",
        "seq_id": 44,
        "frame_id": 44,
        "trace_id": "unit",
        "capture_ts": time.time(),
        "count": 1000,
        "trace_ids": ["foreign-id"],
        "first_capture_ts": 1.0,
        "last_capture_ts": 2.0,
        "other_field": "keep",
        **fields,
    }

    [out] = p.process([item])

    assert out is item
    assert out["frame"] is frame
    assert out["inspection_result"]["action"] == policy
    assert out["inspection_result"]["reason"] == "not_inspected"
    assert out["inspection_result"]["origin"] == origin
    assert (out["camera_id"], out["device_id"], out["seq_id"], out["frame_id"], out["trace_id"]) == (
        3,
        "serial",
        44,
        44,
        "unit",
    )
    assert (out["count"], out["trace_ids"], out["other_field"]) == (1000, ["foreign-id"], "keep")
    stats = p.cmd_get_stats({})
    assert stats["total_inspected"] == stats["total_rejected"] == 0
    assert stats["total_not_inspected"] == 1
    assert stats["actuation_fired_items"] == (1 if policy == "reject" else 0)
    assert len(ctx.events) == 1
    assert ctx.events[0]["count"] == 1
    assert "trace_ids" not in ctx.events[0]
    assert ctx.events[0]["decisive"] is False
    assert not ctx.documents
    assert not p.confirms_inspection(out)


def test_uninspected_frame_uses_only_its_capture_timestamp():
    p, ctx = _plugin({"transit_ms": 1000})
    now = time.time()
    item = {
        "frame": np.zeros((8, 8, 3), dtype=np.uint8),
        "capture_ts": now,
        "first_capture_ts": 1.0,
        "last_capture_ts": 2.0,
        "count": 999,
    }
    p.process([item])
    assert ctx.scheduler.pending() == 1
    assert ctx.events[0]["fire_at"] == pytest.approx(now + 1.0)
    assert ctx.events[0]["count"] == 1


def test_uninspected_frame_does_not_reset_reject_front():
    p, ctx = _plugin()
    p.process([_defect_item()])
    p.process([{"frame": np.zeros((8, 8, 3), dtype=np.uint8), "paused_by": "detector"}])
    p.process([_defect_item()])
    assert len(ctx.documents) == 1
    assert p._total_inspected == p._total_rejected == 2
    assert p._total_not_inspected == 1


def test_disabled_ordinary_frame_still_passes_even_without_detections():
    p, _ = _plugin({"enabled": False})
    [out] = p.process([{"frame": np.zeros((8, 8, 3), dtype=np.uint8), "paused_by": "detector"}])
    assert out["inspection_result"] == {"action": "pass", "reason": "disabled"}
    assert p._total_inspected == 1
    assert p._total_not_inspected == 0
    assert not p.confirms_inspection(out)


@pytest.mark.parametrize("area", [50, 900])
def test_confirms_inspection_only_accepts_real_pass_or_reject(area):
    p, _ = _plugin()
    [out] = p.process([_defect_item(area=area)])
    assert RobotControlPlugin.confirms_inspection(out)

    for fields in (
        {"paused_by": "detector"},
        {"inspection_status": "suspect"},
        {"inspection_status": "not_inspected", "overflow_marker": True},
        {"inspection_status": "not_inspected"},
        {"detections": None},
    ):
        assert not RobotControlPlugin.confirms_inspection({**out, **fields})

    for reason in ("disabled", "not_inspected"):
        assert not RobotControlPlugin.confirms_inspection(
            {**out, "inspection_result": {**out["inspection_result"], "reason": reason}}
        )

    for key in out["inspection_result"]:
        incomplete = dict(out["inspection_result"])
        incomplete.pop(key)
        assert not RobotControlPlugin.confirms_inspection({**out, "inspection_result": incomplete})
    assert not RobotControlPlugin.confirms_inspection({"detections": []})
