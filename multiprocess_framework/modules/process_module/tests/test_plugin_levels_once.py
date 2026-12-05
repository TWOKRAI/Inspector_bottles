"""L1 (1.5m-race, тест автора): на процесс ровно одно хранилище уровней при одновременном первом обращении.

Всё, что может зависнуть, идёт в daemon-потоке с ``join(timeout)``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.heartbeat.telemetry import (
    PluginLevels,
    get_or_create_plugin_levels,
)

_BARRIER_TIMEOUT_S = 0.2
_DEADLINE_S = 5.0


class _Services:
    pass


class _FrozenServices:
    __slots__ = ()


def test_l1_two_first_callers_get_one_store(monkeypatch: pytest.MonkeyPatch) -> None:
    barrier = threading.Barrier(2)
    built: list[int] = []
    original = PluginLevels.__init__

    def slow_init(self: PluginLevels, *args: Any, **kwargs: Any) -> None:
        built.append(1)
        try:
            barrier.wait(_BARRIER_TIMEOUT_S)
        except threading.BrokenBarrierError:
            pass
        original(self, *args, **kwargs)

    monkeypatch.setattr(PluginLevels, "__init__", slow_init)
    services = _Services()
    got: list[Any] = []
    threads = [
        threading.Thread(target=lambda: got.append(get_or_create_plugin_levels(services)), daemon=True)
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(_DEADLINE_S)

    assert not any(thread.is_alive() for thread in threads), "поток не завершился в срок"
    assert len(got) == 2
    assert got[0] is got[1]
    assert got[0] is services.plugin_levels
    assert len(built) == 1


def test_reentrant_first_call_from_constructor_keeps_inner_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Конструктор сам зовёт функцию на тех же services: без дедлока, объект один."""
    services = _Services()
    inner: list[Any] = []
    original = PluginLevels.__init__

    def reentrant_init(self: PluginLevels, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        if not inner:
            inner.append(None)
            inner[0] = get_or_create_plugin_levels(services)

    monkeypatch.setattr(PluginLevels, "__init__", reentrant_init)
    got: list[Any] = []
    thread = threading.Thread(target=lambda: got.append(get_or_create_plugin_levels(services)), daemon=True)
    thread.start()
    thread.join(_DEADLINE_S)

    assert not thread.is_alive(), "реентерабельный вызов повис"
    assert got == [inner[0]]
    assert services.plugin_levels is inner[0]


def test_services_refusing_attribute_still_get_none() -> None:
    got: list[Any] = []
    # В потоке: если соседний тест оставил зависший поток с общим замком, тест краснеет, а не виснет.
    thread = threading.Thread(target=lambda: got.append(get_or_create_plugin_levels(_FrozenServices())), daemon=True)
    thread.start()
    thread.join(_DEADLINE_S)

    assert not thread.is_alive(), "вызов повис"
    assert got == [None]
