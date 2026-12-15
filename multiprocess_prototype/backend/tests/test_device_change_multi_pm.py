"""Purpose: Проверить общую границу выдачи двух маршрутов на трёх процессах с PM."""

from __future__ import annotations

import threading
import time
from statistics import median
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

import pytest

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from Plugins.processing.word_layout.tests import test_line_pm as line

from . import test_device_change_pm as paused
from . import test_device_change_running_pm as running

__all__ = []


class MultiLayout(running.ProbeLayout):
    """Подтвердить сам факт обработки второго диска в окне отказа."""

    def process(self, items):
        output = super().process(items)
        if any(item.get("sidecar", {}).get("track_id") == 2 for item in items):
            with self._lock:
                reserved = self._progress.number
            self._ctx.state_proxy.set(f"processes.{self._ctx.process_name}.state.probe_counter", reserved)
        return output


class LostReleaseLayout(MultiLayout):
    """Потерять все чтения общего разрешения только у второй раскладки."""

    def configure(self, ctx):
        super().configure(ctx)
        if ctx.process_name != "sorting2":
            return
        request = ctx.router_manager.request

        def drop(*args, **kwargs):
            reply = request(*args, **kwargs)
            result = reply.get("result") if isinstance(reply, dict) else None
            if isinstance(result, dict) and result.get("phase") == "release":
                ctx.state_proxy.set("processes.sorting2.state.lost_release", True)
                return {"success": False, "error": "timeout"}
            return reply

        ctx.router_manager.request = drop


class MultiHub(running.ProbeHub):
    """Каждый физический симулятор один на всё время жизни хаба, включая замену драйверов."""

    def configure(self, ctx):
        transports = {}
        for key in ("rv2", "rv3"):
            transport = line._ClockedTransport()
            transport._dir = transport._dir / key
            transports[key] = transport
        robot = next(kind for kind in self.device_kinds if kind.kind == "robot")

        def build(cls, entry, proto, context):
            options = {**context.options, "transport": transports[entry.id]}
            return robot.build(cls, entry, proto, replace(context, options=options))

        self.device_kinds = tuple(replace(k, build=build) if k is robot else k for k in self.device_kinds)
        super().configure(ctx)

    def cmd_device_describe(self, data):
        result = super().cmd_device_describe(data)
        ledger = self._manager.get_driver(data["device_id"]).operations.ledger
        with ledger.lock:
            result["active"] = len(ledger._active)
        audit = self._operation_audit
        with audit._lock:
            result["receipts"] = len(audit._pending)
        result["workers"] = sorted(self._ctx.worker_manager.list_workers())
        result["threads"] = len(threading.enumerate())
        return result


class MissingWorkerHub(MultiHub):
    """Отказать WorkerManager только в создании второго поколения воркера rv3."""

    def configure(self, ctx):
        super().configure(ctx)
        create = ctx.worker_manager.create_worker
        online = False

        def create_worker(worker_name, *args, **kwargs):
            nonlocal online
            if worker_name == "dev_rv3" and online:
                ctx.state_proxy.set("devices.state.rv3.worker_refused", True)
                return False
            started = create(worker_name, *args, **kwargs)
            if worker_name == "dev_rv3" and started:
                online = True
            return started

        ctx.worker_manager.create_worker = create_worker


def _two_robots(tmp_path, monkeypatch, hub=MultiHub, layout=MultiLayout):
    for key in ("rv2", "rv3"):
        (tmp_path / key).mkdir(exist_ok=True)
    monkeypatch.setattr(line, "WordLayoutPlugin", layout)
    monkeypatch.setattr(line, "RobotIoPlugin", running.ProbeSender)
    monkeypatch.setattr(paused, "ChangeProbeHub", hub)
    target = paused._simulation(tmp_path, monkeypatch)
    children = line._children(tmp_path, journal=False)
    second = deepcopy(target["processes"][0])
    assert second["process_name"] == "sorting"
    second["process_name"] = "sorting2"
    for plugin in second["plugins"]:
        plugin["config"]["device_id"] = "rv3"
    target["processes"].append(second)
    target["devices"].append(dict(deepcopy(target["devices"][0]), id="rv3", name="rv3"))
    original = deepcopy(target["devices"])
    for entry in original:
        entry["params"]["servo_off_running"] = "warning"
    prepared = line.inject_recipe_devices(target, original, "pm_sim")
    children["sorting2"] = deepcopy(children["sorting"])
    for proc in prepared["processes"]:
        children[proc["process_name"]]["config"]["plugins"] = proc["plugins"]
    return target


