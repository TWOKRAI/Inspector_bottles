# -*- coding: utf-8 -*-
"""Task 2.15f (system-run-state) — предупреждения готовности доставляются сразу (слепые acceptance-тесты A1–A6).

Источник ожиданий — раздел ACCEPTANCE файла ``plans/2026-10-27_system-run-state/tasks/2.15f.md``. «Ушло» — снимок
отправлен регулярным или внеочередным сообщением. Вызывается настоящий ``ProcessHeartbeat.push_if_changed`` с
подменным ``services`` (стенд соседнего ``test_heartbeat_readiness_push_hazards``); проверяется возвращённое значение
и содержимое реально отправленного сообщения. Часы настоящие.
"""

from __future__ import annotations

import time

import pytest

from multiprocess_framework.modules.process_module.tests.test_heartbeat_readiness_push_hazards import (
    _push,
    _regular,
    _snap,
    _started,
    _Svc,
)

#: Окно антидребезга по спеке — 0,5 с.
_WINDOW_S = 0.5
#: Пауза между двумя ожидаемыми внеочередными: больше окна.
_PAUSE_S = 0.6

_WARN_A = {"node": "n", "severity": "out_of_spec", "reason": "текст А", "source": "plugin"}
_WARN_B = {"node": "n", "severity": "out_of_spec", "reason": "текст Б", "source": "plugin"}
_MAINT = {"node": "n", "severity": "maintenance", "reason": "нужно обслуживание", "source": "plugin"}


def _sent_state(*reasons: dict):
    """Носитель, у которого снимок с ``reasons`` уже ушёл регулярным сообщением."""
    svc = _Svc(_snap(reasons=[dict(r) for r in reasons]))
    hb = _started(svc)
    _regular(hb)
    assert len(svc.sent) == 1
    assert svc.sent[0]["readiness"]["reasons"] == list(reasons)
    return svc, hb


def _set(svc: _Svc, *reasons: dict, **extra) -> None:
    svc._readiness_snapshot = _snap(reasons=[dict(r) for r in reasons], **extra)


def _last_reasons(svc: _Svc) -> list[dict]:
    return svc.sent[-1]["readiness"]["reasons"]


# --------------------------------------------------------------------------- #
# A1: out_of_spec появилась
# --------------------------------------------------------------------------- #


def test_out_of_spec_added_pushes() -> None:
    """Ушло ``ready=True, reasons=[]``; появилась ``out_of_spec`` -> ``True``, в сообщении она есть."""
    svc, hb = _sent_state()
    _set(svc, _WARN_A)

    assert _push(hb) is True

    assert len(svc.sent) == 2
    assert svc.sent[-1]["command"] == "heartbeat"
    assert svc.sent[-1]["readiness"]["ready"] is True
    assert _last_reasons(svc) == [_WARN_A]


# --------------------------------------------------------------------------- #
# A2: out_of_spec ушла
# --------------------------------------------------------------------------- #


def test_out_of_spec_cleared_pushes() -> None:
    """Ушла ``out_of_spec``; причина исчезла -> ``True``, в сообщении её нет."""
    svc, hb = _sent_state(_WARN_A)
    _set(svc)

    assert _push(hb) is True

    assert len(svc.sent) == 2
    assert _last_reasons(svc) == []


def test_out_of_spec_cleared_after_pushed_appearance_pushes() -> None:
    """«Ушло» внеочередным: появление отправлено push-ем, после паузы исчезновение отправляется тоже."""
    svc, hb = _sent_state()
    _set(svc, _WARN_A)
    assert _push(hb) is True
    time.sleep(_PAUSE_S)
    _set(svc)

    assert _push(hb) is True

    assert [m["readiness"]["reasons"] for m in svc.sent] == [[], [_WARN_A], []]


# --------------------------------------------------------------------------- #
# A3: maintenance появилась
# --------------------------------------------------------------------------- #


def test_maintenance_added_pushes() -> None:
    """Ушло ``reasons=[]``; появилась ``maintenance`` -> ``True``, в сообщении она есть."""
    svc, hb = _sent_state()
    _set(svc, _MAINT)

    assert _push(hb) is True

    assert len(svc.sent) == 2
    assert _last_reasons(svc) == [_MAINT]


# --------------------------------------------------------------------------- #
# A4: та же пара (node, severity), меняются тексты
# --------------------------------------------------------------------------- #


def test_second_warning_same_pair_pushes() -> None:
    """Ушла одна ``out_of_spec`` узла ``n``; добавилась вторая с другим текстом -> ``True``, в сообщении обе."""
    svc, hb = _sent_state(_WARN_A)
    _set(svc, _WARN_A, _WARN_B)

    assert _push(hb) is True

    assert len(svc.sent) == 2
    assert _last_reasons(svc) == [_WARN_A, _WARN_B]


@pytest.mark.parametrize(
    "remaining",
    [pytest.param(_WARN_A, id="second_gone"), pytest.param(_WARN_B, id="first_gone")],
)
def test_one_of_two_warnings_same_pair_cleared_pushes(remaining: dict) -> None:
    """Ушли две ``out_of_spec`` узла ``n``; одна из них исчезла -> ``True``, в сообщении только оставшаяся."""
    svc, hb = _sent_state(_WARN_A, _WARN_B)
    _set(svc, remaining)

    assert _push(hb) is True

    assert len(svc.sent) == 2
    assert _last_reasons(svc) == [remaining]


