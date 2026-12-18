"""A recipe must opt into the same per-frame path that the runtime can drain."""

import pytest

from multiprocess_framework.modules.process_module.plugins.base import ProcessModulePlugin
from multiprocess_prototype.backend.assembly.assembler import BlueprintAssembler, BlueprintInvalid
from multiprocess_prototype.domain.entities.process import Process


class _Source(ProcessModulePlugin):
    category = "source"

    def capture_watermark(self):
        return 0

    def capture_status(self):
        return {}


class _WatermarkOnly(_Source):
    capture_status = None


class _Stage(ProcessModulePlugin):
    category = "processing"


class _Terminal(_Stage):
    @staticmethod
    def confirms_inspection(item):
        return True


def _definition(cls):
    return {"plugin_class": f"{cls.__module__}.{cls.__name__}", "plugin_name": cls.__name__, "category": cls.category}


def _processes():
    return [
        {"process_name": "cam", "chain_targets": ["detector"], "plugins": [_definition(_Source)]},
        {
            "process_name": "detector",
            "chain_targets": ["inspector"],
            "extras": {"overflow": "every"},
            "plugins": [_definition(_Stage)],
        },
        {
            "process_name": "inspector",
            "extras": {"overflow": "every", "drain_sources": ["cam"]},
            "plugins": [_definition(_Terminal)],
        },
    ]


def _assemble(processes):
    return BlueprintAssembler(observability_section={}).assemble({"processes": processes})


@pytest.mark.parametrize("form", ["flat", "extras", "equal"])
def test_drain_sources_survives_domain_roundtrip_and_assembly(form):
    processes = _processes()
    terminal = processes[-1]
    if form == "flat":
        terminal["drain_sources"] = terminal["extras"].pop("drain_sources")
    elif form == "equal":
        terminal["drain_sources"] = ["cam"]
    processes = [Process.from_dict(process).to_dict() for process in processes]

    configs = _assemble(processes)

    assert configs["cam"]["config"]["drain_source"] is True
    assert configs["inspector"]["config"]["drain_sources"] == ["cam"]
    assert "drain_source" not in configs["detector"]["config"]


@pytest.mark.parametrize(
    "fields",
    [
        {"drain_sources": ["different"]},
        {"drain_sources": None},
        {"metadata": {"drain_sources": ["cam"]}},
    ],
)
def test_conflicting_or_misplaced_drain_configuration_is_rejected(fields):
    processes = _processes()
    terminal = {**processes[-1], **fields}
    processes[-1] = terminal
    with pytest.raises(ValueError, match="drain_sources"):
        _assemble(processes)
    with pytest.raises(ValueError, match="drain_sources"):
        Process.from_dict(terminal)


@pytest.mark.parametrize("value", [None, [], [" "], ["cam ", "cam"], ["cam", "cam"], 5, "cam"])
def test_invalid_flat_drain_sources_never_disable_opt_in(value):
    processes = _processes()
    processes[-1]["extras"].pop("drain_sources")
    processes[-1]["drain_sources"] = value
    with pytest.raises(ValueError, match="drain_sources"):
        _assemble(processes)


@pytest.mark.parametrize("target", ["broadcast", "all", "detector.worker", "detector"])
def test_duplicate_broadcast_or_hierarchical_mandatory_routes_are_rejected(target):
    processes = _processes()
    processes[0]["chain_targets"].append(target)
    with pytest.raises(ValueError, match="drain_sources"):
        _assemble(processes)


def test_untracked_upstream_source_is_rejected():
    processes = _processes()
    processes.append({"process_name": "second", "chain_targets": ["detector"]})
    with pytest.raises(ValueError, match="drain_sources excludes incoming processes"):
        _assemble(processes)


@pytest.mark.parametrize("index", [1, 2])
def test_join_is_not_a_per_frame_inspection_path(index):
    processes = _processes()
    processes[index]["collector"] = {"mode": "join", "inputs": ["frame", "overlay"]}
    with pytest.raises(ValueError, match="drain_sources does not support a multi-input join"):
        _assemble(processes)


