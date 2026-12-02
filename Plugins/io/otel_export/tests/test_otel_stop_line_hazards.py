"""Опасности автора 1.5j у строки останова ``otel_export`` (не слепой набор; Р10 — ``test_otel_inflight_on_close.py``).

Стенд — ``test_f2_task24_acceptance.py``: настоящей сети нет, записей в очереди нет.
"""

from __future__ import annotations

import pytest

from multiprocess_framework.modules.logger_module.core.windowed_voice import reset_process_voices
from Plugins.io.otel_export.tests.test_f2_task24_acceptance import _boot, _call_with_deadline
from Services.otel_export.interfaces import FlushOutcome


@pytest.fixture(autouse=True)
def _fresh_voices():
    """Окна голосов — процессный синглтон."""
    reset_process_voices()
    yield
    reset_process_voices()


def test_stop_line_without_drain_on_stop_reads_zero_in_flight(monkeypatch: pytest.MonkeyPatch):
    """K строки останова — состояние плагина с ``__init__``: без ``_drain_on_stop`` (он ставит K) — 0, не отказ.

    Ревью 1.5j, п. 3: ``shutdown`` читает ``_stop_inflight``, а ставит его только ``_drain_on_stop``.
    Подменённый (или переопределённый) ``_drain_on_stop`` его не ставит — обе строки останова обязаны
    выйти с K = 0.
    """
    boot = _boot(monkeypatch, {"endpoint": "http://127.0.0.1:4318/v1/logs", "flush_timeout_ms": 200})
    monkeypatch.setattr(boot.plugin, "_drain_on_stop", lambda: FlushOutcome(flushed=0, lost=0))

    _call_with_deadline(lambda: boot.plugin._do_shutdown(boot.ctx), timeout=6.0, message="останов без дожатия")

    flush_lines = [entry for entry in boot.service_logs if "otel flush:" in entry["msg"]]
    assert [entry["level"] for entry in flush_lines] == ["info"], flush_lines
    assert flush_lines[0]["msg"].endswith("otel flush: 0 дожато, 0 потеряно"), flush_lines

    stop_lines = [entry for entry in boot.service_logs if "otel_export: остановлен" in entry["msg"]]
    assert [entry["level"] for entry in stop_lines] == ["info"], stop_lines
    assert "(не дожато за 0.2 с) 0, счётчики" in stop_lines[0]["msg"], stop_lines
