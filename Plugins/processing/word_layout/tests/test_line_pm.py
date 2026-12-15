"""Purpose: Два процесса, штатные плагины и клиент. Ручное управление только часами симулятора."""

__all__ = []

import multiprocessing
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

from multiprocess_framework.modules.app_module.orchestrator import GenericProcessManagerApp
from multiprocess_framework.modules.process_manager_module.core.stop_budget import stop_budget
from multiprocess_framework.modules.shared_resources_module import SharedResourcesManager
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_prototype.recipes.devices_sync import inject_recipe_devices
from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.io.robot_io.plugin import RobotIoPlugin
from Plugins.processing.word_layout.plugin import WordLayoutPlugin
from Services.modbus.sdk.errors import ModbusWriteRevoked
from Services.robot_comm.core.protocol_v2 import OP, REG
from Services.robot_comm.server.belt import BeltDrive
from Services.robot_comm.server.sim_core_v2 import RobotSimCoreV2
from Services.robot_comm.testing.fake_transport import FakeRobotTransport

from .test_pair_pm import _child, _request
from .test_state_progress import _BASE, _disc

_LAYOUT = "processes.sorting.state.word_layout"
_TRANSFER = "processes.sorting.state.robot_io.job_outcomes"
_EXECUTION = "devices.state.rv2.job_outcomes"


class _ClockedTransport(FakeRobotTransport):
    supports_revocation = True

    def __init__(self):
        self._lock = threading.Lock()
        self._dir = Path(os.environ["PAIR_PM_DIR"])
        self._number = 0
        super().__init__(RobotSimCoreV2(belt=BeltDrive.from_enc_rate(0, 0.01), on_event=self._event))

    def _event(self, text):
        if "CMD seq=" in text and "op=CVT_JOB" in text:
            self._number += 1
            # Новый экземпляр симулятора снова начинает с 1. Сохраняем каждую выдачу.
            with (self._dir / "issued.txt").open("a", encoding="utf-8") as issued:
                issued.write(f"{os.getpid()} {text}\n")
            (self._dir / f"sent.{self._number}").touch()
        if "DONE seq=" in text and "op=CVT_JOB" in text:
            (self._dir / f"done.{self._number}").touch()

    def read_registers(self, address, count=1):
        with self._lock:
            self.ticks_per_read = 0 if self._number and not (self._dir / f"go.{self._number}").exists() else 4
            return super().read_registers(address, count)

    def transaction(self, ops, *, revoked=(), **kwargs):
        with self._lock:
            if any(flag.is_set() for flag in revoked):
                raise ModbusWriteRevoked("revoked")
            for kind, address, words in ops:
                if kind == "wm" and address == REG["CMD_SEQ"] and words[1] == OP["CVT_JOB"]:
                    (self._dir / f"angle.{self._number + 1}").write_text(str(words[3 + 9]), encoding="ascii")
            return super().transaction(ops, **kwargs)


class SimHub(DeviceHubPlugin):
    def configure(self, ctx):
        super().configure(ctx)
        self._manager.set_driver_options("robot", "delta_v2", transport=_ClockedTransport())


def _plugin(cls, name, **config):
    return {"plugin_name": name, "plugin_class": f"{cls.__module__}.{cls.__name__}", "config": config}


