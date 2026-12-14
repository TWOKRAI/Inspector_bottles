"""Purpose: Явный прогон pytest -s. Измеряем публикацию полных окон, без камер и реальных приводов."""

__all__ = []

import threading
import time
from types import SimpleNamespace

import psutil
import pytest

from Plugins.hub.device_hub.operation_publisher import OperationPublisher
from Plugins.hub.device_hub.tests.test_async_outcomes import _Hub, _Sorter
from Plugins.hub.device_hub.tests.test_operation_publisher import _level
from Services.device_hub.registry.entry import DeviceEntry

from .test_job_outcome_slice import route  # noqa: F401


@pytest.mark.parametrize("count", [1, 8, 16, 32])
def test_full_windows(route, count):  # noqa: F811
    """Запросы и публикации идут в очередь multiprocessing, ответы и дельты идут через QueueChannel."""
    proxy, subs, _ = route
    process = psutil.Process()
    before = process.memory_info().rss
    base = subs.subscription_count
    stop = threading.Event()
    errors = []
    reads, missing, source_ages = [], [], []

    def read(path, *args, **kwargs):
        started = time.perf_counter()
        value = proxy.get(path, *args, **kwargs)
        reads.append(time.perf_counter() - started)
        if value is not None:
            source_ages.append(time.time() - value[0]["_fresh"]["src_ts"])
        elif resumed:
            missing.append(path)
        return value

    ctx = SimpleNamespace(
        state_proxy=SimpleNamespace(get=read, set=proxy.set),
        health=SimpleNamespace(report_error=lambda exc, **kw: errors.append(exc)),
    )
    drivers, routes, latest, seen, gaps, times = {}, [], {}, {}, [], []
    manager = SimpleNamespace(get_driver=drivers.get)
    subscriptions, workers = [], []

    def observe(deltas):
        for delta in deltas:
            h = delta.new_value[0]
            if len(h["events"]) != 64:
                errors.append("incomplete window")
                continue
            now = time.time()
            name = h["events"][-1]["subject"]
            times.append(now - h["_fresh"]["src_ts"])
            if name in seen:
                gaps.append(now - seen[name])
            seen[name] = now
            latest[name] = h

    try:
        for i in range(count):
            name = f"bin{i}"
            config = _Hub.device_kinds[-1].operation_route(
                name, "local", sender=name, owner=f"{name}.owner", transfer=f"{name}.transfer"
            )
            driver = drivers[name] = _Sorter(DeviceEntry(id=name, name=name, kind="sorter"))
            driver.connect()
            assert driver.open_operations("feed", "init", "warmup", time.monotonic() + 10)
            for n in range(32):
                assert driver.call("bin", dict(ticket=f"t{n}", bin=n, run_token="warmup"))["stage"] == "queued"
                driver.complete()
            driver.close_operations("warmup")
            routes.append(config)
            key = proxy.subscribe(config["execution"], observe, exclude_self=False, timeout=1)
            subscriptions.append(key)
            assert proxy.is_subscription_confirmed(key)
        resumed = False
        writers = OperationPublisher.for_routes(routes, manager, ctx)
        for writer in writers.values():
            writer.stop()
            worker = threading.Thread(target=writer.run, args=(stop, threading.Event()), daemon=True)
            worker.start()
            workers.append(worker)
        start = time.monotonic()
        rev = peak = 0
        while time.monotonic() - start < 20:
            rev += 1
            if not resumed and len(latest) == count:
                for writer in writers.values():
                    writer.resume()
                resumed = True
            for name, writer in writers.items():
                token = latest.get(name, {}).get("run_token", "")
                proxy.set(writer.route["owner"], _level("run" if resumed else "", token, rev=rev))
            peak = max(peak, process.memory_info().rss)
            stop.wait(0.12)  # независимый пульс владельца
        elapsed = time.monotonic() - start
        ages = sorted(times)
        latencies = sorted(reads)
        accepting = sum(driver.operation_snapshot(time.time())[0]["accepting"] for driver in drivers.values())
        assert ages and not errors and len(latest) == count
        print(
            f"routes={count} accepting={accepting} delivered/s={len(ages) / elapsed:.1f} "
            f"p95_ms={ages[int(0.95 * len(ages))] * 1000:.1f} "
            f"max_gap_ms={max(gaps, default=0) * 1000:.1f} rss_delta_MiB={(peak - before) / 2**20:.1f} "
            f"read_p95_ms={latencies[int(0.95 * len(latencies))] * 1000:.1f} missing={len(missing)} "
            f"max_owner_age_ms={max(source_ages) * 1000:.1f}"
        )
        assert accepting == count, "доставка окна сама по себе не подтверждает сохранение допуска"
        assert all(w.is_alive() for w in workers)
    finally:
        stop.set()
        for worker in workers:
            worker.join(2)
        for key in subscriptions:
            assert proxy.unsubscribe(key, timeout=1)
        assert not any(w.is_alive() for w in workers)
        assert subs.subscription_count == base
