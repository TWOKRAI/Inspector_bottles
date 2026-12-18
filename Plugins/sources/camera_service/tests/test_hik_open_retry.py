"""Regression: initial busy open retries use the same common owner (not SDK mocks)."""

from __future__ import annotations

import sys
import threading

import pytest

from Plugins.sources.camera_service.backends import hikvision
from Services.camera_device.interface import PortError
from Services.camera_device.testing.fake_port import make_port


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="MVS platform")
@pytest.mark.parametrize(("failures", "expected_attempts", "running"), [(0, 1, True), (2, 3, True), (3, 3, False)])
def test_initial_open_retries(monkeypatch, failures, expected_attempts, running):
    port = make_port(frame_period_s=0.025)
    original_open = port.open
    calls = []

    def scripted(ident):
        calls.append(threading.get_ident())
        if len(calls) <= failures:
            raise PortError("busy", "open")
        original_open(ident)

    monkeypatch.setattr(port, "open", scripted)
    monkeypatch.setattr(hikvision, "make_port", lambda: port)
    monkeypatch.setattr(hikvision.HikvisionBackend, "_RETRY_DELAY", 0.02)
    backend = hikvision.HikvisionBackend()
    try:
        backend.start()
        assert len(calls) == expected_attempts
        assert backend._running is running
        assert len(set(calls)) == 1
        assert calls[0] != threading.get_ident()
    finally:
        backend.close()
    assert port.sdk.refs == port.open_handles == 0
