"""Слепая приёмка F2: рецепты букв задают ``servo_off_running: warning`` явно.

Purpose:
    Умолчание ключа стало «остановка», поэтому оба рецепта букв несут ``warning`` в ``params`` записи робота
    (``plans/2026-11-30_device-signal-foundation/tasks/F2.md``, Д2). Рецепты читаются ``yaml.safe_load``; ожидаемые
    значения — литералы задачи. Тест живёт в прототипе: тесты ``Plugins`` рецепты прототипа не читают (слои).

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

from pathlib import Path

import yaml

_RECIPES_DIR = Path(__file__).resolve().parents[1]
_LETTER_RECIPES = ("hikvision_letter_robot.yaml", "letter_robot_sim.yaml")


def test_letter_recipes_set_warning_explicitly() -> None:
    seen: dict[str, object] = {}
    for name in _LETTER_RECIPES:
        recipe = yaml.safe_load((_RECIPES_DIR / name).read_text(encoding="utf-8"))
        robots = [d for d in recipe["devices"] if d["id"] == "robot_main"]
        assert [d["kind"] for d in robots] == ["robot"], f"{name}: запись robot_main не найдена"
        seen[name] = robots[0]["params"].get("servo_off_running")
    assert seen == {"hikvision_letter_robot.yaml": "warning", "letter_robot_sim.yaml": "warning"}
