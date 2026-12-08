"""Тесты live_tail_stop_check.py на СУХОМ прогоне (случайный порт на 127.0.0.1, не симулятор)."""

import builtins
import runpy
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/robot/pc_platform_probe")
import dry_run  # noqa: E402
import pc_probe  # noqa: E402

SCRIPT = str(Path(__file__).with_name("live_tail_stop_check.py"))


@pytest.fixture
def run():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port not in (502, 504)
    r = dry_run.DryRun(port=port)
    r.start()
    yield r
    r.stop()


def _play(run, monkeypatch, capsys, answer="yes"):
    shown = []

    def prompt(_text):
        assert answer is not None, "спрашивать yes здесь нельзя"
        shown.append(capsys.readouterr().out)
        return answer

    monkeypatch.setattr(builtins, "input", prompt)
    monkeypatch.setattr(sys, "argv", [SCRIPT, "127.0.0.1", str(run.port), str(dry_run.UNIT)])
    code = None
    try:
        runpy.run_path(SCRIPT, run_name="__main__")
    except SystemExit as exc:
        code = str(exc)
    except Exception as exc:
        code = f"{type(exc).__name__}: {exc}"
    return code, "".join(shown), capsys.readouterr().out


def test_coordinates_before_yes(run, monkeypatch, capsys):
    code, before, _ = _play(run, monkeypatch, capsys, answer="no")
    assert "X 300.0 Y -210.0 Z -40.0" in before and "цель X 345.0" in before
    assert run.robot.servo_calls == [] and run.robot.motion_log == [] and "отменено" in code


def test_refuses_outside_reach_rule(run, monkeypatch, capsys):
    run.robot.pose.update(X=580.0, Y=0.0)
    code, _, _ = _play(run, monkeypatch, capsys, answer=None)
    assert code and "590" in code
    assert run.robot.servo_calls == [] and run.robot.motion_log == []


def test_probe_refusal_reports_servo_left_on(run, monkeypatch, capsys):
    real = pc_probe.go_back

    def prompt_then_change_hand(p, start):
        real(p, start)
        run.robot.fixed_hand = 0  # следующий ход проба отклонит

    monkeypatch.setattr(pc_probe, "go_back", prompt_then_change_hand)
    code, _, out = _play(run, monkeypatch, capsys)
    assert code and "отказ пробы" in code
    assert "СЕРВО ОСТАЛОСЬ ВКЛЮЧЁННЫМ" in out and run.robot.servo_calls == ["on"]


def test_exception_reports_servo_left_on(run, monkeypatch, capsys):
    def boom(_p, _start):
        raise pc_probe.MotionAbort("обрыв")

    monkeypatch.setattr(pc_probe, "go_back", boom)
    code, _, out = _play(run, monkeypatch, capsys)
    assert code and "обрыв" in code
    assert "СЕРВО ОСТАЛОСЬ ВКЛЮЧЁННЫМ" in out and run.robot.servo_calls == ["on"]


def test_success_switches_servo_off(run, monkeypatch, capsys):
    code, _, out = _play(run, monkeypatch, capsys)
    assert code is None, code
    assert "СЕРВО ОСТАЛОСЬ" not in out and run.robot.servo_calls == ["on", "off"]


def test_refuses_old_probe(run, monkeypatch, capsys):
    real = pc_probe.Probe.run

    def old(self, test, *args, **kwargs):
        res = real(self, test, *args, **kwargs)
        if test == 1:
            res.text = res.text.replace("probe_rev=6", "probe_rev=5")
        return res

    monkeypatch.setattr(pc_probe.Probe, "run", old)
    code, _, _ = _play(run, monkeypatch, capsys, answer=None)
    assert code and "probe_rev=6" in code
    assert run.robot.servo_calls == [] and run.robot.motion_log == []
