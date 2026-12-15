"""Purpose: Проверить F7a в работе на закрытом стенде. Команды перехода существуют только в этом тесте."""

from __future__ import annotations

import threading
from uuid import uuid4

import pytest

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from Plugins.processing.word_layout.tests import test_line_pm as line

from . import test_device_change_pm as paused

__all__ = []


def _migration(plugin, data, *, sender=False):
    key, step = data["change_id"], data["step"]
    if step == "begin":
        value = plugin.begin_migration(data["snapshot"] if sender else key)
    elif step == "status" and not sender:
        value = plugin.migration_status(key)
    elif step == "commit" and not sender:
        value = plugin.seal_migration(key, data["revision"])
    else:
        action = {"pause": plugin.pause_migration, "resume": plugin.resume_migration, "commit": plugin.commit_migration}
        value = action[step](key)
    return {"status": "ok", "value": value}


class ProbeLayout(line.WordLayoutPlugin):
    commands = {**line.WordLayoutPlugin.commands, "layout_migration": "cmd_migration"}

    def cmd_migration(self, data):
        return _migration(self, data)


class ProbeSender(line.RobotIoPlugin):
    commands = {**line.RobotIoPlugin.commands, "io_migration": "cmd_migration"}

    def cmd_migration(self, data):
        return _migration(self, data, sender=True)


class ProbeHub(paused.ChangeProbeHub):
    commands = {**paused.ChangeProbeHub.commands, "hub_migration": "cmd_migration"}
    migrations = 0
    ready_faults = None

    def cmd_migration(self, data):
        self.migrations += 1
        return self._change.submit(data, running=True)

    def cmd_device_list(self, data):
        reply = super().cmd_device_list(data)
        if reply.get("device_sync", {}).get("phase") == "ready" and self.ready_faults is None:
            # Детерминированно проверяем готовность ДО commit, независимо от частоты опроса PM.
            driver = self._manager.get_driver("rv2")
            self.ready_faults = [c["code"] for c in driver.conditions() if c["on_run"] == "stop"]
        return reply

    def cmd_device_describe(self, data):
        reply = super().cmd_device_describe(data)
        reply["probe"]["migrations"] = self.migrations
        reply["probe"]["ready_faults"] = self.ready_faults
        return reply


def _frozen(store, change_id, token):
    owner, transfer, _ = line._windows(store)
    return (
        transfer.get("migration_id") == change_id
        and transfer.get("migration_phase") == "draining"
        and owner.get("ready_for_jobs") is False
        and owner.get("run_token") == token
    )


def _progress(pm, store):
    owner, transfer, execution = line._windows(store)
    return (
        pm._run_detail_snapshot(),
        store.get("system.device_change"),
        store.get(line._LAYOUT + ".outcome_fault"),
        owner,
        transfer,
        execution,
    )


def _inflight(pm, store, tmp_path):
    token = line._start(pm, store)
    for index, char in enumerate("МИР", 1):
        line._feed_disc(pm, char, index)
        assert _wait_until(lambda: len(line._windows(store)[2]["active"]) == index, 3), _progress(pm, store)
    assert _wait_until(lambda: (tmp_path / "sent.1").exists(), 2)
    assert _wait_until(lambda: any(e["stage"] == "sent" for e in line._windows(store)[2]["events"]), 2)
    assert store.get(line._LAYOUT + ".slots_state") == "rrr"
    assert store.get(line._LAYOUT + ".slots_filled") == 0
    return token


def _finish_original_jobs(pm, store, tmp_path):
    for index in range(1, 4):
        (tmp_path / f"go.{index}").touch()
        assert _wait_until(lambda: (tmp_path / f"done.{index}").exists(), 6), _progress(pm, store)
        assert _wait_until(lambda: store.get(line._LAYOUT + ".slots_filled") == index, 2), _progress(pm, store)
    assert store.get(line._LAYOUT + ".assembled") == "МИР"
    assert store.get(line._LAYOUT + ".cells") == "###"


class _Replies:
    """Доставить реальную команду, затем потерять выбранную квитанцию на стороне PM."""

    def __init__(self, request, scenario, change_id):
        self.request = request
        self.scenario = scenario
        self.change_id = change_id
        self.hub = []
        self.commits = []
        self.statuses = []

    def __call__(self, message, *args, **kwargs):
        reply = self.request(message, *args, **kwargs)
        data = message.get("data", {})
        if data.get("change_id") != self.change_id:
            return reply
        lost = {"success": False, "error": "timeout"}
        if message.get("command") == "hub_migration":
            self.hub.append(reply)
            if self.scenario == "lost_reply":
                return lost
        if message.get("command") == "layout_migration":
            if data.get("step") == "commit":
                self.commits.append(reply)
                if self.scenario in ("lost_commit", "lost_status"):
                    return lost
            elif self.commits and data.get("step") == "status":
                self.statuses.append(reply)
                if self.scenario == "lost_status":
                    return lost
        return reply

    def check_delivery(self):
        assert len(self.hub) == 1 and self.hub[0]["success"] and self.hub[0]["result"]["status"] == "ok"
        assert len(self.commits) == 1 and self.commits[0]["result"]["value"] is True, self.commits
        assert any(reply.get("result", {}).get("value", {}).get("phase") == "committed" for reply in self.statuses)


