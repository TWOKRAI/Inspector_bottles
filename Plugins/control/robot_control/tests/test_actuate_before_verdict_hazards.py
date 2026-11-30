"""Опасности перестановки «привод, потом вердикт» (тесты автора).

Привод теперь стоит перед записью, значит его сбой может унести с собой вердикт
или сбить фронт решения.
"""

from __future__ import annotations

from typing import Any

import pytest

from Plugins.control.robot_control.tests.test_actuate_before_verdict import _Rig, _feed, _item


def _rig_with_broken_scheduler() -> _Rig:
    rig = _Rig(200)

    def boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("планировщик упал")

    rig.scheduler.schedule = boom  # type: ignore[method-assign]
    return rig


def test_raising_scheduler_does_not_take_the_verdict_with_it() -> None:
    rig = _rig_with_broken_scheduler()

    with pytest.raises(RuntimeError, match="планировщик упал"):
        _feed(rig.plugin, _item(capture_ts=1000.0))

    assert rig.writes == ["verdict"]


def test_scheduler_failure_does_not_reopen_the_front() -> None:
    rig = _rig_with_broken_scheduler()

    for capture_ts in (1000.0, 1000.04):
        with pytest.raises(RuntimeError, match="планировщик упал"):
            _feed(rig.plugin, _item(capture_ts=capture_ts))

    assert rig.writes == ["verdict"]
