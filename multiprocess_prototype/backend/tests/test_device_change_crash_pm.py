"""Purpose: Проверить аварийную гибель владельцев и холодный старт на изолированной линии."""

from __future__ import annotations

import multiprocessing
import sys
import threading
import time
from uuid import uuid4

import psutil
import pytest

from multiprocess_framework.modules.app_module import ManifestStore
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_prototype import run
from Plugins.processing.word_layout.tests import test_line_pm as line

from . import test_device_change_pm as paused
from . import test_device_change_running_pm as active
from . import test_device_change_multi_pm as multi

__all__ = []


def _simulate(tmp_path, patch):
    patch.setattr(line, "WordLayoutPlugin", active.ProbeLayout)
    patch.setattr(line, "RobotIoPlugin", active.ProbeSender)
    patch.setattr(paused, "ChangeProbeHub", active.ProbeHub)
    return paused._simulation(tmp_path, patch)


def _migrate(pm, target, key):
    status = paused._request(pm, "device_list", {"sync_status": True})["device_sync"]
    return pm._device_changes.migrate(target, change_id=key, expected_revision=status["revision"])


def _during_release(pm, store, tmp_path, issue):
    assert _wait_until(lambda: multi._first_open_only(store), 3)
    if issue:
        # У PM уже есть общее решение. Первый маршрут может получить реальное задание,
        # хотя второй пока не прочитал разрешение и PM ещё не ответил об успехе.
        assert store.get("system.device_change")[0]["release_authorized"] is True
        # Независимый эталон из окна владельца до резервирования. При восстановлении
        # процесс уже другой, вычислять ключ из его счётчика нельзя.
        owner = line._windows(store)[0]["owner"]
        (tmp_path / "expected.key").write_text(f"{owner}-1", encoding="utf-8")
        line._feed_disc(pm, "М", 1)
        multi._feed_second(pm)
        assert _wait_until(lambda: (tmp_path / "rv2/sent.1").exists(), 3)
        if issue == "done":
            (tmp_path / "rv2/go.1").touch()
            assert _wait_until(lambda: store.get(line._LAYOUT + ".slots_filled") == 1, 5)
            assert (tmp_path / "rv2/done.1").exists()
            # Публикация слота и доставка квитанции независимы. Убить PM именно после
            # подтверждения записи. Потеря между DONE и записью отдельно проверена на ticket.
            assert _wait_until(
                lambda: any(
                    row["outcome"] == "done" for row in store.get("system.device_change")[0].get("operations", [])
                ),
                2,
            )
        assert multi._first_open_only(store)
        assert not (tmp_path / "rv3/issued.txt").exists()


def _crash_target(tmp_path, phase, key, start, ready, issue):
    """Родитель прерывает настоящий PM. Временная остановка строго после записи на диск."""
    assert start.wait(15)
    with pytest.MonkeyPatch.context() as patch:
        target = (
            multi._two_robots(tmp_path, patch, layout=multi.LostReleaseLayout)
            if phase == "release"
            else _simulate(tmp_path, patch)
        )
        with line._line(tmp_path, patch, journal=False) as (pm, store):
            if phase == "release":
                multi._start_both(pm, store)
            else:
                active._inflight(pm, store, tmp_path)
            changes = pm._device_changes
            publish = changes._publish

            def intercept(state):
                publish(state)
                if state["phase"] == "drain" and state.get("reservations") and phase == "commit":
                    for i in range(1, 4):
                        (tmp_path / f"go.{i}").touch()
                if state["phase"] == phase and state.get("reservations") and not state.get("operations"):
                    if phase == "release":
                        _during_release(pm, store, tmp_path, issue)
                    ready.set()
                    time.sleep(30)

            patch.setattr(changes, "_publish", intercept)
            raise AssertionError(_migrate(pm, target, key))


