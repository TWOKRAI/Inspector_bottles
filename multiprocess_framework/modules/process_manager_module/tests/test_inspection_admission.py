"""H11: a START is not evidence that the SDK is capturing or products are allowed."""

import time

import pytest

from ..process.inspection_drain import InspectionAdmission
from .test_run_commands import _Store, beat, make_readiness_pm


def _leaf(at, inspection, *, consumers=True):
    return {
        "at": at,
        "ready": True,
        "paused": False,
        "consumers_ready": consumers,
        "reasons": [],
        "inspection": inspection,
    }


def _source(active=True, accepted=0):
    return {"epoch": "camera-epoch", "active": active, "accepted": accepted, "error": "", "pressure": False}


def _terminal(seq=None):
    return {"positions": {"cam": None if seq is None else ("camera-epoch", seq)}, "error": ""}


@pytest.fixture
def rig(monkeypatch):
    pm, monitor = make_readiness_pm(
        {
            "cam": {"config": {"drain_source": True, "drain_targets": ["detector"]}},
            "detector": {"config": {"drain_targets": ["terminal"]}},
            "terminal": {"config": {"drain_sources": ["cam"]}},
            "gui": {"run_required": False},
        }
    )
    pm._state_store_manager = _Store()
    faults = []
    monkeypatch.setattr(pm, "_start_fault_stop", lambda: faults.append(True))
    for name in ("cam", "detector", "terminal"):
        beat(monitor, name)
    pm._run_readiness_tick()
    assert pm._cmd_system_run_start()["success"]
    now = [pm._consumers_since + 0.1]
    monkeypatch.setattr(time, "time", lambda: now[0])

    def report(name, inspection, *, consumers=True, at=None):
        now[0] += 0.1
        monitor._on_heartbeat_received(
            {
                "sender": name,
                "timestamp": now[0],
                "pid": pm._process_registry.get_process_by_name(name).pid,
                "readiness": _leaf(now[0] if at is None else at, inspection, consumers=consumers),
            }
        )

    return pm, monitor, report, faults


def _all_active(report, accepted=0, seq=None):
    report("cam", _source(accepted=accepted))
    report("detector", {})
    report("terminal", _terminal(seq))


def test_admission_waits_for_current_capture_and_each_route_process(rig):
    pm, monitor, report, _ = rig
    assert not pm._consumers_ready_event.is_set()
    assert not pm._cmd_system_run_status()["products_allowed"]
    report("cam", _source(), at=pm._consumers_since - 0.1)
    report("detector", {})
    report("terminal", _terminal())
    pm._run_readiness_tick()
    assert not pm._cmd_system_run_status()["products_allowed"]
    report("cam", _source(active=False))
    pm._run_readiness_tick()
    assert pm._consumers_ready_event.is_set()
    assert not pm._cmd_system_run_status()["products_allowed"]
    report("cam", _source())
    beat(monitor, "gui", ready=False)
    pm._run_readiness_tick()
    assert pm._cmd_system_run_status()["products_allowed"]
    assert pm._state_store_manager.values("system.run.products_allowed") == [False, True]
    pm._run_apply("stop", hold_event=True)
    assert pm._run_event.is_set()  # STOP is still draining results.
    assert not pm._cmd_system_run_status()["products_allowed"]
    assert pm._state_store_manager.values("system.run.products_allowed")[-1] is False


def test_timeout_when_armed_without_grabbing(rig, monkeypatch):
    pm, _, report, faults = rig
    report("cam", _source(active=False))
    report("detector", {})
    report("terminal", _terminal())
    expired = pm._inspection_admission.deadline + 1
    monkeypatch.setattr(time, "monotonic", lambda: expired)
    pm._run_readiness_tick()
    status = pm._cmd_system_run_status()
    assert status["state"] == "fault"
    assert "срок запуска" in repr(status["last_fault"])
    assert not status["products_allowed"] and not pm._consumers_ready_event.is_set()
    assert faults == [True]


@pytest.mark.parametrize("failure", ["lost_capture", "paused_stage", "pressure", "dead_stage", "delivery"])
def test_revocation_is_latched_and_does_not_reopen_on_late_recovery(rig, failure):
    pm, _, report, faults = rig
    _all_active(report)
    pm._run_readiness_tick()
    assert not pm._cmd_system_run_status()["products_allowed"]
    report("cam", _source())
    pm._run_readiness_tick()
    assert pm._cmd_system_run_status()["products_allowed"]
    if failure == "lost_capture":
        report("cam", _source(active=False))
    elif failure == "paused_stage":
        report("detector", {}, consumers=False)
    elif failure == "pressure":
        report("terminal", {**_terminal(), "pressure": True})
    elif failure == "dead_stage":
        pm._process_registry.get_process_by_name("detector").is_alive = lambda: False
    else:
        report("detector", {"error": "failed_delivery:terminal"})
    pm._run_readiness_tick()
    assert pm._cmd_system_run_status()["state"] == "fault"
    assert not pm._cmd_system_run_status()["products_allowed"]
    assert not pm._consumers_ready_event.is_set()
    _all_active(report)
    pm._run_readiness_tick()
    assert not pm._consumers_ready_event.is_set()
    assert not pm._cmd_system_run_status()["products_allowed"]
    assert faults == [True]


