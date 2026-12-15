"""Purpose: Второй вид, собственный ключ и путь, независимые читатели. Без оборудования."""

__all__ = []

import threading
import time
from types import SimpleNamespace

import pytest

from multiprocess_framework.modules.state_store_module.core.event_window import WindowCursor
from multiprocess_framework.modules.state_store_module.core.freshness import stamp
from Plugins.hub.device_hub.operation_publisher import OperationPublisher
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.spi import OpSpec

from .conftest import make_ctx
from .test_async_outcomes import _Hub, _Sorter


def _level(arm="", token="", *, rev=1, ts=None):
    return [
        dict(
            owner="feed",
            arm=arm,
            run_token=token,
            enabled=bool(token),
            rev=rev,
            _fresh=stamp(rev, time.time() if ts is None else ts, "feed", 0.2),
        )
    ]


def _rig():
    route = _Hub.device_kinds[-1].operation_route(
        "sort_a", "local", sender="feeder", owner="feeder.owner", transfer="feeder.results"
    )
    driver = _Sorter(DeviceEntry(id="sort_a", name="A", kind="sorter"))
    driver.connect()
    state = {}

    def read(path, default, *, refresh, timeout):
        assert refresh and 0 < timeout <= 0.1
        return state.get(path, default)

    ctx = SimpleNamespace(state_proxy=SimpleNamespace(get=read, set=state.__setitem__))
    manager = SimpleNamespace(get_driver={"sort_a": driver}.get)
    return OperationPublisher(route, manager, ctx), driver, state


def _running():
    writer, driver, state = _rig()
    writer.stop()
    state["feeder.owner"] = _level()
    writer.publish_once()
    writer.resume()
    state["feeder.owner"] = _level("a1", rev=2)
    writer.publish_once()
    token = state["sorting.sort_a.outcomes"][0]["run_token"]
    state["feeder.owner"] = _level("a1", token, rev=3)
    writer.publish_once()
    assert state["sorting.sort_a.outcomes"][0]["accepting"]
    return writer, driver, state, token


@pytest.mark.parametrize("failure", ["skip", "missing", "active", "replacement", "disconnected"])
def test_required_participant_must_confirm_pause(failure):
    writer, driver, state, token = _running()
    hub = _Hub()
    hub._operation_publishers = {"sort_a": writer}
    hub._manager = writer._manager
    results = {"sort_a": {"status": "ok", "op": "stop"}}
    hub._manager.pause_all = lambda deadline: results
    if failure == "skip":
        results["sort_a"] = dict(status="skipped", reason="not_connected")
    elif failure == "missing":
        results.clear()
    elif failure == "active":
        assert driver.call("bin", dict(ticket="one", bin=2, run_token=token))["stage"] == "queued"
    elif failure == "replacement":
        other = _rig()[1]
        hub._manager.get_driver = lambda _: other
    else:
        driver.disconnect()
    ctx = SimpleNamespace(log_warning=lambda _: None)
    with pytest.raises(RuntimeError):
        hub.pause(ctx)
    assert not driver.operation_snapshot(0)[0]["accepting"]
    state["feeder.owner"] = _level(rev=4)
    writer.publish_once()
    writer.resume()
    state["feeder.owner"] = _level("a2", rev=5)
    writer.publish_once()
    assert not state["sorting.sort_a.outcomes"][0]["run_token"]


def test_replaced_during_snapshot_never_publishes_stale_admission(monkeypatch):
    writer, driver, state, token = _running()
    snapshot = driver.operation_snapshot
    other = _rig()[1]
    del state["sorting.sort_a.outcomes"]

    def replace(now):
        value = snapshot(now)
        writer._manager.get_driver = lambda _: other
        return value

    monkeypatch.setattr(driver, "operation_snapshot", replace)
    writer.publish_once()
    assert "sorting.sort_a.outcomes" not in state
    assert driver.call("bin", dict(ticket="old", bin=1, run_token=token))["stage"] == "refused"


