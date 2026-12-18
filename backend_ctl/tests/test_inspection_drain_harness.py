"""Four independent source/inspector pairs with real PM, SHM, IPC and normal STOP."""

import json
import math
import os
import sqlite3
import time
from contextlib import ExitStack, closing

import pytest
import yaml

from backend_ctl.harness import BackendHarness
from backend_ctl.probes.camera_stand_probe import _state_value


@pytest.fixture(autouse=True)
def isolated_journals(tmp_path, monkeypatch, request):
    """The harness log_dir does not redirect the document and audit databases."""
    if not request.node.get_closest_marker("harness_smoke"):
        yield
        return
    from multiprocess_prototype import main

    config = yaml.safe_load(main.CONFIG_PATH.read_text(encoding="utf-8"))
    stores = config["observability"]["documents"]["config"]["storages"]
    for name, spec in stores.items():
        spec["config"] = {"db_path": str(tmp_path / f"{name}.db")}
    with ExitStack() as stack:
        dsn = None
        if os.getenv("H12_POSTGRES") == "1" and request.node.originalname == "test_full_frame_scale":
            from Services.documents.testing.postgres_cluster import temporary_postgres

            dsn = stack.enter_context(temporary_postgres())
            for key in list(os.environ):
                if key.upper().startswith("PG"):
                    monkeypatch.delenv(key)
            monkeypatch.setenv("INSPECTOR_JOURNAL_DSN", dsn)
            profile = main.CONFIG_PATH.with_name("postgres-verdict.example.yaml")
            overlay = yaml.safe_load(profile.read_text(encoding="utf-8"))["observability"]["documents"]["config"]
            assert overlay["storages"]["verdict_pg"]["config"]["dsn_env"] == "INSPECTOR_JOURNAL_DSN"
            stores.update(overlay["storages"])
            config["observability"]["documents"]["config"]["journals"]["verdict"].update(overlay["journals"]["verdict"])
        elif os.getenv("H12_GROUP_COMMIT") == "1":
            stores["main"]["factory"] = "Services.documents.wiring:make_grouped_storage"
        path = tmp_path / "system.yaml"
        path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        monkeypatch.setattr(main, "CONFIG_PATH", path)
        yield dsn


def _recipe(*, limited=False, scale=None):
    from backend_ctl.probes.inspection_drain_plugins import RATES, RecordingInspector, SimCamera

    rates = RATES
    if scale:
        from backend_ctl.probes.inspection_scale_plugins import ScaleCamera, ScaleInspector

        SimCamera, RecordingInspector = ScaleCamera, ScaleInspector
        streams, fps = scale
        rates = [fps] * streams
    processes, wires = [], []
    for i in range(len(rates)):
        camera, inspector = f"camera_{i}", f"inspector_{i}"
        # A finite 200 ms execution backlog in this fixture, plus 2 transport
        # and 2 reader/writer slots. Keep the same ring for the overload test.
        lag = math.ceil(rates[i] * 0.2)
        extras = {"overflow": "every", "drain_sources": [camera]}
        if not (limited and i == 2):
            extras["chain_max_lag_items"] = lag
        processes.extend(
            [
                {
                    "process_name": camera,
                    "source_target_fps": 100,
                    "extras": {"frame_ring_depth": lag + 4},
                    "chain_targets": [inspector],
                    "plugins": [
                        {
                            "plugin_class": f"{SimCamera.__module__}.{SimCamera.__name__}",
                            "plugin_name": SimCamera.name,
                            "category": "source",
                            "driver": "fake",
                            "camera_id": i,
                            "device_select": "first",
                            "auto_start": True,
                            "source_queue_frames": 32,
                        }
                    ],
                },
                {
                    "process_name": inspector,
                    "extras": extras,
                    "plugins": [
                        {
                            "plugin_class": f"{RecordingInspector.__module__}.{RecordingInspector.__name__}",
                            "plugin_name": RecordingInspector.name,
                            "category": "processing",
                            "min_defect_area": 500,
                            "buffer_verdicts": os.getenv("H12_BUFFER", "1") == "1",
                        }
                    ],
                },
            ]
        )
        for port in ("frame", "detections"):
            wires.append(
                {
                    "source": f"{camera}.{SimCamera.name}.{port}",
                    "target": f"{inspector}.{RecordingInspector.name}.{port}",
                }
            )
    return {"name": "h12_sim", "processes": processes, "wires": wires}


