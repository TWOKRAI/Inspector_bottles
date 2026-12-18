"""The quad recipe must not claim the same physical camera twice."""

from pathlib import Path

import pytest
import yaml

from multiprocess_prototype.backend.assembly.assembler import BlueprintAssembler, BlueprintInvalid


@pytest.mark.parametrize(("name", "field"), [("camera", "device_serial"), ("reader", "device_ip")])
@pytest.mark.parametrize("nested", [False, True])
def test_quad_rejects_duplicate_automatic_owners(name, field, nested):
    recipe = Path(__file__).resolve().parents[3] / "recipes" / "hikvision_id3013_quad.yaml"
    quad = yaml.safe_load(recipe.read_text(encoding="utf-8"))["blueprint"]
    # No GUI, shortcuts or device access needed for the owner check.
    pair = [p for p in quad["processes"] if p["process_name"].startswith(name + "_")]
    assert len(pair) == 2
    for process in pair:
        process["chain_targets"] = []
        process["plugins"][0].pop("code_preview_fps", None)
    assembler = BlueprintAssembler(observability_section={})
    blueprint = {"processes": pair}
    assert len(assembler.assemble(blueprint)) == 2
    first, second = [p["plugins"][0] for p in pair]
    if nested:
        second = second.setdefault("config", {})
    second[field] = first[field]
    with pytest.raises(BlueprintInvalid, match="Два владельца камеры") as exc:
        assembler.assemble(blueprint)
    assert all(p["process_name"] in str(exc.value) for p in pair)
    assert first[field] not in str(exc.value)
    second["auto_start"] = False
    assert len(assembler.assemble(blueprint)) == 2


@pytest.mark.parametrize("nested", [False, True])
def test_code_preview_must_not_feed_pixel_inspector(nested):
    # Register both sides of the actual wires even when running this file in isolation.
    from Plugins.render.overlay_draw.plugin import OverlayDrawPlugin
    from Services.code_reader.plugin.device_plugin import CodeReaderDevicePlugin

    recipe = Path(__file__).resolve().parents[3] / "recipes" / "hikvision_id3013_quad.yaml"
    quad = yaml.safe_load(recipe.read_text(encoding="utf-8"))["blueprint"]
    procs = {p["process_name"]: p for p in quad["processes"]}
    reader = procs["reader_1"]
    plugin = reader["plugins"][0]
    assert plugin["plugin_name"] == CodeReaderDevicePlugin.name
    assert procs["draw_1"]["plugins"][0]["plugin_name"] == OverlayDrawPlugin.name
    plugin.pop("code_preview_fps", None)
    settings = plugin.setdefault("config", {}) if nested else plugin
    settings["code_preview_fps"] = 10
    assembler = BlueprintAssembler(observability_section={})
    assembler.assemble(quad)
    reader["chain_targets"].append("camera_0")
    with pytest.raises(BlueprintInvalid, match="code_preview_fps"):
        assembler.assemble(quad)
    reader["chain_targets"].pop()
    procs["draw_1"]["chain_targets"] = ["camera_0"]
    with pytest.raises(BlueprintInvalid, match="code_preview_fps"):
        assembler.assemble(quad)


@pytest.mark.parametrize(
    "second_class", ["camera_service", "Plugins.sources.camera_service.plugin.CameraServicePlugin"]
)
@pytest.mark.parametrize("nested", [False, True])
def test_camera_service_duplicate_index_uses_runtime_name_and_config_precedence(second_class, nested):
    first = {
        "plugin_class": "camera_service",
        "plugin_name": "first",
        "category": "source",
        "camera_type": "hikvision",
        "camera_index": 1,
        "auto_start": True,
    }
    second = {**first, "plugin_class": second_class, "plugin_name": "second", "camera_index": 2}
    settings = second.setdefault("config", {}) if nested else second
    settings["camera_index"] = 1
    blueprint = {"processes": [{"process_name": name, "plugins": [p]} for name, p in (("a", first), ("b", second))]}
    assembler = BlueprintAssembler(observability_section={})
    with pytest.raises(BlueprintInvalid, match="Два владельца камеры mvs по index"):
        assembler.assemble(blueprint)
    settings["camera_index"] = 3
    assert len(assembler.assemble(blueprint)) == 2


@pytest.mark.parametrize("class_form", ["hikvision", ""])
def test_short_name_owner_conflict_with_full_path(class_form):
    first = {
        "plugin_class": "Services.hikvision_camera.plugin.plugin.HikvisionCameraPlugin",
        "plugin_name": "first",
        "category": "source",
        "device_serial": "SameCamera",
    }
    second = {**first, "plugin_class": class_form, "plugin_name": "hikvision", "device_serial": "samecamera"}
    blueprint = {"processes": [{"process_name": name, "plugins": [p]} for name, p in (("a", first), ("b", second))]}
    with pytest.raises(BlueprintInvalid, match="Два владельца камеры mvs по serial"):
        BlueprintAssembler(observability_section={}).assemble(blueprint)