def test_terminal_must_not_route_back_into_its_own_path():
    processes = _processes()
    processes[-1]["chain_targets"] = ["detector"]
    with pytest.raises(ValueError, match="drain_sources"):
        _assemble(processes)


def test_mandatory_reader_cannot_be_excluded_from_shm_loan_accounting():
    processes = _processes()
    processes[0]["extras"] = {"copy_out_targets": ["detector"]}
    with pytest.raises(ValueError, match="drain_sources mandatory destination.*copy_out_targets"):
        _assemble(processes)


def test_optional_preview_can_still_copy_out_alongside_mandatory_edges():
    processes = _processes()
    processes[0]["chain_targets"].append("display")
    processes[0]["extras"] = {"copy_out_targets": ["display"]}
    processes[1]["collector"] = {"mode": "fanin", "timeout_sec": 0.1}
    processes.append({"process_name": "display", "run_required": False})

    configs = _assemble(processes)

    assert configs["cam"]["config"]["copy_out_targets"] == ["display"]
    assert configs["cam"]["config"]["drain_source"] is True
    assert configs["display"]["run_required"] is False


def test_parallel_origins_may_share_the_same_loss_accounted_processing_path():
    processes = _processes()
    processes.append({"process_name": "second", "chain_targets": ["detector"], "plugins": [_definition(_Source)]})
    processes[2]["extras"]["drain_sources"].append("second")

    configs = _assemble(processes)

    assert configs["cam"]["config"]["drain_source"] is True
    assert configs["second"]["config"]["drain_source"] is True


def test_wire_into_mandatory_process_requires_a_real_data_route():
    from multiprocess_framework.modules.process_module.plugins.registry import PluginRegistry
    from Plugins.control.robot_control.plugin import RobotControlPlugin
    from Plugins.processing.blob_detector.plugin import BlobDetectorPlugin
    from Plugins.processing.color_mask.plugin import ColorMaskPlugin
    from Services.hikvision_camera.plugin.plugin import HikvisionCameraPlugin

    def definition(cls):
        return {
            "plugin_class": f"{cls.__module__}.{cls.__name__}",
            "plugin_name": cls.name,
            "category": cls.category,
        }

    classes = [HikvisionCameraPlugin, BlobDetectorPlugin, RobotControlPlugin, ColorMaskPlugin]
    snapshot = PluginRegistry.snapshot()
    try:
        for cls in classes:
            PluginRegistry.register(name=cls.name, plugin_class=cls, category=cls.category)
        processes = _processes()
        processes.append({"process_name": "aux", "chain_targets": []})
        processes[0]["chain_targets"].append("aux")
        for process, cls in zip(processes, classes, strict=True):
            process["plugins"] = [definition(cls)]
        wires = [
            {"source": "cam.hikvision.frame", "target": "detector.blob_detector.frame"},
            {"source": "cam.hikvision.frame", "target": "aux.color_mask.frame"},
            {"source": "detector.blob_detector.frame", "target": "inspector.robot_control.frame"},
            {"source": "detector.blob_detector.detections", "target": "inspector.robot_control.detections"},
        ]
        assembler = BlueprintAssembler(observability_section={})
        assembler.assemble({"processes": processes, "wires": wires})
        wires.append({"source": "aux.color_mask.mask", "target": "detector.blob_detector.mask"})
        with pytest.raises(ValueError, match="drain_sources wire has no corresponding chain_targets route"):
            assembler.assemble({"processes": processes, "wires": wires})
    finally:
        PluginRegistry.restore(snapshot)


