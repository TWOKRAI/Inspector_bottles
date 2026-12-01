"""Приёмка задачи 1.5j (слепой RED): строка останова ``otel_export`` называет записи в полёте (Р10).

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.5j.md`` и ``contract/diagnostics.md``,
разделы «Сводка потерь (задача 1.5j)» и «Литералы тестов 1.5j». Написано до реализации.
Стенд — ``test_f2_task24_acceptance.py``: настоящей сети нет, отправка подменена на классе экспортёра.
Все ожидаемые значения — литералы контракта.
"""

from __future__ import annotations

import threading

import pytest

from multiprocess_framework.modules.logger_module.core.windowed_voice import reset_process_voices
from Plugins.io.otel_export.tests.test_f2_task24_acceptance import (
    _boot,
    _call_with_deadline,
    _log_record,
    _patch_hanging_export,
)


@pytest.fixture(autouse=True)
def _fresh_voices():
    """Окна голосов — процессный синглтон."""
    reset_process_voices()
    yield
    reset_process_voices()


def test_otel_stop_names_in_flight(monkeypatch: pytest.MonkeyPatch):
    """Р10: отправка не ответила к сроку останова — 4 записи «в полёте», а не «потеряно»."""
    entered, release = threading.Event(), threading.Event()
    _patch_hanging_export(monkeypatch, entered, release)
    boot = _boot(monkeypatch, {"endpoint": "http://127.0.0.1:4318/v1/logs", "flush_timeout_ms": 200})
    try:
        records = [_log_record(f"m{i}", float(i)) for i in range(4)]  # 4 записи ОДНИМ конвертом
        boot.handler({"command": "observability.record", "data": {"records": records}})

        _call_with_deadline(lambda: boot.plugin._do_shutdown(boot.ctx), timeout=6.0, message="останов плагина")

        assert entered.is_set(), "стенд: отправка не позвана — в полёте ничего нет"
        snapshot = boot.plugin._queue_snapshot()
        assert snapshot.get("inflight_on_close") == 4, snapshot
        assert snapshot["lost_on_close"] == 0, snapshot

        flush_lines = [entry for entry in boot.service_logs if "otel flush:" in entry["msg"]]
        assert len(flush_lines) == 1, flush_lines
        assert flush_lines[0]["msg"].endswith("otel flush: 0 дожато, 0 потеряно, 4 в полёте на закрытии"), flush_lines
        assert flush_lines[0]["level"] == "warning", flush_lines

        stop_lines = [entry for entry in boot.service_logs if "otel_export: остановлен" in entry["msg"]]
        assert len(stop_lines) == 1, stop_lines
        assert "не дожато за 0.2 с) 4, из них в полёте 4" in stop_lines[0]["msg"], stop_lines
        assert stop_lines[0]["level"] == "warning", stop_lines
    finally:
        release.set()
