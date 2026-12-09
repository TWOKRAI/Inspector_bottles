"""Hazard-тесты RIO1b (автор кода): замки и гонки паузы прогона.

Приёмка по ТЗ — в ``test_robot_io_pause_drop_blind.py``.

Здесь только то, что слепая приёмка не видит: инвариант «отчёты и state вне ``_deque_lock``» и сохранение учёта
(``jobs_forwarded + jobs_dropped == принято``) при ``pause`` из другого потока посреди потока заданий.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from Plugins.io.robot_io.tests.test_robot_io_hub_busy import J1, J2, J3, OK, _Hub, _job, _Rig, _wait

_DEADLINE_S = 5.0


def _watch_lock(rig: _Rig) -> list[str]:
    """Записать, где ``_deque_lock`` оказался взят в момент отчёта в health или публикации в state."""
    held_at: list[str] = []
    lock = rig.plugin._deque_lock
    track_error = rig.services.track_error
    merge = rig.services.state_proxy.merge

    def spy_track_error(exc: BaseException, payload: Any = None) -> None:
        if lock.locked():
            held_at.append("health.report_error")
        track_error(exc, payload)

    def spy_merge(path: str, data: dict, *args: Any, **kwargs: Any) -> None:
        if lock.locked():
            held_at.append("state.merge")
        merge(path, data, *args, **kwargs)

    rig.services.track_error = spy_track_error  # type: ignore[method-assign]
    rig.services.state_proxy.merge = spy_merge  # type: ignore[method-assign]
    return held_at


def test_pause_reports_and_publishes_outside_deque_lock() -> None:
    """Агрегат очереди при ``pause`` и отказ ``_enqueue`` на паузе: ни одной записи и публикации под замком."""
    rig = _Rig()
    held_at = _watch_lock(rig)
    rig.process(J1, J2)
    rig.plugin.pause(rig.ctx)
    rig.process(J3)  # отказ на паузе

    assert (rig.reg.jobs_dropped, len(rig.services.incidents), held_at) == (3, 2, [])


def test_forwarder_pause_drop_reports_outside_deque_lock() -> None:
    rig = _Rig()
    held_at = _watch_lock(rig)
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: len(rig.hub.calls) >= 1), "J1 не дошёл до хаба"
        rig.plugin.pause(rig.ctx)
        assert _wait(lambda: rig.reg.jobs_dropped >= 1, 2.0), "форвардер не снял задание в руках"
    finally:
        rig.finish()

    assert (rig.reg.jobs_dropped, len(rig.services.incidents), held_at) == (1, 1, [])


def test_pause_amid_job_stream_accounts_every_job_once_and_stops_the_robot() -> None:
    """Поток заданий и ``pause`` из другого потока: принято == учтено; после ``pause`` хабу уйдёт не больше одного."""
    total = 60
    rig = _Rig(maxlen=200, hub=_Hub(default=OK))
    rig.start()
    paused = threading.Event()

    def producer() -> None:
        for slot in range(total):
            rig.plugin.process([_job(slot, float(slot))])
            if slot == total // 3:
                paused.set()  # пауза придёт посреди потока
            time.sleep(0.002)

    thread = threading.Thread(target=producer, daemon=True)
    thread.start()
    assert paused.wait(_DEADLINE_S)
    rig.plugin.pause(rig.ctx)
    calls_at_pause = len(rig.hub.calls)
    thread.join(_DEADLINE_S)
    assert not thread.is_alive(), "поток заданий завис"
    _wait(lambda: rig.reg.jobs_forwarded + rig.reg.jobs_dropped >= total, 2.0)
    time.sleep(0.3)
    try:
        calls_final = len(rig.hub.calls)
    finally:
        rig.finish()

    assert rig.reg.jobs_forwarded + rig.reg.jobs_dropped == total
    assert rig.reg.queue_len == 0
    assert rig.plugin._in_flight is None
    # запрос, прошедший проверку до pause, мог уйти позже возврата pause; второго такого быть не может
    assert calls_final - calls_at_pause <= 1, (calls_at_pause, calls_final)