@pytest.mark.harness_smoke
def test_quad_inspection_drain(tmp_path, monkeypatch):
    from backend_ctl.probes.inspection_drain_plugins import RATES, SimCamera

    recipe = tmp_path / "quad.yaml"
    recipe.write_text(yaml.safe_dump(_recipe()), encoding="utf-8")
    monkeypatch.setenv("H12_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("H12_STALL", "inspector_2")
    harness = BackendHarness(recipe=recipe, log_dir=tmp_path / "logs", run_gate=True, ready_timeout=60)
    previous = [0] * len(RATES)
    with harness as driver:
        for cycle in range(2):
            harness.start_run()
            time.sleep(6)
            assert driver.run_stop()["result"]["accepted"], driver.run_status()
            deadline = time.monotonic() + 25
            while (state := driver.run_status()["result"])["state"] == "stopping":
                assert time.monotonic() < deadline, state
                time.sleep(0.1)
            assert state["state"] == "ready", state
            # Read the decision files immediately at ready. Only telemetry may catch up later.
            for i in range(len(RATES)):
                source = f"camera_{i}"
                rows = (tmp_path / f"inspector_{i}.jsonl").read_text(encoding="utf-8").splitlines()
                decisions = [json.loads(row) for row in rows]
                assert len(rows) > previous[i]
                previous[i] = len(rows)
                assert len({key[1] for key, _ in decisions}) == 1
                for seq, (key, action) in enumerate(decisions, 1):
                    assert key == [source, decisions[0][0][1], seq]
                    assert action == ("pass" if seq % 2 else "reject")
                while True:
                    plugins = _state_value(driver, f"processes.{source}.state.plugins")
                    obs = plugins[SimCamera.name]
                    if obs.get("captured_total") == obs.get("frames") == len(rows) and obs.get("pending") == 0:
                        break
                    assert time.monotonic() < deadline, (source, obs)
                    time.sleep(0.2)
                assert obs["overwritten"] == obs["frame_callback_errors"] == obs["source_skipped_total"] == 0
            print(f"H12 cycle {cycle + 1}: {previous}, total {sum(previous)}")


@pytest.mark.harness_smoke
@pytest.mark.parametrize("overload", [False, True], ids=["lost_verdict", "lag_overflow"])
def test_missing_result_blocks_next_run(tmp_path, monkeypatch, overload):
    recipe = tmp_path / "quad.yaml"
    recipe.write_text(yaml.safe_dump(_recipe(limited=overload)), encoding="utf-8")
    monkeypatch.setenv("H12_RESULTS_DIR", str(tmp_path))
    if overload:
        monkeypatch.setenv("H12_STALL", "inspector_2")
    else:
        monkeypatch.setenv("H12_DROP_RESULT", "inspector_0")
    harness = BackendHarness(recipe=recipe, log_dir=tmp_path / "logs", run_gate=True, ready_timeout=60)
    with harness as driver:
        harness.start_run()
        deadline = time.monotonic() + 25
        while not (state := driver.run_status()["result"])["ack_allowed"]:
            assert time.monotonic() < deadline, state
            time.sleep(0.1)
        assert state["state"] == "fault", state
        if overload:
            assert "not_inspected" in str(state["last_fault"]), state
            rows = (tmp_path / "inspector_2.jsonl").read_text(encoding="utf-8").splitlines()
            assert any(json.loads(row) == [None, "not_inspected"] for row in rows)
        else:
            assert "invalid_result" in str(state["last_fault"]), state
            rows = (tmp_path / "inspector_0.jsonl").read_text(encoding="utf-8").splitlines()
            assert len(rows) == 39
        assert driver.run_ack()["success"]
        state = driver.run_status()["result"]
        assert state["state"] == "not_ready" and not state["start_allowed"], state
        assert not driver.run_start()["success"]


@pytest.mark.harness_smoke
def test_blocked_verdict_storage_revokes_admission(tmp_path, monkeypatch):
    """Keep the test DB locked past the commit deadline. No write can repair the fault."""
    recipe = tmp_path / "blocked.yaml"
    recipe.write_text(yaml.safe_dump(_recipe()), encoding="utf-8")
    monkeypatch.setenv("H12_RESULTS_DIR", str(tmp_path))
    harness = BackendHarness(recipe=recipe, log_dir=tmp_path / "logs", run_gate=True, ready_timeout=60)
    with harness as driver:
        harness.start_run()
        deadline = time.monotonic() + 15
        while not driver.run_status()["result"]["products_allowed"]:
            assert time.monotonic() < deadline, driver.run_status()
            time.sleep(0.1)
        with closing(sqlite3.connect(tmp_path / "main.db")) as locker:
            locker.execute("BEGIN IMMEDIATE")
            deadline = time.monotonic() + 10
            while (state := driver.run_status()["result"])["products_allowed"]:
                assert time.monotonic() < deadline, state
                time.sleep(0.05)
            assert state["state"] == "fault", state
            assert any(word in str(state) for word in ("commit", "очереди", "buffer_full")), state
            locker.rollback()
        assert not driver.run_status()["result"]["products_allowed"]
        assert not driver.run_start()["success"]


def test_scale_pixel_oracle():
    import numpy as np

    from backend_ctl.probes.inspection_scale_plugins import FRAME_BYTES, HEIGHT, WIDTH, valid_pixels

    frame = np.full(FRAME_BYTES // 4, 0x02000003, dtype=np.uint32).view(np.uint8).reshape(HEIGHT, WIDTH, 3)
    assert valid_pixels(frame, 1, 3)
    assert not valid_pixels(frame, 0, 3)
    assert not valid_pixels(frame, 1, 4)
    frame[-1, -1, -1] ^= 1
    assert not valid_pixels(frame, 1, 3)


def _cpu_seconds(processes):
    return sum(t.user + t.system for t in (p.cpu_times() for p in processes))


@pytest.mark.harness_smoke
@pytest.mark.skipif(os.getenv("H12_SCALE") != "1", reason="Opt-in full-frame throughput benchmark")
@pytest.mark.parametrize(("streams", "fps"), [(1, 20), (2, 20), (4, 20), (4, 40), (8, 20), (8, 40)])
def test_full_frame_scale(tmp_path, monkeypatch, streams, fps, isolated_journals):
    from backend_ctl.harness import _subtree
    from backend_ctl.probes.inspection_scale_plugins import FRAME_BYTES, ScaleCamera

    recipe = tmp_path / "scale.yaml"
    recipe.write_text(yaml.safe_dump(_recipe(scale=(streams, fps))), encoding="utf-8")
    monkeypatch.setenv("H12_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("H12_SCALE_FPS", str(fps))
    reject_every = int(os.getenv("H12_REJECT_EVERY", "2"))
    assert 2 <= reject_every <= fps * 5
    monkeypatch.setenv("H12_REJECT_EVERY", str(reject_every))
    harness = BackendHarness(recipe=recipe, log_dir=tmp_path / "logs", run_gate=True, ready_timeout=60)
    dsn = isolated_journals
    if dsn is not None:
        import psycopg

    with harness as driver, ExitStack() as resources:
        db_path = tmp_path / "main.db"
        keep_open = os.getenv("H12_WAL_READER") == "1"
        if dsn is not None:
            reader = psycopg.connect(dsn, autocommit=True)
            resources.callback(reader.close)
            reader.execute("SELECT COUNT(*) FROM inspector_journal.documents").fetchone()
            if not keep_open:
                reader.close()
        else:
            assert db_path.is_file(), "Missing isolated verdict database"
        if keep_open and dsn is None:
            reader = resources.enter_context(closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)))
            assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            reader.execute("SELECT COUNT(*) FROM documents").fetchone()
        harness.start_run()
        time.sleep(2)
        tree = _subtree(harness._orch_pid)
        assert len(tree) >= 2 * streams + 1
        start = time.perf_counter_ns()
        cpu = _cpu_seconds(tree)
        rss = []
        locked_ms = int(os.getenv("H12_LOCK_MS", "0"))
        allowed = False
        for second in range(10):
            if second == 3 and locked_ms:
                if dsn is not None:
                    with psycopg.connect(dsn) as locker:
                        locker.execute("SET LOCAL lock_timeout = '5s'")
                        locker.execute("LOCK TABLE inspector_journal.documents IN ACCESS EXCLUSIVE MODE")
                        time.sleep(locked_ms / 1000)
                        locker.rollback()
                else:
                    with closing(sqlite3.connect(db_path)) as locker:
                        locker.execute("BEGIN IMMEDIATE")
                        time.sleep(locked_ms / 1000)
                        locker.rollback()
                time.sleep(max(0, 1 - locked_ms / 1000))
            else:
                time.sleep(1)
            status = driver.run_status()["result"]
            if status["state"] != "running":
                pytest.fail(f"inspection interrupted: {status!r}")
            allowed |= status["products_allowed"]
            rss.append(sum(p.memory_info().rss for p in tree))
        assert allowed
        cpu = _cpu_seconds(tree) - cpu
        end = time.perf_counter_ns()
        assert driver.run_stop()["result"]["accepted"], driver.run_status()
        deadline = time.monotonic() + 25
        while (state := driver.run_status()["result"])["state"] == "stopping":
            assert time.monotonic() < deadline, state
            time.sleep(0.05)
        assert state["state"] == "ready", state
        stop_ms = (time.perf_counter_ns() - end) / 1e6
        samples, totals, writes, commits, durable = [], [], [], [], []
        for i in range(streams):
            source = f"camera_{i}"
            rows = (tmp_path / f"inspector_{i}.jsonl").read_text(encoding="utf-8").splitlines()
            totals.append(len(rows))
            assert rows
            epoch = json.loads(rows[0])[0][1]
            acks = [json.loads(row) for row in (tmp_path / f"inspector_{i}.ack").read_text().splitlines()]
            assert [ack[0] for ack in acks] == [
                [source, epoch, seq] for seq in range(reject_every, len(rows) + 1, reject_every)
            ]
            count = 0
            for seq, row in enumerate(rows, 1):
                key, action, stamps, write_ns = json.loads(row)
                assert key == [source, epoch, seq] and stamps == sorted(stamps)
                assert action == ("pass" if seq % reject_every else "reject")
                assert bool(write_ns) == (action == "reject")
                if start <= stamps[0] < end:
                    samples.append(stamps)
                    if write_ns:
                        writes.append(write_ns / 1e6)
                        _, begin, done = acks[seq // reject_every - 1]
                        assert stamps[3] <= begin <= done
                        commits.append((done - begin) / 1e6)
                        durable.append((done - stamps[0]) / 1e6)
                    count += 1
            # At most one frame of phase uncertainty at each edge of the sample.
            expected = fps * (end - start) / 1e9
            assert abs(count - expected) <= 2, (source, count, expected)
            while True:
                obs = _state_value(driver, f"processes.{source}.state.plugins")[ScaleCamera.name]
                if obs["captured_total"] == obs["frames"] == len(rows) and obs["pending"] == 0:
                    break
                assert time.monotonic() < deadline, (source, obs)
                time.sleep(0.2)
            assert obs["overwritten"] == obs["frame_callback_errors"] == obs["source_skipped_total"] == 0
        duration = (end - start) / 1e9
        rate = len(samples) / duration
        stats = dict(
            backend="postgresql" if dsn is not None else "sqlite",
            streams=streams,
            target=fps,
            reject_every=reject_every,
            verified=totals,
            sample=len(samples),
            fps=round(rate, 2),
            payload_mib_s=round(rate * FRAME_BYTES / 2**20, 2),
            cpu_cores=round(cpu / duration, 3),
            sum_rss_mib=round(max(rss) / 2**20),
            stop_ms=round(stop_ms, 1),
        )

        def percentiles(values):
            values = sorted(values)
            return [round(values[math.ceil(q * len(values)) - 1], 3) for q in (0.50, 0.95, 0.99, 1)]

        assert writes
        stats["submit"] = percentiles(writes)
        stats["commit"] = percentiles(commits)
        stats["durable"] = percentiles(durable)
        stats["lock_ms"] = locked_ms
        for stage, a, b in (("prepare", 0, 1), ("ipc", 1, 2), ("pixels", 2, 3), ("decision", 3, 4), ("total", 0, 4)):
            stats[stage] = percentiles((ts[b] - ts[a]) / 1e6 for ts in samples)
        if dsn is not None:
            with psycopg.connect(dsn) as db:
                docs = db.execute(
                    "SELECT process, payload_json FROM inspector_journal.documents WHERE kind='verdict'"
                ).fetchall()
        else:
            with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as db:
                docs = db.execute("SELECT process, payload_json FROM documents WHERE kind='verdict'").fetchall()
        written = len(docs)
        assert written == sum(n // reject_every for n in totals)
        assert {
            (proc, tuple((json.loads(raw) if isinstance(raw, str) else raw)["inspection_key"])) for proc, raw in docs
        } == {
            (f"inspector_{i}", tuple(json.loads(row)[0]))
            for i in range(streams)
            for row in (tmp_path / f"inspector_{i}.jsonl").read_text(encoding="utf-8").splitlines()
            if json.loads(row)[1] == "reject"
        }
        stats["documents"] = written
        stats["group_commit"] = dsn is None and os.getenv("H12_GROUP_COMMIT") == "1"
        stats["buffered"] = os.getenv("H12_BUFFER", "1") == "1"
        stats["idle_reader"] = keep_open
        print("H12_SCALE " + json.dumps(stats))
