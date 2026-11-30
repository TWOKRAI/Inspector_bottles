"""Тесты рисков реализации: граница FULL_FRAME_MIN_SIDE = 512 в обоих режимах ``dir --crop``.

Кадр с большей стороной 512 — вырез, 513 — полный кадр; считается большая сторона, а не только ширина.
Движок сети — фейк, плагины рецепта — настоящие. Ожидаемые значения — литералы.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from scripts import letters_baseline as lb

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE = REPO_ROOT / "multiprocess_prototype" / "recipes" / "letter_robot_sim.yaml"


class FakeEngine:
    def predict(self, frame, *, top_k=5, threshold=0.0):
        return [{"class_id": 0, "label": "А", "confidence": 0.9}]


@pytest.fixture(autouse=True)
def fake_engine(monkeypatch):
    monkeypatch.setattr(lb, "load_engine", lambda *a, **k: FakeEngine())


def _run(tmp_path: Path, crop: str, width: int, height: int) -> int:
    """Один чёрный кадр (круга нет) width x height через ``dir --crop <crop>``."""
    root = tmp_path / "set"
    (root / "А").mkdir(parents=True)
    ok, buf = cv2.imencode(".png", np.zeros((height, width, 3), dtype=np.uint8))
    assert ok
    (root / "А" / "a000_000001.png").write_bytes(buf.tobytes())
    return lb.main(["dir", str(root), "--crop", crop, "--recipe", str(RECIPE)])


def test_crop_none_accepts_side_512(tmp_path, capsys):
    assert _run(tmp_path, "none", 512, 100) == 0
    assert "всего кадров" in capsys.readouterr().out


@pytest.mark.parametrize(("width", "height"), [(513, 100), (100, 513)])
def test_crop_none_rejects_side_513(tmp_path, capsys, width, height):
    assert _run(tmp_path, "none", width, height) == 2
    captured = capsys.readouterr()
    assert "--crop pipeline" in captured.err
    assert "всего кадров" not in captured.out


@pytest.mark.parametrize(("width", "height"), [(512, 400), (400, 512)])
def test_crop_pipeline_rejects_side_512(tmp_path, capsys, width, height):
    assert _run(tmp_path, "pipeline", width, height) == 2
    captured = capsys.readouterr()
    assert "--crop none" in captured.err
    assert "всего кадров" not in captured.out


def test_crop_pipeline_takes_side_513_as_full_frame(tmp_path, capsys):
    """513 проходит проверку размера и доходит до поиска круга (на чёрном кадре его нет)."""
    assert _run(tmp_path, "pipeline", 513, 400) == 2
    err = capsys.readouterr().err
    assert "круг не найден ни на одном из 1 кадров" in err
    assert "--crop none" not in err
