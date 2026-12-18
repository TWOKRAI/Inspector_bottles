"""H11. Допуск SDK зависит от потребителей, а допуск линии — от всех приборов."""

import time

import pytest

from ..process.run_state import EvalInput
from .test_run_commands import beat, make_readiness_pm, tick


def _camera_beat(monitor, consumers_ready):
    monitor._on_heartbeat_received(
        {
            "sender": "cam",
            "timestamp": time.time(),
            "readiness": {
                "ready": False,
                "consumers_ready": consumers_ready,
                "paused": True,
                "at": time.time(),
                "reasons": [
                    {"node": "cam.source", "severity": "check_function", "reason": "idle", "source": "readiness"}
                ],
            },
        }
    )


@pytest.mark.parametrize("run_gate", [True, False])
def test_camera_can_start_after_inspector_but_line_waits_for_camera(run_gate):
    pm, monitor = make_readiness_pm({"cam": {}, "inspector": {}, "gui": {"run_required": False}}, run_gate=run_gate)
    permit = pm._consumers_ready_event
    _camera_beat(monitor, True)
    tick(pm, monitor)
    assert not permit.is_set()
    beat(monitor, "inspector", ready=False)
    tick(pm, monitor)
    assert not permit.is_set()
    beat(monitor, "inspector")
    tick(pm, monitor)
    assert permit.is_set()
    assert pm._run_state == "not_ready"
    assert not pm._cmd_system_run_start()["success"]
    beat(monitor, "cam")
    tick(pm, monitor)
    assert pm._cmd_system_run_start()["success"]


@pytest.mark.parametrize("failure", ["stale", "restarting", "dead", "invalid", "mixed", "shutdown", "replace"])
def test_consumer_admission_revoked(failure):
    pm, monitor = make_readiness_pm({"cam": {}, "inspector": {}})
    _camera_beat(monitor, True)
    beat(monitor, "inspector")
    tick(pm, monitor)
    assert pm._consumers_ready_event.is_set()
    if failure == "stale":
        beat(monitor, "inspector", age_s=3600)
    elif failure == "restarting":
        monitor.mark_restarting("inspector")
    elif failure == "dead":
        pm._process_registry.get_process_by_name("inspector").is_alive = lambda: False
    elif failure == "invalid":
        _camera_beat(monitor, "true")
    elif failure == "mixed":
        _camera_beat(monitor, False)
    elif failure == "shutdown":
        pm._begin_system_stop("graceful", "test", deadline_s=None, window_s=2.0)
        assert not pm._consumers_ready_event.is_set()
    elif failure == "replace":
        pm._replace_in_progress = True
    pm._run_readiness_tick()
    assert not pm._consumers_ready_event.is_set()


def test_late_tick_cannot_reopen_after_replacement():
    pm, _ = make_readiness_pm({"inspector": {}})
    generation = pm._consumers_generation
    old = EvalInput(["inspector"], {"inspector": {"ready": True, "at": 50.0}}, {"inspector": True}, 51.0, 10.0)
    with pm._run_lock:
        pm._invalidate_consumers_locked()
    pm._sync_consumers_ready(old, generation)
    assert not pm._consumers_ready_event.is_set()
    pm._consumers_since = 50.5
    pm._sync_consumers_ready(old, pm._consumers_generation)
    assert not pm._consumers_ready_event.is_set()


def test_start_requires_new_confirmations_and_waits_for_resume(monkeypatch):
    pm, monitor = make_readiness_pm({"cam": {}, "inspector": {}})
    permit = pm._consumers_ready_event
    beat(monitor, "cam")
    beat(monitor, "inspector")
    tick(pm, monitor)
    assert permit.is_set()
    assert pm._cmd_system_run_start()["success"]
    assert not permit.is_set()
    # Снимки после START строго новее, независимо от дискретности системных часов.
    now = pm._consumers_since + 0.1
    monkeypatch.setattr(time, "time", lambda: now)
    beat(monitor, "cam")
    tick(pm, monitor)
    assert not permit.is_set()
    monitor._on_heartbeat_received(
        {
            "sender": "inspector",
            "timestamp": time.time(),
            "readiness": {"ready": True, "consumers_ready": False, "paused": False, "at": time.time()},
        }
    )
    tick(pm, monitor)
    assert not permit.is_set() and pm._run_state == "running"
    beat(monitor, "inspector")
    tick(pm, monitor)
    assert permit.is_set()
    pm._run_apply("stop")
    assert not permit.is_set()


def test_late_normal_ready_report_cannot_undo_consumer_pause(monkeypatch):
    pm, monitor = make_readiness_pm({"cam": {}, "inspector": {}})
    _camera_beat(monitor, True)
    beat(monitor, "inspector")
    tick(pm, monitor)
    assert pm._consumers_ready_event.is_set()
    now = time.time() + 1
    monkeypatch.setattr(time, "time", lambda: now)
    monitor._on_heartbeat_received(
        {
            "sender": "inspector",
            "timestamp": now,
            "readiness": {"ready": True, "consumers_ready": False, "paused": False, "at": now},
        }
    )
    tick(pm, monitor)
    assert not pm._consumers_ready_event.is_set()
    beat(monitor, "inspector", age_s=0.25)
    tick(pm, monitor)
    assert not pm._consumers_ready_event.is_set()
