"""Purpose: Проверка локальной смены допуска при непрерывной публикации двух окон."""

import os
import threading
import time
from types import SimpleNamespace

import pytest

from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow
from Plugins.hub.device_hub.operation_publisher import OperationPublisher
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _Rig, _wait
from Services.device_hub.operation_gate import OperationGate
from Services.device_hub.tests.test_operation_handoff_blind import _install_robot_client, routes  # noqa: F401
from Services.device_hub.tests.test_robot_driver_v2 import driver_scope  # noqa: F401

from .test_state_progress import _disc, _feed, _make

__all__ = []


class _Line:
    """Реальные участники линии и курсоры. Исполнение задаёт стенд без оборудования."""

    def __init__(self, subject="a"):
        route = {"subject": subject, "execution": "execution", "owner": "owner", "transfer": "transfer"}
        self.layout, _, self.state = _make("МИР", {"device_id": subject, "operation_route": route}, start=False)
        self.progress = self.layout._progress
        self.rig = _Rig(device_id=subject)
        self.io = self.rig.plugin
        self.io._route = route
        self.gate = OperationGate()
        self.window = EventWindow()
        self.publisher_paused = False
        self.layout.pause(self.layout._ctx)
        self.io.pause(self.rig.ctx)
        self.pulse(paused=True)
        self.layout.resume(self.layout._ctx)
        self.io.resume(self.rig.ctx)
        self.pulse()
        self.pulse()
        assert self.progress.ready(time.time())
        self.old = dict(owner=self.progress.owner, arm=self.progress.arm, run_token=self.progress.token)

    def pulse(self, *, paused=False, active=False, transfer=True):
        now = time.time()
        level = self.progress.level(now)
        if self.publisher_paused:
            self.gate.close()
        self.gate.observe(level, now, paused=paused or self.publisher_paused, issuer=True)
        execution = self.window.snapshot(
            now,
            owner=self.gate.owner,
            arm=self.gate.arm,
            run_token=self.gate.token,
            accepting=self.gate.valid(now),
            active=[{}] if active else [],
            **({"migration_id": "m", "migration_phase": "paused"} if self.publisher_paused else {}),
        )
        self.layout.receive_outcomes("execution", execution)
        if transfer:
            with self.io._deque_lock:
                self.io._transfer.observe(level, execution, now, self.io._paused)
                snapshot = self.io._transfer.snapshot(now)
            self.layout.receive_outcomes("transfer", snapshot)
        return level[0]

    def outcome(self, key, stage="done", seq=1, op="enqueue_job", **fields):
        self.window.append(
            dict(
                **self.old,
                subject=self.progress.subject,
                op=op,
                job_id=key,
                stage=stage,
                cmd_seq=seq,
                **fields,
            )
        )

    def freeze(self):
        snapshot = self.layout.begin_migration("m")
        assert self.layout.begin_migration("m") == snapshot
        assert self.io.begin_migration(snapshot)
        assert self.io.begin_migration(snapshot)
        assert not self.layout.migration_status("m")["drained"]
        return snapshot

    def empty(self):
        self.pulse()
        assert self.layout.migration_status("m")["drained"]
        assert self.io.pause_migration("m")
        assert not self.layout.pause_migration("m")
        self.pulse()
        assert not self.layout.pause_migration("m")
        self.publisher_paused = True
        self.pulse()
        assert self.io.pause_migration("m")
        assert self.layout.pause_migration("m")
        assert self.layout.pause_migration("m")
        assert not self.layout.resume_migration("m")
        self.pulse(paused=True, transfer=False)
        assert not self.layout.migration_status("m")["paused"]
        self.pulse(paused=True)
        assert self.layout.migration_status("m")["paused"]

    def resume(self):
        assert self.io.resume_migration("m")
        assert self.layout.resume_migration("m")
        self.publisher_paused = False
        arm = self.progress.arm
        assert self.io.resume_migration("m") and self.layout.resume_migration("m")
        assert arm == self.progress.arm

    def rearm(self, revision=""):
        self.resume()
        self.pulse()
        assert not self.layout.commit_migration("m")
        self.pulse()
        assert self.layout.migration_status("m")["ready"]
        assert "robot_job" not in _feed(self.layout, _disc("И", 2))
        assert self.io.commit_migration("m")
        self.pulse()
        assert not self.layout.commit_migration("m")
        assert self.layout.seal_migration("m", revision)
        assert not self.progress.ready(time.time())
        assert "robot_job" not in _feed(self.layout, _disc("И", 2))
        if not revision:
            assert self.layout.commit_migration("m")