@pytest.mark.parametrize("lose_both", [False, True])
def test_owner_retry_never_renews_from_a_missing_answer(lose_both):
    writer, driver, state, token = _running()
    until = writer._until
    attempts = []

    def read(path, default, *, refresh, timeout):
        attempts.append(timeout)
        if lose_both or len(attempts) == 1:
            return default
        return _level("a1", token, rev=4)

    writer._ctx.state_proxy.get = read
    writer.publish_once()
    assert len(attempts) == 2 and all(0 < t <= 0.08 for t in attempts)
    assert writer._gate.rev == (3 if lose_both else 4)
    if lose_both:
        assert writer._until == until
    writer.stop()
    writer.publish_once()
    assert len(attempts) == 3 and not driver.operation_snapshot(0)[0]["accepting"]


def test_concurrent_start_spreads_readers_and_never_skips_an_overdue_tick(monkeypatch):
    from Plugins.hub.device_hub import operation_publisher

    kind = _Hub.device_kinds[-1]
    routes = [
        kind.operation_route(name, "local", sender=name, owner=f"{name}.owner", transfer=f"{name}.transfer")
        for name in ("left", "right")
    ]
    waits = []
    stop = threading.Event()

    def wait(delay):
        waits.append(delay)
        stop.set()

    def run(elapsed):
        writers = OperationPublisher.for_routes(routes, None, None)
        for writer in writers.values():
            stop.clear()
            ticks = iter([0.01, 0.01 + elapsed])
            monkeypatch.setattr(operation_publisher, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
            writer._wake.wait = wait
            writer.publish_once = lambda: None
            writer.run(stop, threading.Event())

    run(0.01)
    period = OperationPublisher.PERIOD
    assert 0 < period <= 0.2
    assert waits == pytest.approx([period - 0.02, period / 2 - 0.02])
    run(0.2)
    assert waits[-2:] == [0, 0]


@pytest.mark.parametrize("published_at", [0.31, 0.35, None])
def test_owner_read_schedule_respects_active_deadline(monkeypatch, published_at):
    from Plugins.hub.device_hub import operation_publisher

    writer, _, state, token = _running()
    initial = state["feeder.owner"]
    wall_origin = initial[0]["_fresh"]["src_ts"]
    deadline = writer._until
    monotonic_origin = deadline - 0.4
    elapsed = 0.273
    writer._phase = 0.106
    stop = threading.Event()
    seen = []

    def wait(delay):
        nonlocal elapsed
        accepting = state["sorting.sort_a.outcomes"][0]["accepting"]
        seen.append((elapsed, accepting))
        elapsed += delay
        if writer._gate.rev == 4 or not accepting or len(seen) == 5:
            stop.set()

    def read(path, default, *, refresh, timeout):
        if published_at is None or elapsed < published_at:
            return initial
        return _level("a1", token, rev=4, ts=wall_origin + published_at)

    monkeypatch.setattr(
        operation_publisher,
        "time",
        SimpleNamespace(
            perf_counter=lambda: elapsed,
            monotonic=lambda: monotonic_origin + elapsed,
            time=lambda: wall_origin + elapsed,
        ),
    )
    monkeypatch.setattr(writer._ctx.state_proxy, "get", read)
    monkeypatch.setattr(writer._wake, "wait", wait)
    writer.run(stop, threading.Event())
    assert 0.273 < seen[1][0] < 0.4, seen
    if published_at is None:
        assert seen[-1][0] >= 0.4 and not seen[-1][1] and writer._until == deadline, seen
    else:
        assert published_at <= seen[-1][0] < 0.4 and all(accepting for _, accepting in seen), seen
        assert writer._gate.rev == 4


def test_shutdown_while_reading_owner_discards_late_snapshot():
    writer, driver, state, token = _running()
    path = "sorting.sort_a.outcomes"
    del state[path]

    def delayed(*args, **kwargs):
        writer.stop(permanent=True)
        return _level("a1", token, rev=4)

    writer._ctx.state_proxy.get = delayed
    writer.publish_once()
    assert path not in state
    assert not driver.operation_snapshot(0)[0]["accepting"]


def test_publisher_revokes_before_reporting_health():
    writer, driver, state, token = _running()
    errors = []

    def fail(*args):
        raise RuntimeError("store down")

    def report(exc, **fields):
        assert not driver.operation_snapshot(0)[0]["accepting"]
        errors.append((str(exc), fields))

    writer._ctx.state_proxy.set = fail
    writer._ctx.health = SimpleNamespace(report_error=report)
    writer.run(threading.Event(), threading.Event())
    assert errors == [("store down", dict(context="device_hub.operation_publisher", device_id="sort_a"))]


def test_sorter_handshake_freshness_and_two_readers():
    writer, driver, state = _rig()
    path = "sorting.sort_a.outcomes"
    owner = "feeder.owner"
    state[owner] = _level("old", "retained")
    writer.publish_once()
    assert path not in state
    writer.stop()
    state[owner] = _level(rev=2)
    writer.publish_once()
    assert not state[path][0]["accepting"]
    epoch = state[path][0]["epoch"]
    writer.resume()
    writer.publish_once()  # уровень паузы ещё в пути
    state[owner] = _level("run1", rev=3)
    writer.publish_once()
    token = state[path][0]["run_token"]
    assert token and not state[path][0]["accepting"]
    args = dict(ticket="t-8", bin=2, run_token=token)
    assert driver.call("bin", args)["stage"] == "refused"
    state[owner] = _level("run1", token, rev=4)
    writer.publish_once()
    assert state[path][0]["accepting"]
    assert driver.call("bin", args)["stage"] == "queued"
    writer.publish_once()
    readers = WindowCursor(), WindowCursor()
    first, gap = readers[0].read(state[path], time.time(), epoch)
    assert not gap and [e["stage"] for e in first] == ["queued"]
    driver.complete()
    writer.publish_once()
    for reader, expected in zip(readers, (["sent", "done"], ["queued", "sent", "done"]), strict=True):
        events, gap = reader.read(state[path], time.time(), epoch)
        assert not gap and [e["stage"] for e in events] == expected
        assert all(e["ticket"] == "t-8" and "job_id" not in e for e in events)
    state[owner] = _level("run1", token, rev=5, ts=time.time() - 0.5)
    writer.publish_once()
    state[owner] = _level("run1", token, rev=6)
    writer.publish_once()
    assert not state[path][0]["accepting"]
    assert driver.call("bin", dict(args, ticket="t-9"))["stage"] == "refused"
    writer.stop()
    assert writer.confirm_pause({"status": "ok"}, time.monotonic() + 1)
    state[owner] = _level(rev=7)
    writer.publish_once()
    writer.resume()
    state[owner] = _level("run2", rev=8)
    writer.publish_once()
    new_token = state[path][0]["run_token"]
    assert new_token and new_token != token
    state[owner] = _level("run2", new_token, rev=9)
    writer.publish_once()
    assert state[path][0]["accepting"]
    assert driver.call("bin", args)["stage"] == "refused"
    writer.stop(permanent=True)
    assert driver.call("bin", dict(args, run_token=new_token))["stage"] == "refused"


@pytest.mark.parametrize("overlap", ["left.owner", "left.owner.new", "left", "sorting.left.outcomes.changes"])
def test_hub_rejects_overlapping_paths_before_start(tmp_path, overlap):
    kind = _Hub.device_kinds[-1]
    routes = [
        kind.operation_route(name, "local", sender=name, owner=f"{name}.owner", transfer=f"{name}.transfer")
        for name in ("left", "right")
    ]
    routes[1]["transfer"] = overlap
    ctx = make_ctx({"operation_routes": routes}, tmp_registry=tmp_path / "devices.yaml")
    hub = _Hub()
    try:
        with pytest.raises(ValueError, match="писатель|пересечение"):
            hub.configure(ctx)
    finally:
        hub.shutdown(ctx)


def test_driver_cannot_publish_into_owner_subtree():
    kind = _Hub.device_kinds[-1]
    with pytest.raises(ValueError, match="пересечение"):
        kind.operation_route("left", "local", sender="feed", owner="sorting.left", transfer="feed.transfers")


def test_slow_first_publisher_does_not_expire_second(tmp_path):
    subjects = ("left", "right")
    routes = [
        _Hub.device_kinds[-1].operation_route(
            name, "local", sender=name, owner=f"{name}.owner", transfer=f"{name}.transfer"
        )
        for name in subjects
    ]
    hub = _Hub()
    ctx = make_ctx({"operation_routes": routes}, tmp_registry=tmp_path / "devices.yaml")
    hub.configure(ctx)
    hub.start(ctx)
    for name in subjects:
        hub._manager.upsert({"kind": "sorter", "id": name, "name": name})
        assert hub._manager.connect(name)
    hub.pause(ctx)
    revisions = dict.fromkeys(subjects, 0)
    snapshots = {}
    run, hold, entered, release, stop = (threading.Event() for _ in range(5))
    condition = threading.Condition()

    def read(path, default, *, refresh, timeout):
        name = path.split(".")[0]
        if name == "left" and hold.is_set():
            entered.set()
            release.wait(4)
        revisions[name] += 1
        token = snapshots.get(name, {}).get("run_token", "")
        return _level("arm" if run.is_set() else "", token, rev=revisions[name])

    def write(path, value):
        if path.startswith("sorting."):
            with condition:
                snapshots[path.split(".")[1]] = value[0]
                condition.notify_all()

    ctx.state_proxy.get.side_effect = read
    ctx.state_proxy.set.side_effect = write
    threads = []
    try:
        for name in subjects:
            worker = ctx.worker_manager.workers[f"operation_results_{name}"]
            assert worker["auto_start"]
            thread = threading.Thread(target=worker["fn"], args=(stop, threading.Event()))
            thread.start()
            threads.append(thread)
        with condition:
            assert condition.wait_for(lambda: len(snapshots) == 2, 2)
        hub.resume(ctx)
        run.set()
        with condition:
            assert condition.wait_for(lambda: all(s["accepting"] for s in snapshots.values()), 2)
        hold.set()
        assert entered.wait(1)
        after = time.time() + 0.6
        with condition:
            assert condition.wait_for(lambda: snapshots["right"]["_fresh"]["src_ts"] >= after, 2)
        assert not release.is_set()
        assert snapshots["right"]["accepting"]
        for name, stage in (("left", "refused"), ("right", "queued")):
            args = dict(ticket="one", bin=2, run_token=snapshots[name]["run_token"])
            assert hub._manager.call(name, "bin", args)["stage"] == stage
    finally:
        stop.set()
        release.set()
        for thread in threads:
            thread.join(2)
            assert not thread.is_alive()


@pytest.mark.parametrize(
    "key",
    [
        "subject",
        "owner",
        "status",
        "op",
        "seq",
        "stage",
        "arm",
        "reason_code",
        "reason",
        "message",
        "cmd_seq",
        "run_token",
        "device_id",
        "duplicate",
        "correlation_id",
        "journal_seq",
        "position",
    ],
)
def test_reserved_key_rejected_at_declaration(key):
    with pytest.raises(ValueError, match="invalid asynchronous operation"):
        OpSpec("bin", result_key=key, output="sort.{device_id}.outcomes")


def test_owner_cannot_repeat_unconfirmed_stop():
    writer, driver, state, _ = _running()
    writer.stop()
    assert not writer.confirm_pause(None, time.monotonic() + 1)
    calls = []
    writer.reconfirm_stop = lambda: calls.append(1)
    state["feeder.owner"] = _level(rev=4)
    state["feeder.owner"][0]["recovery_binding"] = "restart"
    writer.publish_once()
    assert not calls


@pytest.mark.parametrize("case", ["missing_execution", "driver_starting"])
def test_empty_windows_require_usable_pause_before_start(case):
    from Plugins.io.robot_io.transfer import TransferWindow
    from Plugins.processing.word_layout.outcomes import JobProgress
    from Services.device_hub.operation_gate import OperationGate

    writer, driver, state = _rig()
    p = JobProgress("sort_a", {})
    p.pause()
    writer.stop()
    io = TransferWindow("sort_a", OperationGate())
    if case == "driver_starting":
        driver.disconnect()

    def pulse(drop=False):
        level = state["feeder.owner"] = p.level(time.time())
        writer.publish_once()
        execution = state["sorting.sort_a.outcomes"]
        io.observe(level, None if drop else execution, time.time(), paused=p.paused)
        p.receive("execution", execution, None, time.time())
        p.receive("transfer", io.snapshot(time.time()), None, time.time())

    pulse(case == "missing_execution")
    if case == "driver_starting":
        assert driver.connect()
    assert not p.can_start(time.time())
    pulse()
    assert p.can_start(time.time())
    # При разных порядках локальных хуков не потерять уже подтверждённую паузу.
    writer.resume()
    pulse()
    p.resume(time.time())
    pulse(True)
    for _ in range(4):
        pulse()
    assert p.ready(time.time())
