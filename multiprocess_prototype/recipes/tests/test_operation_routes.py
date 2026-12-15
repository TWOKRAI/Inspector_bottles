"""Purpose: P5a. Reject a broken device binding while the blueprint is still valid."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from multiprocess_prototype.backend.recipe_format_hook import InspectorRecipeFormatHook

__all__ = []


@pytest.mark.parametrize("name", ["word_layout", "robot_io", "device_hub"])
@pytest.mark.parametrize("style", ["nested", "flat"])
@pytest.mark.parametrize("policy", [{"severity": {"failure": "out_of_spec"}}, {"hold_s": 1.0}])
def test_route_cannot_delay_or_downgrade_execution_failure(name, style, policy):
    from multiprocess_prototype.recipes.devices_sync import inject_recipe_devices
    from multiprocess_prototype.recipes.save import RecipeValidationError

    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / "letter_robot_sim.yaml").read_text(encoding="utf-8"))
    plugins = [pl for p in raw["blueprint"]["processes"] for pl in p.get("plugins", [])]
    plugin = next(pl for pl in plugins if pl["plugin_name"] == name)
    node = plugin.setdefault("config", {}) if style == "nested" else plugin
    node["readiness"] = policy
    assert any("readiness" in str(e) for e in InspectorRecipeFormatHook().validate(raw))
    with pytest.raises(RecipeValidationError, match="readiness"):
        inject_recipe_devices(raw["blueprint"], raw["devices"])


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
@pytest.mark.parametrize(
    "defect", ["protocol", "flat_topology", "no_hub", "extra_hub", "recipe_devices", "recipe_origin"]
)
def test_activating_invalid_recipe_has_no_side_effects(recipe, defect):
    from multiprocess_prototype.frontend.widgets.tabs.recipes.presenter import RecipesPresenter

    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / f"{recipe}.yaml").read_text(encoding="utf-8"))
    store, view = MagicMock(), MagicMock()
    store.get_active.return_value = "previous"
    store.read_raw.return_value = raw
    store.read_raw_with_rev.return_value = raw, "first"
    calls = []
    presenter = RecipesPresenter(
        store=store,
        view=view,
        upsert_devices_fn=lambda *_: calls.append("upsert"),
        apply_topology_fn=lambda *a, **k: calls.append("apply"),
    )
    store.set_active.side_effect = lambda name: calls.append(name) or True
    plugins = next(p for p in raw["blueprint"]["processes"] if p["process_name"] == "devices")["plugins"]
    hub = next(p for p in plugins if p["plugin_name"] == "device_hub")
    if defect == "no_hub":
        plugins.remove(hub)
    elif defect == "extra_hub":
        plugins.append(dict(hub))
    elif defect in ("recipe_devices", "recipe_origin"):
        hub["config"][defect] = (
            [dict(raw["devices"][0], protocol="delta_v1")] if defect == "recipe_devices" else "other"
        )
    else:
        raw["devices"][0]["protocol"] = "delta_v1"
        if defect == "flat_topology":
            raw.update(raw.pop("blueprint"))
    presenter.on_set_active(recipe)
    assert calls == []
    view.show_error.assert_called_once()
    errors = InspectorRecipeFormatHook().validate(raw)
    assert errors
    if defect in ("protocol", "flat_topology"):
        assert errors[0]["path"] == "devices[0].protocol"


@pytest.mark.parametrize("recipe", ["letter_robot_sim", "hikvision_letter_robot"])
@pytest.mark.parametrize("style", ["nested", "flat"])
def test_layout_mismatch_rejected_before_boot(recipe, style):
    from multiprocess_prototype.recipes.devices_sync import inject_recipe_devices
    from multiprocess_prototype.recipes.save import RecipeValidationError

    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / f"{recipe}.yaml").read_text(encoding="utf-8"))
    proc = next(p for p in raw["blueprint"]["processes"] if p["process_name"] == "layout")
    layout = next(p for p in proc["plugins"] if p["plugin_name"] == "word_layout")
    (layout["config"] if style == "nested" else layout)["device_id"] = "no_such_robot"
    errors = InspectorRecipeFormatHook().validate(raw)
    assert any("word_layout.config.device_id" in str(e) for e in errors)
    with pytest.raises(RecipeValidationError, match="word_layout.config.device_id"):
        inject_recipe_devices(raw["blueprint"], raw["devices"])


@pytest.mark.parametrize(
    "recipe,source,source_class,source_type",
    [
        ("letter_robot_sim", "camera_service", "Plugins.sources.camera_service.plugin.CameraServicePlugin", "stream"),
        ("hikvision_letter_robot", "hikvision", "Services.hikvision_camera.plugin.plugin.HikvisionCameraPlugin", None),
    ],
)
def test_real_builder_binds_all_three_participants(recipe, source, source_class, source_type, tmp_path, monkeypatch):
    from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
    from multiprocess_prototype.backend.config.manifest import load_manifest
    from multiprocess_prototype.backend.launch import SystemBuilder

    manifest = load_manifest(Path(__file__).resolve().parents[2] / "app.yaml")
    procs = dict(SystemBuilder.from_manifest(manifest, recipe).build()._processes)
    camera = procs["camera_0"]["config"]["plugins"][0]
    assert (camera["plugin_name"], camera["plugin_class"]) == (source, source_class)
    assert PluginOrchestrator._extract_plugin_config(camera).get("camera_type") == source_type
    plugins = {
        p["plugin_name"]: PluginOrchestrator._extract_plugin_config(p)
        for name in ("layout", "devices")
        for p in procs[name]["config"]["plugins"]
        if p["plugin_name"] in ("word_layout", "robot_io", "device_hub")
    }
    route = dict(
        subject="robot_main",
        sender="layout",
        owner="processes.layout.state.word_layout.owner",
        execution="devices.state.robot_main.job_outcomes",
        transfer="processes.layout.state.robot_io.job_outcomes",
    )
    assert plugins["device_hub"]["operation_routes"] == [route]
    for role in ("word_layout", "robot_io"):
        assert plugins[role]["operation_route"] == route
        assert plugins[role]["device_id"] == "robot_main"
    devices = plugins["device_hub"]["recipe_devices"]
    assert {(d["id"], d["kind"], d["protocol"]) for d in devices} == {
        ("robot_main", "robot", "delta_v2"),
        ("vfd_belt", "vfd", "gd20_bridge"),
    }
    _check_catalog(devices, procs["devices"]["config"]["executors"], tmp_path, monkeypatch)


def _check_catalog(devices, executors, tmp_path, monkeypatch):
    """Сверить объявления выбранных драйверов с регистрацией F8f, без подключения приборов."""
    from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
    from multiprocess_framework.modules.process_module.tests.test_plugin_command_contract import _Services
    from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import Rig
    from Services.device_hub.kinds import DEFAULT_KINDS

    kinds = {kind.kind: kind for kind in DEFAULT_KINDS}
    specs = {}
    for entry in devices:
        kind = kinds[entry["kind"]]
        driver = kind.driver_class(entry["protocol"])
        specs.update({f"{kind.prefix}_{spec.name}": spec for spec in driver.OP_SPECS})
    rig = Rig(tmp_path, monkeypatch, executors=executors)
    try:
        services = _Services(name="devices", router_manager=object())
        services.command_manager = rig.cm
        services.contract_registry = rig.ctx.services.contract_registry
        BuiltinCommands(services)._register_introspect_commands()
        reply = rig.cm.handle_command({"command": "introspect.capabilities", "data": {}})
        assert reply["success"]
        catalog = {e["name"]: e for e in reply["commands"]}
        common = dict(
            device_id=("str", True),
            run_token=("str", True),
            job_id=("str", True),
            char=("str", True),
            slot=("int", True),
            x_mm=("float", True),
            y_mm=("float", True),
            z_mm=("float", False),
            track_id=("str | int | None", False),
        )
        expected = {
            "robot_return_job": common,
            "robot_enqueue_job": dict(
                common,
                place_x=("float", True),
                place_y=("float", True),
                place_z=("float", False),
                place_rz=("float", False),
                e_capture=("int | None", False),
            ),
            "vfd_set_freq": dict(device_id=("str", True), freq_hz=("float", True)),
        }
        for name in (*expected, "robot_stop", "vfd_stop"):
            spec, item = specs[name], catalog[name]
            operation = dict(mode="sync", order_by="device_id", stop_class=name.endswith("_stop"))
            if name in ("robot_enqueue_job", "robot_return_job"):
                operation.update(
                    mode="async",
                    key="job_id",
                    type="OperationSnapshot",
                    output="devices.state.{device_id}.job_outcomes",
                )
            assert item["operation"] == spec.operation("device_id") == operation
            if name in expected:
                assert {p["name"]: (p["type"], p["required"]) for p in item["params_schema"]} == expected[name]
                assert rig.plugin.command_options(name)["contract"] is spec.argument_type()
    finally:
        rig.close()


@pytest.mark.parametrize("defect", ["model", "output", "stop"])
def test_bad_driver_declaration_rejected_before_boot(defect):
    from dataclasses import replace

    from multiprocess_prototype.recipes.devices_sync import validate_operation_routes
    from multiprocess_prototype.recipes.save import RecipeValidationError
    from Services.device_hub.kinds import DEFAULT_KINDS
    from Services.device_hub.operation_models import ReturnJob

    kind = next(k for k in DEFAULT_KINDS if k.kind == "robot")
    driver = kind.driver_class("delta_v2")
    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / "letter_robot_sim.yaml").read_text(encoding="utf-8"))
    specs = {s.name: s for s in driver.OP_SPECS}
    if defect == "model":
        specs["enqueue_job"] = replace(specs["enqueue_job"], args_model=ReturnJob)
    elif defect == "output":
        specs["enqueue_job"] = replace(specs["enqueue_job"], output="other.{device_id}.jobs")
    else:
        specs["stop"] = replace(specs["stop"], preempts=False)

    class Changed(driver):
        OP_SPECS = tuple(specs.values())

    invalid = replace(kind, drivers={"delta_v2": Changed})
    with pytest.raises(RecipeValidationError, match="robot_main"):
        validate_operation_routes(raw, device_kinds=[invalid])


@pytest.mark.parametrize("defect", ["reverse", "alias", "empty", "no_sender", "intent_alias"])
def test_direction_and_distinct_ports_required(defect):
    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / "letter_robot_sim.yaml").read_text(encoding="utf-8"))
    plugins = next(p for p in raw["blueprint"]["processes"] if p["process_name"] == "layout")["plugins"]
    layout = next(p for p in plugins if p["plugin_name"] == "word_layout")
    sender = next(p for p in plugins if p["plugin_name"] == "robot_io")
    if defect == "reverse":
        plugins.reverse()
    elif defect == "no_sender":
        plugins.remove(sender)
    else:
        value = {"alias": "robot_job", "intent_alias": "return_intent"}.get(defect)
        layout["config"]["return_jobs_key"] = sender["config"]["return_jobs_source"] = value
    assert InspectorRecipeFormatHook().validate(raw)


def test_two_instances_and_one_writer_per_subject():
    from multiprocess_prototype.recipes.devices_sync import inject_recipe_devices
    from multiprocess_prototype.recipes.save import RecipeValidationError

    def line(device):
        return dict(
            process_name=f"layout_{device}",
            plugins=[
                dict(plugin_name="word_layout"),
                dict(plugin_name="robot_io", device_id=device, target_process="station"),
            ],
        )

    devices = [dict(id=name, kind="robot", protocol="delta_v2") for name in ("left", "right")]
    hub = dict(process_name="station", plugins=[dict(plugin_name="device_hub")])
    topology = dict(processes=[line("left"), line("right"), hub])
    prepared = inject_recipe_devices(topology, devices)
    routes = prepared["processes"][-1]["plugins"][0]["config"]["operation_routes"]
    assert [r["execution"] for r in routes] == ["devices.state.left.job_outcomes", "devices.state.right.job_outcomes"]
    assert routes[1]["sender"] == "layout_right"
    assert "config" not in hub["plugins"][0]
    topology["processes"][1]["plugins"][1]["device_id"] = "left"
    with pytest.raises(RecipeValidationError, match="повторный писатель"):
        inject_recipe_devices(topology, devices)
