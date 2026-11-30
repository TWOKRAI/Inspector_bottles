"""Hazard-тесты автора: удержание буферных кадров frame_saver (карточка 2026-11-30_save-now-buffer_task).

Дополняют слепую приёмку B1-B14: восстановление удалённой папки, сбой скана, ошибки после записи картинки,
негодный кадр в голове буфера, кадр ``None``, shutdown после неудачного configure, замок сброса на data-потоке.
Каждый вызов плагина идёт в daemon-потоке с дедлайном. Ожидаемые значения — литералы.
"""

from __future__ import annotations

import shutil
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
BLOCKED_PROBE_S = 0.5


class _Registers:
    def __init__(self, register: FrameSaverRegisters) -> None:
        self.register = register

    def get_register(self, name: str) -> FrameSaverRegisters | None:
        return self.register if name == "frame_saver" else None


def _ctx(out_dir: Path, **config: Any) -> MagicMock:
    ctx = MagicMock()
    ctx.config = {
        "output_dir": str(out_dir),
        "subfolder_by_date": False,
        "image_format": "png",
        "filename_prefix": "img",
        "index_padding": 4,
        **config,
    }
    ctx.registers = _Registers(FrameSaverRegisters())
    return ctx


def _saver(out_dir: Path, **config: Any) -> FrameSaverPlugin:
    plugin = FrameSaverPlugin()
    plugin.configure(_ctx(out_dir, **config))
    return plugin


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


def _item(value: int, **extra: Any) -> dict:
    return {"frame": np.full((4, 4, 3), value, dtype=np.uint8), **extra}


def _feed(plugin: FrameSaverPlugin, *items: dict) -> None:
    for item in items:
        _call(plugin.process, [item])


def _save_now(plugin: FrameSaverPlugin) -> dict:
    return _call(plugin._cmd_save_now, {})


def _pending(plugin: FrameSaverPlugin) -> int:
    return _call(plugin._cmd_get_stats, {})["pending"]


def _images(folder: Path) -> list[tuple[str, int]]:
    """(имя, значение пикселя) всех картинок папки в порядке имён."""
    out: list[tuple[str, int]] = []
    for path in sorted(folder.glob("*.png")):
        image = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        out.append((path.name, int(image[0, 0, 0])))
    return out


def _health_contexts(plugin: FrameSaverPlugin) -> list[str | None]:
    return [c.kwargs.get("context") for c in plugin._ctx.health.report_error.call_args_list]


def test_deleted_folder_is_recreated_by_next_save(tmp_path):
    """Папку удалили после удачной записи — следующий save_now создаёт её и пишет кадр."""
    out = tmp_path / "out"
    plugin = _saver(out, save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, _item(1))
    assert _save_now(plugin)["saved"] == 1
    shutil.rmtree(out)
    _feed(plugin, _item(2))

    reply = _save_now(plugin)

    assert reply == {"status": "ok", "saved": 1, "total": 2}
    assert _images(out) == [("img_0002.png", 2)]
    assert _pending(plugin) == 0


def test_failed_scan_does_not_mark_folder_as_scanned(tmp_path):
    """Скан новой папки один раз бросил OSError — следующая запись идёт после максимума на диске.

    Сначала удачная запись в другую папку: иначе ``_cur_name is None`` и ветка смены префикса/формата
    пересканирует сама, маскируя папку, ошибочно отмеченную как разобранная.
    """
    out = tmp_path / "out"
    out.mkdir()
    cv2.imwrite(str(out / "img_0007.png"), _item(7)["frame"])
    plugin = _saver(tmp_path / "before", save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, _item(9))
    assert _save_now(plugin)["saved"] == 1
    plugin._reg.output_dir = str(out)
    original = plugin._scan_last_index
    scans: list[Path] = []

    def failing_once(d: Path, prefix: str, ext: str) -> int:
        scans.append(d)
        if len(scans) == 1:
            raise OSError("scan failed")
        return original(d, prefix, ext)

    plugin._scan_last_index = failing_once
    _feed(plugin, _item(1))

    first = _save_now(plugin)
    second = _save_now(plugin)

    assert first["status"] == "error"
    assert first["failed"] == 1
    assert second["status"] == "ok"
    assert _images(out) == [("img_0007.png", 7), ("img_0008.png", 1)]