def test_text_change_pushes() -> None:
    """У единственной ``out_of_spec`` сменился только текст -> ``True``, в сообщении новый текст."""
    svc, hb = _sent_state(_WARN_A)
    _set(svc, _WARN_B)

    assert _push(hb) is True

    assert len(svc.sent) == 2
    assert [r["reason"] for r in _last_reasons(svc)] == ["текст Б"]


# --------------------------------------------------------------------------- #
# A5: что сменой не является
# --------------------------------------------------------------------------- #

_PAIR_ONE = {"node": "n1", "severity": "out_of_spec", "reason": "первое", "source": "plugin"}
_PAIR_TWO = {"node": "n2", "severity": "maintenance", "reason": "второе", "source": "plugin"}

_NOT_A_CHANGE = [
    pytest.param([{**_PAIR_ONE, "source": "other"}, _PAIR_TWO], {}, id="only_source"),
    pytest.param([_PAIR_ONE, _PAIR_TWO], {"at": 2.0}, id="only_at"),
    pytest.param([_PAIR_ONE, _PAIR_TWO], {"stale_after_s": 30.0}, id="only_stale_after_s"),
    pytest.param([_PAIR_TWO, _PAIR_ONE], {}, id="only_order"),
]


@pytest.mark.parametrize(("reasons", "extra"), _NOT_A_CHANGE)
def test_non_signature_change_pushes_nothing(reasons: list[dict], extra: dict) -> None:
    """Изменились только ``source`` / ``at`` / ``stale_after_s`` / порядок двух причин с разными парами -> ``False``.

    Контроль в конце: на том же носителе смена ``paused`` отправляется — тишина выше не от неживого стенда.
    """
    svc = _Svc(_snap(reasons=[dict(_PAIR_ONE), dict(_PAIR_TWO)], stale_after_s=15.0))
    hb = _started(svc)
    _regular(hb)
    svc._readiness_snapshot = _snap(reasons=[dict(r) for r in reasons], **{"stale_after_s": 15.0, **extra})

    assert _push(hb) is False
    assert len(svc.sent) == 1

    _set(svc, _PAIR_ONE, _PAIR_TWO, paused=True)
    assert _push(hb) is True
    assert len(svc.sent) == 2


# --------------------------------------------------------------------------- #
# A6: мигающая out_of_spec
# --------------------------------------------------------------------------- #


def test_blinking_warning_one_push_per_window() -> None:
    """``out_of_spec`` есть / нет на каждом вызове ~1,3 с: не больше одного внеочередного за 0,5 с.

    Для каждой пары соседних отправок: от НАЧАЛА вызова предыдущей до КОНЦА вызова следующей прошло не меньше
    окна (граница не зависит от того, в какой момент внутри вызова код читал часы).
    """
    svc, hb = _sent_state()
    spans: list[tuple[float, float]] = []  # (начало, конец) вызовов, вернувших True
    started = time.monotonic()
    i = 0
    while time.monotonic() - started < 1.3:
        _set(svc, *([_WARN_A] if i % 2 == 0 else []))
        before = time.monotonic()
        pushed = _push(hb)
        after = time.monotonic()
        if pushed:
            spans.append((before, after))
        i += 1
        time.sleep(0.02)

    assert len(spans) >= 2, f"{len(spans)} внеочередных за 1,3 с мигания ({i} вызовов)"
    gaps = [nxt[1] - prev[0] for prev, nxt in zip(spans, spans[1:])]
    assert all(gap >= _WINDOW_S for gap in gaps), f"два внеочередных ближе 0,5 с: {gaps}"
    assert len(svc.sent) == 1 + len(spans), "отправленных сообщений не столько, сколько вернулось True"
    sent = [m["readiness"]["reasons"] for m in svc.sent]
    assert all(prev != nxt for prev, nxt in zip(sent, sent[1:])), f"внеочередное повторило ушедшее: {sent}"


def test_after_pause_snapshot_differing_from_sent_pushes() -> None:
    """Ушла ``out_of_spec``, исчезла внутри окна (подавлено); после паузы вызов даёт ``True`` и несёт исчезновение."""
    svc, hb = _sent_state()
    _set(svc, _WARN_A)
    assert _push(hb) is True
    _set(svc)
    assert _push(hb) is False  # внутри окна
    time.sleep(_PAUSE_S)

    assert _push(hb) is True

    assert [m["readiness"]["reasons"] for m in svc.sent] == [[], [_WARN_A], []]


def test_after_pause_snapshot_equal_to_sent_pushes_nothing() -> None:
    """Мигнула внутри окна и вернулась к ушедшему: после паузы вызов даёт ``False``."""
    svc, hb = _sent_state()
    _set(svc, _WARN_A)
    assert _push(hb) is True
    _set(svc)
    assert _push(hb) is False  # внутри окна
    _set(svc, _WARN_A)
    time.sleep(_PAUSE_S)

    assert _push(hb) is False

    assert len(svc.sent) == 2
