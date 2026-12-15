"""Purpose: Проверить шаг 7 приёмки 2.15d через штатный PM и рецепт letter_robot_sim.
Дочерние процессы PM только devices и layout. Камера, сеть и backend_ctl не нужны.
"""

__all__ = []

import os
import hashlib
import json
import multiprocessing
import re
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from multiprocess_prototype.backend.launch import SystemBuilder
from multiprocess_prototype.frontend.widgets.chrome.run_control import build_view
from Plugins.processing.word_layout.tests import test_line_pm as base

wait = base._wait_until
DEV = "robot_main"
ACT = {"op": "servo", "args": {"on": True}}
BLOCK = "робот остановлен: включите серво"


class Capture(base._ClockedTransport):
    def _event(self, text):
        super()._event(text)
        with (self._dir / "sim.log").open("a", encoding="utf-8") as fh:
            print(time.monotonic_ns(), text, file=fh)

    def transaction(self, ops, *, revoked=(), **kwargs):
        result = super().transaction(ops, revoked=revoked, **kwargs)
        for kind, address, words in ops:
            if kind == "wm" and address == base.REG["CMD_SEQ"] and words[1] == base.OP["SERVO"]:
                with (self._dir / "servo.tsv").open("a", encoding="ascii") as fh:
                    print(time.monotonic_ns(), words[0], words[3], sep="\t", file=fh)
        return result


def _offline(event, data):
    if event in {"socket.connect", "socket.bind", "socket.sendto"} and data[0].family in {
        socket.AF_INET,
        socket.AF_INET6,
    }:
        raise PermissionError("Проба только в памяти")


class ObservedLayout(base.WordLayoutPlugin):
    """Фиксировать результат отписки у клиента до прекращения обмена."""

    def _unsubscribe_results(self, proxy):
        subscribed = sorted(self._unconfirmed)
        super()._unsubscribe_results(proxy)
        if subscribed:
            directory = Path(os.environ["PAIR_PM_DIR"])
            record = {"ids": subscribed, "pending": sorted(self._unconfirmed)}
            (directory / "unsubscribe.json").write_text(json.dumps(record), encoding="utf-8")


class SimHub(base.DeviceHubPlugin):
    def configure(self, ctx):
        # Защита от обращения к TCP при случайной потере опции transport.
        sys.addaudithook(_offline)
        super().configure(ctx)
        self._manager.set_driver_options("robot", "delta_v2", transport=Capture())


def _children(tmp_path, auto=False):
    root = Path(__file__).resolve().parents[4] / "multiprocess_prototype"
    src = root / "recipes/letter_robot_sim.yaml"
    raw = yaml.safe_load(src.read_text(encoding="utf-8"))
    robot, belt = raw["devices"]
    assert raw["name"] == "letter_robot_sim"
    assert (robot["id"], robot["kind"], robot["protocol"]) == (DEV, "robot", "delta_v2")
    assert robot["transport"]["host"] == "127.0.0.1" and "on_connect" not in robot["params"]
    assert (belt["id"], belt["kind"], belt["protocol"]) == ("vfd_belt", "vfd", "gd20_bridge")
    assert belt["transport"] == {"type": "bridge", "bridge": DEV}
    robot["params"]["on_run_start"] = ACT
    assert "on_connect" not in robot["params"]
    for row in raw["blueprint"]["processes"]:
        if row["process_name"] == "layout":
            row["plugins"][0]["config"].update(target_word="МИР", word_source="")
    pipeline = tmp_path / src.name
    pipeline.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    config = yaml.safe_load((root / "backend/config/system.yaml").read_text(encoding="utf-8"))
    assert config["backend_ctl"]["enabled"] is False
    config["run_autostart"] = False
    config.setdefault("discovery", {})["auto_discover"] = False
    docs = config["observability"]["documents"]
    for name, sink in docs["config"]["storages"].items():
        sink["config"]["db_path"] = str(tmp_path / f"{name}.db")
    system = tmp_path / "system.yaml"
    system.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    manifest = SimpleNamespace(
        base=[], system=system, pipeline=pipeline, presentation=None, source=tmp_path / "app.yaml", styles=None
    )
    built = SystemBuilder.from_manifest(manifest, include_presentation=False, run_autostart=auto)
    assert built._sys_config.run_autostart is auto
    children = {}
    for proc in built._blueprint["processes"]:
        name = proc["process_name"]
        if name not in ("devices", "layout"):
            continue
        child = base._child(SimHub, "device_hub")
        child["config"]["plugins"] = proc["plugins"]
        children[name] = child
    assert set(children) == {"devices", "layout"}
    assert [p["plugin_class"] for p in children["layout"]["config"]["plugins"]] == [
        "Plugins.processing.word_layout.plugin.WordLayoutPlugin",
        "Plugins.io.robot_io.plugin.RobotIoPlugin",
    ]
    children["layout"]["config"]["plugins"][0]["plugin_class"] = f"{__name__}.ObservedLayout"
    dev = children["devices"]["config"]
    (hub,) = dev["plugins"]
    assert hub["plugin_class"] == "Plugins.hub.device_hub.plugin.DeviceHubPlugin"
    hub["plugin_class"] = f"{__name__}.SimHub"
    hub["config"]["registry_path"] = str(tmp_path / "devices.yaml")
    records = hub["recipe_devices"]
    assert [e["id"] for e in records] == [DEV, "vfd_belt"]
    if auto:
        assert "on_run_start" not in records[0]["params"]
    else:
        assert records[0]["params"]["on_run_start"] == ACT
    dev["observability_app"] = {"documents": docs}
    dev["executors"] = {
        "device_io": dict(max_workers=4, max_pending=64, max_pending_per_key=8, preempt_on_pause=True),
        "device_stop": dict(max_workers=1, max_pending=4),
    }
    (pre,) = config["shutdown"]["pre_stop"]
    assert (pre["process"], pre["command"]) == ("devices", "device_safe_stop_all")
    return children, [pre], hashlib.sha256(src.read_bytes()).hexdigest()


