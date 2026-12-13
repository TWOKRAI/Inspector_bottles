"""P5a. Reject a broken device binding while the blueprint is still valid."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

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
    assert any("devices" in str(e) or "robot_main" in str(e) for e in errors)


@pytest.mark.parametrize("recipe", ["letter_robot_sim", "hikvision_letter_robot"])
def test_activating_invalid_recipe_has_no_side_effects(recipe):
    from multiprocess_prototype.frontend.widgets.tabs.recipes.presenter import RecipesPresenter

    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / f"{recipe}.yaml").read_text(encoding="utf-8"))
    store, view = MagicMock(), MagicMock()
    store.get_active.return_value = "previous"
    store.read_raw.return_value = raw
    calls = []
    presenter = RecipesPresenter(
        store=store,
        view=view,
        upsert_devices_fn=lambda *_: calls.append("upsert"),
        apply_topology_fn=lambda *a, **k: calls.append("apply"),
    )
    store.set_active.side_effect = lambda name: calls.append(name) or True
    next(d for d in raw["devices"] if d["kind"] == "robot")["protocol"] = "delta_v1"
    presenter.on_set_active(recipe)
    assert calls == []
    view.show_error.assert_called_once()