def _windows(store, second=False):
    if not second:
        return line._windows(store)
    return [
        store.get(path, [{}])[0]
        for path in (
            "processes.sorting2.state.word_layout.owner",
            "processes.sorting2.state.robot_io.job_outcomes",
            "devices.state.rv3.job_outcomes",
        )
    ]


def _feed_second(pm, char="М", index=1):
    pm._process_queues_snapshot("sorting2")["data"].put(
        dict(
            type="data",
            sender="input",
            targets=["sorting2"],
            data=dict(line._disc(char, index, 0), pick_xy=dict(x_mm=300.0, y_mm=-250.0)),
        ),
        timeout=1,
    )


def _start_both(pm, store):
    assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
    for enabled in (False, True):
        if enabled:
            result = pm._cmd_system_run_start()
            assert result["success"], result
        assert _wait_until(
            lambda: all(line._windows_agree(_windows(store, second), enabled) for second in (False, True)), 4
        ), (pm._run_detail_snapshot(), _windows(store), _windows(store, True))


def _resources(pm):
    hub = [paused._request(pm, "device_describe", {"device_id": key}) for key in ("rv2", "rv3")]
    assert all(r["status"] == "ok" for r in hub), hub
    return {
        "workers": hub[0]["workers"],
        "threads": hub[0]["threads"],
        "subscriptions": pm._state_store_manager.subscription_manager.subscription_count,
        "active": [r["active"] for r in hub],
        "receipts": hub[0]["receipts"],
    }


def _migrate(pm, target, key):
    status = paused._request(pm, "device_list", {"sync_status": True})["device_sync"]
    assert status["routes"] == {"rv2": "sorting", "rv3": "sorting2"}
    return pm._device_changes.migrate(target, change_id=key, expected_revision=status["revision"])


def _drain(pm, store, tmp_path, target):
    key = uuid4().hex
    results = []
    scope = open_scope("two-routes", budget_s=14)
    try:
        scope.spawn(lambda _: results.append(_migrate(pm, target, key)), name="migrate")
        for second in (False, True):
            assert _wait_until(lambda second=second: _windows(store, second)[1].get("migration_id") == key, 4), (
                _windows(store, second),
                results,
            )
        start = time.monotonic()
        (tmp_path / "rv3/go.1").touch()
        assert _wait_until(lambda: store.get("processes.sorting2.state.word_layout.slots_filled") == 1, 5)
        elapsed = time.monotonic() - start
        assert not (tmp_path / "rv2/done.1").exists()
        assert not results
        (tmp_path / "rv2/go.1").touch()
        assert _wait_until(lambda: bool(results), 12), pm._run_detail_snapshot()
    finally:
        for subject in ("rv2", "rv3"):
            (tmp_path / subject / "go.1").touch()
        report = scope.close()
        assert not report.survivors and not report.errors, report
    return results[0], elapsed


def _interrupt_second(pm, store, monkeypatch):
    attempted = []
    request = pm._device_changes._request

    def refuse_last(address, command, **data):
        if command == "layout_migration" and data.get("step") == "commit":
            attempted.append(address)
            if address == "sorting2":
                line._feed_disc(pm, "И", 2)
                _wait_until(lambda: store.get("processes.sorting.state.probe_counter", None) is not None, 2)
                raise TimeoutError("Не доставлена фиксация второй раскладке")
        return request(address, command, **data)

    monkeypatch.setattr(pm._device_changes, "_request", refuse_last)
    return attempted