def test_release_reader_survives_broken_replies_and_checks_route_identity():
    line = _Line()
    line.freeze()
    line.empty()
    line.rearm("new")
    ctx = line.layout._ctx
    ctx.services._run_event = threading.Event()
    ctx.services._run_event.set()
    valid = dict(
        phase="release",
        change_id="m",
        decision="commit",
        revision="new",
        release_authorized=True,
        owners={"a": line.progress.owner},
        routes={"a": ctx.process_name},
        generations={ctx.process_name: {"pid": os.getpid()}},
        deadline=time.monotonic() + 2,
    )

    def broken(*args, **kwargs):
        raise TimeoutError

    ctx.router_manager = SimpleNamespace(request=broken)
    line.layout._observe_release()
    for fields in (
        dict(routes=None),
        dict(generations={ctx.process_name: None}),
        dict(deadline=None),
        dict(owners={"a": "old"}),
        dict(release_authorized=1),
        dict(revision="old"),
        {},
    ):
        ctx.router_manager.request = lambda *a, **kw: dict(success=True, result=valid | fields)
        line.layout._observe_release()
        assert bool(line.progress.migration) == bool(fields)


def test_next_drain_captures_batch_while_waiting_for_previous_window():
    line = _Line()
    ctx = line.layout._ctx
    ctx.services._run_event = threading.Event()
    ctx.services._run_event.set()
    line.layout._release = ("previous", "revision", line.progress.arm)

    def reserve(msg, **kwargs):
        assert line.freeze()["pending"] == [msg["data"]["items"][0]["key"]]
        return dict(success=True, result=dict(status="closed"))

    ctx.router_manager = SimpleNamespace(request=reserve)
    item = _feed(line.layout, _disc("М", 1))
    assert item["robot_job"]["job_id"] in line.progress.migration.keys
    assert not line.progress.can_forward(time.time(), {"foreign"})
    assert "robot_job" not in _feed(line.layout, _disc("И", 2))
    assert not line.progress.blocked


def test_drain_reserved_job_before_delivery_then_rearm_without_replay():
    line = _Line()
    neighbor = _Line("b")
    item = _feed(line.layout, _disc("М", 1))
    job = item["robot_job"]
    key = job["job_id"]
    pending = line.progress.pending[key]
    deadline = pending.deadline
    before = {name: (cursor.epoch, cursor.rev) for name, cursor in line.progress.cursors.items()}
    snapshot = line.freeze()
    assert snapshot["pending"] == [key]
    assert not line.io.pause_migration("m")
    assert not neighbor.io.begin_migration(snapshot)
    assert not line.io.begin_migration(dict(snapshot, change_id="other"))
    assert not line.layout.begin_migration("other")
    assert not line.layout.pause_migration("other")
    assert not line.layout.commit_migration("m")
    level = line.pulse()
    assert level["enabled"] and not level["ready_for_jobs"]
    assert line.progress.pending[key] is pending and pending.deadline == deadline
    assert "robot_job" not in _feed(line.layout, _disc("И", 2))
    assert "robot_job" in _feed(neighbor.layout, _disc("М", 1))
    assert line.layout.cmd_reset({})["status"] == "error"
    line.rig.process({"robot_job": dict(job, job_id=f"{line.progress.owner}-999")})
    assert not line.io._deque
    sent = []

    def reply(command, data, timeout):
        sent.append(data)
        return {"status": "ok", "stage": "queued", "job_id": data["job_id"]}

    line.rig.hub.request = reply
    line.rig.process(item, item)
    assert len(line.io._deque) == 1
    assert not line.io.pause_migration("m")
    line.rig.start()
    try:
        assert _wait(lambda: line.rig.reg.jobs_forwarded == 1)
        line.pulse()
        assert not line.layout.migration_status("m")["drained"]
        assert line.state.last()["cells"] == "r.."
        line.outcome(key, "sent")
        line.pulse(active=True)
        assert not line.layout.pause_migration("m")
        line.outcome(key)
        line.pulse(active=True)
        assert not line.layout.migration_status("m")["drained"]
        assert line.state.last()["cells"] == "#.."
        line.empty()
        line.rearm()
        assert line.layout.commit_migration("m")
        assert not line.layout.begin_migration("m")
        assert line.progress.arm != line.old["arm"] and line.progress.token != job["run_token"]
        for name, (epoch, rev) in before.items():
            assert line.progress.cursors[name].epoch == epoch
            assert line.progress.cursors[name].rev > rev
        line.outcome(key)
        line.pulse()
        assert not line.progress.blocked
        line.rig.process(item)
        next_item = _feed(line.layout, _disc("И", 2))
        assert next_item["robot_job"]["job_id"] == f"{line.old['owner']}-2"
        line.rig.process(next_item)
        assert _wait(lambda: line.rig.reg.jobs_forwarded == 2)
        assert [x["job_id"] for x in sent] == [key, next_item["robot_job"]["job_id"]]
        line.outcome(key, seq=2)
        line.pulse()
        assert line.progress.blocked
    finally:
        line.rig.finish()


