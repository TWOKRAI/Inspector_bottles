"""H11: four owner threads and four SourceProducer loops across two run cycles."""

from __future__ import annotations

import threading
import time

from multiprocess_framework.modules.process_module.generic.source_producer import SourceProducer
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from Services.camera_device.interface import DeviceInfo
from Services.camera_device.plugin_base import CameraDevicePlugin
from Services.camera_device.testing.fake_port import make_port

CAMERA_COUNT = 4
FRAMES_PER_RUN = 6
DEADLINE_S = 8.0


def _wait_for(predicate, description: str) -> None:
    deadline = time.monotonic() + DEADLINE_S
    while not predicate():
        assert time.monotonic() < deadline, description
        time.sleep(0.005)


class _Source:
    def __init__(self, number, ready, run, *, deliver=None):
        serial = f"FAKE-MULTI-{number}"
        self.number = number
        self.serial = serial
        self.port = make_port(
            frame_period_s=0.025 + number * 0.005,
            enum_entries=(DeviceInfo(serial, "Fake camera", f"192.0.2.{number + 1}"),),
        )
        self.final_frame_entered = [threading.Event(), threading.Event()]
        self.release_final_frame = [threading.Event(), threading.Event()]
        self.received = []
        original_get_frame = self.port.get_frame

        def get_frame(timeout_ms):
            raw = original_get_frame(timeout_ms)
            if raw is not None:
                # The fake resets the device frame number on every StartGrabbing.
                cycle = self.call_count("start_grabbing") - 1
                if raw.frame_num == FRAMES_PER_RUN:
                    self.final_frame_entered[cycle].set()
                    assert self.release_final_frame[cycle].wait(DEADLINE_S), "test did not release final frame"
                self.received.append((cycle, raw.frame_num))
            return raw

        self.port.get_frame = get_frame
        config = {
            "auto_start": True,
            "device_select": "serial",
            "device_serial": serial,
            "camera_id": number,
            "source_queue_frames": 32,
        }
        services = MockProcessServices(name=serial, config=config)
        self.workers = services.worker_manager = WorkerManager(serial)
        services._consumers_ready_event = ready
        services._run_event = run
        self.plugin = CameraDevicePlugin()
        self.plugin.create_port = lambda: self.port
        self.ctx = PluginContext(services=services, config=config, plugin_name=self.plugin.name)
        self.plugin.configure(self.ctx)
        self.items = []
        self.errors = []
        self.stop = threading.Event()
        self.producer = SourceProducer(
            self.plugin,
            None,
            deliver or (lambda target, msg: self.items.append((target, msg["data"]))),
            ["inspector"],
            target_fps=100,
            node_name=serial,
            log_error=self.errors.append,
            ready_event=ready if deliver is None else None,
            run_event=run,
            drain_source=deliver is not None,
        )
        self.thread = threading.Thread(target=self.producer.run_loop, args=(self.stop, threading.Event()), daemon=True)
        self.plugin.start(self.ctx)
        self.thread.start()

    def call_count(self, operation):
        return sum(name == operation for name, *_ in self.port.calls)

    def close(self):
        for release in self.release_final_frame:
            release.set()
        self.stop.set()
        self.thread.join(DEADLINE_S)
        self.plugin.shutdown(self.ctx)
        self.workers.stop_all_workers(2.0)
        assert not self.thread.is_alive()


def test_four_sources_wait_for_inspector_and_deliver_final_frame_of_both_runs():
    ready = threading.Event()
    run = threading.Event()
    sources = []
    try:
        for number in range(CAMERA_COUNT):
            sources.append(_Source(number, ready, run))

        # A run request during slow inspector initialization must not start any SDK.
        run.set()
        time.sleep(0.1)
        assert all(not source.port.calls and not source.items for source in sources)
        run.clear()
        ready.set()
        _wait_for(
            lambda: all(source.plugin._session.state == "armed" for source in sources),
            "not all four sources armed after inspector readiness",
        )
        assert all(source.call_count("open") == 1 for source in sources)
        assert all(source.call_count("start_grabbing") == 0 for source in sources)

        for cycle in range(2):
            run.set()
            _wait_for(
                lambda: all(source.final_frame_entered[cycle].is_set() for source in sources),
                f"not all final frames in flight during cycle {cycle}",
            )
            # Prove the final frame must still be sent after STOP clears run_event.
            count_before_last = cycle * FRAMES_PER_RUN + FRAMES_PER_RUN - 1
            _wait_for(
                lambda: all(len(source.items) == count_before_last for source in sources),
                "frames before the final in-flight frame were not dispatched",
            )
            run.clear()
            for source in sources:
                source.release_final_frame[cycle].set()
            expected_count = (cycle + 1) * FRAMES_PER_RUN
            _wait_for(
                lambda: all(
                    source.plugin._session.state == "armed"
                    and not source.plugin.has_pending_output()
                    and len(source.items) == expected_count
                    for source in sources
                ),
                f"STOP did not drain all four sources in cycle {cycle}",
            )
            for source in sources:
                assert source.call_count("start_grabbing") == cycle + 1
                assert source.call_count("stop_grabbing") == cycle + 1
                assert source.call_count("open") == 1
                assert source.plugin._seq == source.plugin._prepared_total == expected_count
                assert source.plugin._overwritten == source.plugin._dropped == 0

        # SDK frame numbers repeat across runs. Source seq_id spans the whole session.
        expected_frames = [(cycle, frame_num) for cycle in range(2) for frame_num in range(1, FRAMES_PER_RUN + 1)]
        for source in sources:
            assert source.received == expected_frames
            assert not source.errors
            assert [target for target, _ in source.items] == ["inspector"] * len(expected_frames)
            assert [
                (item["camera_id"], item["device_id"], item["seq_id"], item["frame_id"], item["device_frame_num"])
                for _, item in source.items
            ] == [
                (source.number, source.serial, sequence, sequence, frame_num)
                for sequence, (_, frame_num) in enumerate(expected_frames, 1)
            ]
    finally:
        run.clear()
        for source in sources:
            source.close()
