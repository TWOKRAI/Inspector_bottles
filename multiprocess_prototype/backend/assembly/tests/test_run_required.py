"""Preserve the explicit run-gate requirement through recipe assembly."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from multiprocess_framework.modules.process_manager_module.launcher import assemble_launcher
from multiprocess_framework.modules.process_manager_module.process.process_manager_process import (
    ProcessManagerProcess,
)
from multiprocess_framework.modules.process_manager_module.topology.blueprint import ProcessConfig
from multiprocess_framework.modules.process_module.configs.process_launch_config import ProcessLaunchConfig
from multiprocess_prototype.backend.assembly.assembler import BlueprintAssembler
from multiprocess_prototype.domain.entities.process import Process


@pytest.mark.parametrize("required", [False, True])
def test_explicit_run_required_reaches_pm_after_recipe_roundtrip(required: bool) -> None:
    gui = Process.from_dict({"process_name": "gui", "run_required": required})
    camera = Process.from_dict({"process_name": "camera"})
    assert gui.to_dict()["run_required"] is required
    assert "run_required" not in camera.to_dict()

    processes = BlueprintAssembler(observability_section={}).assemble({"processes": [gui.to_dict(), camera.to_dict()]})
    configs = assemble_launcher(processes)._get_processes_config()
    assert configs["gui"]["run_required"] is required
    assert "run_required" not in configs["gui"]["config"]
    assert "run_required" not in configs["camera"]
    assert "run_required" not in configs["camera"]["config"]

    # PM copies these startup configs verbatim, then filters the required names.
    pm = SimpleNamespace(name="ProcessManager", _process_configs=configs)
    expected = ["gui", "camera"] if required else ["camera"]
    assert ProcessManagerProcess._run_expected_names(pm) == expected


@pytest.mark.parametrize("model", [Process, ProcessConfig, ProcessLaunchConfig])
@pytest.mark.parametrize("invalid", ["false", "0", "off", 0, 1, [], {}])
def test_run_required_rejects_non_boolean_values(model, invalid) -> None:
    with pytest.raises(ValidationError, match="run_required"):
        model(process_name="camera", run_required=invalid)


@pytest.mark.parametrize("bag", ["metadata", "extras"])
def test_opaque_fields_cannot_make_process_optional(bag: str) -> None:
    process = Process.from_dict({"process_name": "camera", bag: {"run_required": False}})
    configs = BlueprintAssembler(observability_section={}).assemble({"processes": [process.to_dict()]})
    assert "run_required" not in configs["camera"]
    assert "run_required" not in configs["camera"]["config"]
    pm = SimpleNamespace(name="ProcessManager", _process_configs=configs)
    assert ProcessManagerProcess._run_expected_names(pm) == ["camera"]
