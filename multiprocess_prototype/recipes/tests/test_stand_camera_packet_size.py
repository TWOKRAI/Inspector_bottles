# -*- coding: utf-8 -*-
"""Каждый рецепт, открывающий камеры стенда, задаёт настройки GigE-пакета явно.

DA1689923 после включения питания держала GevSCPSPacketSize 8164, и все повреждённые кадры были
чёрными (docs/reviews/2026-11-26_stand-camera-packet-size.md). По замерам F3 в
docs/reports/2026-12-04_camera-h7-window.md нулевая задержка уменьшила потери пакетов.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from Services.hikvision_camera.plugin.plugin import HikvisionCameraPlugin

_RECIPES_DIR = Path(__file__).resolve().parents[1]
_STAND_SERIALS = {"DA1689923", "DA1689977"}
_FRAME_RATE_WITH_ZERO_DELAY = {
    "hikvision_dual.yaml": 26.0,
    "hikvision_id3013_quad.yaml": 20.0,
    "hikvision_id3013_quad_hw.yaml": 20.0,
}


def _stand_camera_configs(path: Path) -> list[tuple[str, dict[str, Any]]]:
    """(process_name, плоский конфиг плагина как в бою) для плагинов с серийником камеры стенда."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    found: list[tuple[str, dict[str, Any]]] = []
    for proc in (raw.get("blueprint") or {}).get("processes") or []:
        for pdef in proc.get("plugins") or []:
            cfg = PluginOrchestrator._extract_plugin_config(pdef)
            if cfg.get("device_serial") in _STAND_SERIALS:
                found.append((proc["process_name"], cfg))
    return found


def test_stand_cameras_set_packet_settings_explicitly() -> None:
    files: set[str] = set()
    wrong: list[str] = []
    for path in sorted(_RECIPES_DIR.glob("*.yaml")):
        expected_delay = 0 if path.name in _FRAME_RATE_WITH_ZERO_DELAY else 400
        for proc, cfg in _stand_camera_configs(path):
            files.add(path.name)
            got = (cfg.get("packet_managed"), cfg.get("packet_size"), cfg.get("packet_delay"))
            if got[0] is not True or got[1:] != (1500, expected_delay):
                wrong.append(f"{path.name}:{proc} -> {got}")
    assert len(files) >= 9, f"рецептов с камерами стенда найдено меньше 9: {sorted(files)}"
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(("recipe_name", "frame_rate"), _FRAME_RATE_WITH_ZERO_DELAY.items())
def test_packet_settings_reach_register(recipe_name: str, frame_rate: float) -> None:
    cameras = _stand_camera_configs(_RECIPES_DIR / recipe_name)
    assert len(cameras) == 2
    assert {cfg["device_serial"] for _, cfg in cameras} == _STAND_SERIALS
    for _, cfg in cameras:
        assert cfg["frame_rate_enable"] is True
        assert cfg["frame_rate"] == frame_rate
        reg = HikvisionCameraPlugin()._init_register(SimpleNamespace(config=cfg, registers=None))
        assert reg.packet_managed is True
        assert reg.packet_size == 1500
        assert reg.sdk_image_nodes == (4 if recipe_name == "hikvision_id3013_quad.yaml" else 0)
        assert reg.packet_delay == 0
        assert reg.frame_rate_enable is True
        assert reg.frame_rate == frame_rate