def _interrupt(tmp_path, phase, key, *, issue=False):
    ctx = multiprocessing.get_context("spawn")
    start, ready = ctx.Event(), ctx.Event()
    owner = ctx.Process(target=_crash_target, args=(tmp_path, phase, key, start, ready, issue))
    owner.start()
    job = None
    children = []
    try:
        # Используем защиту штатного лаунчера. До назначения в Job Object потомков нет.
        if sys.platform == "win32":
            job = run._job_create()
            handle = run._proc_open(owner.pid)
            try:
                run._job_assign(job, handle)
            finally:
                run._handle_close(handle)
        start.set()
        assert _wait_until(lambda: ready.is_set() or not owner.is_alive(), 40)
        assert ready.is_set() and owner.is_alive(), owner.exitcode
        children = psutil.Process(owner.pid).children(recursive=True)
        assert len(children) >= 2
        owner.kill()
        owner.join(5)
        assert owner.exitcode not in (0, None)
        # Выдержать потерю пульсов PM, затем потерять всех оставшихся участников.
        forbidden = {"drain": "sent.2", "commit": "sent.4", "release": "rv2/sent.2"}[phase]
        assert not _wait_until(lambda: (tmp_path / forbidden).exists(), 0.8)
        if phase == "drain":
            (tmp_path / "go.1").touch()
            assert not _wait_until(lambda: (tmp_path / "sent.2").exists(), 1.0)
    finally:
        if owner.is_alive():
            children = psutil.Process(owner.pid).children(recursive=True)
            owner.kill()
            owner.join(5)
        if job:
            run._handle_close(job)
        else:
            for child in children:
                if child.is_running():
                    child.kill()
        assert not psutil.wait_procs(children, timeout=6)[1]
        owner.close()