@contextmanager
def _line(tmp_path, monkeypatch, auto=False):
    monkeypatch.delenv("BACKEND_CTL", raising=False)
    for name in ("PAIR_PM_DIR", "MULTIPROCESS_LOG_DIR", "INSPECTOR_DATA_DIR", "INSPECTOR_LOG_DIR"):
        monkeypatch.setenv(name, str(tmp_path))
    for k, v in (
        ("_LAYOUT", "processes.layout.state.word_layout"),
        ("_TRANSFER", "processes.layout.state.robot_io.job_outcomes"),
        ("_EXECUTION", "devices.state.robot_main.job_outcomes"),
    ):
        monkeypatch.setattr(base, k, v)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4]))
    for i in range(1, 5):
        (tmp_path / f"go.{i}").touch()
    children, pre, sha = _children(tmp_path, auto)
    monkeypatch.chdir(tmp_path)
    srm = base.SharedResourcesManager()
    assert srm.initialize()
    srm._system_stop_event = multiprocessing.get_context("spawn").Event()
    pm = base.GenericProcessManagerApp(
        shared_resources=srm,
        config={
            "initial_state": {"probe": True},
            "processes_config": children,
            "stop_process_timeout": 5.0,
            "shutdown_timeout": 12.0,
            "pre_stop": pre,
            "run_gate": True,
            "run_autostart": auto,
            "run_stop_timeout_s": 45.0,
            "backend_ctl": {"enabled": False},
        },
    )
    pm.attach_stop_budget(base.stop_budget(12.0))
    before = set(threading.enumerate())
    try:
        assert pm.initialize()
        yield pm, pm._state_store_manager.store, sha
    finally:
        processes = [pm._process_registry.get_process_by_name(name) for name in children]
        queues = [q for name in (*children, pm.name) for q in pm._process_queues_snapshot(name).values()]
        subs = pm._state_store_manager.subscription_manager
        initial = subs.subscription_count
        stopped = pm.stop_process("layout")
        subscriptions_closed = wait(lambda: subs.subscription_count == initial - 2, 2)
        final = subs.subscription_count
        srm._system_stop_event.set()
        pm.shutdown()
        srm.shutdown()
        forced = []
        for child in processes:
            if child is None:
                continue
            if child.is_alive():
                forced.append(child.name)
                child.kill()
            child.join(5)
            assert not child.is_alive()
        for q in queues:
            q.close()
        assert wait(lambda: not (set(threading.enumerate()) - before), 3)
        assert not forced, forced
        assert stopped and subscriptions_closed, (initial, final)
        cleanup = json.loads((tmp_path / "unsubscribe.json").read_text(encoding="utf-8"))
        assert len(set(cleanup["ids"])) == 2 and cleanup["pending"] == [], cleanup


