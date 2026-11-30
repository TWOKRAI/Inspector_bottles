"""Слепая приёмка: frame_saver не затирает кадры (карточка 2026-11-30_day1-capture-traps, REDS F1-F8).

Написано ДО реализации по разделу DESIGN карточки. Проверяются только эффекты на диске: имена файлов и их байты.
Регистр — managed (``ctx.registers.get_register``): тест держит тот же объект и меняет поля так, как это делает
живой set_register. Каждый ``process()`` идёт в daemon-потоке с дедлайном: зацикливание поиска свободного имени
или двойной захват lock дают красный тест, а не зависание. Ожидаемые имена и данные — литералы из карточки.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np

from Plugins.io.frame_saver.plugin import FrameSaverPlugin
from Plugins.io.frame_saver.registers import FrameSaverRegisters

JOIN_DEADLINE_S = 5.0


class _Registers:
    """Менеджер регистров с одним managed-регистром frame_saver."""

    def __init__(self, register: FrameSaverRegisters) -> None:
        self.register = register

    def get_register(self, name: str) -> FrameSaverRegisters | None:
        return self.register if name == "frame_saver" else None


def _make_saver(out_dir: Path, **config) -> tuple[FrameSaverPlugin, FrameSaverRegisters]:
    """Плагин, пишущий в out_dir без папки даты, и его живой регистр."""
    register = FrameSaverRegisters()
    ctx = MagicMock()
    ctx.config = {"output_dir": str(out_dir), "subfolder_by_date": False, "image_format": "png", **config}
    ctx.registers = _Registers(register)
    plugin = FrameSaverPlugin()
    plugin.configure(ctx)
    return plugin, register


def _save(plugin: FrameSaverPlugin, **item_extra) -> None:
    """Один кадр через process() с дедлайном."""
    item = {"frame": np.zeros((4, 4, 3), dtype=np.uint8), **item_extra}
    errors: list[BaseException] = []

    def target() -> None:
        try:
            plugin.process([item])
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в тест как есть
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(JOIN_DEADLINE_S)
    assert not thread.is_alive(), f"process() не вернулся за {JOIN_DEADLINE_S} с"
    if errors:
        raise errors[0]


def _put(folder: Path, files: dict[str, bytes]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)


def _read(folder: Path, names: list[str]) -> dict[str, bytes]:
    return {name: (folder / name).read_bytes() for name in names}


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_f1_prefix_change_in_same_folder_does_not_overwrite(tmp_path):
    """F1: префикс сменили a000 -> a045 в той же папке -> новый a045_000004.png, три старых целы."""
    old = {"a045_000001.png": b"old-1", "a045_000002.png": b"old-2", "a045_000003.png": b"old-3"}
    _put(tmp_path, old)
    plugin, register = _make_saver(tmp_path, index_source="counter", filename_prefix="a000")

    _save(plugin)
    register.filename_prefix = "a045"
    _save(plugin)

    assert _read(tmp_path, ["a045_000001.png", "a045_000002.png", "a045_000003.png"]) == {
        "a045_000001.png": b"old-1",
        "a045_000002.png": b"old-2",
        "a045_000003.png": b"old-3",
    }
    assert _names(tmp_path) == [
        "a000_000001.png",
        "a045_000001.png",
        "a045_000002.png",
        "a045_000003.png",
        "a045_000004.png",
    ]


def test_f2_format_change_in_same_folder_does_not_overwrite(tmp_path):
    """F2: формат png -> jpeg в той же папке -> frame_000004.jpg, старые jpg целы."""
    old = {"frame_000001.jpg": b"old-1", "frame_000002.jpg": b"old-2", "frame_000003.jpg": b"old-3"}
    _put(tmp_path, old)
    plugin, register = _make_saver(tmp_path, image_format="png")

    _save(plugin)
    register.image_format = "jpeg"
    _save(plugin)

    assert _read(tmp_path, ["frame_000001.jpg", "frame_000002.jpg", "frame_000003.jpg"]) == {
        "frame_000001.jpg": b"old-1",
        "frame_000002.jpg": b"old-2",
        "frame_000003.jpg": b"old-3",
    }
    assert _names(tmp_path) == [
        "frame_000001.jpg",
        "frame_000001.png",
        "frame_000002.jpg",
        "frame_000003.jpg",
        "frame_000004.jpg",
    ]


def test_f3_file_that_appeared_after_first_save_is_not_overwritten(tmp_path):
    """F3: после первого сохранения кто-то положил frame_000002.png -> следующий кадр frame_000003.png."""
    plugin, _ = _make_saver(tmp_path)

    _save(plugin)
    assert _names(tmp_path) == ["frame_000001.png"]
    _put(tmp_path, {"frame_000002.png": b"foreign"})
    _save(plugin)

    assert (tmp_path / "frame_000002.png").read_bytes() == b"foreign"
    assert _names(tmp_path) == ["frame_000001.png", "frame_000002.png", "frame_000003.png"]


def test_f4_prefix_with_glob_characters_resumes_numbering(tmp_path):
    """F4: префикс a[1], на диске a[1]_000002.png -> первый сохранённый a[1]_000003.png."""
    _put(tmp_path, {"a[1]_000002.png": b"old-2"})
    plugin, _ = _make_saver(tmp_path, filename_prefix="a[1]")

    _save(plugin)

    assert (tmp_path / "a[1]_000002.png").read_bytes() == b"old-2"
    assert _names(tmp_path) == ["a[1]_000002.png", "a[1]_000003.png"]


def test_f5_format_change_keeps_both_sidecars(tmp_path):
    """F5: jpeg, затем png с write_sidecar -> два .json, у каждого данные своего кадра."""
    plugin, register = _make_saver(tmp_path, image_format="jpeg", write_sidecar=True)

    _save(plugin, sidecar={"track_id": 11})
    register.image_format = "png"
    _save(plugin, sidecar={"track_id": 22})

    assert _names(tmp_path) == [
        "frame_000001.jpg",
        "frame_000001.json",
        "frame_000002.json",
        "frame_000002.png",
    ]
    first = json.loads((tmp_path / "frame_000001.json").read_text(encoding="utf-8"))
    second = json.loads((tmp_path / "frame_000002.json").read_text(encoding="utf-8"))
    assert (first["track_id"], first["file"]) == (11, "frame_000001.jpg")
    assert (second["track_id"], second["file"]) == (22, "frame_000002.png")


def test_f6_frame_id_source_without_frame_id_does_not_overwrite(tmp_path):
    """F6: index_source=frame_id, в item нет frame_id, на диске frame_000001.png -> новый frame_000002.png."""
    _put(tmp_path, {"frame_000001.png": b"old-1"})
    plugin, _ = _make_saver(tmp_path, index_source="frame_id")

    _save(plugin)

    assert (tmp_path / "frame_000001.png").read_bytes() == b"old-1"
    assert _names(tmp_path) == ["frame_000001.png", "frame_000002.png"]


def test_f7_prefix_change_does_not_restart_numbering(tmp_path):
    """F7: папка буквы, префикс a000, затем a045 -> a000_000001.png и a045_000002.png (номер не заново)."""
    folder = tmp_path / "П"
    plugin, register = _make_saver(folder, filename_prefix="a000")

    _save(plugin)
    register.filename_prefix = "a045"
    _save(plugin)

    assert _names(folder) == ["a000_000001.png", "a045_000002.png"]


def test_f8_orphan_sidecar_is_not_overwritten(tmp_path):
    """F8: на диске только frame_000001.json -> новый кадр frame_000002.png, старый .json байт в байт."""
    old_json = b'{"track_id": 7, "mark": "old"}'
    _put(tmp_path, {"frame_000001.json": old_json})
    plugin, _ = _make_saver(tmp_path, write_sidecar=True)

    _save(plugin, sidecar={"track_id": 99})

    assert (tmp_path / "frame_000001.json").read_bytes() == b'{"track_id": 7, "mark": "old"}'
    assert _names(tmp_path) == ["frame_000001.json", "frame_000002.json", "frame_000002.png"]
