"""P5a. Reject a broken device binding while the blueprint is still valid."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from multiprocess_prototype.backend.recipe_format_hook import InspectorRecipeFormatHook

__all__ = []


@pytest.mark.parametrize("recipe", ["letter_robot_sim", "hikvision_letter_robot"])
@pytest.mark.parametrize("defect", ["missing", "unknown_protocol", "v1", "duplicate"])
def test_two_devices_and_invalid_target_rejected(recipe, defect):
    path = Path(__file__).resolve().parents[1] / f"{recipe}.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    hook = InspectorRecipeFormatHook()
    assert not hook.validate(raw)
    devices = raw["devices"]
    assert {d["id"]: d["protocol"] for d in devices} == {"robot_main": "delta_v2", "vfd_belt": "gd20_bridge"}
    robot = next(d for d in devices if d["id"] == "robot_main")
    if defect == "missing":
        devices.remove(robot)
    elif defect == "duplicate":
        devices.append(dict(robot))
    else:
        robot["protocol"] = "INVALID" if defect == "unknown_protocol" else "delta_v1"
    errors = hook.validate(raw)
    assert errors, f"{recipe} accepts {defect} with unchanged blueprint"