@pytest.mark.parametrize("phase", ["drain", "commit"])
def test_pm_death_requires_reconciliation_before_cold_start(tmp_path, monkeypatch, phase):
    key = uuid4().hex
    _interrupt(tmp_path, phase, key)
    disk = ManifestStore(tmp_path / "app.yaml").read_checkpoint("device_change")
    assert disk["phase"] == phase and disk["change_id"] == key
    assert len(set(disk["reservations"]["rv2"])) == 3
    assert (disk.get("decision") == "commit") == (phase == "commit")
    assert "devices" not in disk and "deadline" not in disk
    target = _simulate(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        restored = pm._device_changes.get(change_id=key)
        assert restored["phase"] == "hold" and restored["interrupted_phase"] == phase
        assert restored["execution"] == "unknown"
        assert store.get("system.device_change") == [restored]
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        assert not pm.apply_topology({"processes": []})["success"]
        assert not _migrate(pm, target, key)["success"]
        assert not _migrate(pm, target, uuid4().hex)["success"]
        assert not line._windows(store)[0]["ready_for_jobs"]
        assert paused._request(pm, "device_list", {"sync_status": True})["device_sync"]["boot"] != disk["boot"]
    issued = (tmp_path / "issued.txt").read_text(encoding="utf-8").splitlines()
    assert len(issued) == (1 if phase == "drain" else 3)


def test_cold_hold_reconciles_then_requires_separate_start(tmp_path, monkeypatch):
    key = uuid4().hex
    _interrupt(tmp_path, "drain", key)
    checkpoint = ManifestStore(tmp_path / "app.yaml")
    before = checkpoint.read_checkpoint("device_change")
    issued = (tmp_path / "issued.txt").read_bytes()
    paused._simulation(tmp_path, monkeypatch, journal=True)
    config = {"run_gate": False, "run_autostart": True}
    with line._line(tmp_path, monkeypatch, journal=True, pm_config=config) as (pm, store):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert _wait_until(lambda: line._agreed(store, False), 4), line._windows(store)
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"

        def reconcile(data=None, **kwargs):
            replies = []
            delivered = threading.Event()

            def receive(reply):
                replies.append(reply)
                delivered.set()

            pm.command_manager.handle_command(
                {"command": "device_change.reconcile", "data": {**(data or {}), **kwargs}}, reply=receive
            )
            assert delivered.wait(5)
            return replies[0]

        prepared = reconcile(step="prepare", change_id=key)
        assert prepared["success"] and prepared["phase"] == "hold", prepared
        keys = before["reservations"]["rv2"]
        assert prepared["outcomes"] == {"rv2": dict.fromkeys(keys, "unknown")}
        confirmation = dict(
            step="confirm",
            change_id=key,
            hub=prepared["hub"],
            outcomes={"rv2": dict.fromkeys(keys, "cleared")},
            routes=prepared["routes"],
        )
        assert not reconcile(confirmation)["success"]
        assert _wait_until(lambda: store.get(line._LAYOUT + ".recovery_id"), 8), (
            store.get(line._LAYOUT),
            line._windows(store),
            pm._run_detail_snapshot(),
        )
        layout = store.get(line._LAYOUT)
        reset = {name: layout[name] for name in ("generation", "request_id", "recovery_id")}
        reset.update(owner=prepared["routes"]["rv2"]["owner"], cleared=True)
        reply = pm.router_manager.request(
            dict(type="command", command="reset_word", sender=pm.name, targets=["sorting"], data=reset), timeout=3
        )
        assert reply["result"]["status"] == "pending", reply
        assert _wait_until(lambda: store.get(line._LAYOUT + ".last_recovery_id") == reset["recovery_id"], 6)
        confirmation["routes"]["rv2"]["recovery_id"] = reset["recovery_id"]
        assert not reconcile(confirmation)["success"]
        assert (tmp_path / "issued.txt").read_bytes() == issued
        park = paused._request(pm, "robot_park_all", {"timeout_s": 2})
        assert park["status"] == "ok", park
        servo = paused._request(pm, "robot_servo", {"device_id": "rv2", "on": True})
        assert servo["status"] == "ok", servo
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 6), pm._run_detail_snapshot()
        assert not reconcile(dict(confirmation, outcomes={}))["success"]
        assert not reconcile(dict(confirmation, hub=dict(prepared["hub"], revision="old")))["success"]
        save = pm._device_changes._checkpoint.save

        def lose_generation(record):
            save(record)
            if record["phase"] == "reconciled":
                pm._instance_restarts["station"] = pm._instance_restarts.get("station", 0) + 1

        with monkeypatch.context() as patch:
            patch.setattr(pm._device_changes._checkpoint, "save", lose_generation)
            assert not reconcile(confirmation)["success"]
        assert checkpoint.read_checkpoint("device_change")["phase"] == "hold"
        assert not pm._run_event.is_set()
        result = reconcile(confirmation)
        assert result["success"] and result["phase"] == "reconciled", result
        assert reconcile(confirmation) == result
        saved = checkpoint.read_checkpoint("device_change")
        assert saved["reservations"] == before["reservations"]
        assert saved["resolution"]["outcomes"] == confirmation["outcomes"]
        assert pm._device_changes._checkpoint.recover() == saved
        assert not pm._run_event.is_set()
        token = line._start(pm, store)
        stale = dict(
            device_id="rv2",
            job_id=keys[0],
            run_token=token,
            char="М",
            slot=0,
            x_mm=300.0,
            y_mm=-250.0,
            place_x=450.0,
            place_y=-300.0,
            e_capture=0,
        )
        reply = pm.router_manager.request(
            dict(
                type="command",
                command="robot_enqueue_job",
                origin="line",
                sender="sorting",
                reply_to=pm.name,
                targets=["station"],
                data=stale,
            ),
            timeout=3,
        )
        assert reply.get("result", {}).get("reason_code") == "operation.key_invalid", reply
        assert (tmp_path / "issued.txt").read_bytes() == issued
        line._feed_disc(pm, "М", 2)
        assert _wait_until(lambda: (tmp_path / "issued.txt").read_bytes() != issued, 4)
        assert _wait_until(lambda: store.get(line._LAYOUT + ".slots_filled") == 1, 5)

    with line._line(tmp_path, monkeypatch, journal=True, pm_config=config) as (pm, _):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert pm._device_changes.get(change_id=key)["phase"] == "reconciled"
        assert pm._run_gate and not pm._run_event.is_set()


def _assert_release_operations(state, tmp_path, issue, revision):
    operations = state.get("operations", [])
    if not issue:
        assert operations == []
        return
    expected = (tmp_path / "expected.key").read_text(encoding="utf-8")
    assert expected not in state["reservations"]["rv2"]
    assert len(operations) == 1, operations
    row = operations[0]
    assert (row["subject"], row["op"], row["result_key"], row["key"]) == ("rv2", "enqueue_job", "job_id", expected)
    assert row["revision"] == revision
    assert row["outcome"] == ("done" if issue == "done" else "unknown")


