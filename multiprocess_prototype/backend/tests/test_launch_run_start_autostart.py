"""Purpose: Проверить действие при пуске при сборке манифеста. Слепая приёмка 2.15d."""

from __future__ import annotations

__all__ = []

from types import SimpleNamespace

import pytest
import yaml
from multiprocess_prototype.backend.launch import SystemBuilder


def _enable():
    return {"op": "servo", "args": {"on": True}}


def _warnings(caplog):
    return [(r.levelname, r.getMessage()) for r in caplog.records if "on_run_start" in r.getMessage()]


def _from_manifest(tmp_path, configured, override, location="recipe"):
    records = [
        {"id": "r", "kind": "robot", "params": {"on_run_start": _enable(), "keep": 7}},
        {"id": "g", "kind": "gate", "params": {"on_run_start": {"op": "open", "args": {}}, "keep": 8}},
        {"id": "quiet", "kind": "vfd", "params": {"keep": 9}},
    ]
    system = tmp_path / "system.yaml"
    system.write_text(
        yaml.safe_dump({"run_autostart": configured, "discovery": {"auto_discover": False}}), encoding="utf-8"
    )
    pipeline = tmp_path / "recipe.yaml"
    topology = {"processes": [{"process_name": "devices", "plugins": [{"plugin_name": "device_hub"}]}]}
    data = {"name": "demo", "devices": records, "blueprint": topology}
    plugin = topology["processes"][0]["plugins"][0]
    if location == "secondary":
        plugin.update(plugin_name="hub_secondary", plugin_class="Plugins.hub.device_hub.plugin.DeviceHubPlugin")
    if location != "recipe":
        target = plugin if location == "flat" else plugin.setdefault("config", {})
        target["recipe_devices"] = records
        if location != "both":
            del data["devices"]
    pipeline.write_text(yaml.safe_dump(data), encoding="utf-8")
    app = SimpleNamespace(
        base=[], system=system, pipeline=pipeline, presentation=None, source=tmp_path / "app.yaml", styles=None
    )
    built = SystemBuilder.from_manifest(app, run_autostart=override)
    assert yaml.safe_load(pipeline.read_text(encoding="utf-8")) == data
    assert built._sys_config.run_autostart is (configured if override is None else override)
    from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator

    built_plugin = built._blueprint["processes"][0]["plugins"][0]
    actual = PluginOrchestrator._extract_plugin_config(built_plugin)
    return actual["recipe_devices"], records


@pytest.mark.parametrize("location", ["recipe", "flat", "nested", "both", "secondary"])
@pytest.mark.parametrize("configured,override", [(True, None), (False, True)])
def test_autostart_drops_action(tmp_path, caplog, configured, override, location):
    obtained, records = _from_manifest(tmp_path, configured, override, location)
    for record in records:
        record["params"].pop("on_run_start", None)
    assert obtained == records
    assert sorted(_warnings(caplog)) == [
        ("WARNING", f"run_autostart: у {dev} on_run_start выключен — сочетание запрещено") for dev in ("g", "r")
    ]


@pytest.mark.parametrize("configured,override", [(False, None), (True, False)])
def test_no_autostart_keeps_action(tmp_path, caplog, configured, override):
    obtained, records = _from_manifest(tmp_path, configured, override)
    assert obtained == records
    assert _warnings(caplog) == []
