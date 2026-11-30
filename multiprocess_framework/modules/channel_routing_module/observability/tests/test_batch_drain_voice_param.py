"""Hazard-тесты голоса вытеснения ``BatchDrainWorker``: ``write(..., voice=False)`` и ``voice_overflow()``.

Зовущий ``write`` под своим замком не может отдавать голос изнутри: голос идёт в обработчики логов, а
обработчик вправе писать обратно и ждать этот замок. ``voice=False`` переносит голос к зовущему: в ответе
``"overflowed": True``, голос — :meth:`BatchDrainWorker.voice_overflow`. Умолчание — прежнее поведение.
"""

from __future__ import annotations

import logging
import threading

import pytest

from multiprocess_framework.modules.channel_routing_module.observability.batch_drain import BatchDrainWorker
from multiprocess_framework.modules.logger_module.core.windowed_voice import reset_process_voices


class _OverflowLines(logging.Handler):
    """Строки голоса о вытеснении, дошедшие до корневого логгера."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if "переполнена" in message:
            self.lines.append(message)


@pytest.fixture
def lines():
    handler = _OverflowLines()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler.lines
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        reset_process_voices()


@pytest.mark.parametrize("overflow", ["drop_oldest", "drop_newest"])
def test_voice_false_moves_overflow_voice_to_caller(lines, overflow):
    gate = threading.Event()
    taken = threading.Event()

    def sink(chunk: list) -> int:
        taken.set()
        gate.wait(10.0)  # потолок: поток дренажа не висит вечно
        return len(chunk)

    worker = BatchDrainWorker(
        sink, 1, counter_name="evicted", overflow=overflow, name=f"voice57_{overflow}", flush_interval_sec=0.01
    )
    try:
        worker.write({"n": 0})
        assert taken.wait(5.0), "дренаж не забрал первую запись"
        assert "overflowed" not in worker.write({"n": 1})  # очередь полна, вытеснения ещё нет

        reset_process_voices()
        lines.clear()
        quiet = worker.write({"n": 2}, voice=False)
        assert quiet.get("overflowed") is True
        assert lines == [], "voice=False: голос в write прозвучал"
        worker.voice_overflow()
        assert len(lines) == 1, lines

        reset_process_voices()
        lines.clear()
        loud = worker.write({"n": 3})
        assert "overflowed" not in loud, "умолчание: ответ прежний"
        assert len(lines) == 1, lines
    finally:
        gate.set()
        worker.close(2.0)