def _check_next_jobs(pm, store, tmp_path):
    for key in ("rv2", "rv3"):
        (tmp_path / key / "go.2").touch()
    line._feed_disc(pm, "И", 2)
    _feed_second(pm, "И", 2)
    for second, key in enumerate(("rv2", "rv3")):
        owner, _, _ = _windows(store, second)
        assert _wait_until(lambda key=key: (tmp_path / key / "done.2").exists(), 5), _windows(store, second)
        assert _wait_until(lambda second=second: len(_windows(store, second)[2]["events"]) >= 6, 2)
        events = _windows(store, second)[2]["events"]
        assert [e["stage"] for e in events] == ["queued", "sent", "done"] * 2
        assert {e["job_id"] for e in events[-3:]} == {f"{owner['owner']}-2"}
        assert {e["run_token"] for e in events[-3:]} == {owner["run_token"]}
        assert not (tmp_path / key / "sent.3").exists()


def _assert_new_admission(store, previous):
    for second, (owner, sender, executor) in enumerate(previous):
        assert _wait_until(lambda second=second: _windows(store, second)[0].get("ready_for_jobs"), 3)
        current, sent, executed = _windows(store, second)
        assert owner["owner"] == current["owner"] and owner["arm"] != current["arm"]
        assert current["run_token"] and current["run_token"] != owner["run_token"]
        assert sender["epoch"] == sent["epoch"] and executor["epoch"] == executed["epoch"]


def _assert_original_outcomes(store, previous, result):
    for second, (owner, _, _) in enumerate(previous):
        events = _windows(store, second)[2]["events"]
        assert [event["stage"] for event in events] == ["queued", "sent", "done"], (result, events)
        assert {event["job_id"] for event in events} == {f"{owner['owner']}-1"}
        assert {event["run_token"] for event in events} == {owner["run_token"]}


def _measure(monkeypatch, changes):
    def timed(obj, name):
        samples = []
        original = getattr(obj, name)

        def call(*args, **kwargs):
            start = time.perf_counter()
            result = original(*args, **kwargs)
            samples.append(1000 * (time.perf_counter() - start))
            return result

        monkeypatch.setattr(obj, name, call)
        return samples

    return {"save": timed(changes._checkpoint, "save"), "ipc": timed(changes, "_request")}