@pytest.mark.parametrize("done_before_freeze", [False, True])
def test_done_before_forwarder_reply_does_not_confirm_idle_sender(done_before_freeze):
    line = _Line()
    item = _feed(line.layout, _disc("М", 1))
    key = item["robot_job"]["job_id"]
    entered, release = threading.Event(), threading.Event()

    def request(command, data, timeout):
        entered.set()
        assert release.wait(2)
        return {"status": "ok", "stage": "queued", "job_id": key}

    line.rig.hub.request = request
    line.rig.process(item)
    line.rig.start()
    try:
        assert entered.wait(1)
        if not done_before_freeze:
            line.freeze()
        line.outcome(key)
        line.pulse()
        assert not line.progress.pending
        if done_before_freeze:
            assert line.freeze()["pending"] == []
        assert not line.io.pause_migration("m")
        assert not line.layout.migration_status("m")["drained"]
        release.set()
        assert _wait(lambda: line.rig.reg.jobs_forwarded == 1)
        line.empty()
        line.rearm()
    finally:
        release.set()
        line.rig.finish()


@pytest.mark.parametrize("during_retry", [False, True], ids=["queued", "busy"])
def test_missing_reservation_blocks_delivery_across_freeze(during_retry):
    line = _Line()
    # Искажённое задание пришло до снимка. Токен ещё действителен, но такого резерва у владельца нет.
    key = f"{line.progress.owner}-997"
    extra = dict(job_id=key, run_token=line.progress.token, x_mm=1, y_mm=2, char="М", slot=0)
    line.rig.process({"robot_return_jobs": [extra]})
    assert len(line.io._deque) == 1
    snapshot = line.layout.begin_migration("m")
    assert snapshot["pending"] == []
    if during_retry:
        # Хаб отказал до принятия. Между попытками отправитель получил границу.
        line.rig.hub.hooks[0] = lambda: line.io.begin_migration(snapshot)
    else:
        line.io.begin_migration(snapshot)
    allowed = int(during_retry)
    line.rig.hub.script[allowed] = {"status": "ok", "stage": "queued", "job_id": key}
    line.rig.start()
    try:
        assert _wait(lambda: line.rig.reg.jobs_dropped + line.rig.reg.jobs_forwarded == 1)
        assert len(line.rig.hub.calls) == allowed
        assert line.rig.reg.jobs_dropped == 1
        assert not line.io.begin_migration(snapshot)
        assert not line.io.pause_migration("m")
        status = line.io._transfer.snapshot(time.time())[0]
        assert status["migration_phase"] == "held" and not status["accepting"]
        assert [(e["job_id"], e["stage"]) for e in status["events"]] == [(key, "dropped")]
    finally:
        line.rig.finish()


