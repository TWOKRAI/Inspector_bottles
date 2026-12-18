"""CameraDevicePlugin must retain the owned buffer, never a borrowed SDK pointer."""

import gc
import time
import tracemalloc

import numpy as np
import pytest

from Services.camera_device.interface import RawFrame
from Services.camera_device.plugin_base import CameraDevicePlugin


@pytest.mark.parametrize(("fmt", "channels"), [("mono8", 1), ("bgr8", 3)])
def test_array_keeps_frame_storage_alive(fmt, channels):
    raw = RawFrame(bytearray(range(6 * channels)), 3, 2, fmt, 1)
    frame = CameraDevicePlugin._frame_array(raw)
    assert frame.flags.c_contiguous and frame.flags.writeable
    assert np.shares_memory(frame, np.frombuffer(raw.data, np.uint8))
    # A later capture owns separate storage. Drop the entire first envelope.
    del raw
    other = CameraDevicePlugin._frame_array(RawFrame(bytearray(6 * channels), 3, 2, fmt, 2))
    other.fill(42)
    assert frame.tobytes() == bytes(range(6 * channels))


def test_rgb_order_changes_without_mutating_the_capture():
    raw = RawFrame(bytearray([1, 2, 3, 4, 5, 6]), 2, 1, "rgb8", 1)
    frame = CameraDevicePlugin._frame_array(raw)
    assert frame.flags.c_contiguous
    assert frame.tolist() == [[[3, 2, 1], [6, 5, 4]]]
    assert raw.data == bytearray([1, 2, 3, 4, 5, 6])


def test_read_only_storage_still_produces_a_writable_frame():
    raw = RawFrame(bytes([1, 2]), 2, 1, "mono8", 1)
    frame = CameraDevicePlugin._frame_array(raw)
    frame[0, 0] = 9
    assert raw.data == bytes([1, 2])


def _measure(fn, raw):
    for _ in range(30):
        fn(raw)
    elapsed = []
    for _ in range(300):
        start = time.perf_counter_ns()
        fn(raw)
        elapsed.append(time.perf_counter_ns() - start)
    gc.collect()
    tracemalloc.start()
    try:
        sample = fn(raw)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert sample.nbytes == len(raw.data)
    return np.percentile(elapsed, [50, 95, 99]) / 1000, peak


if __name__ == "__main__":
    # Only array preparation. Same inputs for both versions, no SDK, IPC or display.
    for fmt, channels in [("mono8", 1), ("bgr8", 3)]:
        raw = RawFrame(bytearray(1280 * 1024 * channels), 1280, 1024, fmt, 1)
        print(fmt, "p50/p95/p99 us and peak traced bytes", _measure(CameraDevicePlugin._frame_array, raw))
