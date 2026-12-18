"""C3.4: retain legacy rendered pixels and isolate input without a redundant gray copy."""

from __future__ import annotations

import hashlib

import cv2
import numpy as np
import pytest

from Plugins.render.overlay_draw.tests.test_gray_and_scale import _render


@pytest.mark.parametrize(
    "kind,expected_sha256",
    [
        ("gray", "2e268b55c84dadebc1467842ec9c4952d339faaf4593466f97ea11e185ae5734"),
        ("gray3", "2e268b55c84dadebc1467842ec9c4952d339faaf4593466f97ea11e185ae5734"),
        ("bgr", "81718d3736990025349b26fb6bd5ded2b3e98432893edb950f87b8ed7e9b10d3"),
    ],
)
def test_overlay_copy_and_pixels_match_legacy(kind, expected_sha256, monkeypatch):
    # Hashes measured from 572d688d2's pre-optimization implementation, which copied
    # even a gray image before cvtColor. Only fixed lines and circles are drawn.
    gray = np.arange(12 * 15, dtype=np.uint8).reshape((12, 15))
    if kind == "gray":
        frame = gray
    elif kind == "gray3":
        frame = gray[:, :, None]
    else:
        frame = np.stack([gray, gray // 2, gray[::-1]], axis=2)
    original = frame.copy()
    overlay = {
        "lines": [{"p1": [1, 1], "p2": [13, 1], "color": [20, 30, 40], "thickness": 1}],
        "points": [{"xy": [7, 6], "color": [200, 100, 50], "radius": 2}],
    }

    original_cvt = cv2.cvtColor
    conversions = []

    def observe_conversion(src, *args, **kwargs):
        conversions.append(src)
        return original_cvt(src, *args, **kwargs)

    monkeypatch.setattr(cv2, "cvtColor", observe_conversion)
    output = _render(frame, overlay)
    assert hashlib.sha256(output.tobytes()).hexdigest() == expected_sha256
    if kind.startswith("gray"):
        assert len(conversions) == 1
        assert conversions[0] is frame
    else:
        assert not conversions
    assert not np.shares_memory(output, frame)
    output[0, 0] = 255
    assert np.array_equal(frame, original)
