"""Слепая приёмка: сторожа letters_baseline и UTF-8 вывод (карточка 2026-11-30_day1-capture-traps, REDS L1-L6).

Написано ДО реализации по разделу DESIGN карточки. Проверяются эффекты: код выхода, текст stderr/stdout,
существование json. Движок сети — фейк (как в test_letters_baseline.py), плагины рецепта в L2/L3 — настоящие.
Строка «один кадр с диском и один без -> код 0» уже покрыта test_pipeline_crop_runs_recipe_plugins.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from scripts import letters_baseline as lb

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE = REPO_ROOT / "multiprocess_prototype" / "recipes" / "letter_robot_sim.yaml"
SUBPROCESS_TIMEOUT_S = 90


class FakeEngine:
    """Всегда отвечает «А» с уверенностью 0.9: сеть и модель тестам сторожей не нужны."""

    def predict(self, frame, *, top_k=5, threshold=0.0):
        return [
            {
                "class_id": 0,
                "label": "А",
                "confidence": 0.9,
                "angle_deg": 0.0,
                "angle_valid": True,
                "angle_symmetry": "none",
            }
        ]


@pytest.fixture
def fake_engine(monkeypatch):
    monkeypatch.setattr(lb, "load_engine", lambda *a, **k: FakeEngine())


def _write_black_frames(root: Path, width: int, height: int, count: int) -> None:
    """count чёрных кадров (диска нет) в <root>/А/ по схеме дня №1."""
    ok, buf = cv2.imencode(".png", np.zeros((height, width, 3), dtype=np.uint8))
    assert ok
    (root / "А").mkdir(parents=True, exist_ok=True)
    for index in range(1, count + 1):
        (root / "А" / f"a000_{index:06d}.png").write_bytes(buf.tobytes())


def _run_dir(root: Path, crop: str, json_out: Path) -> int:
    return lb.main(["dir", str(root), "--crop", crop, "--recipe", str(RECIPE), "--json-out", str(json_out)])


def _assert_no_table(stdout: str) -> None:
    assert "всего кадров" not in stdout
    assert "пороги PASS/FAIL не заданы" not in stdout


def test_l1_crop_none_rejects_full_camera_frame(tmp_path, fake_engine, capsys):
    """L1: --crop none на кадре 1440x1080 -> код 2, подсказка --crop pipeline, без таблицы и json."""
    root = tmp_path / "frames"
    _write_black_frames(root, 1440, 1080, 1)
    out = tmp_path / "m.json"

    rc = _run_dir(root, "none", out)
    captured = capsys.readouterr()

    assert rc == 2
    assert "--crop pipeline" in captured.err
    # DESIGN В1: сообщение называет файл и размер. Путь набора вырезается, чтобы цифры не взялись из него.
    message = captured.err.replace(str(root), "")
    assert "a000_000001.png" in message
    assert "1440" in message and "1080" in message
    _assert_no_table(captured.out)
    assert not out.exists()


def test_l2_crop_pipeline_rejects_ready_crops(tmp_path, fake_engine, capsys):
    """L2: --crop pipeline на кадрах 128x128 -> код 2, подсказка --crop none, без таблицы и json."""
    root = tmp_path / "crops"
    _write_black_frames(root, 128, 128, 2)
    out = tmp_path / "m.json"

    rc = _run_dir(root, "pipeline", out)
    captured = capsys.readouterr()

    assert rc == 2
    assert "--crop none" in captured.err
    # На 128x128 круга тоже нет: код 2 обязан прийти от проверки размера, а не от сторожа В3.
    assert "круг не найден" not in captured.err
    _assert_no_table(captured.out)
    assert not out.exists()


def test_l3_crop_pipeline_with_no_disc_on_any_frame_fails(tmp_path, fake_engine, capsys):
    """L3: два кадра 1440x1080 без диска -> код 2 и сообщение, без таблицы и json."""
    root = tmp_path / "empty_belt"
    _write_black_frames(root, 1440, 1080, 2)
    out = tmp_path / "m.json"

    rc = _run_dir(root, "pipeline", out)
    captured = capsys.readouterr()

    assert rc == 2
    assert "круг не найден ни на одном из 2 кадров" in captured.err
    _assert_no_table(captured.out)
    assert not out.exists()


def test_l4_data_root_with_preset_outside_tree_explains_itself(tmp_path, fake_engine, capsys):
    """L4: sim --data-root с пресетом вне дерева скрипта -> код 2, понятное сообщение."""
    assert not tmp_path.resolve().is_relative_to(REPO_ROOT), "предусловие: tmp_path вне дерева репозитория"
    preset = tmp_path / "preset.yaml"
    preset.write_text("catalog_dir: letters_ink\n", encoding="utf-8")

    rc = lb.main(["sim", "--preset", str(preset), "--data-root", str(tmp_path / "data")])
    captured = capsys.readouterr()

    assert rc == 2
    assert "только с пресетом внутри" in captured.err
    assert "is not in the subpath" not in captured.err
    _assert_no_table(captured.out)


def test_l5_missing_letter_lists_catalog_letters_and_resolved_dir(tmp_path, monkeypatch):
    """L5: буквы нет в каталоге сима -> ValueError с буквами каталога и разрешённым путём каталога."""
    from Services.layer_render import ScenePreset

    class FakeGenerator:
        def __init__(self, preset, *, seed=None):
            self.class_names = ["А", "К"]

    monkeypatch.setattr("Services.dataset_gen.core.layer_scene.LayerSceneGenerator", FakeGenerator)
    preset_file = tmp_path / "presets" / "p.yaml"
    preset_file.parent.mkdir()
    preset_file.write_text("catalog_dir: ../letters_ink\n", encoding="utf-8")
    preset = ScenePreset.from_yaml(preset_file)

    with pytest.raises(ValueError) as excinfo:
        list(lb.iter_sim_frames(preset, ["П"], [0.0], 1, 0))

    message = str(excinfo.value)
    assert "А, К" in message
    assert str((Path(preset.base_dir) / preset.catalog_dir).resolve()) in message


def _run_isolated(*args: str) -> subprocess.CompletedProcess[bytes]:
    """python -I <args> в трубу, без PYTHONUTF8/PYTHONIOENCODING; вывод — байты."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    return subprocess.run(
        [sys.executable, "-I", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        timeout=SUBPROCESS_TIMEOUT_S,
        check=False,
    )


def test_l6_day1_capture_check_writes_utf8_to_pipe(tmp_path):
    """L6: day1_capture_check <нет папки> -> код 2, stderr — UTF-8 с русским текстом."""
    proc = _run_isolated(str(REPO_ROOT / "scripts" / "day1_capture_check.py"), str(tmp_path / "no_such_dir"))

    assert proc.returncode == 2, proc.stderr.decode("ascii", "replace")
    proc.stdout.decode("utf-8")
    assert "нет каталога" in proc.stderr.decode("utf-8")


def test_l6_letters_baseline_help_writes_utf8_to_pipe():
    """L6: letters_baseline --help -> код 0, stdout — UTF-8 с русским текстом."""
    proc = _run_isolated(str(REPO_ROOT / "scripts" / "letters_baseline.py"), "--help")

    assert proc.returncode == 0, proc.stderr.decode("ascii", "replace")[-600:]
    assert "Замер базовой линии сети букв" in proc.stdout.decode("utf-8")
    proc.stderr.decode("utf-8")