def test_sidecar_failure_after_image_does_not_return_frame(tmp_path):
    """_write_sidecar бросает после записи картинки — save_now не бросает, кадр записан, дубля нет."""
    out = tmp_path / "out"
    plugin = _saver(out, save_mode="trigger", buffer_mode="accumulate", write_sidecar=True)
    plugin._write_sidecar = MagicMock(side_effect=RuntimeError("sidecar boom"))
    _feed(plugin, _item(1))

    reply = _save_now(plugin)

    assert plugin._write_sidecar.call_count == 1, "сбой sidecar не внедрён"
    assert reply == {"status": "ok", "saved": 1, "total": 1}
    assert _pending(plugin) == 0
    assert _images(out) == [("img_0001.png", 1)]
    assert "frame_saver.sidecar" in _health_contexts(plugin)


def test_one_dimensional_frame_does_not_raise_after_image_written(tmp_path):
    """imencode принимает 1-D массив: картинка записана, значит save_now не бросает и кадр не повторяется."""
    out = tmp_path / "out"
    plugin = _saver(out, save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, {"frame": np.full((4,), 9, dtype=np.uint8)})

    reply = _save_now(plugin)

    assert reply == {"status": "ok", "saved": 1, "total": 1}
    assert _pending(plugin) == 0
    assert [name for name, _ in _images(out)] == ["img_0001.png"]


def test_bad_frame_id_at_head_does_not_block_frames_behind(tmp_path):
    """frame_id="a1" в голове буфера — ошибка записи только этого кадра."""
    out = tmp_path / "out"
    plugin = _saver(out, save_mode="trigger", buffer_mode="accumulate", index_source="frame_id")
    _feed(plugin, _item(1, frame_id="a1"), _item(2, frame_id=5), _item(3, frame_id=6))

    reply = _save_now(plugin)

    assert reply["status"] == "error"
    assert reply["saved"] == 2
    assert reply["failed"] == 1
    assert _images(out) == [("img_0005.png", 2), ("img_0006.png", 3)]
    assert _pending(plugin) == 1
    assert "frame_saver.write" in _health_contexts(plugin)


def test_infinite_frame_id_at_head_does_not_block_frames_behind(tmp_path):
    """frame_id=inf в голове буфера (OverflowError из int) — ошибка записи только этого кадра."""
    out = tmp_path / "out"
    plugin = _saver(out, save_mode="trigger", buffer_mode="accumulate", index_source="frame_id")
    _feed(plugin, _item(1, frame_id=float("inf")), _item(2, frame_id=5))

    reply = _save_now(plugin)

    assert reply["status"] == "error"
    assert reply["saved"] == 1
    assert reply["failed"] == 1
    assert _images(out) == [("img_0005.png", 2)]
    assert _pending(plugin) == 1
    assert "frame_saver.write" in _health_contexts(plugin)


def test_none_frame_is_neither_returned_nor_counted(tmp_path):
    """Кадр None из буфера не входит ни в saved, ни в failed и не возвращается."""
    bad = tmp_path / "not_a_dir"
    bad.write_bytes(b"ordinary file")
    plugin = _saver(bad, save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, {"frame": None}, _item(1))

    reply = _save_now(plugin)

    assert reply["saved"] == 0
    assert reply["failed"] == 1
    assert _pending(plugin) == 1