def test_late_heartbeat_from_current_pid_cannot_replace_newer_capture_report(rig):
    pm, monitor, report, _ = rig
    _all_active(report)
    report("cam", _source(active=False))
    revoked_at = monitor.readiness_snapshot()["cam"]["at"]
    report("cam", _source(), at=revoked_at - 0.05)
    assert monitor.readiness_snapshot()["cam"]["inspection"]["active"] is False
    pm._run_readiness_tick()
    assert not pm._cmd_system_run_status()["products_allowed"]


def test_failed_store_revocation_is_retried(rig, monkeypatch):
    pm, _, report, _ = rig
    _all_active(report)
    pm._run_readiness_tick()
    report("cam", _source())
    pm._run_readiness_tick()
    store = pm._state_store_manager
    assert store.values("system.run.products_allowed")[-1] is True
    original = store.handle_state_set

    def refuse(message):
        if message["data"]["path"] == "system.run.products_allowed":
            return {"status": "rejected"}
        return original(message)

    monkeypatch.setattr(store, "handle_state_set", refuse)
    pm._run_apply("stop", hold_event=True)
    assert not pm._cmd_system_run_status()["products_allowed"]
    assert store.values("system.run.products_allowed")[-1] is True
    monkeypatch.setattr(store, "handle_state_set", original)
    pm._publish_run_state()
    assert store.values("system.run.products_allowed")[-1] is False


def test_last_unconfirmed_frame_ages_without_new_capture_or_confirmation():
    gate = InspectionAdmission(deadline=10, decision_timeout_s=2)
    routes = {"terminal": ("cam",)}
    nodes = {"cam", "terminal"}
    leaves = {"cam": _leaf(101, _source(accepted=3)), "terminal": _leaf(101, _terminal(2))}
    assert gate.observe(routes, nodes, leaves, 100, 101, 1, 15, True) == (True, {})
    assert gate.observe(routes, nodes, leaves, 100, 102, 2, 15, True) == (True, {})
    allowed, problems = gate.observe(routes, nodes, leaves, 100, 103, 3, 15, True)
    assert not allowed and "срок подтверждения" in problems["cam"]


def test_advancing_confirmed_prefix_does_not_hide_oldest_unconfirmed_sample():
    gate = InspectionAdmission(deadline=10, decision_timeout_s=2)
    routes = {"terminal": ("cam",)}
    nodes = {"cam", "terminal"}
    for seq in (1, 2):
        leaves = {"cam": _leaf(100 + seq, _source(accepted=seq + 4)), "terminal": _leaf(100 + seq, _terminal(seq))}
        assert gate.observe(routes, nodes, leaves, 100, 100 + seq, seq, 15, True) == (True, {})
    leaves["terminal"] = _leaf(103, _terminal(3))
    allowed, problems = gate.observe(routes, nodes, leaves, 100, 103, 3, 15, True)
    assert not allowed and "cam" in problems


@pytest.mark.parametrize("terminal", [{"positions": {"cam": None}}, _terminal(0)])
def test_invalid_terminal_report_cannot_admit_products(terminal):
    gate = InspectionAdmission(deadline=10, decision_timeout_s=2)
    leaves = {"cam": _leaf(101, _source()), "terminal": _leaf(101, terminal)}
    allowed, problems = gate.observe({"terminal": ("cam",)}, {"cam", "terminal"}, leaves, 100, 101, 1, 15, True)
    assert not allowed and "terminal" in problems


def test_await_source_report_when_terminal_prefix_is_newer_before_admission():
    gate = InspectionAdmission(deadline=10, decision_timeout_s=2)
    routes = {"terminal": ("cam",)}
    nodes = {"cam", "terminal"}
    leaves = {"cam": _leaf(101, _source()), "terminal": _leaf(101, _terminal(1))}
    assert gate.observe(routes, nodes, leaves, 100, 101, 1, 15, True) == (False, {})
    leaves["cam"] = _leaf(102, _source(accepted=1))
    leaves["terminal"] = _leaf(102, _terminal(5))
    assert gate.observe(routes, nodes, leaves, 100, 102, 2, 15, True) == (True, {})


def test_expected_source_generation_must_match_even_before_first_frame():
    gate = InspectionAdmission(deadline=10, decision_timeout_s=2)
    terminal = {**_terminal(), "expected_epochs": {"cam": "old-epoch"}}
    leaves = {"cam": _leaf(101, _source()), "terminal": _leaf(101, terminal)}
    allowed, problems = gate.observe({"terminal": ("cam",)}, {"cam", "terminal"}, leaves, 100, 101, 1, 15, True)
    assert not allowed and "поколение" in problems["terminal"]