def test_return_keeps_its_original_key_and_geometry_across_busy_retry():
    line = _Line()
    initial = _feed(line.layout, _disc("М", 1))
    line.rig.hub.script[0] = {"status": "ok", "stage": "queued", "job_id": initial["robot_job"]["job_id"]}
    line.rig.process(initial)
    line.io._forward_job(line.io._deque.popleft(), line.rig.stop, line.rig.pause, line.io._pause_epoch)
    line.outcome(initial["robot_job"]["job_id"])
    line.pulse()
    item = _feed(line.layout, {"signal_1": True})
    (original,) = item["robot_return_jobs"]
    key = original["job_id"]
    entered, release = threading.Event(), threading.Event()
    attempts = []

    def request(command, data, timeout):
        assert command == "robot_return_job"
        attempts.append(dict(data))
        if len(attempts) == 1:
            entered.set()
            assert release.wait(2)
            return {"status": "error", "error": "executor_busy"}
        return {"status": "ok", "stage": "queued", "job_id": key}

    line.rig.hub.request = request
    line.rig.process(item)
    line.rig.start()
    try:
        assert entered.wait(1)
        assert line.freeze()["pending"] == [key]
        assert not line.io.pause_migration("m")
        release.set()
        assert _wait(lambda: line.rig.reg.jobs_forwarded == 2)
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        assert all(attempts[1][k] == original[k] for k in ("job_id", "run_token", "x_mm", "y_mm", "z_mm"))
        line.pulse()
        assert not line.layout.migration_status("m")["drained"]
        line.outcome(key, op="return_job")
        line.empty()
        assert line.state.last()["cells"] == "..."
        line.rearm()
        line.rig.process(item)
        assert not line.io._deque and len(attempts) == 2
    finally:
        release.set()
        line.rig.finish()


def test_stale_token_cannot_fill_fresh_queue_with_future_number():
    line = _Line()
    line.freeze()
    line.empty()
    line.rearm()
    fresh = _feed(line.layout, _disc("М", 1))
    forged = dict(fresh["robot_job"], run_token=line.old["run_token"])
    line.rig.process({"robot_job": forged})
    assert not line.io._deque
    line.rig.process(fresh)
    assert len(line.io._deque) == 1 and line.io._deque[0]["run_token"] == line.progress.token


@pytest.mark.parametrize("phase", ["draining", "paused", "rearming"])
def test_stop_preempts_route_transition(phase):
    line = _Line()
    line.freeze()
    if phase != "draining":
        line.empty()
    if phase == "rearming":
        line.resume()
        line.pulse()
        line.pulse()
    line.layout.pause(line.layout._ctx)
    line.io.pause(line.rig.ctx)
    line.pulse(paused=True)
    line.layout.resume(line.layout._ctx)
    line.io.resume(line.rig.ctx)
    assert not line.io.resume_migration("m")
    assert not line.layout.resume_migration("m")
    assert not line.io.commit_migration("m")
    assert not line.layout.commit_migration("m")
    assert "robot_job" not in _feed(line.layout, _disc("М", 1))


@pytest.mark.parametrize("fault", ["deadline", "epoch", "stale"])
def test_missing_proof_cannot_release_route(fault):
    line = _Line()
    key = _feed(line.layout, _disc("М", 1))["robot_job"]["job_id"]
    line.freeze()
    if fault == "deadline":
        line.progress.pending[key].deadline = time.monotonic() - 0.1
        line.outcome(key)
        line.pulse()
        assert line.state.last()["cells"] == "!.."
    elif fault == "epoch":
        line.window = EventWindow()
        line.pulse()
    else:
        line.progress.level(time.time() + 0.41)
    assert line.progress.blocked
    assert not line.layout.migration_status("m")["drained"]
    assert not line.layout.commit_migration("m")