@pytest.mark.parametrize("issue", [False, True, "done"])
def test_pm_death_after_first_reader_of_common_release(tmp_path, monkeypatch, issue):
    key = uuid4().hex
    _interrupt(tmp_path, "release", key, issue=issue)
    disk = ManifestStore(tmp_path / "app.yaml").read_checkpoint("device_change")
    assert disk["phase"] == "release" and disk["release_authorized"] is True
    assert set(disk["routes"]) == {"rv2", "rv3"}
    _assert_release_operations(disk, tmp_path, issue, disk["revision"])
    multi._two_robots(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        restored = pm._device_changes.get(change_id=key)
        assert restored["phase"] == "hold" and restored["execution"] == "unknown"
        _assert_release_operations(restored, tmp_path, issue, disk["revision"])
        assert store.get("system.device_change") == [restored]
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        assert _wait_until(lambda: all(line._windows_agree(multi._windows(store, s), False) for s in (False, True)), 8)
    assert not (tmp_path / "rv3/issued.txt").exists()
    if issue:
        assert len((tmp_path / "rv2/issued.txt").read_text(encoding="utf-8").splitlines()) == 1
        assert (tmp_path / "rv2/done.1").exists() == (issue == "done")
    else:
        assert not list(tmp_path.rglob("issued.txt"))


def test_missing_checkpoint_after_issue_cannot_reset_hold(tmp_path, monkeypatch):
    key = uuid4().hex
    _interrupt(tmp_path, "release", key, issue=True)
    disk = ManifestStore(tmp_path / "app.yaml").read_checkpoint("device_change")
    assert disk["change_id"] == key and disk["phase"] == "release"
    (tmp_path / "app.yaml.device_change.state.yaml").unlink()
    target = multi._two_robots(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert _wait_until(lambda: all(line._windows_agree(multi._windows(store, s), False) for s in (False, True)), 8)
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        assert not _migrate(pm, target, uuid4().hex)["success"]
        assert not pm._run_event.is_set()
    assert len((tmp_path / "rv2/issued.txt").read_text(encoding="utf-8").splitlines()) == 1
    assert not (tmp_path / "rv3/issued.txt").exists()


@pytest.mark.parametrize("name", ["station", "sorting"])
def test_death_and_restart_with_pending_reservations(tmp_path, monkeypatch, name):
    target = _simulate(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        active._inflight(pm, store, tmp_path)
        keys = [job["job_id"] for job in line._windows(store)[2]["active"]]
        child = pm._process_registry.get_process_by_name(name)
        key = uuid4().hex
        request = pm._device_changes._request

        def interrupt(address, command, **args):
            reply = request(address, command, **args)
            if command == "io_migration" and args["step"] == "begin":
                child.kill()
                child.join(5)
                assert not child.is_alive()
            return reply

        monkeypatch.setattr(pm._device_changes, "_request", interrupt)
        result = _migrate(pm, target, key)
        assert not result["success"] and result["device_sync"]["status"] == "hold", result
        assert not child.is_alive() and child.exitcode != 0
        assert pm._device_changes.get(change_id=key)["reservations"]["rv2"] == keys
        assert pm.restart_process(name)
        replacement = pm._process_registry.get_process_by_name(name)
        assert replacement.is_alive() and replacement.pid != child.pid
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        assert not _migrate(pm, target, key)["success"]
        assert not _wait_until(lambda: (tmp_path / "sent.2").exists(), 0.8)
    assert len((tmp_path / "issued.txt").read_text(encoding="utf-8").splitlines()) == 1


def test_corrupt_checkpoint_with_run_gate_off_cannot_start_children_running(tmp_path, monkeypatch):
    _simulate(tmp_path, monkeypatch)
    factory = line.GenericProcessManagerApp
    (tmp_path / "app.yaml.device_change.state.yaml").write_text("value: {}", encoding="utf-8")

    def ungated(**kwargs):
        kwargs["config"].update(run_gate=False, run_autostart=True)
        return factory(**kwargs)

    monkeypatch.setattr(line, "GenericProcessManagerApp", ungated)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert not pm._run_event.is_set()
        assert _wait_until(lambda: line._agreed(store, False), 8)
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        assert not (tmp_path / "sent.1").exists()