def _children(tmp_path, *, journal):
    topology = {
        "processes": [
            {
                "process_name": "sorting",
                "plugins": [
                    _plugin(WordLayoutPlugin, "word_layout", **dict(_BASE, target_word="МИР", first_y=-270.0)),
                    _plugin(RobotIoPlugin, "robot_io", device_id="rv2", target_process="station"),
                ],
            },
            {
                "process_name": "station",
                "plugins": [
                    _plugin(SimHub, "device_hub", registry_path=str(tmp_path / "devices.yaml")),
                ],
            },
        ]
    }
    entry = dict(
        id="rv2",
        kind="robot",
        protocol="delta_v2",
        name="rv2",
        transport={"type": "tcp", "host": "127.0.0.1", "port": 1, "unit_id": 1},
        params={"on_connect": {"servo": True}, "tick_interval_s": 0.04},
    )
    prepared = inject_recipe_devices(topology, [entry], "pm_sim")
    children = {}
    for proc in prepared["processes"]:
        child = _child(SimHub, "device_hub")
        child["config"]["plugins"] = proc["plugins"]
        children[proc["process_name"]] = child
    if journal:
        system = Path(__file__).resolve().parents[4] / "multiprocess_prototype/backend/config/system.yaml"
        documents = yaml.safe_load(system.read_text(encoding="utf-8"))["observability"]["documents"]
        for name, storage in documents["config"]["storages"].items():
            storage["config"]["db_path"] = str(tmp_path / f"{name}.db")
        children["station"]["config"]["observability_app"] = {"documents": documents}
    children["station"]["config"]["executors"] = {
        "device_io": dict(max_workers=4, max_pending=64, max_pending_per_key=8, preempt_on_pause=True),
        "device_stop": dict(max_workers=1, max_pending=4),
    }
    return children


