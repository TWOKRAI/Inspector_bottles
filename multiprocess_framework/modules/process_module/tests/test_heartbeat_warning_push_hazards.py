# -*- coding: utf-8 -*-
"""Task 2.15f (system-run-state) — hazard-тесты автора: подпись внеочередного heartbeat по всем причинам с текстами.

Не слепой набор (``test_heartbeat_warning_push.py``) — риски самой реализации: хэшируемость подписи на причинах без
текста и с нехэшируемым текстом; подпись «ушедшего» с копии, а не с живого снимка, который плагин правит на месте;
смена одного текста не теряется при подавлении, недоставке и гонке двух зовущих; повтор той же причины сменой не
считается. Стенд — соседнего ``test_heartbeat_readiness_push_hazards``; всё зовётся в daemon-потоке с дедлайном.
"""

from __future__ import annotations

import threading
import time

from multiprocess_framework.modules.process_module.tests.test_heartbeat_readiness_push_hazards import (
    _bounded,
    _push,
    _regular,
    _snap,
    _started,
    _Svc,
)

#: Пауза больше окна антидребезга 0,5 с.
_PAUSE_S = 0.6


def _warn(text: str) -> dict:
    return {"node": "n", "severity": "out_of_spec", "reason": text, "source": "plugin"}


def _sent_state(*reasons: dict):
    svc = _Svc(_snap(reasons=list(reasons)))
    hb = _started(svc)
    _regular(hb)
    assert len(svc.sent) == 1
    return svc, hb


def _texts(svc: _Svc) -> list[list]:
    return [[r.get("reason") for r in m["readiness"]["reasons"]] for m in svc.sent]


def test_unhashable_reason_text_logs_once_and_keeps_regular_heartbeat() -> None:
    """Текст теперь в подписи: нехэшируемый ``reason`` не роняет воркер и не съедает регулярный heartbeat."""
    secret = ["секрет-плагина"]
    svc, hb = _sent_state(_warn("A"))
    svc._readiness_snapshot = _snap(reasons=[{**_warn("A"), "reason": secret}])

    assert [_push(hb), _push(hb)] == [False, False]
    assert len(svc.sent) == 1
    assert svc.errors == ["heartbeat: подпись снимка готовности не посчитана: TypeError"]

    _regular(hb)
    assert len(svc.sent) == 2
    assert svc.sent[-1]["readiness"]["reasons"][0]["reason"] == ["секрет-плагина"]

    # Подпись ушедшего не посчитана -> прежняя (с текстом "A"): исправный снимок с "Б" всё ещё смена.
    svc._readiness_snapshot = _snap(reasons=[_warn("Б")])
    assert _push(hb) is True
    assert svc.sent[-1]["readiness"]["reasons"] == [_warn("Б")]


def test_reason_without_text_is_signed_and_text_appearance_is_a_change() -> None:
    """Причина без ключа ``reason`` не бросает; появившийся текст — смена."""
    bare = {"node": "n", "severity": "out_of_spec"}
    svc, hb = _sent_state(bare)

    assert _push(hb) is False
    svc._readiness_snapshot = _snap(reasons=[_warn("A")])

    assert _push(hb) is True
    assert _texts(svc) == [[None], ["A"]]
    assert svc.errors == []


def test_in_place_text_mutation_is_seen_against_sent_copy() -> None:
    """Плагин правит свой dict на месте: сравнение идёт с ушедшей копией, а не с тем же объектом."""
    reason = _warn("A")
    svc, hb = _sent_state(reason)

    reason["reason"] = "Б"

    assert _push(hb) is True
    assert _texts(svc) == [["A"], ["Б"]]


def test_severity_change_with_same_text_is_a_change() -> None:
    """Степень в подписи (матрица R215, K5): тот же узел и тот же текст, сменилась только степень — внеочередной."""
    svc, hb = _sent_state(_warn("A"))
    svc._readiness_snapshot = _snap(reasons=[{**_warn("A"), "severity": "maintenance"}])

    assert _push(hb) is True
    assert [r["severity"] for r in svc.sent[-1]["readiness"]["reasons"]] == ["maintenance"]
    assert _texts(svc) == [["A"], ["A"]]


def test_duplicate_of_sent_reason_is_not_a_change() -> None:
    """Подпись — множество: дубль уже ушедшей причины внеочередного не даёт."""
    svc, hb = _sent_state(_warn("A"))
    svc._readiness_snapshot = _snap(reasons=[_warn("A"), _warn("A")])

    assert _push(hb) is False
    assert len(svc.sent) == 1


def test_suppressed_text_change_is_sent_after_window_with_latest_text() -> None:
    """Тексты меняются внутри окна: промежуточный не уходит, после паузы уходит последний, и ровно один раз."""
    svc, hb = _sent_state(_warn("A"))
    svc._readiness_snapshot = _snap(reasons=[_warn("Б")])
    assert _push(hb) is True
    for text in ("В", "Г"):
        svc._readiness_snapshot = _snap(reasons=[_warn(text)])
        assert _push(hb) is False
    time.sleep(_PAUSE_S)

    assert _push(hb) is True
    time.sleep(_PAUSE_S)
    assert _push(hb) is False
    assert _texts(svc) == [["A"], ["Б"], ["Г"]]


def test_undelivered_text_change_is_retried() -> None:
    """Недоставка (``send_message`` -> ``False``) не записывает новый текст ушедшим: повтор после паузы."""
    svc, hb = _sent_state(_warn("A"))
    svc._readiness_snapshot = _snap(reasons=[_warn("Б")])
    svc.deliver = False
    assert _push(hb) is False
    svc.deliver = True
    time.sleep(_PAUSE_S)

    assert _push(hb) is True
    assert _texts(svc) == [["A"], ["Б"]]


def test_concurrent_pushes_send_one_message_per_text_change() -> None:
    """Восемь одновременных зовущих на одной смене текста -> одно внеочередное сообщение."""
    svc, hb = _sent_state(_warn("A"))
    svc._readiness_snapshot = _snap(reasons=[_warn("Б")])
    barrier = threading.Barrier(8, timeout=30.0)
    results: list[bool] = []

    def _call() -> None:
        barrier.wait()
        results.append(hb.push_if_changed())

    def _run_all() -> None:
        threads = [threading.Thread(target=_call, daemon=True) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30.0)

    _bounded(_run_all)

    assert sorted(results) == [False] * 7 + [True]
    assert _texts(svc) == [["A"], ["Б"]]
