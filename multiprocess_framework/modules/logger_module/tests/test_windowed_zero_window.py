"""V1б (1.5m-race, тест автора): окно ``<= 0`` не подавляет никогда, накопленный долг отдаётся."""

from __future__ import annotations

from multiprocess_framework.modules.logger_module.core.windowed_voice import WindowedVoices


def test_v1b_zero_window_hands_out_the_debt_of_earlier_positive_window() -> None:
    voices = WindowedVoices(clock=lambda: 100.0)

    got = [voices.take("d", interval=window) for window in (60, 60, 0, 0)]

    assert got == [(True, 0), (False, 1), (True, 1), (True, 0)]


def test_negative_window_is_not_suppressed_when_clock_goes_back() -> None:
    stamps = iter([10.0, 5.0])
    voices = WindowedVoices(clock=lambda: next(stamps))

    got = [voices.take("n", interval=-1.0), voices.take("n", interval=-1.0)]

    assert got == [(True, 0), (True, 0)]
