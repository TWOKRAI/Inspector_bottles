"""Inspection reports use the normal readiness heartbeat and the actual routing destination."""

import threading
from types import SimpleNamespace

from ..generic.generic_process import GenericProcess
from ..generic.pipeline_executor import PipelineExecutor
from ..generic.source_producer import SourceProducer
from ..heartbeat.process_heartbeat import _readiness_signature


def test_running_report_keeps_pressure_from_terminal_and_has_no_timestamp_churn():
    run, ready = threading.Event(), threading.Event()
    run.set()
    ready.set()
    proc = SimpleNamespace(
        _run_event=run,
        _consumers_ready_event=ready,
        _drain_snapshot=lambda: {"error": ""},
        _inspection_snapshot=lambda: {"positions": {"cam": ("epoch", 1)}, "error": "", "pressure": True},
    )
    leaf = {"at": 100, "ready": True, "paused": False}
    report = GenericProcess._readiness_details(proc, dict(leaf))
    assert report["inspection"]["pressure"] is True
    assert "drain" not in report
    assert _readiness_signature(report) == _readiness_signature({**report, "at": 101})
    ready.clear()
    report = GenericProcess._readiness_details(proc, dict(leaf))
    assert report["drain"] == {"error": ""}
    assert report["inspection"]["pressure"] is True


def test_dynamic_target_does_not_hide_unrouted_last_inspection_frame():
    proc = SimpleNamespace(_drain_targets=frozenset({"terminal"}))
    sent = []

    def check(targets):
        GenericProcess._validate_inspection_targets(proc, targets)

    def send(target, _msg):
        sent.append(target)

    producer = SourceProducer(
        plugin=SimpleNamespace(name="camera"),
        shm_middleware=None,
        send_fn=send,
        chain_targets=["terminal", "gui"],
        target_fps=20,
        node_name="cam",
        drain_source=True,
        validate_targets=check,
    )
    producer._send_item({"seq_id": 1})
    assert sent == ["terminal", "gui"] and not getattr(proc, "_failed_delivery", "")
    producer._send_item({"seq_id": 2, "target": "gui"})
    assert proc._failed_delivery == "terminal"
    proc._failed_delivery = ""
    executor = PipelineExecutor([], ["terminal", "gui"], None, send, overflow="every", validate_targets=check)
    executor._send_results([{"inspection_key": ("cam", "epoch", 2), "target": "gui"}])
    assert proc._failed_delivery == "terminal"