def _servo(tmp_path):
    path = tmp_path / "servo.tsv"
    if not path.exists():
        return []
    return [int(line.split("\t")[2]) for line in path.read_text(encoding="ascii").splitlines()]


def _feed(pm):
    q = pm._process_queues_snapshot("layout")["data"]
    for i, char in enumerate("МИР", 1):
        q.put(
            dict(
                type="data",
                sender="recog",
                targets=["layout"],
                data=dict(base._disc(char, i, 300 if char == "Р" else 0), pick_xy=dict(x_mm=300.0, y_mm=-250.0)),
            ),
            timeout=1,
        )


def _regs(pm):
    return base._request(pm, "layout", "introspect.registers")["result"]["registers"]


def _commands(pm):
    page = pm.router_manager.request(
        dict(
            type="command",
            command="journal.read",
            sender=pm.name,
            targets=["devices"],
            data={"journal": "device_command", "where": {"subject": DEV}},
        ),
        timeout=3,
    )["result"]
    assert page.get("status") == "ok" and not page["error"], page
    return sorted([row for row in page["records"] if row["op"] == "enqueue_job"], key=lambda r: r["seq"])


def _view(store):
    return build_view(
        store.get("system.run", {}), busy=False, conditions={"devices": store.get("devices.conditions", {})}
    )


def _stop(pm, store, tmp_path):
    assert pm._cmd_system_run_stop()["accepted"]
    assert wait(lambda: pm._run_snapshot()[0].value == "ready" and base._agreed(store, False), 45), (
        pm._run_detail_snapshot(),
        base._windows(store),
        _servo(tmp_path),
    )
    assert _servo(tmp_path)[-1] == 0
    assert wait(lambda: _view(store).start_enabled, 2), store.get("system.run")
    assert store.get("devices.conditions.robot_main"), store.get("devices.conditions")
    assert not _view(store).cond_buttons


