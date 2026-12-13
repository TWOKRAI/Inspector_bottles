"""Тесты тестового Modbus-slave сервера.

``format_recv`` и ``trace_write`` — чистая логика, тестируется без pymodbus
(PDU подменяется duck-typed заглушкой). Реальный round-trip (запустить сервер +
записать клиентом) помечен importorskip и пропускается без pymodbus.
"""

from __future__ import annotations

import types

import pytest

from Services.modbus.server import format_recv, trace_write


def test_format_recv_basic() -> None:
    assert format_recv(100, [640, 480, 1234], ts="16:21:07") == ("[16:21:07] recv holding[100..102] = [640, 480, 1234]")


def test_format_recv_single_value() -> None:
    assert format_recv(5, [42], ts="00:00:00") == "[00:00:00] recv holding[5..5] = [42]"


def test_format_recv_uses_current_time_when_none() -> None:
    s = format_recv(0, [1, 2])
    assert "recv holding[0..1] = [1, 2]" in s
    assert s.startswith("[") and "]" in s


def _pdu(function_code: int, address: int, registers: list[int]) -> types.SimpleNamespace:
    """Duck-typed заглушка PDU (как у pymodbus write-запросов)."""
    return types.SimpleNamespace(function_code=function_code, address=address, registers=registers)


def test_trace_write_logs_incoming_multiple() -> None:
    out: list[str] = []
    pdu = _pdu(16, 100, [640, 480, 1234])
    result = trace_write(False, pdu, emit=out.append)
    assert result is pdu  # фильтр обязан вернуть pdu без изменений
    assert len(out) == 1
    assert "recv holding[100..102] = [640, 480, 1234]" in out[0]


def test_trace_write_logs_incoming_single() -> None:
    out: list[str] = []
    trace_write(False, _pdu(6, 5, [42]), emit=out.append)
    assert len(out) == 1
    assert "recv holding[5..5] = [42]" in out[0]


def test_trace_write_skips_outgoing() -> None:
    out: list[str] = []
    trace_write(True, _pdu(16, 100, [1, 2, 3]), emit=out.append)
    assert out == []


def test_trace_write_skips_non_write_fc() -> None:
    out: list[str] = []
    trace_write(False, _pdu(3, 100, [1, 2, 3]), emit=out.append)  # FC=03 read
    assert out == []


def test_real_roundtrip_server_receives_write() -> None:
    """Keep the blocking loopback server in an owned process with bounded teardown."""
    pytest.importorskip("pymodbus")

    import socket
    import subprocess
    import sys
    import time

    from pymodbus.client import ModbusTcpClient

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = ModbusTcpClient(host="127.0.0.1", port=port, timeout=3)
    server = subprocess.Popen(
        [sys.executable, "-u", "-m", "Services.modbus.server", "--tcp", f"127.0.0.1:{port}", "--size", "300"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        deadline = time.monotonic() + 8
        while not client.connect():
            assert server.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        rr = client.write_registers(100, [640, 480, 1234], device_id=1)
        assert not rr.isError()
    finally:
        client.close()
        server.kill()
        captured, _ = server.communicate(timeout=5)
    assert b"recv holding[100..102] = [640, 480, 1234]" in captured
