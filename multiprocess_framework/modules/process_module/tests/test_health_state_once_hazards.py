"""1.5m-race, тест автора: реентерабельный первый вызов не даёт двух ``HealthState``.

Всё, что может зависнуть, идёт в daemon-потоке с ``join(timeout)``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.health import get_or_create_health_state
from multiprocess_framework.modules.process_module.health.state import HealthState

_DEADLINE_S = 5.0


class _Services:
    pass


def test_reentrant_first_call_from_constructor_keeps_inner_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Конструктор сам зовёт функцию на тех же services: без дедлока, объект один."""
    services = _Services()
    inner: list[Any] = []
    original = HealthState.__init__

    def reentrant_init(self: HealthState, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        if not inner:
            inner.append(None)
            inner[0] = get_or_create_health_state(services)

    monkeypatch.setattr(HealthState, "__init__", reentrant_init)
    got: list[Any] = []
    thread = threading.Thread(target=lambda: got.append(get_or_create_health_state(services)), daemon=True)
    thread.start()
    thread.join(_DEADLINE_S)

    assert not thread.is_alive(), "реентерабельный вызов повис"
    assert got == [inner[0]]
    assert services._health_state is inner[0]
