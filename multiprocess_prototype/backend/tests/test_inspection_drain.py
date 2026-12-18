"""Exercise gated capture -> DataReceiver -> real verdict -> operator STOP without hardware."""

import queue
import threading
import time
from copy import copy

import pytest

from multiprocess_framework.modules.process_manager_module.tests.test_run_stop import _Rig
from multiprocess_framework.modules.process_module.generic.collector_registry import PassThroughCollector
from multiprocess_framework.modules.process_module.generic.data_receiver import DataReceiver
from multiprocess_framework.modules.process_module.generic.inspection_progress import InspectionProgress
from multiprocess_framework.modules.process_module.generic.pipeline_executor import PipelineExecutor
from multiprocess_prototype.backend.assembly.assembler import BlueprintAssembler
from Plugins.control.robot_control.tests.test_t47d4_marker_policy import _plugin
from Services.camera_device.tests.test_inspector_multisource import (
    CAMERA_COUNT,
    DEADLINE_S,
    FRAMES_PER_RUN,
    _Source,
    _wait_for,
)


def _assemble(names):
    # Match the runtime capabilities of the test rig during pre-boot validation.
    source = {
        "plugin_class": "backend_ctl.probes.inspection_drain_plugins.SimCamera",
        "plugin_name": "h12_sim_camera",
        "category": "source",
    }
    terminal = {
        "plugin_class": "backend_ctl.probes.quad_integrity_plugins.IntegritySink",
        "plugin_name": "quad_integrity",
        "category": "processing",
    }
    specs = [{"process_name": name, "chain_targets": ["inspector"], "plugins": [source]} for name in names]
    specs.append(
        {
            "process_name": "inspector",
            "extras": {"drain_sources": list(names), "overflow": "every"},
            "plugins": [terminal],
        }
    )
    return BlueprintAssembler(observability_section={}).assemble({"processes": specs})


@pytest.mark.parametrize("exit_mode", ["stop", "shutdown", "stop_then_shutdown"])
def test_stop_waits_for_inflight_camera_and_each_terminal_result(monkeypatch, exit_mode):
    names = [f"FAKE-MULTI-{i}" for i in range(CAMERA_COUNT)]
    configs = _assemble(names)
    assert all(configs[n]["config"]["drain_source"] for n in names)
    assert configs["inspector"]["config"]["drain_sources"] == names
    rig = _Rig(tuple(names + ["inspector"]), timeout_s=4.0)
    pm = rig.pm
    pm._process_configs = configs
    run, ready = pm._run_event, pm._consumers_ready_event
    stop, pause = threading.Event(), threading.Event()
    release = threading.Event()
    inspecting_last = threading.Event()
    incoming, work = queue.Queue(32), queue.Queue(32)
    cameras, sent, decisions = [], [], []
    plugin, _ctx = _plugin()
    progress = InspectionProgress(names, plugin.confirms_inspection)

    def send(target, msg):
        item = msg["data"]
        sent.append((item["inspection_key"], item["trace_id"]))
        item["detections"] = [] if item["seq_id"] % 2 else [{"area": 2000}]
        incoming.put(msg, timeout=1)

    def receive(**kwargs):
        try:
            return incoming.get(timeout=kwargs["timeout"])
        except queue.Empty:
            return None

    def verdict(target, msg):
        item = msg["data"]
        decisions.append((item["inspection_key"], item["trace_id"], item["inspection_result"]["action"]))

    def barrier(items):
        if items[0]["seq_id"] % FRAMES_PER_RUN == 0:
            inspecting_last.set()
            assert release.wait(DEADLINE_S)

    collector = PassThroughCollector()
    receiver = DataReceiver(receive, None, collector, work, overflow="every")

    def enqueue(items):
        barrier(items)
        receiver.on_items_ready(items)

    collector._on_ready = enqueue
    executor = PipelineExecutor([plugin], ["out"], None, verdict, overflow="every", progress=progress)
    workers = [
        threading.Thread(target=receiver.run_loop, args=(stop, pause), daemon=True),
        threading.Thread(target=executor.run_loop, args=(work, stop, pause), daemon=True),
    ]
    original_view = pm._readiness_view

    def view():
        leaves, restarting = original_view()
        # The rig simulates heartbeat transport. Use actual SDK owner and executor snapshots.
        if run.is_set() and not ready.is_set() and rig.state == "stopping":
            for c in cameras:
                leaves[c.serial] = {**leaves[c.serial], "drain": c.producer.drain_snapshot()}
            leaves["inspector"] = {**leaves["inspector"], "drain": progress.snapshot()}
        return leaves, restarting

    monkeypatch.setattr(pm, "_readiness_view", view)
    try:
        for thread in workers:
            thread.start()
        for i in range(CAMERA_COUNT):
            cameras.append(_Source(i, ready, run, deliver=send))
        for cycle in range(2):
            release.clear()
            inspecting_last.clear()
            rig.to_running()
            ready.set()
            _wait_for(lambda: all(c.final_frame_entered[cycle].is_set() for c in cameras), "SDK calls missing")
            if cycle == 0 or exit_mode != "shutdown":
                assert rig.stop()["accepted"]
            if cycle == 1 and exit_mode != "stop":
                assert pm._cmd_system_shutdown()["accepted"]
                assert not pm._cmd_system_shutdown()["accepted"]
                assert not pm._system_stop_event.is_set()
            assert run.is_set() and not ready.is_set()
            for c in cameras:
                c.release_final_frame[cycle].set()
            assert inspecting_last.wait(DEADLINE_S)
            _wait_for(lambda: all(c.plugin.capture_watermark() is not None for c in cameras), "sources never parked")
            assert rig.state == "stopping" and run.is_set()
            assert not pm._cmd_system_run_start()["success"]
            release.set()
            assert rig.wait_not_stopping()
            if cycle == 1 and exit_mode != "stop":
                assert pm._system_stop_event.wait(DEADLINE_S)
                assert rig.state == "shutting_down", rig.status()
                assert not pm._incomplete_inspection
                assert rig.log.index("clear") < rig.log.index("stop_events")
            else:
                assert rig.state == "ready", rig.status()
            assert len(decisions) == len(sent) == (cycle + 1) * CAMERA_COUNT * FRAMES_PER_RUN
            assert sorted((k, t) for k, t, _ in decisions) == sorted(sent)
            assert all(action == ("pass" if key[2] % 2 else "reject") for key, _, action in decisions)
            assert all(not c.errors for c in cameras)
    finally:
        release.set()
        run.clear()
        for c in cameras:
            c.close()
        stop.set()
        for thread in workers:
            thread.join(DEADLINE_S)
        rig.close()


