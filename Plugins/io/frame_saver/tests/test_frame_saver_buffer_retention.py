"""Слепая приёмка: frame_saver не теряет буферные кадры (карточка 2026-11-30_save-now-buffer_task, REDS B1-B14).

Написано ДО реализации по разделу DESIGN карточки. Проверяются наблюдаемые эффекты: файлы на диске, ответ команды,
get_stats, log_error и health-отчёты. Содержимое буфера наблюдается тем, что следующий сброс пишет его в годную папку.
Единственный шов на экземпляре — обёртка ``_save_frame`` (назван в карточке).

«Негодный output_dir» — путь, где лежит обычный файл. Кадры различаются значением пикселя (png без потерь).
Каждый вызов плагина идёт в daemon-потоке с дедлайном: двойной захват lock даёт красный тест, а не зависание.
Ожидаемые значения — литералы из карточки.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest

from Plugins.io.frame_saver.plugin import FrameSaverPlugin
from Plugins.io.frame_saver.registers import FrameSaverRegisters

JOIN_DEADLINE_S = 5.0
SECOND_FLUSH_ENTRY_S = 0.5


class _Registers:
    """Менеджер регистров с одним managed-регистром frame_saver."""

    def __init__(self, register: FrameSaverRegisters) -> None:
        self.register = register

    def get_register(self, name: str) -> FrameSaverRegisters | None:
        return self.register if name == "frame_saver" else None


class _Saver:
    """Плагин, его живой регистр и mock-контекст; все вызовы — с дедлайном."""

    def __init__(self, out_dir: Path, **config: Any) -> None:
        self.register = FrameSaverRegisters()
        self.ctx = MagicMock()
        self.ctx.config = {
            "output_dir": str(out_dir),
            "subfolder_by_date": False,
            "image_format": "png",
            **config,
        }
        self.ctx.registers = _Registers(self.register)
        self.plugin = FrameSaverPlugin()
        self.plugin.configure(self.ctx)

    def feed(self, *values: int) -> None:
        """Кадры с заданными значениями пикселя, по одному вызову process() на кадр."""
        for value in values:
            _call(self.plugin.process, [_frame(value)])

    def save_now(self) -> dict:
        return _call(self.plugin._cmd_save_now, {})

    def stats(self) -> dict:
        return _call(self.plugin._cmd_get_stats, {})

    def point_to(self, out_dir: Path) -> None:
        """Сменить output_dir так, как это делает живой set_register."""
        self.register.output_dir = str(out_dir)

    def health_contexts(self) -> list[str | None]:
        return [c.kwargs.get("context") for c in self.ctx.health.report_error.call_args_list]

    def error_messages(self) -> list[str]:
        return [str(c.args[0]) for c in self.ctx.log_error.call_args_list]


def _frame(value: int) -> dict:
    return {"frame": np.full((4, 4, 3), value, dtype=np.uint8)}


def _call(fn: Callable[..., Any], *args: Any) -> Any:
    """Вызов в daemon-потоке: зависание даёт красный тест, исключение пробрасывается как есть."""
    result: list[Any] = []
    errors: list[BaseException] = []

    def target() -> None:
        try:
            result.append(fn(*args))
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в тест как есть
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(JOIN_DEADLINE_S)
    assert not thread.is_alive(), f"вызов не вернулся за {JOIN_DEADLINE_S} с"
    if errors:
        raise errors[0]
    return result[0]


def _bad_dir(tmp_path: Path) -> Path:
    """Негодный output_dir: на этом пути лежит обычный файл."""
    path = tmp_path / "not_a_dir"
    path.write_bytes(b"ordinary file")
    return path


def _values(folder: Path, pattern: str = "*.png") -> list[int]:
    """Значения пикселя картинок в порядке имён файлов (нет папки — пустой список)."""
    out: list[int] = []
    for path in sorted(folder.glob(pattern)):
        image = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        out.append(int(image[0, 0, 0]))
    return out


def _feed_during_first_save(saver: _Saver, *values: int) -> list[int]:
    """Обёртка _save_frame: после первого вызова подать кадры в process(). Возвращает журнал вызовов."""
    original = saver.plugin._save_frame
    calls: list[int] = []

    def wrapped(item: dict) -> dict | None:
        calls.append(int(item["frame"][0, 0, 0]))
        first = len(calls) == 1
        meta = original(item)
        if first:
            for value in values:
                saver.plugin.process([_frame(value)])
        return meta

    saver.plugin._save_frame = wrapped
    return calls


def test_b1_unwritable_dir_keeps_all_frames_and_reports_error(tmp_path):
    """B1: accumulate, 3 кадра, негодная папка -> ответ error, все 3 кадра остаются в буфере."""
    bad = _bad_dir(tmp_path)
    saver = _Saver(bad, save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2, 3)

    reply = saver.save_now()

    assert reply["status"] == "error"
    assert reply["saved"] == 0
    assert reply["failed"] == 3
    assert reply["total"] == 0
    assert reply["message"] == "не записано кадров: 3; в буфере сейчас: 3"
    stats = saver.stats()
    assert stats["pending"] == 3
    assert stats["total_errors"] == 3
    assert "frame_saver.write" in saver.health_contexts()
    assert any("not_a_dir" in message for message in saver.error_messages())


def test_b2_retry_after_dir_fixed_writes_frames_in_order(tmp_path):
    """B2: после неудачи output_dir стал годным -> те же 3 кадра на диске в прежнем порядке."""
    good = tmp_path / "good"
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2, 3)
    saver.save_now()

    saver.point_to(good)
    reply = saver.save_now()

    assert reply["status"] == "ok"
    assert reply["saved"] == 3
    assert reply["total"] == 3
    assert _values(good) == [1, 2, 3]
    assert saver.stats()["pending"] == 0


def test_b3_only_failed_frame_stays_and_is_written_next_time(tmp_path, monkeypatch):
    """B3: запись второго из трёх падает (OSError) -> в буфере он один, следующий save_now пишет именно его."""
    good = tmp_path / "good"
    saver = _Saver(good, save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2, 3)
    real_write_bytes = Path.write_bytes
    writes: list[Path] = []

    def failing_second_write(self: Path, data: bytes) -> int:
        writes.append(self)
        if len(writes) == 2:
            raise OSError("disk full")
        return real_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", failing_second_write)

    reply = saver.save_now()

    assert len(writes) >= 2, "сбой записи не был внедрён"
    assert reply["status"] == "error"
    assert reply["saved"] == 2
    assert reply["failed"] == 1
    assert reply["total"] == 2
    assert reply["message"] == "не записано кадров: 1; в буфере сейчас: 1"
    assert saver.stats()["pending"] == 1
    assert _values(good) == [1, 3]

    retry = saver.save_now()

    assert retry["status"] == "ok"
    assert retry["saved"] == 1
    assert retry["total"] == 3
    assert _values(good) == [1, 3, 2]
    assert saver.stats()["pending"] == 0


def test_b4_last_mode_newer_frame_replaces_retained_one(tmp_path):
    """B4: last, неудача -> pending 1; новый кадр вытесняет удержанный, на диске только новый."""
    good = tmp_path / "good"
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="last")
    saver.feed(1)

    saver.save_now()

    assert saver.stats()["pending"] == 1

    saver.feed(2)
    saver.point_to(good)
    saver.save_now()

    assert _values(good) == [2]
    assert saver.stats()["pending"] == 0


def test_b5_accumulate_retained_frames_are_evicted_by_buffer_size(tmp_path):
    """B5: buffer_size=3, после неудачи ещё 2 кадра -> вытеснены самые старые, на диске 3, 4, 5."""
    good = tmp_path / "good"
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="accumulate", buffer_size=3)
    saver.feed(1, 2, 3)
    saver.save_now()
    saver.feed(4, 5)

    assert saver.stats()["pending"] == 3

    saver.point_to(good)
    saver.save_now()

    assert _values(good) == [3, 4, 5]


def test_b6_trigger_edge_with_unwritable_dir_does_not_raise_or_lose_frames(tmp_path):
    """B6: фронт триггера при негодной папке -> process() не бросает, pending не меняется, ошибки учтены."""
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2)
    assert saver.stats()["pending"] == 2

    _call(saver.plugin.process, [{"trigger": True}])

    stats = saver.stats()
    assert stats["pending"] == 2
    assert stats["total_errors"] > 0
    assert "frame_saver.write" in saver.health_contexts()


def test_b7_stream_with_unwritable_dir_counts_error_without_raising(tmp_path):
    """B7: stream, негодная папка -> process() не бросает, total_errors > 0, saved_count 0."""
    saver = _Saver(_bad_dir(tmp_path), save_mode="stream")

    saver.feed(1)

    stats = saver.stats()
    assert stats["total_errors"] > 0
    assert stats["saved_count"] == 0
    assert "frame_saver.write" in saver.health_contexts()


def test_b8_shutdown_with_unwritable_dir_logs_lost_frames_once(tmp_path):
    """B8: shutdown, 3 кадра, негодная папка -> не бросает, ровно одно сообщение о потере 3 кадров."""
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2, 3)

    _call(saver.plugin.shutdown, saver.ctx)

    lost = [m for m in saver.error_messages() if "потеряны буферные кадры при остановке: 3" in m]
    assert len(lost) == 1, saver.error_messages()


def test_b9_successful_reply_has_no_new_keys(tmp_path):
    """B9 (сторож, зелёный до правки): всё записалось -> в ответе ровно status, saved, total."""
    saver = _Saver(tmp_path / "good", save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2, 3)

    reply = saver.save_now()

    assert set(reply) == {"status", "saved", "total"}
    assert reply == {"status": "ok", "saved": 3, "total": 3}


def test_b10_frames_arriving_during_failed_flush_stay_behind_retained_ones(tmp_path):
    """B10: accumulate, buffer_size=3; во время сброса 1,2,3 приходят 4 и 5 -> в буфере [3, 4, 5]."""
    good = tmp_path / "good"
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="accumulate", buffer_size=3)
    saver.feed(1, 2, 3)
    calls = _feed_during_first_save(saver, 4, 5)

    saver.save_now()

    assert calls, "сброс не прошёл через _save_frame"
    del saver.plugin._save_frame
    assert saver.stats()["pending"] == 3
    saver.point_to(good)
    saver.save_now()
    assert _values(good) == [3, 4, 5]


def test_b11_last_mode_frame_arriving_during_failed_flush_wins(tmp_path):
    """B11: last, кадр 1; во время сброса приходит 2 -> в буфере [2]."""
    good = tmp_path / "good"
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="last")
    saver.feed(1)
    calls = _feed_during_first_save(saver, 2)

    saver.save_now()

    assert calls, "сброс не прошёл через _save_frame"
    del saver.plugin._save_frame
    assert saver.stats()["pending"] == 1
    saver.point_to(good)
    saver.save_now()
    assert _values(good) == [2]


def test_b12_exception_out_of_flush_keeps_unwritten_rest(tmp_path):
    """B12: второй вызов _save_frame бросает RuntimeError -> исключение идёт дальше, в буфере [2, 3]."""
    good = tmp_path / "good"
    saver = _Saver(good, save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2, 3)
    original = saver.plugin._save_frame
    calls: list[dict] = []

    def wrapped(item: dict) -> dict | None:
        calls.append(item)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return original(item)

    saver.plugin._save_frame = wrapped

    with pytest.raises(RuntimeError, match="boom"):
        saver.save_now()

    del saver.plugin._save_frame
    assert saver.stats()["pending"] == 2
    assert _values(good) == [1]
    saver.save_now()
    assert _values(good) == [1, 2, 3]


def test_b13_second_flush_does_not_reorder_buffer(tmp_path):
    """B13: два параллельных сброса при негодной папке -> порядок буфера [1, 2, 3, 4] сохранён.

    A забрал [1, 2] и стоит в _save_frame; приходят 3, 4; запущен B. Его входа в _save_frame ждём не дольше 0.5 с
    (с замком сброса он туда не попадает, пока A не закончил). Отпускаем A и дожидаемся, затем отпускаем B.
    """
    good = tmp_path / "good"
    saver = _Saver(_bad_dir(tmp_path), save_mode="trigger", buffer_mode="accumulate")
    saver.feed(1, 2)
    original = saver.plugin._save_frame
    entered = {"A": threading.Event(), "B": threading.Event()}
    release = {"A": threading.Event(), "B": threading.Event()}
    errors: dict[str, BaseException] = {}

    def wrapped(item: dict) -> dict | None:
        name = threading.current_thread().name
        entered[name].set()
        if not release[name].wait(JOIN_DEADLINE_S):
            raise AssertionError(f"поток {name} не отпущен за {JOIN_DEADLINE_S} с")
        return original(item)

    def flush() -> None:
        try:
            saver.plugin._cmd_save_now({})
        except BaseException as exc:  # noqa: BLE001 — проверяется в главном потоке
            errors[threading.current_thread().name] = exc

    saver.plugin._save_frame = wrapped
    thread_a = threading.Thread(target=flush, name="A", daemon=True)
    thread_b = threading.Thread(target=flush, name="B", daemon=True)
    try:
        thread_a.start()
        assert entered["A"].wait(JOIN_DEADLINE_S), "сброс A не дошёл до _save_frame"
        saver.feed(3, 4)
        thread_b.start()
        entered["B"].wait(SECOND_FLUSH_ENTRY_S)  # оба исхода законны здесь; порядок буфера проверяется ниже
        release["A"].set()
        thread_a.join(JOIN_DEADLINE_S)
        assert not thread_a.is_alive(), "сброс A не вернулся"
        release["B"].set()
        thread_b.join(JOIN_DEADLINE_S)
        assert not thread_b.is_alive(), "сброс B не вернулся"
    finally:
        release["A"].set()
        release["B"].set()

    assert errors == {}
    del saver.plugin._save_frame
    assert saver.stats()["pending"] == 4
    saver.point_to(good)
    saver.save_now()
    assert _values(good) == [1, 2, 3, 4]


def test_b14_retention_walk_failure_does_not_fail_saved_frame(tmp_path, monkeypatch):
    """B14: обход базовой папки при retention бросает PermissionError -> кадр записан, save_now не бросает."""
    base = tmp_path / "good"
    saver = _Saver(base, save_mode="trigger", buffer_mode="accumulate", subfolder_by_date=True, max_days=3)
    saver.feed(1)
    real_iterdir = Path.iterdir
    walked: list[Path] = []

    def failing_base_iterdir(self: Path):
        if self == base.resolve():
            walked.append(self)
            raise PermissionError("access denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_base_iterdir)

    reply = saver.save_now()

    assert walked, "retention не обходил базовую папку — сбой не внедрён"
    assert reply["status"] == "ok"
    assert reply["saved"] == 1
    assert saver.stats()["pending"] == 0
    assert _values(base, "*/*.png") == [1]
    assert "frame_saver.retention" in saver.health_contexts()
