"""C3.4: one owned SDK image buffer from capture through the camera_device port.

Bench snapshot 18.12.2026, Windows project .venv (Python 3.12.12), 300 timed
frames after 30 warmup, OpenCV threads=1. The repeated fake SDK buffer uses
1280x1024 uint8 seed 42, JPEG quality 40. Run this file as a module to reproduce.
To reproduce the baseline, run the same benchmark with this test module in
an isolated checkout of 572d688d2 (pre-C3.4 copy path).

Mono8 1310720 B, before p50/p95 milliseconds get_frame 0.666/1.136,
decode 0.239/0.419, total 0.912/1.549; traced peak 3935166 bytes.
JPEG 505671 B, before get_frame 0.199/0.413, decode 5.088/6.298,
total 5.310/6.596; traced peak 2324976 bytes.
With the final fixed-size ctypes pointer, Mono8 get_frame 0.527/0.979,
decode 0.004/0.011, total 0.532/0.989; traced peak 1313941 bytes.
JPEG get_frame 0.193/0.346, decode 5.099/6.419, total 5.300/6.734;
traced peak 1819584 bytes.

Fake acquisition includes driver calls and copying into the fake SDK buffer.
Traced peak measures Python/NumPy allocation in a separate single-frame
sample. Timing varies with workstation load; no live camera was involved.
"""

from __future__ import annotations

import ctypes
from dataclasses import replace

import cv2
import numpy as np

from Services.camera_device.interface import DeviceIdentity
from Services.code_reader.core.sdk_frame import decode_image, frame_from_raw
from Services.code_reader.driver import make_port
from Services.code_reader.sdk.api import MvCodeReaderApi
from Services.code_reader.tests.test_sdk_layer import FakeLib, PIX_JPEG, PIX_MONO8
from Services.code_reader.tests.test_sdk_reader import make_raw


class _RecordingApi(MvCodeReaderApi):
    def get_frame(self, *args):
        self.last_raw = super().get_frame(*args)
        return self.last_raw


def _spec(image, *, pixel=PIX_MONO8, number=1, width=4, height=2):
    return {
        "image": image,
        "width": width,
        "height": height,
        "pixel_type": pixel,
        "trigger_index": 1,
        "frame_num": number,
        "codes": [],
        "null_code_list": True,
    }


def _opened(frames):
    lib = FakeLib(
        frames=frames,
        devices=[{"ip_int": 0x0A000001, "serial": "S1", "model": "Fake ID3013"}],
    )
    api = _RecordingApi(lib)
    port = make_port(api)
    port.open(DeviceIdentity("ip", "10.0.0.1"))
    port.start_grabbing()
    return port, api, lib


def test_mono8_one_owned_image_buffer_even_when_sdk_reuses_its_memory():
    first_bytes = bytes(range(8))
    second_bytes = b"\xff" * 8
    port, api, lib = _opened([_spec(first_bytes), _spec(second_bytes, number=2)])
    try:
        first = port.get_frame(100)
        decoded = decode_image(first.extras["sdk_frame"])
        assert isinstance(api.last_raw.image, bytearray)
        assert first.data is api.last_raw.image
        assert first.extras["sdk_frame"].image is first.data
        assert decoded.flags.writeable
        assert np.shares_memory(decoded, np.frombuffer(first.data, dtype=np.uint8))
        assert decoded.tolist() == [[0, 1, 2, 3], [4, 5, 6, 7]]

        decoded[0, 0] = 123
        assert first.data[0] == 123
        assert ctypes.string_at(lib.image_buf, 8) == first_bytes
        second = port.get_frame(100)
        assert second.data is api.last_raw.image
        assert second.data == second_bytes
        assert decoded.tolist() == [[123, 1, 2, 3], [4, 5, 6, 7]]
        assert not np.shares_memory(decoded, np.frombuffer(second.data, dtype=np.uint8))
    finally:
        port.close()


def test_jpeg_shares_encoded_buffer_through_port_and_decodes_same_pixels():
    pixels = np.arange(64, dtype=np.uint8).reshape((8, 8))
    ok, encoded = cv2.imencode(".jpg", pixels)
    assert ok
    data = encoded.tobytes()
    port, api, _ = _opened([_spec(data, pixel=PIX_JPEG, width=8, height=8)])
    try:
        raw = port.get_frame(100)
        frame = raw.extras["sdk_frame"]
        assert raw.data is api.last_raw.image is frame.image
        actual = decode_image(frame)
        expected = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
        assert np.array_equal(actual, expected)
        assert actual.flags.writeable
        assert not np.shares_memory(actual, np.frombuffer(raw.data, dtype=np.uint8))
        actual[0, 0] = 99
        assert raw.data == data
    finally:
        port.close()


def test_legacy_bytes_frame_still_decodes_writable_mono8():
    frame = frame_from_raw(make_raw([], width=4, height=2, pixel=PIX_MONO8, image=bytes(range(8))))
    # Direct constructor calls can still supply immutable bytes.
    frame = replace(frame, image=bytes(frame.image))
    output = decode_image(frame)
    assert output.flags.writeable
    output[0, 0] = 123
    assert frame.image[0] == 0


def benchmark_frame_copies():
    """Run manually with python -m Services.code_reader.tests.test_frame_copies."""
    import gc
    import json
    import statistics
    import time
    import tracemalloc

    w, h = 1280, 1024
    count, warmup = 300, 30
    cv2.setNumThreads(1)
    pixels = np.random.default_rng(42).integers(0, 256, (h, w), dtype=np.uint8)
    encoded = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 40])[1].tobytes()
    for label, payload, pix in [("mono8", pixels.tobytes(), PIX_MONO8), ("jpeg", encoded, PIX_JPEG)]:
        # The fake deliberately writes every payload into the same SDK buffer.
        specs = [_spec(payload, pixel=pix, number=i + 1, width=w, height=h) for i in range(count + warmup + 1)]
        port, _, lib = _opened(specs)
        lib.image_buf = ctypes.create_string_buffer(len(payload))
        stages = [[], [], []]
        try:
            for i in range(count + warmup):
                begin = time.perf_counter_ns()
                raw = port.get_frame(100)
                captured = time.perf_counter_ns()
                decoded = decode_image(raw.extras["sdk_frame"])
                end = time.perf_counter_ns()
                if i >= warmup:
                    for stage, elapsed in zip(stages, (captured - begin, end - captured, end - begin), strict=True):
                        stage.append(elapsed / 1e6)
                del raw, decoded
                lib.calls.clear()
            gc.collect()
            tracemalloc.start()
            raw = port.get_frame(100)
            decoded = decode_image(raw.extras["sdk_frame"])
            usage = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            del raw, decoded
            timings = {
                name: {
                    "p50": round(statistics.median(stage), 3),
                    "p95": round(sorted(stage)[int(len(stage) * 0.95) - 1], 3),
                }
                for name, stage in zip(("get_frame", "decode", "total"), stages, strict=True)
            }
            print(
                json.dumps(
                    {
                        "kind": label,
                        "bytes": len(payload),
                        "frames": count,
                        "ms": timings,
                        "traced_current_bytes": usage[0],
                        "traced_peak_bytes": usage[1],
                    }
                )
            )
        finally:
            port.close()


if __name__ == "__main__":
    benchmark_frame_copies()