@pytest.mark.parametrize("kind", ["timeout", "stale", "wrong_epoch", "duplicate", "uninspected"])
def test_failed_drain_latches_fault_until_ack(monkeypatch, kind):
    rig = _Rig(("cam", "inspector"), timeout_s=0.2)
    pm = rig.pm
    pm._process_configs = _assemble(["cam"])
    original_view = pm._readiness_view

    def view():
        leaves, restarting = original_view()
        if rig.state == "stopping" and pm._run_event.is_set():
            terminal = InspectionProgress(["cam"], lambda item: kind != "uninspected")
            row = {"inspection_key": ("cam", "old" if kind == "wrong_epoch" else "new", 1)}
            if kind != "timeout":
                terminal.complete(terminal.begin([row]), [row])
            if kind == "duplicate":
                terminal.begin([row])
            leaves["cam"] = {**leaves["cam"], "drain": {"epoch": "new", "accepted": 1, "error": ""}}
            leaves["inspector"] = {**leaves["inspector"], "drain": terminal.snapshot()}
            if kind == "stale":
                leaves["cam"]["at"] = time.time() - 30
        return leaves, restarting

    monkeypatch.setattr(pm, "_readiness_view", view)
    try:
        rig.to_running()
        assert rig.stop()["accepted"]
        _wait_for(lambda: rig.status()["ack_allowed"], "no fault after missing inspection")
        assert not pm._run_event.is_set()
        assert rig.status()["last_fault"]["reasons"]
        if kind == "timeout":
            reason = rig.status()["last_fault"]["reasons"][0]
            assert reason["node"] == "inspector" and "cam не подтверждены кадры 1..1" in reason["reason"]
        assert not pm._cmd_system_run_start()["success"]
        assert pm._cmd_system_run_ack()["success"]
        assert rig.state == "not_ready"
        assert not pm._cmd_system_run_start()["success"]
    finally:
        rig.close()


