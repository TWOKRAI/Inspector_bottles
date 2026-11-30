"""Тесты рисков реализации: frame_saver не затирает кадры (карточка 2026-11-30_day1-capture-traps).

Дополняют слепую приёмку (test_frame_saver_overwrite.py) там, где её мало: проверка занятого имени по файловой
системе (а не по списку имён из скана), пересканирование без маскировки проверкой «имя занято», два потока
(process и save_now) над общей папкой, отказ самой проверки имени. Ожидаемые значения — литералы.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from Plugins.io.frame_saver import plugin as plugin_module
from Plugins.io.frame_saver.plugin import FrameSaverPlugin
from Plugins.io.frame_saver.registers import FrameSaverRegisters

JOIN_DEADLINE_S = 20.0


def _make_saver(out_dir: Path, **config) -> tuple[FrameSaverPlugin, FrameSaverRegisters, MagicMock]:
    """Плагин, пишущий в out_dir без папки даты, его живой регистр и ctx."""
    register = FrameSaverRegisters()
    ctx = MagicMock()
    ctx.config = {"output_dir": str(out_dir), "subfolder_by_date": False, "image_format": "png", **config}
    ctx.registers.get_register.side_effect = lambda name: register if name == "frame_saver" else None
    plugin = FrameSaverPlugin()
    plugin.configure(ctx)
    return plugin, register, ctx


def _frame_item() -> dict:
    return {"frame": np.zeros((4, 4, 3), dtype=np.uint8)}


def _start(target, errors: list[BaseException]) -> threading.Thread:
    """daemon-поток, исключение из которого не теряется."""

    def wrapper() -> None:
        try:
            target()
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в тест как есть
            errors.append(exc)

    thread = threading.Thread(target=wrapper, daemon=True)
    thread.start()
    return thread


def _join(*threads: threading.Thread) -> None:
    deadline = time.monotonic() + JOIN_DEADLINE_S
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
        assert not thread.is_alive(), f"поток не вернулся за {JOIN_DEADLINE_S} с"


def _save(plugin: FrameSaverPlugin) -> None:
    errors: list[BaseException] = []
    _join(_start(lambda: plugin.process([_frame_item()]), errors))
    if errors:
        raise errors[0]


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def _case_insensitive_fs(folder: Path) -> bool:
    probe = folder / "Probe.tmp_case"
    probe.write_bytes(b"x")
    found = (folder / "probe.tmp_case").exists()
    probe.unlink()
    return found


def test_taken_name_is_checked_on_disk_not_in_scanned_names(tmp_path):
    """A045_000001.png на диске, префикс a045: на NTFS это тот же файл -> пишется a045_000002.png."""
    if not _case_insensitive_fs(tmp_path):
        pytest.skip("файловая система различает регистр: это два разных имени")
    (tmp_path / "A045_000001.png").write_bytes(b"old-upper")
    plugin, _, _ = _make_saver(tmp_path, filename_prefix="a045")

    _save(plugin)

    assert (tmp_path / "A045_000001.png").read_bytes() == b"old-upper"
    assert _names(tmp_path) == ["A045_000001.png", "a045_000002.png"]


def test_prefix_change_rescans_beyond_first_free_number(tmp_path):
    """Только a045_000005.png на диске: после a000 -> a045 номер идёт от максимума (000006), а не в дыру (000002)."""
    (tmp_path / "a045_000005.png").write_bytes(b"old-5")
    plugin, register, _ = _make_saver(tmp_path, index_source="counter", filename_prefix="a000")

    _save(plugin)
    register.filename_prefix = "a045"
    _save(plugin)

    assert (tmp_path / "a045_000005.png").read_bytes() == b"old-5"
    assert _names(tmp_path) == ["a000_000001.png", "a045_000005.png", "a045_000006.png"]


def test_save_now_flush_concurrent_with_process_stream_saving(tmp_path, monkeypatch):
    """save_now сливает буфер из одного потока, process() сохраняет из другого: чужие файлы целы, счёт сходится.

    Перекрытие потоков гарантировано: буфер набран в trigger-режиме, поток process() стартует (в stream-режиме)
    только после первого кодирования внутри слива; кодирование замедлено, чтобы отдавать GIL.
    """
    plugin, register, ctx = _make_saver(tmp_path, buffer_mode="accumulate", buffer_size=30)
    _save(plugin)  # скан папки уже позади: дальше чужие файлы появляются «после скана»
    foreign = {"frame_000002.png": b"foreign-2", "frame_000005.png": b"foreign-5", "frame_000040.png": b"foreign-40"}
    for name, data in foreign.items():
        (tmp_path / name).write_bytes(data)

    register.save_mode = "trigger"
    for _ in range(30):
        _save(plugin)

    real_imencode = plugin_module.cv2.imencode
    flush_started = threading.Event()
    savers: list[str] = []

    def slow_imencode(*args, **kwargs):
        savers.append(threading.current_thread().name)
        flush_started.set()
        time.sleep(0.002)
        return real_imencode(*args, **kwargs)

    monkeypatch.setattr(plugin_module.cv2, "imencode", slow_imencode)
    errors: list[BaseException] = []
    flusher = _start(lambda: plugin._cmd_save_now({}), errors)
    assert flush_started.wait(JOIN_DEADLINE_S), "слив буфера не начался"
    register.save_mode = "stream"

    def feed() -> None:
        for _ in range(30):
            plugin.process([_frame_item()])

    producer = _start(feed, errors)
    _join(flusher, producer)

    assert errors == []
    assert len(set(savers)) == 2, "сохраняли не два потока — перекрытия не было"
    assert {name: (tmp_path / name).read_bytes() for name in foreign} == {
        "frame_000002.png": b"foreign-2",
        "frame_000005.png": b"foreign-5",
        "frame_000040.png": b"foreign-40",
    }
    stats = plugin._cmd_get_stats({})
    assert (stats["saved_count"], stats["total_errors"]) == (61, 0)
    assert len([n for n in _names(tmp_path) if n not in foreign]) == 61
    ctx.health.report_error.assert_not_called()


def test_failing_name_check_is_reported_not_raised(tmp_path, monkeypatch):
    """Проверка «имя занято» сама может упасть (сетевая папка): кадр не пишется, ошибка учтена, process() жив."""
    plugin, _, ctx = _make_saver(tmp_path)
    real_exists = Path.exists

    def broken_exists(self: Path, *args, **kwargs) -> bool:
        if self.parent == tmp_path.resolve():
            raise PermissionError("нет доступа")
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", broken_exists)
    _save(plugin)

    assert plugin._cmd_get_stats({})["total_errors"] == 1
    assert plugin._cmd_get_stats({})["saved_count"] == 0
    assert _names(tmp_path) == []
    ctx.health.report_error.assert_called_once()
