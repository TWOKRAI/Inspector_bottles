# -*- coding: utf-8 -*-
"""К2: копия рецепта ``hikvision_letter_robot`` без переподключения камеры (стенд H6). Слепая приёмка.

Источник ожиданий — ``docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md``, раздел 4, К2.
Приёмка — по разобранному YAML; переводы строк файла здесь не проверяются. Ожидаемые значения — литералы.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import yaml

from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from Services.hikvision_camera.plugin.plugin import HikvisionCameraPlugin

_PROTOTYPE = Path(__file__).resolve().parents[2]
_APP = _PROTOTYPE / "app.yaml"
_ORIGINAL = _PROTOTYPE / "recipes" / "hikvision_letter_robot.yaml"
_COPY = _PROTOTYPE / "recipes" / "hikvision_letter_robot_noreconn.yaml"


def _load(path: Path) -> dict:
    assert path.is_file(), f"нет файла рецепта: {path.name}"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _label(item, index: int) -> str:
    if isinstance(item, dict):
        for key in ("process_name", "plugin_name"):
            if key in item:
                return item[key]
    return str(index)


def _diff(left, right, path: str = "") -> list[str]:
    """Пути, по которым два разобранных YAML различаются; смена типа (``25`` -> ``25.0``) — тоже различие."""
    if type(left) is not type(right):
        return [f"{path}: {left!r} -> {right!r}"]
    if isinstance(left, dict):
        found = [f"{path}.{k}: ключ только с одной стороны" for k in sorted(set(left) ^ set(right), key=str)]
        for key in left:
            if key in right:
                found += _diff(left[key], right[key], f"{path}.{key}" if path else str(key))
        return found
    if isinstance(left, list):
        if len(left) != len(right):
            return [f"{path}: длина {len(left)} -> {len(right)}"]
        found = []
        for index, (a, b) in enumerate(zip(left, right)):
            found += _diff(a, b, f"{path}[{_label(a, index)}]")
        return found
    return [] if left == right else [f"{path}: {left!r} -> {right!r}"]


def _camera_config(raw: dict) -> dict:
    found = [
        PluginOrchestrator._extract_plugin_config(pdef)
        for proc in raw["blueprint"]["processes"]
        if proc["process_name"] == "camera_0"
        for pdef in proc.get("plugins") or []
        if pdef.get("plugin_name") == "hikvision"
    ]
    assert len(found) == 1
    return found[0]


def test_copy_differs_from_original_only_in_name_and_reconnect() -> None:
    assert _diff(_load(_ORIGINAL), _load(_COPY)) == [
        "name: 'hikvision_letter_robot' -> 'hikvision_letter_robot_noreconn'",
        "blueprint.processes[camera_0].plugins[hikvision].config.reconnect: True -> False",
    ]


def test_copy_camera_register_does_not_reconnect() -> None:
    """Настоящий register плагина камеры из конфига копии."""
    config = _camera_config(_load(_COPY))
    reg = HikvisionCameraPlugin()._init_register(SimpleNamespace(config=config, registers=None))
    assert reg.reconnect is False
    assert reg.link_silence_s == 3.0


def test_copy_is_not_wired_into_app_manifest() -> None:
    assert _load(_COPY)["name"] == "hikvision_letter_robot_noreconn"  # якорь: копия есть
    assert "hikvision_letter_robot_noreconn" not in _APP.read_text(encoding="utf-8")


def test_original_keeps_reconnect_on() -> None:
    """Сторож: зелёный и до реализации — оригинал менять нельзя."""
    raw = _load(_ORIGINAL)
    assert raw["name"] == "hikvision_letter_robot"
    assert _camera_config(raw)["reconnect"] is True


def test_copy_builds_through_system_builder() -> None:
    from multiprocess_prototype.backend.config.manifest import load_manifest
    from multiprocess_prototype.backend.launch import SystemBuilder

    assert _COPY.is_file(), f"нет файла рецепта: {_COPY.name}"
    app = load_manifest(_APP)
    launcher = SystemBuilder.from_manifest(app, "hikvision_letter_robot_noreconn").build()

    built = {name for name, _ in launcher._processes}
    original = {name for name, _ in SystemBuilder.from_manifest(app, "hikvision_letter_robot").build()._processes}
    assert "camera_0" in built  # сборка не пустая: рецепт действительно прочитан
    assert built == original
