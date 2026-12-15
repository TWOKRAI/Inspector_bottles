"""Run explicitly with pytest -s, using a separate StateStore process and no hardware."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import math
import multiprocessing
import os
import platform
import sys
import threading
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psutil
import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.registry import PluginRegistry
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.process_module.threads import system_threads
from multiprocess_framework.modules.router_module.channels import queue_channel
from multiprocess_framework.modules.router_module.core import router_manager
from multiprocess_framework.modules.state_store_module import interfaces
from multiprocess_framework.modules.state_store_module.manager.state_store_manager import StateStoreManager
from multiprocess_framework.modules.state_store_module.proxy import state_proxy
from multiprocess_framework.modules.state_store_module.tests.test_integration_u1_delivery import _RealQueueRegistry
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import (
    _start_receive_loop,
    _wait_until,
)
from Plugins.hub.device_hub import operation_publisher
from Plugins.hub.device_hub.tests.test_async_outcomes import _Hub, _Sorter
from Plugins.io.robot_io import plugin as robot_io
from Plugins.processing.word_layout import outcomes as layout_outcomes
from Plugins.processing.word_layout import plugin as word_layout
from Services.device_hub.registry.entry import DeviceEntry

from .test_job_outcome_slice import _router

__all__ = []

_ROOT = Path(__file__).resolve().parents[4]
_READ_COMMANDS = {"state.get", "state.get_subtree"}
_PUBLISHERS = {"layout": "owner", "sender": "transfer", "hub": "execution"}
_PROCESS = {"ProcessManager", "layout", "devices"}
_MODULES = (interfaces, state_proxy, operation_publisher, robot_io, layout_outcomes, word_layout)


def _source_hashes(modules, root):
    files = [Path(module.__file__).resolve().relative_to(_ROOT) for module in modules]
    return {
        path.as_posix(): hashlib.sha256((root / path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for path in files
    }


def _modules():
    """Load the pre-change sources from an overlay without restoring the working tree."""
    baseline = os.environ.get("OPERATION_IPC_BASELINE")
    files = [Path(module.__file__).resolve().relative_to(_ROOT) for module in _MODULES]
    root = Path(baseline) if baseline else _ROOT
    hashes = _source_hashes(_MODULES, root)
    if not baseline:
        return (
            word_layout.WordLayoutPlugin,
            robot_io.RobotIoPlugin,
            operation_publisher.OperationPublisher,
            state_proxy.StateProxy,
            hashes,
        )

    old = {}
    with patch.dict(sys.modules), patch.dict(PluginRegistry._plugins):
        PluginRegistry._plugins.pop("robot_io")
        PluginRegistry._plugins.pop("word_layout")
        for module, path in zip(_MODULES, files, strict=True):
            spec = importlib.util.spec_from_file_location(module.__name__, root / path)
            previous = importlib.util.module_from_spec(spec)
            sys.modules[module.__name__] = previous
            spec.loader.exec_module(previous)
            old[module.__name__] = previous
    return (
        old[word_layout.__name__].WordLayoutPlugin,
        old[robot_io.__name__].RobotIoPlugin,
        old[operation_publisher.__name__].OperationPublisher,
        old[state_proxy.__name__].StateProxy,
        hashes,
    )


class _QueueRegistry(_RealQueueRegistry):
    def __init__(self, queues, on_send=None):
        super().__init__()
        self._queues.update(queues)
        self.on_send = on_send

    def send_to_queue(self, process, qtype, msg):
        sent = super().send_to_queue(process, qtype, msg)
        if sent and self.on_send is not None and process == "ProcessManager" and qtype == "system":
            self.on_send(msg)
        return sent


def _start_receiver(router, stop, receiver, report_error):
    if receiver == "legacy":
        return _start_receive_loop(router, stop)
    if hasattr(router, "wait_for_input"):
        assert router.wait_for_input(0, channel_types=["system", "state"]) is not None
    message_processor = system_threads.SystemThreads(SimpleNamespace(router_manager=router, _log_error=report_error))
    thread = threading.Thread(
        name=f"message_processor:{router.manager_name}",
        target=message_processor._message_processing_loop,
        args=(stop, threading.Event()),
        daemon=True,
    )
    thread.start()
    return thread


def _serve(queues, ready, stop, subscriptions, receiver, timing_file):
    manager = CommandManager("pm")
    manager.initialize()
    router = _router("ProcessManager", _QueueRegistry(queues), manager)
    server = StateStoreManager(router=router, auto_register_ipc=False)
    server.initialize()
    handler_times = {}
    if timing_file is not None:
        handler = server.handle_state_get_subtree

        def timed_subtree(data):
            entered = time.perf_counter()
            result = handler(data)
            exited = time.perf_counter()
            if request_id := server._extract_data(data).get("correlation_id"):
                handler_times[request_id] = (entered, exited)
            return result

        server.handle_state_get_subtree = timed_subtree
    server.register_commands(manager)
    manager.register_command("probe.drain", lambda _: {"subscriptions": server.subscription_manager.subscription_count})
    errors = []
    try:
        pump = _start_receiver(router, stop, receiver, errors.append)
        ready.set()
        stop.wait()
        pump.join(2)
        subscriptions.value = server.subscription_manager.subscription_count
        if timing_file is not None:
            assert not pump.is_alive()
            timing_file.write_text(json.dumps(handler_times), encoding="utf-8")
        assert not errors, errors
    finally:
        server.shutdown()
        router.shutdown()
        manager.shutdown()


@contextmanager
def _ipc(proxy_class, probe, receiver, timing_file):
    ctx = multiprocessing.get_context("spawn")
    queues = {(name, channel): ctx.Queue() for name in sorted(_PROCESS) for channel in ("system", "state")}
    ready, stop_server = ctx.Event(), ctx.Event()
    subscriptions = ctx.Value("i", -1)
    child = ctx.Process(target=_serve, args=(queues, ready, stop_server, subscriptions, receiver, timing_file))
    child.start()
    routers, pumps = [], []
    stop_pumps = threading.Event()
    try:
        assert ready.wait(8), "StateStore did not start"
        registry = _QueueRegistry(queues, probe.enqueued)
        proxies = {}
        for name in ("layout", "devices"):
            router = _router(name, registry)
            proxy = proxy_class(name, router)
            router.register_message_handler("state.changed", proxy.on_state_changed)
            routers.append(router)
            probe.observe_requests(router)
            pumps.append(_start_receiver(router, stop_pumps, receiver, probe.error))
            proxies[name] = proxy
        yield proxies, psutil.Process(child.pid)
    finally:
        # A child with a pending Queue feeder must be able to flush its replies before exit.
        drained = False
        if routers and child.is_alive():
            reply = routers[0].request(
                dict(type="command", command="probe.drain", targets=["ProcessManager"], sender="layout", data={}),
                timeout=12,
            )
            drained = (reply.get("result") or {}).get("subscriptions") is not None
            if not drained:
                probe.error(reply.get("error", "queue drain failed"), worker="teardown")
        stop_server.set()
        child.join(8)
        if child.is_alive():
            child.terminate()
            child.join(2)
        stop_pumps.set()
        for pump in pumps:
            pump.join(2)
        if timing_file is not None:
            try:
                if timing_file.is_file():
                    probe.handler_times = json.loads(timing_file.read_text(encoding="utf-8"))
                elif child.exitcode == 0:
                    probe.error("StateStore timings missing", worker="teardown")
            finally:
                timing_file.unlink(missing_ok=True)
        for router in routers:
            router.shutdown()
        for (name, _), queue in queues.items():
            if child.exitcode != 0 or (name == "ProcessManager" and not drained):
                queue.cancel_join_thread()
            queue.close()
            queue.join_thread()
        assert child.exitcode == 0
        assert subscriptions.value == 0, f"{subscriptions.value} StateStore subscriptions leaked"


def _header(value):
    header = value[0] if isinstance(value, list) and value else {}
    if not header:
        return None
    fields = ("owner", "epoch", "rev", "arm", "run_token", "enabled", "accepting", "ready_for_jobs", "closed_reason")
    return {
        **{key: header[key] for key in fields if key in header},
        "source_ts": header["_fresh"]["src_ts"],
        "events": len(header.get("events", ())),
    }


def _values(msg, reply):
    data = msg["data"]
    result = reply.get("result") or {}
    value = result.get("value")
    if msg["command"] == "state.get":
        return {data["path"]: _header(value)}
    found = {}
    for path in data.get("paths", ()):
        leaf = value
        for segment in path.split("."):
            leaf = leaf.get(segment) if isinstance(leaf, dict) else None
        found[path] = _header(leaf)
    return found


def _distribution(samples):
    if not samples:
        return None
    ordered = sorted(samples)
    return {
        "p50": round(1000 * ordered[math.ceil(0.50 * len(ordered)) - 1], 3),
        "p95": round(1000 * ordered[math.ceil(0.95 * len(ordered)) - 1], 3),
        "p99": round(1000 * ordered[math.ceil(0.99 * len(ordered)) - 1], 3),
        "max": round(1000 * ordered[-1], 3),
    }


class _Probe:
    def __init__(self):
        self.started = time.perf_counter()
        self.trace_startup = os.environ.get("OPERATION_IPC_TRACE_STARTUP") == "1"
        self.timing = os.environ.get("OPERATION_IPC_TIMING") == "1"
        self.handler_times = {}
        self.client_arrivals = {}
        self.pending_resolutions = {}
        self.lock = threading.Lock()
        self.latest = {}
        self.events = defaultdict(list)
        self.background_reads = []
        self.problems = []
        self.failure = None
        self.first_fault = None
        self.frozen_execution = set()

    def enqueued(self, msg):
        if msg.get("command") not in _READ_COMMANDS:
            return
        key = self._worker()
        if key:
            self._record(key, "enqueue", command=msg["command"], request_id=msg.get("request_id"))
        else:
            data = msg["data"]
            with self.lock:
                self.background_reads.append(
                    (
                        time.perf_counter(),
                        msg["command"],
                        len(data.get("paths") or [data.get("path")]),
                    )
                )

    @staticmethod
    def _worker():
        result = threading.current_thread().name.split("/", 1)
        return tuple(result) if len(result) == 2 and result[0] in _PUBLISHERS else None

    def _record(self, key, kind, **fields):
        record = dict(at=time.perf_counter(), wall=time.time(), kind=kind, **fields)
        with self.lock:
            self.events[key].append(record)
        return record

    def observe_requests(self, router):
        request = router.request

        def observe(msg, *args, **kwargs):
            command = msg.get("command")
            key = self._worker()
            if key is None or command not in _READ_COMMANDS:
                return request(msg, *args, **kwargs)
            started = time.perf_counter()
            reply = request(msg, *args, **kwargs)
            elapsed = time.perf_counter() - started
            self._record(
                key,
                "read",
                command=command,
                started=started,
                elapsed=elapsed,
                request_id=reply.get("request_id") or reply.get("correlation_id") or msg["data"].get("request_id"),
                error=reply.get("error") or (reply.get("result") or {}).get("error"),
                revision=(reply.get("result") or {}).get("revision"),
                values=_values(msg, reply),
            )
            return reply

        router.request = observe
        if self.timing:
            self.observe_replies(router)

    def observe_replies(self, router):
        receive = router._recv_mw.apply
        resolve = router._resolve_pending

        def receive_response(msg):
            result = receive(msg)
            if result is not None and result.get("type") == "response":
                # The router can bypass _resolve_pending entirely when no slot is waiting.
                self.client_arrivals[router._extract_correlation_id(result)] = time.perf_counter()
            return result

        def resolve_response(request_id, response):
            entered = time.perf_counter()
            accepted = resolve(request_id, response)
            self.pending_resolutions[request_id] = (entered, accepted)
            return accepted

        router._recv_mw.apply = receive_response
        router._resolve_pending = resolve_response

    def error(self, exc, **fields):
        with self.lock:
            self.problems.append(dict(at=time.perf_counter(), error=str(exc), **fields))

    def publish(self, proxy, routes, layouts, senders, hubs):
        paths = {route[role]: (worker, route["subject"]) for route in routes for worker, role in _PUBLISHERS.items()}
        set_value = proxy.set

        def observe(path, value):
            if path not in paths:
                return set_value(path, value)
            worker, subject = paths[path]
            if worker == "hub" and subject in self.frozen_execution:
                return None
            set_value(path, value)
            header = _header(value)
            if worker == "layout":
                progress = layouts[subject]._progress
                header.update(
                    fault=progress.fault, fault_detail=progress.fault_detail, first_unconfirmed=progress._lost_admission
                )
            elif worker == "sender":
                header["gate_blocked"] = senders[subject]._gate.blocked
            elif self.trace_startup:
                header["gate_blocked"] = hubs[subject]._gate.blocked
            event = self._record((worker, subject), "publish", header=header)
            with self.lock:
                key = (worker, subject)
                previous = self.latest.get(key)
                self.latest[key] = event
                if previous and self._accepted(previous) and not self._accepted(event) and self.failure is None:
                    self.failure = dict(worker=worker, subject=subject, at=event["at"], header=header)
                if header.get("fault") and self.first_fault is None:
                    self.first_fault = dict(worker=worker, subject=subject, at=event["at"], header=header)
            return None

        proxy.set = observe

    @staticmethod
    def _accepted(event):
        header = event["header"]
        return header.get("ready_for_jobs", header.get("accepting", False))

    def admitted_count(self, routes):
        with self.lock:
            now = time.time()
            return sum(
                all(
                    (event := self.latest.get((worker, route["subject"])))
                    and self._accepted(event)
                    and 0 <= now - event["header"]["source_ts"] <= 0.4
                    for worker in _PUBLISHERS
                )
                for route in routes
            )

    def revocation(self, subject, start):
        losses = {}
        with self.lock:
            for worker in _PUBLISHERS:
                events = self.events[(worker, subject)]
                previous = None
                for event in events:
                    if event["kind"] != "publish":
                        continue
                    if worker in losses:
                        if self._accepted(event):
                            losses[worker]["readmitted"] = True
                        continue
                    if event["at"] >= start and previous and self._accepted(previous) and not self._accepted(event):
                        losses[worker] = dict(event, from_stimulus_ms=round((event["at"] - start) * 1000, 3))
                    previous = event
        return losses

    def summary(self, start, end):
        result = {}
        with self.lock:
            events = {key: list(events) for key, events in self.events.items()}
        for worker in _PUBLISHERS:
            counts, each_cycle = Counter(), Counter()
            reads, cycles, ages, gaps = [], [], [], []
            revocations = timeouts = missing = delivered = 0
            for key, records in events.items():
                if key[0] != worker:
                    continue
                pending = []
                requests = 0
                first_request = previous = None
                for event in records:
                    at, kind = event["at"], event["kind"]
                    if kind == "enqueue":
                        requests += 1
                        if start <= at < end:
                            counts[event["command"]] += 1
                    if kind == "read":
                        pending.append(event)
                        first_request = event["started"] if first_request is None else first_request
                    if kind != "publish":
                        continue
                    if start <= at < end:
                        delivered += 1
                        if previous is not None:
                            gaps.append(at - previous["at"])
                            if self._accepted(previous) and not self._accepted(event):
                                revocations += 1
                        if pending and first_request >= start:
                            each_cycle[requests] += 1
                            cycles.append(at - first_request)
                            reads.extend(read["elapsed"] for read in pending)
                            for read in pending:
                                timeouts += read["error"] == "timeout"
                                for header in read["values"].values():
                                    if header is None:
                                        missing += 1
                                    else:
                                        ages.append(read["wall"] - header["source_ts"])
                        elif not pending and previous and previous["at"] >= start:
                            each_cycle[requests] += 1
                    previous, first_request, pending, requests = event, None, [], 0
            result[worker] = dict(
                ipc_requests=dict(counts),
                completed_cycles=len(cycles),
                requests_per_cycle=dict(each_cycle),
                read_rtt_ms=_distribution(reads),
                cycle_ms=_distribution(cycles),
                read_source_age_ms=_distribution(ages),
                publication_gap_ms=_distribution(gaps),
                publications=delivered,
                timeouts=timeouts,
                missing_values=missing,
                revocations=revocations,
            )
        return result

    def trace(self, subject, at):
        start = self.started if self.trace_startup else at - 0.6
        with self.lock:
            events = [
                dict(worker=worker, subject=name, **record)
                for (worker, name), records in self.events.items()
                if name == subject
                for record in records
                if start <= record["at"] <= at + 2.5
            ]
        return sorted(events, key=lambda event: event["at"])

    def first_timeout(self, start, end):
        with self.lock:
            return min(
                (
                    dict(worker=worker, subject=subject, **record)
                    for (worker, subject), records in self.events.items()
                    for record in records
                    if record.get("error") == "timeout" and start <= record["started"] and record["at"] < end
                ),
                key=lambda event: event["at"],
                default=None,
            )

    def timing_summary(self, start, end):
        by_worker = {}
        first_late = None
        for worker in ("layout", "sender"):
            spans = defaultdict(list)
            counters = Counter(
                successful=0,
                successful_missing_timing=0,
                successful_inconsistent_clock=0,
                successful_timed=0,
                failed=0,
                timeouts=0,
                timeouts_processed_by_server=0,
                timeouts_without_observed_reply=0,
                timeouts_with_reply_before_return=0,
                timeouts_with_late_reply=0,
            )
            for (role, subject), records in self.events.items():
                if role != worker:
                    continue
                for event in records:
                    if event.get("command") != "state.get_subtree" or event["kind"] != "read":
                        continue
                    started = event["started"]
                    returned = started + event["elapsed"]
                    if not start <= started <= returned < end:
                        continue
                    request_id = event["request_id"]
                    handler_at = self.handler_times.get(request_id)
                    resolved_at, accepted = self.pending_resolutions.get(request_id, (None, False))
                    if event["error"] == "timeout":
                        received = self.client_arrivals.get(request_id)
                        counters["timeouts"] += 1
                        if handler_at is not None:
                            counters["timeouts_processed_by_server"] += 1
                        if received is None:
                            counters["timeouts_without_observed_reply"] += 1
                        elif received <= returned:
                            counters["timeouts_with_reply_before_return"] += 1
                        else:
                            counters["timeouts_with_late_reply"] += 1
                            if first_late is None or returned < first_late["client_returned"]:
                                first_late = dict(
                                    worker=worker,
                                    subject=subject,
                                    request_id=request_id,
                                    paths=list(event["values"]),
                                    client_started=started,
                                    server_entered=handler_at[0] if handler_at else None,
                                    server_exited=handler_at[1] if handler_at else None,
                                    client_received=received,
                                    client_resolve_entered=resolved_at,
                                    pending_accepted=accepted,
                                    client_returned=returned,
                                    late_ms=round((received - returned) * 1000, 3),
                                )
                    elif event["error"] is not None:
                        counters["failed"] += 1
                    else:
                        counters["successful"] += 1
                        if handler_at is None or resolved_at is None or not accepted:
                            counters["successful_missing_timing"] += 1
                            continue
                        entered, exited = handler_at
                        if not started <= entered <= exited <= resolved_at <= returned:
                            counters["successful_inconsistent_clock"] += 1
                            continue
                        counters["successful_timed"] += 1
                        spans["request_to_handler"].append(entered - started)
                        spans["handler"].append(exited - entered)
                        spans["handler_exit_to_resolve"].append(resolved_at - exited)
                        spans["resolve_to_request_return"].append(returned - resolved_at)
                        spans["request_total"].append(returned - started)
            by_worker[worker] = {
                "counts": dict(counters),
                "successful_ms": {name: _distribution(samples) for name, samples in spans.items()},
            }
        return {
            "command": "state.get_subtree",
            "clock": time.get_clock_info("perf_counter").implementation,
            "client_received_stage": "after receive middleware, before pending resolution",
            "consumers": by_worker,
            "first_late_reply": first_late,
        }

    def background(self, start, end):
        with self.lock:
            reads = [(command, paths) for at, command, paths in self.background_reads if start <= at < end]
        return dict(
            ipc_requests=dict(Counter(command for command, _ in reads)),
            requested_paths=sum(paths for _, paths in reads),
        )


def _seed(window, subject, history):
    for seq in range(history):
        window.append(
            dict(
                job_id=f"historical-{seq}",
                op="enqueue_job",
                stage="done",
                subject=subject,
                owner="previous",
                arm="previous",
                run_token="previous",
                cmd_seq=seq + 1,
            )
        )


@contextmanager
def _routes(count, classes, proxies, probe, history):
    layout_class, sender_class, hub_class, _, _ = classes
    layout_proxy, hub_proxy = proxies["layout"], proxies["devices"]
    drivers, routes, layouts, senders = {}, [], {}, {}
    for i in range(count):
        name = f"bin{i:02}"
        route = _Hub.device_kinds[-1].operation_route(
            name,
            "local",
            sender="layout",
            owner=f"processes.layout.owner.{name}",
            transfer=f"processes.layout.transfer.{name}",
        )
        routes.append(route)
        driver = drivers[name] = _Sorter(DeviceEntry(id=name, name=name, kind="sorter"))
        assert driver.connect()
        _seed(driver.operations.ledger.window, name, history)
        for plugin_class, plugins, plugin_name in (
            (layout_class, layouts, "word_layout"),
            (sender_class, senders, "robot_io"),
        ):
            config = dict(device_id=name, operation_route=route)
            services = MockProcessServices(name="layout", config=config, state_proxy=layout_proxy)
            services.track_error = probe.error
            plugin = plugins[name] = plugin_class()
            plugin.configure(PluginContext(services=services, config=config, plugin_name=plugin_name))
            plugin.pause(plugin._ctx)
        _seed(senders[name]._transfer.window, name, history)

    context = SimpleNamespace(state_proxy=hub_proxy, health=SimpleNamespace(report_error=probe.error))
    hubs = hub_class.for_routes(routes, SimpleNamespace(get_driver=drivers.get), context)
    for proxy in proxies.values():
        probe.publish(proxy, routes, layouts, senders, hubs)
    stop, pause = threading.Event(), threading.Event()
    workers = []

    def boot(worker, subject, target):
        thread = threading.Thread(name=f"{worker}/{subject}", target=target, args=(stop, pause), daemon=True)
        thread.start()
        workers.append(thread)

    try:
        for i, subject in enumerate(drivers):
            hubs[subject].stop()
            boot("hub", subject, hubs[subject].run)
            boot("sender", subject, senders[subject]._transfer_loop)
            boot("layout", subject, layouts[subject]._result_loop)
            if count > 1:
                stop.wait(0.16 / count)
        ready = _wait_until(lambda: all(layout._progress.can_start(time.time()) for layout in layouts.values()), 8)
        if ready:
            for subject in drivers:
                if probe.trace_startup:
                    now = time.time()
                    probe._record(
                        ("layout", subject),
                        "resume",
                        layout_can_start=layouts[subject]._progress.can_start(now),
                        sender_gate_blocked=senders[subject]._gate.blocked,
                        sender_owner_age_s=now - senders[subject]._gate.seen_at,
                        hub_gate_blocked=hubs[subject]._gate.blocked,
                        hub_owner_age_s=now - hubs[subject]._gate.seen_at,
                    )
                hubs[subject].resume()
                senders[subject].resume(senders[subject]._ctx)
                layouts[subject].resume(layouts[subject]._ctx)
        yield routes, drivers, layouts, senders, ready
        assert all(worker.is_alive() for worker in workers)
    finally:
        stop.set()
        for plugin in layouts.values():
            plugin._wake.set()
        for plugin in senders.values():
            plugin._transfer_wake.set()
        for hub in hubs.values():
            hub._wake.set()
        for worker in workers:
            worker.join(4)
        assert not any(worker.is_alive() for worker in workers)


def _save(summary):
    out = os.environ.get("OPERATION_IPC_REPORT_DIR")
    if out:
        path = Path(out)
        path.mkdir(parents=True, exist_ok=True)
        target = path / f"{summary['profile']}-{summary['routes']:02}-{summary['scenario']}.json"
        payload = (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode()
        if len(payload) > 1024**2:
            target.with_suffix(".json.gz").write_bytes(gzip.compress(payload, mtime=0))
        else:
            target.write_bytes(payload)
    print(
        json.dumps(
            {key: value for key, value in summary.items() if not key.endswith("trace") and key != "sources"},
            ensure_ascii=True,
        )
    )


@pytest.mark.parametrize(
    ("count", "scenario"),
    [
        (1, "steady"),
        (8, "steady"),
        (16, "steady"),
        (32, "steady"),
        (1, "revoke"),
        (1, "no-fresh-execution"),
        (32, "no-fresh-execution"),
    ],
)
def test_full_windows(count, scenario, tmp_path):
    """Count requests accepted by the actual queue and trace the first lost admission."""
    classes = _modules()
    probe = _Probe()
    timing_file = tmp_path / "server-timings.json" if probe.timing else None
    history = int(os.environ.get("OPERATION_IPC_HISTORY", "64"))
    assert 0 <= history <= 64
    baseline = bool(os.environ.get("OPERATION_IPC_BASELINE"))
    if baseline and count > 1 and scenario != "steady":
        pytest.skip("Multi-route fault isolation requires all routes to be admitted")
    receiver = "legacy" if baseline else os.environ.get("OPERATION_IPC_RECEIVER", "system")
    assert receiver in {"legacy", "system"}
    summary = dict(
        profile="before" if baseline else "after",
        routes=count,
        scenario=scenario,
        history_events_per_window=history,
        receiver=receiver,
        sources=classes[-1],
        receiver_sources=_source_hashes(
            (router_manager, system_threads, queue_channel) if receiver == "system" else (router_manager,), _ROOT
        ),
        python=platform.python_version(),
        platform=platform.platform(),
    )
    start, end = probe.started, float("inf")
    try:
        with (
            _ipc(classes[3], probe, receiver, timing_file) as (proxies, server_process),
            _routes(count, classes, proxies, probe, history) as rig,
        ):
            routes, drivers, layouts, senders, idle = rig
            subject = routes[0]["subject"]
            summary["idle_confirmed"] = idle
            summary["all_admitted"] = _wait_until(lambda: probe.admitted_count(routes) == count, 5) if idle else False
            with probe.lock:
                sizes = {
                    event["header"]["events"]
                    for (worker, _), event in probe.latest.items()
                    if worker in {"hub", "sender"}
                }
            summary["observed_window_event_counts"] = sorted(sizes)
            assert sizes <= {history}, sizes
            server_cpu_before = server_process.cpu_times()
            client_cpu_before = time.process_time()
            start = time.perf_counter()
            summary["admitted_at_start"] = probe.admitted_count(routes)
            if scenario == "steady":
                time.sleep(float(os.environ.get("OPERATION_IPC_SECONDS", "20")))
                summary["admitted_at_end"] = probe.admitted_count(routes)
            else:
                assert summary["all_admitted"], "scenario requires an admitted route"
                stimulus_at, stimulus_wall = time.perf_counter(), time.time()
                summary["stimulus"] = {"at": stimulus_at, "wall": stimulus_wall, "subject": subject}
                if scenario == "revoke":
                    drivers[subject].disconnect()
                else:
                    summary["stimulus"]["last_execution"] = probe.latest["hub", subject]["header"]
                    probe.frozen_execution.add(subject)
                assert _wait_until(
                    lambda: (
                        not layouts[subject]._progress.ready(time.time())
                        and not senders[subject]._transfer.valid(time.time())
                    ),
                    0.7,
                    interval=0.005,
                ), "both consumers must lose admission"
                time.sleep(2.2)
                neighbors = routes[1:]
                summary["neighbors_admitted_at_end"] = probe.admitted_count(neighbors)
                summary["neighbor_revocations"] = {
                    route["subject"]: lost for route in neighbors if (lost := probe.revocation(route["subject"], start))
                }
                summary["revocation_by_worker"] = probe.revocation(subject, stimulus_at)
                summary["layout_fault"] = layouts[subject]._progress.fault
                summary["sender_gate_blocked"] = senders[subject]._gate.blocked
                summary["hub_accepting_at_end"] = drivers[subject].operations.accepting()
                assert {"layout", "sender"} <= summary["revocation_by_worker"].keys()
                assert not any(event.get("readmitted") for event in summary["revocation_by_worker"].values())
                assert (
                    summary["layout_fault"] and summary["sender_gate_blocked"] and not summary["hub_accepting_at_end"]
                )
                assert summary["neighbors_admitted_at_end"] == len(neighbors)
                assert not summary["neighbor_revocations"]
            end = time.perf_counter()
            server_cpu_after = server_process.cpu_times()
            summary["cpu_s"] = dict(
                clients=round(time.process_time() - client_cpu_before, 3),
                state_store=round(
                    server_cpu_after.user + server_cpu_after.system - server_cpu_before.user - server_cpu_before.system,
                    3,
                ),
            )
            summary["seconds"] = round(end - start, 3)
            summary["consumers"] = probe.summary(start, end)
            summary["background"] = probe.background(start, end)
            assert all(summary["consumers"][worker]["completed_cycles"] for worker in ("layout", "sender"))
            if summary["profile"] == "after":
                assert all(
                    set(summary["consumers"][worker]["requests_per_cycle"]) == {1}
                    and set(summary["consumers"][worker]["ipc_requests"]) == {"state.get_subtree"}
                    for worker in ("layout", "sender")
                )
                if scenario == "steady":
                    assert summary["admitted_at_start"] == summary["admitted_at_end"] == count
                    assert not any(stats["revocations"] for stats in summary["consumers"].values())
    finally:
        summary["problems"] = probe.problems
        if probe.timing:
            summary["ipc_timing"] = probe.timing_summary(start, end)
        if timeout := probe.first_timeout(start, end):
            summary["first_timeout"] = timeout
            summary["timeout_trace"] = probe.trace(timeout["subject"], timeout["at"])
        if probe.failure and probe.failure["at"] < end:
            summary["first_revocation"] = probe.failure
        if probe.first_fault and probe.first_fault["at"] < end:
            summary["first_fault"] = probe.first_fault
        if first := summary.get("first_revocation", summary.get("first_fault")):
            summary["trace"] = probe.trace(first["subject"], first["at"])
            fault = summary.get("first_fault")
            if fault and fault["subject"] != first["subject"]:
                summary["fault_trace"] = probe.trace(fault["subject"], fault["at"])
        elif not summary.get("all_admitted") or "consumers" not in summary:
            at = min(end, time.perf_counter())
            summary["trace"] = {f"bin{i:02}": probe.trace(f"bin{i:02}", at) for i in range(count)}
        _save(summary)
    assert not probe.problems
    if probe.timing:
        for stats in summary["ipc_timing"]["consumers"].values():
            assert stats["counts"]["successful_timed"] == stats["counts"]["successful"], stats["counts"]
