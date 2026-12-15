"""Purpose: Проверить ручную сверку после неизвестной укладки через PM, два процесса и журнал."""

import pytest

from . import test_line_pm as line
from .test_job_fault_run import FaultStopHub, LostOutcomeLayout, _inject_belt

__all__ = []


@pytest.mark.parametrize("lost", [("station",), ("sorting",), ("sorting", "station")])
def test_recovery_after_restart(tmp_path, monkeypatch, lost):
    monkeypatch.setenv("PAIR_STOP_CASE", "confirmed")
    monkeypatch.setattr(line, "SimHub", FaultStopHub)
    monkeypatch.setattr(line, "inject_recipe_devices", _inject_belt)
    with line._line(tmp_path, monkeypatch, journal=True) as (pm, store):
        line._start(pm, store)
        line._feed_disc(pm, "М", 1)
        assert line._wait_until(lambda: (tmp_path / "sent.1").exists(), 4)
        issued = (tmp_path / "issued.txt").read_bytes()
        old = line._windows(store)
        for name in lost:
            process = pm._process_registry.get_process_by_name(name)
            process.kill()
            process.join(5)
        for name in reversed(lost):
            assert pm.restart_process(name)
        if "sorting" in lost:
            assert line._wait_until(lambda: line._windows(store)[0].get("owner") not in (None, old[0]["owner"]), 12)
        if "station" in lost:
            assert line._wait_until(lambda: line._windows(store)[2].get("epoch") not in (None, old[2]["epoch"]), 12)
        assert line._wait_until(lambda: store.get(line._LAYOUT).get("recovery_required"), 5)
        if pm._run_snapshot()[0].value == "fault":
            assert line._wait_until(lambda: pm._cmd_system_run_ack()["success"], pm._run_stop_timeout() + 3)
        assert not pm._cmd_system_run_start()["success"]
        ready = line._wait_until(lambda: store.get(line._LAYOUT).get("recovery_id"), 6)
        if not ready:
            print("RESTART", lost, pm._run_detail_snapshot()[0], store.get(line._LAYOUT), line._windows(store))
        assert ready
        previous = store.get(line._LAYOUT)
        data = {field: previous[field] for field in ("generation", "request_id", "recovery_id")}
        data.update(owner=previous["owner"][0]["owner"], cleared=True)
        reply = pm.router_manager.request(
            dict(type="command", command="reset_word", sender=pm.name, targets=["sorting"], data=data), timeout=3
        )
        assert reply["result"]["status"] == "pending"
        assert line._wait_until(lambda: store.get(line._LAYOUT).get("last_recovery_id") == data["recovery_id"], 5)
        assert (tmp_path / "issued.txt").read_bytes() == issued
        assert not pm._run_event.is_set() and not pm._cmd_system_run_start()["success"]


def test_recover_after_unknown_only_once_in_pause(tmp_path, monkeypatch):
    monkeypatch.setenv("PAIR_STOP_CASE", "confirmed")
    monkeypatch.setattr(line, "WordLayoutPlugin", LostOutcomeLayout)
    monkeypatch.setattr(line, "SimHub", FaultStopHub)
    monkeypatch.setattr(line, "inject_recipe_devices", _inject_belt)
    with line._line(tmp_path, monkeypatch, journal=True) as (pm, store):
        line._start(pm, store)
        line._feed_disc(pm, "М", 1)
        assert line._wait_until(lambda: (tmp_path / "sent.1").exists(), 3)
        assert line._wait_until(lambda: pm._run_snapshot()[0].value == "fault", 8)
        assert line._wait_until(lambda: pm._cmd_system_run_ack()["success"], pm._run_stop_timeout() + 3)
        assert not pm._cmd_system_run_start()["success"]
        assert line._wait_until(lambda: store.get(line._LAYOUT + ".recovery_id"), 5), line._windows(store)
        previous = store.get(line._LAYOUT)
        assert previous["cells"] == "!.." and previous["in_flight"] == 0
        data = {field: previous[field] for field in ("generation", "request_id", "recovery_id")}
        data.update(owner=previous["owner"][0]["owner"], cleared=True)

        def confirm(body):
            return pm.router_manager.request(
                dict(type="command", command="reset_word", sender=pm.name, targets=["sorting"], data=body),
                timeout=3,
            )

        assert confirm(dict(data, cleared=False))["result"]["status"] == "error"
        reply = confirm(data)
        assert reply["result"]["status"] == "pending", reply
        assert confirm(data)["result"]["status"] == "error"
        assert line._wait_until(lambda: store.get(line._LAYOUT + ".last_recovery_id") == data["recovery_id"], 5), (
            line._windows(store),
            store.get(line._LAYOUT),
        )
        after = store.get(line._LAYOUT)
        assert after["cells"] == "..." and not after["recovery_required"]
        assert after["generation"] == previous["generation"] + 1
        assert not pm._run_event.is_set() and not (tmp_path / "sent.2").exists()
        assert confirm(data)["result"]["status"] == "error"
        assert not (tmp_path / "robot.home").exists()
        assert not store.get(line._LAYOUT + ".owner")[0]["enabled"]
        assert line._wait_until(lambda: "после сверки" in str(pm._run_detail_snapshot()[0]), 3), (
            pm._run_detail_snapshot()
        )
        assert not pm._cmd_system_run_start()["success"]