def _evidence(pm, store, tmp_path, sha, trial, tokens, start_ns, feed_ns, before, mark):
    reg = _regs(pm)
    lay, io = reg["word_layout"], reg["robot_io"]
    jobs = lay["jobs_emitted"] - before["word_layout"]["jobs_emitted"]
    wait(lambda: len(_commands(pm)) >= 2 * jobs, 3, 0.1)
    rows = _commands(pm)
    sim = (tmp_path / "sim.log").read_text(encoding="utf-8")
    sent = list(map(int, re.findall(r"CMD seq=(\d+) op=CVT_JOB", sim)))
    done = list(map(int, re.findall(r"DONE seq=(\d+) op=CVT_JOB", sim)))
    history = base._windows(store)[2]["events"]
    events = [event for event in history if event["stage"] == "done"]
    refs = {row["job_id"] for row in rows if BLOCK in json.dumps(row, ensure_ascii=False)}
    refs |= {
        e["job_id"] for w in base._windows(store)[1:] for e in w["events"] if BLOCK in json.dumps(e, ensure_ascii=False)
    }
    summary = dict(
        trial=trial,
        source_sha256=sha,
        artifacts=str(tmp_path),
        tokens=tokens,
        pids={name: pm._process_registry.get_process_by_name(name).pid for name in ("devices", "layout")},
        start_to_input_ms=round((feed_ns - start_ns) / 1e6, 2),
        servo_all_before_final_stop=_servo(tmp_path),
        servo_this_start=_servo(tmp_path)[mark:],
        emitted=jobs,
        received=len(sent),
        completed=len(done),
        forwarded=io["jobs_forwarded"] - before["robot_io"]["jobs_forwarded"],
        dropped=io["jobs_dropped"] - before["robot_io"]["jobs_dropped"],
        errors=io["hub_errors"] - before["robot_io"]["hub_errors"],
        servo_refused=len(refs),
        last_dropped=io["last_dropped_job"],
        sim_cmd=sent,
        sim_done=done,
        journal_entries=len(rows),
        assembled=store.get(base._LAYOUT + ".assembled", ""),
    )
    print("STEP7", json.dumps(summary, ensure_ascii=False), flush=True)
    (tmp_path / "evidence.json").write_text(
        json.dumps(
            dict(
                summary=summary,
                journal=rows,
                transitions=history,
                terminal=events,
                registers=reg,
                run=store.get("system.run"),
            ),
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    assert summary["servo_this_start"] == [1], summary
    assert jobs == summary["forwarded"] == len(sent) == len(done) == 3, summary
    assert summary["dropped"] == summary["errors"] == summary["servo_refused"] == 0, summary
    assert lay["done"] and lay["slots_filled"] == 3 and lay["cells"] == "###" and summary["assembled"] == "МИР"
    assert len(rows) == 6 and len(events) == 3 and len(history) == 9
    assert [e["cmd_seq"] for e in events] == sent == done
    assert len({e["job_id"] for e in events}) == 3
    for event in events:
        assert [e["stage"] for e in history if e["job_id"] == event["job_id"]] == ["queued", "sent", "done"]
        assert event["run_token"] == tokens[1]
        admit, outcome = [row for row in rows if row["job_id"] == event["job_id"]]
        assert admit["event"] == "admit" and admit["author"] == "layout" and admit["origin"] == "line"
        assert outcome["event"] == "outcome" and outcome["outcome"] == "done"
        assert outcome["ref_seq"] == admit["seq"] and outcome["boot"] == admit["boot"]
        assert outcome["data"]["cmd_seq"] == event["cmd_seq"]
        assert outcome["data"]["request_id"] == admit["data"]["request_id"]


@pytest.mark.parametrize("trial", [1, 2, 3])
def test_step7(tmp_path, monkeypatch, trial):
    with _line(tmp_path, monkeypatch) as (pm, store, sha):
        assert wait(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert _servo(tmp_path) and 1 not in _servo(tmp_path)
        first = base._start(pm, store)
        assert _servo(tmp_path).count(1) == 1
        _stop(pm, store, tmp_path)
        mark, before = len(_servo(tmp_path)), _regs(pm)
        start_ns = time.monotonic_ns()
        second = base._start(pm, store)
        feed_ns = time.monotonic_ns()
        _feed(pm)
        assert second != first
        wait(lambda: store.get(base._LAYOUT + ".done", False) or store.get(base._LAYOUT + ".outcome_fault", False), 18)
        _evidence(pm, store, tmp_path, sha, trial, (first, second), start_ns, feed_ns, before, mark)
        _stop(pm, store, tmp_path)
        assert _servo(tmp_path).count(1) == 2


def test_autostart(tmp_path, monkeypatch, caplog):
    with _line(tmp_path, monkeypatch, auto=True) as (pm, store, sha):
        assert [(r.levelname, r.getMessage()) for r in caplog.records if "on_run_start" in r.getMessage()] == [
            ("WARNING", "run_autostart: у robot_main on_run_start выключен — сочетание запрещено")
        ]
        assert wait(lambda: pm._run_snapshot()[0].value == "not_ready" and _view(store).cond_enabled, 12), (
            pm._run_detail_snapshot(),
            store.get("system.run"),
            store.get("devices.conditions"),
        )
        assert _servo(tmp_path) and 1 not in _servo(tmp_path)
        (button,) = _view(store).cond_buttons
        assert button.label == "Серво ВКЛ"
        assert (
            button.command == "robot_servo"
            and button.process == "devices"
            and button.args == ({"device_id": DEV, "on": True},)
        )
        response = pm.router_manager.request(
            dict(type="command", command=button.command, sender=pm.name, targets=[button.process], data=button.args[0]),
            timeout=4,
        )
        assert response["result"]["status"] == "ok", response
        assert wait(lambda: pm._run_snapshot()[0].value == "running", 12), pm._run_detail_snapshot()
        assert _servo(tmp_path).count(1) == 1
        auto = dict(
            sha256=sha,
            warnings=[r.getMessage() for r in caplog.records if "on_run_start" in r.getMessage()],
            button=button.label,
            command=button.command,
            args=list(button.args),
            servo=_servo(tmp_path),
            state=pm._run_snapshot()[0].value,
        )
        (tmp_path / "evidence.json").write_text(json.dumps(auto, ensure_ascii=False, indent=2), encoding="utf-8")
        print("AUTO", tmp_path, json.dumps(auto, ensure_ascii=False), flush=True)