@pytest.mark.parametrize(
    "class_path",
    [
        "Services.code_reader.plugin.sdk_plugin.CodeReaderSdkPlugin",
        "code_reader_sdk",
        "camera_service",
    ],
)
def test_legacy_sources_on_mandatory_route_rejected_before_boot(class_path):
    processes = _processes()
    processes[0]["plugins"] = [{"plugin_class": class_path, "plugin_name": "legacy", "category": "source"}]
    with pytest.raises(BlueprintInvalid, match="capture_watermark"):
        _assemble(processes)


def test_legacy_reader_autostart_cannot_bypass_inspector_gate_via_preview_branch():
    preview = {
        "process_name": "preview",
        "plugins": [{"plugin_class": "code_reader_sdk", "plugin_name": "legacy", "category": "source"}],
    }
    assert _assemble([preview])  # Existing standalone demo, without drain.
    with pytest.raises(BlueprintInvalid, match="deferred SDK start"):
        _assemble([*_processes(), preview])
    preview["plugins"][0]["config"] = {"auto_start": False}
    assert _assemble([*_processes(), preview])


@pytest.mark.parametrize(
    "index, replacement, match",
    [
        (0, [], "capture_watermark"),
        (0, [_definition(_Stage)], "capture_watermark"),
        (0, [_definition(_WatermarkOnly)], "capture_status"),
        (0, [_definition(_Source), _definition(_Source)], "capture_watermark"),
        (0, [_definition(_Source), _definition(_Stage)], "processing stages outside"),
        (1, [], "no processing plugin"),
        (1, [_definition(_Source)], "second source"),
        (2, [_definition(_Stage)], "confirms_inspection"),
        (2, [], "confirms_inspection"),
        (2, [_definition(_Terminal), _definition(_Stage)], "confirms_inspection"),
    ],
)
def test_mandatory_path_requires_declared_runtime_capabilities(index, replacement, match):
    processes = _processes()
    processes[index]["plugins"] = replacement
    with pytest.raises(BlueprintInvalid, match=match):
        _assemble(processes)


def test_drain_source_requires_run_gate_even_with_watermark():
    processes = _processes()
    processes[0]["plugins"][0]["config"] = {"run_gated": False}
    with pytest.raises(BlueprintInvalid, match="capture_watermark"):
        _assemble(processes)


@pytest.mark.parametrize("separate", [False, True])
@pytest.mark.parametrize("short_name", [False, True])
def test_circle_detections_cannot_feed_robot_control(separate, short_name):
    from Plugins.control.robot_control.plugin import RobotControlPlugin
    from Plugins.processing.circle_detector.plugin import CircleDetectorPlugin

    circle = _definition(CircleDetectorPlugin)
    robot = _definition(RobotControlPlugin)
    # Keep instance id different from the registry key even for short paths.
    if short_name:
        circle["plugin_class"] = CircleDetectorPlugin.name
        robot["plugin_class"] = RobotControlPlugin.name
    if separate:
        processes = [
            {"process_name": "detector", "plugins": [circle], "chain_targets": ["inspector"]},
            {"process_name": "inspector", "plugins": [robot]},
        ]
        wires = [
            {"source": f"detector.{circle['plugin_name']}.{port}", "target": f"inspector.{robot['plugin_name']}.{port}"}
            for port in ("frame", "detections")
        ]
    else:
        processes = [{"process_name": "inspector", "plugins": [circle, robot]}]
        wires = []
    with pytest.raises(BlueprintInvalid, match="circle_detector.radius.*robot_control.area"):
        BlueprintAssembler(observability_section={}).assemble({"processes": processes, "wires": wires})


def test_area_detector_can_replace_circle_records_before_robot():
    from Plugins.control.robot_control.plugin import RobotControlPlugin
    from Plugins.processing.blob_detector.plugin import BlobDetectorPlugin
    from Plugins.processing.circle_detector.plugin import CircleDetectorPlugin

    processes = [
        {
            "process_name": "inspector",
            "plugins": [
                _definition(CircleDetectorPlugin),
                _definition(BlobDetectorPlugin),
                _definition(RobotControlPlugin),
            ],
        }
    ]
    assert _assemble(processes)