def test_sealed_sender_crosses_old_level_and_new_empty_execution_in_one_read():
    line = _Line()
    line.freeze()
    line.pulse()
    assert line.io.pause_migration("m")
    line.publisher_paused = True
    previous = line.pulse()
    assert line.layout.pause_migration("m")
    line.pulse(paused=True, transfer=False)
    now = time.time()
    execution = line.window.snapshot(now, owner=line.progress.owner, arm="", run_token="", accepting=False, active=[])
    line.io._transfer.observe([previous], execution, now, False)
    line.pulse(paused=True)
    assert line.layout.migration_status("m")["paused"]
    line.rearm()


def test_reissue_of_old_token_on_new_arm_is_not_a_new_admission():
    line = _Line()
    line.freeze()
    line.empty()
    line.resume()
    line.gate.token = line.old["run_token"]
    line.pulse()
    line.pulse()
    assert not line.io.commit_migration("m")
    assert not line.layout.migration_status("m")["ready"]
    assert line.progress.blocked


def test_transfer_worker_publishes_all_phases_without_a_new_frame():
    line = _Line()
    store = {}
    lock = threading.Lock()
    publisher_paused = threading.Event()

    def get_many(paths, *, timeout):
        with lock:
            return {path: store[path] for path in paths if path in store}

    def put(path, snapshot):
        with lock:
            store[path] = snapshot
            if path == "transfer":
                # Подписка на локальный transfer будит читателя раньше резервного опроса.
                line.layout._wake.set()
            if path == "owner":
                now = time.time()
                paused = publisher_paused.is_set()
                if paused:
                    line.gate.close()
                line.gate.observe(snapshot, now, paused=paused or not snapshot[0]["arm"], issuer=True)
                store["execution"] = line.window.snapshot(
                    now,
                    owner=line.gate.owner,
                    arm=line.gate.arm,
                    run_token=line.gate.token,
                    accepting=line.gate.valid(now),
                    active=[],
                    **({"migration_id": "m", "migration_phase": "paused"} if paused else {}),
                )

    put("owner", line.progress.level(time.time()))
    line.layout._state_proxy.get_many = line.rig.services.state_proxy.get_many = get_many
    line.layout._state_proxy.set = line.rig.services.state_proxy.set = put
    line.io._owner_path = "owner"
    stop = threading.Event()
    paths = {"execution": "execution", "transfer": "transfer"}
    workers = [
        threading.Thread(target=line.io._transfer_loop, args=(stop, threading.Event())),
        threading.Thread(target=line.layout._read_results, args=(stop, paths, "owner")),
    ]
    for worker in workers:
        worker.start()
    try:
        assert line.io.begin_migration(line.layout.begin_migration("m"))
        assert _wait(lambda: line.layout.migration_status("m")["drained"])
        assert line.io.pause_migration("m")
        publisher_paused.set()
        assert _wait(lambda: line.layout.pause_migration("m")), (
            line.progress.fault,
            line.progress.headers,
            line.layout.migration_status("m"),
            line.io._gate,
        )
        assert _wait(lambda: line.layout.migration_status("m")["paused"])
        assert _wait(lambda: line.io.resume_migration("m"))
        assert line.layout.resume_migration("m")
        publisher_paused.clear()
        assert _wait(lambda: line.layout.migration_status("m")["ready"]), (
            line.progress.fault,
            line.progress.headers,
            line.layout.migration_status("m"),
            line.io._gate,
        )
        assert line.io.commit_migration("m")
        assert _wait(lambda: line.layout.seal_migration("m"))
        assert _wait(lambda: line.layout.commit_migration("m"))
        assert line.progress.ready(time.time())
    finally:
        stop.set()
        for worker in workers:
            worker.join(2)
            assert not worker.is_alive()


