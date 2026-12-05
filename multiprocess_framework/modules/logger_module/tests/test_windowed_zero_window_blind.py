# -*- coding: utf-8 -*-
"""Слепая приёмка: окно голоса при конкурентных вызовах (``WindowedVoices.take``).

Критерии V1-V2 написаны ДО реализации.

Перекрытие строится инъектированными часами. Поток A получает метку времени ПЕРВЫМ
и задерживается внутри часов, поток B получает более позднюю метку и доводит своё
решение до конца, после чего A отпускается. Ожидание внутри часов ограничено
таймаутом: реализация, зовущая часы под локом, не даст B пройти, A дождётся таймаута
и пойдёт дальше - дедлока нет.
"""

from __future__ import annotations

import threading

from multiprocess_framework.modules.logger_module.core.windowed_voice import WindowedVoices

#: Сколько часы потока A ждут завершения потока B, сек.
_CLOCK_HOLD_TIMEOUT_SEC = 2.0
#: Дедлайн на поток: зависшая реализация даёт красный, а не зависший прогон.
_JOIN_DEADLINE_SEC = 15.0


class _ReorderingClock:
    """Монотонные часы: первый вызов потока A отдаёт раннюю метку и придерживает A."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._now = 100.0
        self.delayed_thread: threading.Thread | None = None
        self._held_once = False
        self.a_reached = threading.Event()
        self.b_done = threading.Event()

    def __call__(self) -> float:
        with self._lock:
            stamp = self._now
            self._now += 1.0
            hold = threading.current_thread() is self.delayed_thread and not self._held_once
            if hold:
                self._held_once = True
        if hold:
            self.a_reached.set()
            self.b_done.wait(_CLOCK_HOLD_TIMEOUT_SEC)
        return stamp

    def jump_to(self, now: float) -> None:
        with self._lock:
            self._now = now


def _stamped_first_decides_last(
    voices: WindowedVoices, clock: _ReorderingClock, key: str, interval: float
) -> tuple[tuple[bool, int], tuple[bool, int]]:
    """Два конкурентных первых вызова с одним ключом. Возвращает (решение A, решение B)."""
    results: dict[str, tuple[bool, int]] = {}
    failures: list[BaseException] = []

    def call_a() -> None:
        try:
            results["a"] = voices.take(key, interval=interval)
        except BaseException as exc:  # noqa: BLE001 - исключение потока должно дойти до теста
            failures.append(exc)
        finally:
            clock.a_reached.set()  # реализация вправе не звать часы вовсе

    def call_b() -> None:
        try:
            clock.a_reached.wait(_CLOCK_HOLD_TIMEOUT_SEC)
            results["b"] = voices.take(key, interval=interval)
        except BaseException as exc:  # noqa: BLE001
            failures.append(exc)
        finally:
            clock.b_done.set()

    thread_a = threading.Thread(target=call_a, daemon=True)
    thread_b = threading.Thread(target=call_b, daemon=True)
    clock.delayed_thread = thread_a
    thread_a.start()
    thread_b.start()
    thread_a.join(_JOIN_DEADLINE_SEC)
    thread_b.join(_JOIN_DEADLINE_SEC)

    assert (thread_a.is_alive(), thread_b.is_alive()) == (False, False), "поток не завершился в дедлайн"
    assert failures == []
    return results["a"], results["b"]


def test_v1_zero_window_is_never_suppressed_when_earlier_stamp_decides_last() -> None:
    clock = _ReorderingClock()
    voices = WindowedVoices(clock=clock)

    decision_a, decision_b = _stamped_first_decides_last(voices, clock, "zero", 0)
    clock.jump_to(200.0)
    decision_next = voices.take("zero", interval=0)

    observed = (decision_a, decision_b, decision_next)
    assert observed == ((True, 0), (True, 0), (True, 0)), "(A: stamped first, decided last; B; next call)"


def test_v2_positive_window_voices_exactly_one_of_two_concurrent_first_calls() -> None:
    clock = _ReorderingClock()
    voices = WindowedVoices(clock=clock)

    decision_a, decision_b = _stamped_first_decides_last(voices, clock, "windowed", 10.0)
    clock.jump_to(200.0)
    decision_after_window = voices.take("windowed", interval=10.0)

    assert sorted([decision_a, decision_b]) == [(False, 1), (True, 0)]
    assert decision_after_window == (True, 1)
