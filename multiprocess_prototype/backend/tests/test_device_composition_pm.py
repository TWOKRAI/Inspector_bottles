"""Purpose: Проверить парное добавление и снятие моста без замены соседнего маршрута."""

from copy import deepcopy
from uuid import uuid4

from Plugins.hub.device_hub.tests.test_bridge_order import _pair
from Plugins.processing.word_layout.tests import test_line_pm as line
from . import test_device_change_pm as paused
from .test_device_change_mixed_pm import MixedHub

__all__ = []


def test_bridge_pair_changes_membership_after_topology_decision(tmp_path, monkeypatch):
    monkeypatch.setattr(paused, "ChangeProbeHub", MixedHub)
    base = paused._simulation(tmp_path, monkeypatch)
    base["devices"][0]["params"]["servo_off_running"] = "warning"
    target = deepcopy(base)
    target["devices"].extend(_pair())
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert line._wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12)

        def status():
            return paused._request(pm, "device_list", {"sync_status": True})["device_sync"]

        initial = status()
        first = line._windows(store)[2]["epoch"]
        changes = pm._device_changes
        calls = []

        def decide(bp):
            calls.append(status()["subjects"])
            return dict(success=len(calls) > 1, rolled_back=len(calls) == 1)

        result = changes.apply(target, decide)
        assert not result["success"] and result.get("rolled_back"), result
        assert calls == [["rv2"]] and status()["revision"] == initial["revision"]
        key = uuid4().hex
        result = changes.apply(target, decide, change_id=key, expected_revision=initial["revision"])
        assert result["success"] and result["device_sync"]["status"] == "applied", result
        replay = changes.apply(target, decide, change_id=key, expected_revision=initial["revision"])
        assert replay["success"] and replay["device_sync"] == result["device_sync"]
        assert calls == [["rv2"], ["rv2"]]
        installed = status()
        assert installed["subjects"] == ["rv2", "belt", "carrier"] and not installed["awaiting_tick"]
        assert paused._request(pm, "vfd_get_status", {"device_id": "belt"})["status"] == "ok"
        retired = changes.apply(base, decide, expected_revision=installed["revision"])
        assert retired["success"] and status()["subjects"] == ["rv2"], retired
        assert line._windows(store)[2]["epoch"] == first
        assert not pm._run_event.is_set() and not (tmp_path / "issued.txt").exists()