def test_real_publisher_switches_v2_between_two_keys(routes):  # noqa: F811
    raw = dict(
        id="rv2",
        kind="robot",
        name="rv2",
        protocol="delta_v2",
        params={"on_connect": {"servo": True}, "servo_off_running": "warning"},
        origin="recipe:picker",
    )
    first = _install_robot_client(routes)
    routes.upsert(raw)
    assert routes.connect("rv2")
    old = routes.get_driver("rv2")
    old.desired_connected = True
    store = {}
    proxy = SimpleNamespace(get=lambda path, default=None, **kw: store.get(path, default), set=store.__setitem__)
    route = dict(subject="rv2", owner="owner", execution="execution", transfer="transfer")
    publisher = OperationPublisher(route, routes, SimpleNamespace(state_proxy=proxy))
    layout, _, state = _make("МИР", {"device_id": "rv2", "operation_route": route}, start=False)
    progress = layout._progress
    rig = _Rig(device_id="rv2")
    io = rig.plugin
    io._route = route

    def request(command, data, timeout):
        assert command == "robot_enqueue_job"
        return routes.call("rv2", "enqueue_job", {k: v for k, v in data.items() if k != "device_id"})

    def pulse():
        store["owner"] = progress.level(time.time())
        publisher.publish_once()
        layout.receive_outcomes("execution", store["execution"])
        io._transfer.observe(store["owner"], store["execution"], time.time(), io._paused)
        layout.receive_outcomes("transfer", io._transfer.snapshot(time.time()))
        assert not progress.blocked, (progress.fault, progress.headers)

    rig.hub.request = request
    layout.pause(layout._ctx)
    io.pause(rig.ctx)
    publisher.stop()
    pulse()
    layout.resume(layout._ctx)
    io.resume(rig.ctx)
    publisher.resume()
    pulse()
    pulse()
    assert progress.ready(time.time())
    old_arm, old_token = progress.arm, progress.token
    item = _feed(layout, _disc("М", 1))
    assert io.begin_migration(layout.begin_migration("m"))
    rig.process(item)
    io._forward_job(io._deque.popleft(), rig.stop, rig.pause, io._pause_epoch)
    pulse()
    assert not layout.migration_status("m")["drained"]
    old.tick(None)
    pulse()
    assert len(first.cvt) == 1 and state.last()["cells"] == "#.."
    assert layout.migration_status("m")["drained"]
    before = layout.migration_status("m")["cursors"]
    assert io.pause_migration("m")
    pulse()
    assert not layout.pause_migration("m")
    handoff = routes.begin_handoff("rv2")
    assert routes.handoff_ready(handoff)
    assert publisher.pause_migration("m")
    pulse()
    assert layout.pause_migration("m")
    pulse()
    assert layout.migration_status("m")["paused"]
    old.desired_connected = False
    routes.disconnect("rv2")
    pulse()
    second = _install_robot_client(routes)
    new = routes.replace_driver(handoff, dict(raw, params=dict(raw["params"], servo_off_running="stop")))
    assert publisher.rebind(handoff, new)
    assert new.connect()
    new.desired_connected = True
    routes.finish_handoff(handoff)
    pulse()
    assert layout.migration_status("m")["paused"]
    assert "robot_job" not in _feed(layout, _disc("И", 2))
    assert io.resume_migration("m")
    pulse()
    assert layout.resume_migration("m")
    pulse()
    assert publisher.resume_migration("m")
    pulse()
    pulse()
    assert layout.migration_status("m")["ready"]
    assert progress.arm != old_arm and progress.token != old_token
    assert "robot_job" not in _feed(layout, _disc("И", 2))
    assert io.commit_migration("m")
    pulse()
    assert layout.seal_migration("m")
    assert layout.commit_migration("m")
    rig.process(item)
    assert not io._deque
    next_item = _feed(layout, _disc("И", 2))
    assert next_item["robot_job"]["job_id"] == f"{progress.owner}-2"
    rig.process(next_item)
    assert io.commit_migration("m") and layout.commit_migration("m")
    io._forward_job(io._deque.popleft(), rig.stop, rig.pause, io._pause_epoch)
    old.tick(None)
    new.tick(None)
    pulse()
    assert len(first.cvt) == len(second.cvt) == 1 and state.last()["cells"] == "##."
    for role, cursor in progress.cursors.items():
        assert cursor.epoch == before[role]["epoch"] and cursor.rev > before[role]["rev"]