@pytest.mark.parametrize("reject_second", [False, True])
def test_joint_change_with_slow_first_robot(tmp_path, monkeypatch, reject_second):
    target = _two_robots(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        _start_both(pm, store)
        previous = [_windows(store, second) for second in (False, True)]
        line._feed_disc(pm, "М", 1)
        _feed_second(pm)
        assert _wait_until(lambda: all((tmp_path / key / "sent.1").exists() for key in ("rv2", "rv3")), 4), (
            _windows(store),
            _windows(store, True),
        )
        before = _resources(pm)
        timings = _measure(monkeypatch, pm._device_changes)
        assert before["active"] == [1, 1] and before["receipts"] == 2, before
        attempted = _interrupt_second(pm, store, monkeypatch) if reject_second else []
        result, elapsed = _drain(pm, store, tmp_path, target)
        _assert_original_outcomes(store, previous, result)
        if reject_second:
            assert attempted == ["sorting", "sorting2"]
            assert store.get("processes.sorting.state.probe_counter") == 1
            assert "Не доставлена фиксация второй раскладке" in result["message"]
            assert not result["success"] and result["device_sync"]["status"] == "hold", result
            assert _wait_until(lambda: pm._run_snapshot()[0].value != "running" and line._agreed(store, False), 5)
            assert not (tmp_path / "rv2/sent.2").exists()
            assert not _windows(store, True)[0]["ready_for_jobs"]
            assert pm._cmd_system_run_start()["error"] == "device_change_pending"
            return
        assert result["success"] and result["device_sync"]["status"] == "applied", (result, pm._run_detail_snapshot())
        _assert_new_admission(store, previous)
        for mode in ("warning", "stop") * 6:
            for entry in target["devices"]:
                entry["params"]["servo_off_running"] = mode
            again = _migrate(pm, target, uuid4().hex)
            assert again["success"] and again["device_sync"]["status"] == "applied", (again, pm._run_detail_snapshot())
        after = _resources(pm)
        print(f"neighbor_done_s={elapsed:.3f} before={before} after={after}")
        for name, samples in timings.items():
            print(f"{name} n={len(samples)} median_ms={median(samples):.2f} max_ms={max(samples):.2f}")
        assert after["workers"] == before["workers"]
        assert after["threads"] <= before["threads"]
        assert after["subscriptions"] == before["subscriptions"]
        assert after["active"] == [0, 0] and after["receipts"] == 0
        _check_next_jobs(pm, store, tmp_path)


@pytest.mark.parametrize("restart_run", [True, False])
def test_first_disc_after_change_of_neighbor_or_pause(tmp_path, monkeypatch, restart_run):
    target = _two_robots(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        _start_both(pm, store)
        target["devices"][1]["params"]["servo_off_running"] = "warning"
        assert _migrate(pm, target, uuid4().hex)["success"]
        if restart_run:
            assert pm._cmd_system_run_stop()["success"]
            _start_both(pm, store)
        else:
            target["devices"][1]["params"]["servo_off_running"] = "stop"
            assert _migrate(pm, target, uuid4().hex)["success"]
        (tmp_path / "rv2/go.1").touch()
        line._feed_disc(pm, "М", 1)
        assert _wait_until(lambda: (tmp_path / "rv2/done.1").exists(), 5), _windows(store)
        assert _wait_until(lambda: store.get(line._LAYOUT + ".slots_filled") == 1, 3)
        assert not (tmp_path / "rv3/issued.txt").exists()


def _first_open_only(store):
    return (
        store.get("processes.sorting2.state.lost_release", False)
        and _windows(store)[0].get("ready_for_jobs") is True
        and _windows(store, True)[0].get("ready_for_jobs") is False
    )


def test_missing_release_reader_revokes_the_whole_group(tmp_path, monkeypatch):
    target = _two_robots(tmp_path, monkeypatch, layout=LostReleaseLayout)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        _start_both(pm, store)
        observed = []
        publish = pm._device_changes._publish

        def observe(state):
            publish(state)
            if state["phase"] == "release" and _wait_until(lambda: _first_open_only(store), 3):
                observed.append(store.get("system.device_change")[0]["release_authorized"])

        monkeypatch.setattr(pm._device_changes, "_publish", observe)
        result = _migrate(pm, target, uuid4().hex)
        assert observed == [True] and not result["success"], result
        assert result["device_sync"]["status"] == "hold"
        assert _wait_until(lambda: all(line._windows_agree(_windows(store, s), False) for s in (False, True)), 5)
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        assert not list(tmp_path.glob("*/issued.txt"))


def test_missing_new_tick_worker_blocks_joint_release(tmp_path, monkeypatch):
    target = _two_robots(tmp_path, monkeypatch, MissingWorkerHub)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        _start_both(pm, store)
        result = _migrate(pm, target, uuid4().hex)
        assert _wait_until(lambda: store.get("devices.state.rv3.worker_refused", False), 1), result
        assert not result["success"] and result["device_sync"]["status"] == "hold", result
        assert _wait_until(lambda: pm._run_snapshot()[0].value != "running" and line._agreed(store, False), 5)
        assert not _windows(store, True)[0]["ready_for_jobs"]
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        hub = pm.live_process_config("station")["config"]["plugins"][0]["config"]
        assert hub["recipe_revision"] == result["device_sync"]["revision"]
        assert hub["recipe_devices"] == target["devices"]
        state = pm._device_changes.get(change_id=result["device_sync"]["change_id"])
        assert state["restart_fingerprint"] and not state.get("release_authorized")