def test_stop_worker_start_failure_cannot_confirm_inspection(monkeypatch):
    rig = _Rig(("cam", "inspector"), timeout_s=0.5)
    pm = rig.pm
    pm._process_configs = _assemble(["cam"])
    try:
        rig.to_running()
        pm._lifecycle_submit = None

        def unavailable(thread):
            raise RuntimeError("no threads")

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", unavailable)
            assert pm._cmd_system_run_stop()["accepted"]
        assert rig.state == "fault"
        assert not pm._run_event.is_set()
        assert "не запущена сверка" in str(rig.status()["last_fault"])
        assert rig.status()["ack_allowed"]
        assert pm._cmd_system_run_ack()["success"]
        assert not pm._cmd_system_run_start()["success"]
    finally:
        rig.close()


@pytest.mark.parametrize("outcome", ["false", "exception"])
def test_refused_last_send_blocks_readiness_before_stop(outcome):
    from types import SimpleNamespace

    from multiprocess_framework.modules.process_module.generic.generic_process import GenericProcess

    configs = _assemble(["cam"])
    targets = configs["cam"]["config"]["drain_targets"]
    assert targets == ["inspector"]
    source = SimpleNamespace(name="cam", _drain_targets=targets, send_message=lambda *_: False)
    msg = {"type": "data"}
    assert GenericProcess._send_inspection(source, "gui", msg) is False
    assert GenericProcess._send_inspection(source, "inspector", {"type": "shm_release"}) is False
    assert not getattr(source, "_failed_delivery", None)
    if outcome == "exception":

        def disconnected(*args):
            raise OSError("closed")

        source.send_message = disconnected
        with pytest.raises(OSError):
            GenericProcess._send_inspection(source, "inspector", msg)
    else:
        assert GenericProcess._send_inspection(source, "inspector", msg) is False
    reasons = GenericProcess._process_readiness_reasons(source)
    assert reasons[0]["severity"] == "failure" and "inspector" in reasons[0]["reason"]


def test_camera_gap_cannot_be_hidden_by_locally_contiguous_results():
    from multiprocess_framework.modules.process_manager_module.process.inspection_drain import pending_results

    leaf = {"at": 1.0, "paused": False, "ready": True}
    leaves = {
        "cam": {**leaf, "drain": {"epoch": "e", "accepted": 2, "error": "lost_frames"}},
        "inspector": {**leaf, "drain": {"positions": {"cam": ["e", 2]}, "error": ""}},
    }
    assert "lost_frames" in pending_results({"inspector": ["cam"]}, leaves, 0, 1, 2)["cam"]


def test_detector_failure_never_confirms_pass(monkeypatch):
    import cv2
    import numpy as np

    from Plugins.processing.circle_detector.plugin import CircleDetectorPlugin
    from Plugins.processing.circle_detector.tests.test_plugin import _make_mock_ctx

    detector = CircleDetectorPlugin()
    detector.configure(_make_mock_ctx())

    def failed(*args, **kwargs):
        raise RuntimeError("Hough failure")

    monkeypatch.setattr(cv2, "HoughCircles", failed)
    item = {"frame": np.zeros((32, 32, 3), dtype=np.uint8), "inspection_key": ("cam", "epoch", 1)}
    detected = detector.process([item])
    assert detected[0]["inspection_status"] == "not_inspected"
    plugin, _ = _plugin()
    progress = InspectionProgress(["cam"], plugin.confirms_inspection)
    executor = PipelineExecutor([plugin], [], None, lambda *_: None, overflow="every", progress=progress)
    executor._run_batch(detected, time.perf_counter())
    assert plugin._total_inspected == 0
    assert progress.error == "invalid_result"
    assert progress.snapshot()["positions"]["cam"] is None


def test_ungated_inspection_keeps_sdk_closed():
    rig = _Rig(("cam", "inspector"), timeout_s=0.5)
    pm = rig.pm
    pm._process_configs = _assemble(["cam"])
    pm._run_gate = False
    try:
        rig.tick()
        rig.tick()
        assert not pm._consumers_ready_event.is_set()
        assert not pm._cmd_system_run_start()["success"]
        assert "run_gate" in str(rig.status()["reasons"])
    finally:
        rig.close()


def test_replacement_during_run_invalidates_even_a_new_empty_pair():
    rig = _Rig(("cam", "inspector"), timeout_s=0.5)
    pm = rig.pm
    pm._process_configs = _assemble(["cam"])
    try:
        rig.to_running()
        for name in ("cam", "inspector"):
            processes = pm._process_registry._processes
            processes[name] = copy(processes[name])
        rig.tick()
        assert rig.state == "fault"
        assert not pm._run_event.is_set()
        assert "сменился процесс" in str(rig.status()["last_fault"])
    finally:
        rig.close()