def test_none_frame_in_unwritten_rest_is_not_returned(tmp_path):
    """Исключение из цикла: в буфер возвращается только остаток с кадром, None отброшен."""
    plugin = _saver(tmp_path / "out", save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, _item(1), {"frame": None})
    plugin._save_frame = MagicMock(side_effect=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        _save_now(plugin)

    assert _pending(plugin) == 1


def test_shutdown_after_failed_configure_does_not_raise(tmp_path):
    """configure упал на проверке sidecar_keys — фреймворк всё равно зовёт shutdown."""
    ctx = _ctx(tmp_path / "out", save_mode="trigger", sidecar_keys="frame")
    plugin = FrameSaverPlugin()
    with pytest.raises(ValueError, match="sidecar_keys"):
        plugin.configure(ctx)

    _call(plugin.shutdown, ctx)


class _HookOnFirstRelease:
    """Замок сброса с hook после первого освобождения: окно «сброс кончился — ответ ещё не собран»."""

    def __init__(self, inner: Any, hook: Callable[[], Any]) -> None:
        self._inner = inner
        self._hook: Callable[[], Any] | None = hook

    def __enter__(self) -> None:
        self._inner.acquire()

    def __exit__(self, *exc: object) -> None:
        self._inner.release()
        hook, self._hook = self._hook, None
        if hook is not None:
            hook()


def test_reply_pending_is_taken_before_next_flush_can_drain_buffer(tmp_path):
    """Второй сброс забирает буфер сразу после первого — в ответе первого всё равно его остаток."""
    bad = tmp_path / "not_a_dir"
    bad.write_bytes(b"ordinary file")
    good = tmp_path / "good"
    plugin = _saver(bad, save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, _item(1), _item(2))

    def second_flush() -> None:
        plugin._reg.output_dir = str(good)
        plugin._flush_buffer()

    plugin._flush_lock = _HookOnFirstRelease(plugin._flush_lock, second_flush)

    reply = _save_now(plugin)

    assert _images(good) == [("img_0001.png", 1), ("img_0002.png", 2)], "второй сброс не забрал буфер"
    assert reply["message"] == "не записано кадров: 2; в буфере сейчас: 2"


def test_shutdown_logs_lost_frames_when_final_flush_raises(tmp_path):
    """Финальный сброс бросил — исключение идёт дальше, но число потерянных кадров в логе есть."""
    plugin = _saver(tmp_path / "out", save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, _item(1), _item(2), _item(3))
    plugin._save_frame = MagicMock(side_effect=MemoryError("no memory"))

    with pytest.raises(MemoryError, match="no memory"):
        _call(plugin.shutdown, plugin._ctx)

    messages = [str(c.args[0]) for c in plugin._ctx.log_error.call_args_list]
    assert len([m for m in messages if "потеряны буферные кадры при остановке: 3" in m]) == 1, messages


def test_clean_shutdown_does_not_log_loss(tmp_path):
    """Финальный сброс записал всё — строки о потерянных кадрах в логе нет."""
    out = tmp_path / "out"
    plugin = _saver(out, save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, _item(1), _item(2))

    _call(plugin.shutdown, plugin._ctx)

    assert _images(out) == [("img_0001.png", 1), ("img_0002.png", 2)]
    messages = [str(c.args[0]) for c in plugin._ctx.log_error.call_args_list]
    assert [m for m in messages if "потеряны" in m] == []


def test_trigger_edge_waits_for_running_save_now(tmp_path):
    """Фронт триггера на data-потоке ждёт идущий save_now: кадр 3 не обгоняет кадры 1 и 2."""
    out = tmp_path / "out"
    plugin = _saver(out, save_mode="trigger", buffer_mode="accumulate")
    _feed(plugin, _item(1), _item(2))
    original = plugin._save_frame
    entered = threading.Event()
    release = threading.Event()

    def wrapped(item: dict) -> dict | None:
        if threading.current_thread().name == "system":
            entered.set()
            release.wait(JOIN_DEADLINE_S)
        return original(item)

    plugin._save_frame = wrapped
    system = threading.Thread(target=plugin._cmd_save_now, args=({},), name="system", daemon=True)
    data = threading.Thread(target=plugin.process, args=([{"trigger": True}],), name="data", daemon=True)
    try:
        system.start()
        assert entered.wait(JOIN_DEADLINE_S), "save_now не дошёл до _save_frame"
        _feed(plugin, _item(3))
        data.start()
        data.join(BLOCKED_PROBE_S)
        waited = data.is_alive()
    finally:
        release.set()
    system.join(JOIN_DEADLINE_S)
    data.join(JOIN_DEADLINE_S)

    assert not system.is_alive() and not data.is_alive()
    assert waited, "фронт триггера не ждал идущий сброс"
    assert _images(out) == [("img_0001.png", 1), ("img_0002.png", 2), ("img_0003.png", 3)]