@contextmanager
def _line(tmp_path, monkeypatch, *, journal=True, pm_config=None):
    manifest = tmp_path / "app.yaml"
    if not manifest.exists():
        manifest.write_text("name: simulation\npipeline: simulation.yaml\n", encoding="utf-8")
    for name in ("PAIR_PM_DIR", "MULTIPROCESS_LOG_DIR", "INSPECTOR_DATA_DIR"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.delenv("BACKEND_CTL", raising=False)
    children = _children(tmp_path, journal=journal)
    srm = SharedResourcesManager()
    assert srm.initialize()
    srm._system_stop_event = multiprocessing.get_context("spawn").Event()
    pm = GenericProcessManagerApp(
        shared_resources=srm,
        config={
            "initial_state": {"probe": True},
            "manifest_path": str(manifest),
            "processes_config": children,
            "stop_process_timeout": 5.0,
            "shutdown_timeout": 12.0,
            "run_gate": True,
            **(pm_config or {}),
        },
    )
    pm.attach_stop_budget(stop_budget(12.0))
    before = set(threading.enumerate())
    feeders = {}

    def remember_queues(generation):
        for name in (*children, pm.name):
            for kind, q in pm._process_queues_snapshot(name).items():
                feeders[q] = (generation, name, kind)

    try:
        assert pm.initialize()
        remember_queues("initial")
        yield pm, pm._state_store_manager.store
    finally:
        for i in range(1, 5):
            (tmp_path / f"go.{i}").touch()
        processes = [pm._process_registry.get_process_by_name(name) for name in children]
        remember_queues("final")
        pm.stop_process("sorting")
        srm._system_stop_event.set()
        pm.shutdown()
        srm.shutdown()
        for child in processes:
            if child is None:
                continue
            if child.is_alive():
                child.kill()
            child.join(5)
            assert not child.is_alive()
        for q in feeders:
            q.close()
        assert _wait_until(lambda: not (set(threading.enumerate()) - before), 3), {
            "threads": [t.name for t in set(threading.enumerate()) - before],
            "queues": [
                (label, q._thread.ident)
                for q, label in feeders.items()
                if getattr(q, "_thread", None) and q._thread.is_alive()
            ],
        }


def _windows(store):
    return [store.get(path, [{}])[0] for path in (_LAYOUT + ".owner", _TRANSFER, _EXECUTION)]


def _agreed(store, enabled):
    return _windows_agree(_windows(store), enabled)


def _windows_agree(windows, enabled):
    owner, transfer, execution = windows
    return (
        owner.get("enabled") is enabled
        and owner.get("ready_for_jobs") is enabled
        and bool(owner.get("arm")) == enabled
        and bool(owner.get("run_token")) == enabled
        and bool(owner.get("owner"))
        and all(
            w.get("accepting") is enabled and all(w.get(k) == owner[k] for k in ("arm", "run_token", "owner"))
            for w in (transfer, execution)
        )
    )


def _start(pm, store):
    assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
    assert _wait_until(lambda: _agreed(store, False), 4), _windows(store)
    result = pm._cmd_system_run_start()
    assert result["success"], result
    assert _wait_until(lambda: _agreed(store, True), 4), (_windows(store), pm._run_detail_snapshot())
    return _windows(store)[0]["run_token"]


def _feed_disc(pm, char, i):
    pm._process_queues_snapshot("sorting")["data"].put(
        dict(
            type="data",
            sender="input",
            targets=["sorting"],
            data=dict(_disc(char, i, 300 if char == "Р" else 0), pick_xy=dict(x_mm=300.0, y_mm=-250.0)),
        ),
        timeout=1,
    )


def _commands(pm, count):
    """Дождаться асинхронного стока через публичную команду дочернего процесса."""
    records = []

    def ready():
        reply = pm.router_manager.request(
            dict(
                type="command",
                command="journal.read",
                sender=pm.name,
                targets=["station"],
                data={"journal": "device_command", "where": {"subject": "rv2"}},
            ),
            timeout=3,
        )
        page = reply["result"]
        assert page.get("status") == "ok" and not page["error"], page
        records[:] = [row for row in page["records"] if row["op"] == "enqueue_job"]
        return len(records) >= count

    assert _wait_until(ready, 3), records
    assert len(records) == count
    return sorted(records, key=lambda row: row["seq"])


def _verify_outcomes(pm, admitted, events):
    rows = _commands(pm, 6)
    assert [row["job_id"] for row in admitted] == [e["job_id"] for e in events]
    for event in events:
        admit, outcome = [row for row in rows if row["job_id"] == event["job_id"]]
        assert outcome["event"] == "outcome" and outcome["outcome"] == "done"
        assert outcome["ref_seq"] == admit["seq"] and outcome["boot"] == admit["boot"]
        assert outcome["data"]["cmd_seq"] == event["cmd_seq"]
        assert outcome["data"]["request_id"] == admit["data"]["request_id"]
    return rows


@pytest.mark.parametrize("journal", [False, True])
def test_pm_mir_from_pause_to_last_done(tmp_path, monkeypatch, journal):
    with _line(tmp_path, monkeypatch, journal=journal) as (pm, store):
        first = _start(pm, store)
        for i, char in enumerate("МИР", 1):
            _feed_disc(pm, char, i)
            assert _wait_until(lambda: len(_windows(store)[2]["active"]) == i, 3), (
                store.get(_LAYOUT, {}),
                _windows(store),
                pm._run_detail_snapshot(),
            )
            if i == 1:
                assert _wait_until(lambda: (tmp_path / "sent.1").exists(), 2), _windows(store)
                time.sleep(0.85)  # длительная операция и пустая очередь отправителя
        assert store.get(_LAYOUT + ".slots_state") == "rrr"
        assert store.get(_LAYOUT + ".slots_filled") == 0
        if journal:
            admitted = _commands(pm, 3)
            assert [row["event"] for row in admitted] == ["admit"] * 3
            assert all(row["origin"] == "line" and row["author"] == "sorting" for row in admitted)
        for i in range(1, 4):
            (tmp_path / f"go.{i}").touch()
            assert _wait_until(lambda: (tmp_path / f"done.{i}").exists(), 6), _windows(store)
            assert _wait_until(lambda: store.get(_LAYOUT + ".slots_filled") == i, 2), store.get(_LAYOUT)
            assert store.get(_LAYOUT + ".done") == (i == 3)
        assert store.get(_LAYOUT + ".assembled") == "МИР"
        assert int((tmp_path / "angle.3").read_text(encoding="ascii")) == 65136
        assert store.get(_LAYOUT + ".cells") == "###"
        assert store.get(_LAYOUT + ".last_job_outcome").endswith("-3 done")
        exchange = pm.router_manager.request(
            dict(
                type="command",
                command="robot_exchange_log_get",
                sender=pm.name,
                targets=["station"],
                data={"device_id": "rv2", "limit": 2000},
            ),
            timeout=3,
        )
        lines = [line["text"] for line in exchange["result"]["lines"]]
        events = [e for e in _windows(store)[2]["events"] if e["stage"] == "done"]
        assert len(events) == 3
        if journal:
            rows = _verify_outcomes(pm, admitted, events)
        for event in events:
            marker = f"# job={event['job_id']} cmd_seq={event['cmd_seq']}"
            pos = lines.index(marker)
            assert lines[pos + 1] == f"W* CMD_SEQ = {event['cmd_seq']}"
            assert "CVT_JOB" in lines[pos + 2]
        registers = _request(pm, "sorting", "introspect.registers")["result"]["registers"]["word_layout"]
        for field in ("cells", "last_job_outcome", "slots_filled", "done"):
            assert registers[field] == store.get(f"{_LAYOUT}.{field}")
        assert pm._cmd_system_run_stop()["accepted"]
        assert _wait_until(lambda: _agreed(store, False), 5), _windows(store)
        assert _start(pm, store) != first
        if journal:
            assert _commands(pm, 6) == rows
        assert not (tmp_path / "sent.4").exists()
        subs = pm._state_store_manager.subscription_manager
        initial = subs.subscription_count
        assert pm.stop_process("sorting")
        assert _wait_until(lambda: subs.subscription_count == initial - 2, 2), (initial, subs.subscription_count)


def test_pm_expired_owner_closes_intake_after_loss(tmp_path, monkeypatch):
    with _line(tmp_path, monkeypatch) as (pm, store):
        first = _start(pm, store)
        old = _windows(store)[0]["owner"]
        subs = pm._state_store_manager.subscription_manager
        baseline = subs.subscription_count
        child = pm._process_registry.get_process_by_name("sorting")
        child.kill()
        child.join(5)
        assert not child.is_alive()
        assert _wait_until(lambda: not _windows(store)[2]["accepting"], 2), _windows(store)
        assert _windows(store)[2]["active"] == []
        assert not (tmp_path / "sent.1").exists()
        station = pm._process_registry.get_process_by_name("station")
        station.kill()
        station.join(5)
        assert not station.is_alive()
        for name in ("station", "sorting"):
            assert pm.restart_process(name)
        assert _wait_until(lambda: _windows(store)[0]["owner"] != old, 10), _windows(store)
        assert _wait_until(lambda: bool(store.get(_LAYOUT + ".outcome_fault", "")), 4), _windows(store)
        assert _windows(store)[0]["run_token"] != first
        assert not _windows(store)[0]["ready_for_jobs"]
        assert not _windows(store)[2]["accepting"]
        assert subs.subscription_count == baseline
        assert not (tmp_path / "sent.1").exists()


def test_pm_loss_in_flight_preserves_admit_without_fictitious_done(tmp_path, monkeypatch):
    with _line(tmp_path, monkeypatch) as (pm, store):
        _start(pm, store)
        _feed_disc(pm, "М", 1)
        assert _wait_until(lambda: (tmp_path / "sent.1").exists(), 3)
        (admit,) = _commands(pm, 1)
        assert admit["event"] == "admit"
        before = _windows(store)[2]["epoch"]
        child = pm._process_registry.get_process_by_name("station")
        child.kill()
        child.join(5)
        assert not child.is_alive()
        assert _wait_until(lambda: bool(store.get(_LAYOUT + ".outcome_fault", "")), 3)
        assert pm.restart_process("station")
        assert _wait_until(lambda: _windows(store)[2].get("epoch") not in (None, before), 10), _windows(store)
        assert _commands(pm, 1) == [admit]
        assert not _windows(store)[0]["ready_for_jobs"]
        assert store.get(_LAYOUT + ".slots_filled") == 0 and not store.get(_LAYOUT + ".done")
        assert not (tmp_path / "done.1").exists()


def test_pm_loss_of_executor_blocks_layout(tmp_path, monkeypatch):
    with _line(tmp_path, monkeypatch) as (pm, store):
        _start(pm, store)
        child = pm._process_registry.get_process_by_name("station")
        child.kill()
        child.join(5)
        assert not child.is_alive()
        assert _wait_until(lambda: not _windows(store)[0]["enabled"], 2), _windows(store)
        assert not _windows(store)[0]["ready_for_jobs"]
        assert _wait_until(lambda: bool(store.get(_LAYOUT + ".outcome_fault", "")), 2), _windows(store)
        assert not (tmp_path / "sent.1").exists()


@pytest.mark.parametrize(
    "lost", [("station",), ("sorting",), ("sorting", "station")], ids=["devices", "layout", "both"]
)
def test_restart_either_side_without_double_occupancy(tmp_path, monkeypatch, lost):
    """После захвата исход неизвестен. Перезапуск не должен разрешать ни повтор, ни новую выдачу."""
    with _line(tmp_path, monkeypatch) as (pm, store):
        old_token = _start(pm, store)
        old_owner = _windows(store)[0]["owner"]
        old_epoch = _windows(store)[2]["epoch"]
        _feed_disc(pm, "М", 1)
        assert _wait_until(lambda: (tmp_path / "sent.1").exists(), 4)
        (admit,) = _commands(pm, 1)
        assert admit["event"] == "admit"
        assert store.get(_LAYOUT + ".cells") == "r.."
        issued = (tmp_path / "issued.txt").read_bytes()
        assert len(issued.splitlines()) == 1
        for name in lost:
            child = pm._process_registry.get_process_by_name(name)
            child.kill()
            child.join(5)
            assert not child.is_alive()
        if "station" not in lost:
            assert _wait_until(lambda: not _windows(store)[2]["accepting"], 2), _windows(store)
        if "sorting" not in lost:
            assert _wait_until(lambda: store.get(_LAYOUT + ".cells") == "!..", 3), store.get(_LAYOUT)
        for name in reversed(lost):
            assert pm.restart_process(name)
        if "sorting" in lost:
            assert _wait_until(lambda: _windows(store)[0].get("owner") not in (None, old_owner), 12)
        if "station" in lost:
            assert _wait_until(lambda: _windows(store)[2].get("epoch") not in (None, old_epoch), 12)
        assert _wait_until(lambda: store.get(_LAYOUT + ".recovery_required"), 5), store.get(_LAYOUT)
        assert _wait_until(lambda: not _windows(store)[2]["accepting"], 3)
        current = store.get(_LAYOUT)
        assert current["hold_reason"] and not current["done"] and current["slots_filled"] == 0
        assert not current["owner"][0]["ready_for_jobs"]
        if "sorting" not in lost:
            assert current["cells"] == "!.." and current["fault_job_id"] == admit["job_id"]
        else:
            assert _windows(store)[0]["run_token"] != old_token
        _feed_disc(pm, "М", 2)
        assert not pm._cmd_system_run_start()["success"]
        assert (tmp_path / "issued.txt").read_bytes() == issued
        assert not (tmp_path / "done.1").exists()
        if "station" in lost:
            assert _commands(pm, 1) == [admit]
        # Задержавшаяся команда прежнего владельца с его действительным в прошлом
        # токеном и следующим номером. Обычная защита от дубля здесь не поможет.
        stale = dict(
            device_id="rv2",
            job_id=f"{old_owner}-2",
            run_token=old_token,
            char="И",
            slot=1,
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
                sender=pm.name,
                targets=["station"],
                data=stale,
            ),
            timeout=3,
        )
        result = reply["result"]
        if "station" not in lost and result.get("error") == "preempted":
            # Пережившая сбой станция может ещё закрывать очередь в ходе аварийной паузы.
            # Тогда команда отклоняется исполнителем очереди до вызова драйвера.
            assert result == {"success": False, "error": "preempted"}
        else:
            assert result.get("stage") == "refused" and result.get("reason_code") == "operation.not_admitted", reply
        assert (tmp_path / "issued.txt").read_bytes() == issued
        assert store.get(_LAYOUT + ".recovery_required")