@pytest.mark.parametrize("scenario", ["normal", "lost_reply", "stop", "lost_commit", "lost_status"])
def test_migrate_three_active_jobs(tmp_path, monkeypatch, scenario):
    monkeypatch.setattr(line, "WordLayoutPlugin", ProbeLayout)
    monkeypatch.setattr(line, "RobotIoPlugin", ProbeSender)
    monkeypatch.setattr(paused, "ChangeProbeHub", ProbeHub)
    target = paused._simulation(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        token = _inflight(pm, store, tmp_path)
        owner, transfer, execution = line._windows(store)
        keys = [job["job_id"] for job in execution["active"]]
        assert len(set(keys)) == 3 and all(job["run_token"] == token for job in execution["active"])
        old = paused._check_device(pm, "warning", 0, running=True)
        status = paused._request(pm, "device_list", {"sync_status": True})["device_sync"]
        change_id = uuid4().hex
        migrate = pm._device_changes.migrate
        done = threading.Event()
        results = []
        replies = _Replies(pm.router_manager.request, scenario, change_id)
        if scenario == "lost_status":
            monkeypatch.setattr(pm._device_changes, "_timeout", 6.0)

        def run(_):
            try:
                results.append(migrate(target, change_id=change_id, expected_revision=status["revision"]))
            finally:
                done.set()

        scope = open_scope("change-probe", budget_s=14)
        try:
            monkeypatch.setattr(pm.router_manager, "request", replies)
            scope.spawn(run, name="migrate")
            assert _wait_until(lambda: done.is_set() or _frozen(store, change_id, token), 4)
            assert not done.is_set() and _frozen(store, change_id, token), (results, _progress(pm, store))
            assert store.get(line._LAYOUT + ".slots_state") == "rrr" and not (tmp_path / "sent.2").exists()
            if scenario == "stop":
                assert pm._cmd_system_run_stop()["accepted"]
                assert _wait_until(lambda: not line._windows(store)[2]["accepting"], 3), _progress(pm, store)
                # После отзыва симулятору нужен следующий такт для обработки уже принятого STOP.
                (tmp_path / "go.1").touch()
                assert _wait_until(lambda: not line._windows(store)[2]["active"], 4), _progress(pm, store)
            else:
                _finish_original_jobs(pm, store, tmp_path)
            assert done.wait(14), _progress(pm, store)
        finally:
            report = scope.close()
            monkeypatch.setattr(pm.router_manager, "request", replies.request)
            assert not report.survivors and not report.errors, report
        assert len(results) == 1, _progress(pm, store)
        result = results[0]
        if scenario == "stop":
            assert result["success"] is False, result
            assert result["device_sync"]["status"] == "hold"
            assert not (tmp_path / "sent.2").exists()
            events = line._windows(store)[2]["events"]
            assert [e["stage"] for e in events if e["job_id"] == keys[0]] == ["queued", "sent", "unknown"]
            for key in keys[1:]:
                assert [e["stage"] for e in events if e["job_id"] == key] == ["queued", "cancelled"]
            probe = paused._request(pm, "device_describe", {"device_id": "rv2"})["probe"]
            assert probe["actual"] == "warning" and probe["generation"] == old
            assert not probe["migrations"]
            return
        probe = paused._request(pm, "device_describe", {"device_id": "rv2"})["probe"]
        assert probe["ready_faults"] == [], (probe, result)
        assert probe["migrations"] == 1 and probe["actual"] == "stop" and probe["generation"] != old
        replies.check_delivery()
        if scenario == "lost_status":
            assert not result["success"] and result["device_sync"]["status"] == "hold", result
            assert store.get("system.device_change")[0]["phase"] == "hold"
            assert _wait_until(lambda: pm._run_snapshot()[0].value != "running" and line._agreed(store, False), 5), (
                _progress(pm, store)
            )
            retry = pm._cmd_system_run_start()
            assert not retry["success"] and retry["error"] == "device_change_pending", retry
            assert not (tmp_path / "sent.4").exists()
            return
        assert result["success"] and result["device_sync"]["status"] == "applied", (
            f"{result}\n{pm._run_detail_snapshot()}\n"
            f"{store.get(line._LAYOUT + '.outcome_fault')}\n{store.get('system.device_change')}"
        )
        assert result["device_sync"]["change_id"] == change_id
        assert result["device_sync"]["revision"] != status["revision"]
        assert migrate(target, change_id=change_id, expected_revision=status["revision"]) == result
        assert paused._check_device(pm, "stop", 0, running=True) != old
        assert paused._request(pm, "device_describe", {"device_id": "rv2"})["probe"]["migrations"] == 1
        assert _wait_until(lambda: line._agreed(store, True), 4), _progress(pm, store)
        current, sent, executed = line._windows(store)
        assert current["owner"] == owner["owner"] and current["arm"] != owner["arm"]
        assert current["run_token"] and current["run_token"] != token
        assert transfer["epoch"] == sent["epoch"] and execution["epoch"] == executed["epoch"]
        assert not executed["active"] and not sent["active"]
        assert [event["job_id"] for event in executed["events"] if event["stage"] == "done"] == keys
        for key in keys:
            events = [event for event in executed["events"] if event["job_id"] == key]
            assert [event["stage"] for event in events] == ["queued", "sent", "done"]
            assert all(event["run_token"] == token and event["arm"] == owner["arm"] for event in events)
        assert not (tmp_path / "sent.4").exists()