@pytest.mark.parametrize("kind", ["disabled", "failed_status"])
def test_bypass_cannot_reuse_old_detections(kind):
    from types import SimpleNamespace

    plugin, _ = _plugin()
    progress = InspectionProgress(["cam"], plugin.confirms_inspection)
    plugins = [plugin]
    item = {"inspection_key": ("cam", "epoch", 1), "detections": []}
    if kind == "disabled":
        plugins.insert(0, SimpleNamespace(name="detector", enabled=False))
    else:
        item["inspection_status"] = "failed"
    executor = PipelineExecutor(plugins, [], None, lambda *_: None, overflow="every", progress=progress)
    executor._run_batch([item], time.perf_counter())
    assert plugin._total_inspected == 0
    assert progress.error == "invalid_result"


@pytest.mark.parametrize("kind", ["stale", "changed_key"])
def test_invalidated_detector_input_never_reaches_actuation(kind):
    from types import SimpleNamespace

    plugin, _ = _plugin()
    progress = InspectionProgress(["cam"], plugin.confirms_inspection)
    ticket = {"name": "frame", "gen": 1}
    generation = 1

    def detect(items):
        nonlocal generation
        if kind == "stale":
            generation += 1
        else:
            items[0]["inspection_key"] = ("cam", "epoch", 2)
        items[0]["detections"] = [{"area": 2000}]
        return items

    shm = SimpleNamespace(frame_view_valid=lambda ref: ref["gen"] == generation)
    detector = SimpleNamespace(name="detector", process=detect)
    executor = PipelineExecutor([detector, plugin], [], shm, lambda *_: None, overflow="every", progress=progress)
    item = {"inspection_key": ("cam", "epoch", 1), "_shm_views": [ticket]}
    executor._run_batch([item], time.perf_counter())
    assert plugin._total_inspected == plugin._actuation_fired_items == plugin._verdicts_written == 0
    assert progress.error == ("stale_result" if kind == "stale" else "non_contiguous_sequence")
    assert progress.snapshot()["positions"]["cam"] is None


def test_duplicate_is_detected_before_second_actuation():
    plugin, _ = _plugin()
    progress = InspectionProgress(["cam"], plugin.confirms_inspection)
    executor = PipelineExecutor([plugin], [], None, lambda *_: None, overflow="every", progress=progress)
    item = {"inspection_key": ("cam", "epoch", 1), "detections": [{"area": 2000}]}
    for _ in range(2):
        executor._run_batch([dict(item)], time.perf_counter())
    assert plugin._total_rejected == 1
    assert progress.error == "non_contiguous_sequence"


def test_cannot_confirm_pass_from_bypassed_terminal():
    plugin, _ = _plugin()
    progress = InspectionProgress(["cam"], plugin.confirms_inspection)
    executor = PipelineExecutor([plugin], [], None, lambda *_: None, overflow="every", progress=progress)
    for _ in range(5):
        executor._on_plugin_fail(plugin.name, ValueError("unavailable"))
    assert executor.is_bypassed(plugin.name)
    item = plugin.process([{"inspection_key": ("cam", "epoch", 1), "detections": []}])[0]
    assert plugin.confirms_inspection(item)
    executor._run_batch([item], time.perf_counter())
    assert progress.error == "invalid_result"
    assert progress.snapshot()["positions"]["cam"] is None


@pytest.mark.parametrize("kind", ["unknown", "empty", "optional", "disconnected", "ambiguous", "lossy", "cycle"])
def test_invalid_drain_paths_do_not_launch(kind):
    source = {"process_name": "cam", "chain_targets": ["process"]}
    middle = {"process_name": "process", "chain_targets": ["out"], "extras": {"overflow": "every"}}
    end = {"process_name": "out", "extras": {"drain_sources": ["cam"], "overflow": "every"}}
    if kind == "unknown":
        end["extras"]["drain_sources"] = ["other"]
    elif kind == "empty":
        end["extras"]["drain_sources"] = []
    elif kind == "optional":
        middle["run_required"] = False
    elif kind == "disconnected":
        middle["chain_targets"] = []
    elif kind == "ambiguous":
        source["chain_targets"].append("out")
    elif kind == "lossy":
        middle["extras"]["overflow"] = "latest"
    elif kind == "cycle":
        middle["chain_targets"].append("cam")
    with pytest.raises(ValueError, match="drain_sources"):
        BlueprintAssembler(observability_section={}).assemble({"processes": [source, middle, end]})
