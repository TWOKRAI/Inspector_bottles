# -*- coding: utf-8 -*-
"""Слепая приёмка: один HealthState на процесс при конкурентном первом обращении.

Критерии H1-H5 написаны ДО реализации.

Как строится перекрытие. ``HealthState.__init__`` обёрнут: каждый вход считается и
встаёт на барьер на двоих ВНУТРИ окна «проверил — сконструировал — сохранил».
Реализация с гонкой пускает в конструктор оба потока, и барьер срабатывает.
Реализация, сериализующая конструирование, пускает один поток: он ждёт свой таймаут,
получает ``BrokenBarrierError`` и идёт дальше. Дедлока нет ни в одном из случаев.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.health.state import (
    HealthState,
    get_or_create_health_state,
)
from multiprocess_framework.modules.process_module.plugins.base import PluginContext

#: Сколько конструктор ждёт второго участника, сек.
_BARRIER_TIMEOUT_SEC = 2.0
#: Дедлайн на поток: зависшая реализация даёт красный, а не зависший прогон.
_JOIN_DEADLINE_SEC = 15.0


class _Services:
    """Минимальные services процесса без health-состояния."""

    def __init__(self) -> None:
        self.name = "blind_process"

    def log_debug(self, message: str, **kwargs: Any) -> None:
        pass

    def log_info(self, message: str, **kwargs: Any) -> None:
        pass

    def log_warning(self, message: str, **kwargs: Any) -> None:
        pass

    def log_error(self, message: str, **kwargs: Any) -> None:
        pass

    def log_critical(self, message: str, **kwargs: Any) -> None:
        pass

    def track_error(self, *args: Any, **kwargs: Any) -> None:
        pass


class _SetattrRefusingServices(_Services):
    """Любое присваивание атрибута после конструктора бросает."""

    def __init__(self) -> None:
        object.__setattr__(self, "name", "frozen_process")

    def __setattr__(self, key: str, value: Any) -> None:
        raise AttributeError(f"immutable services: cannot set {key}")


class _SlotsServices:
    """Иммутабельный по построению фейк: ни ``__dict__``, ни ``__weakref__``."""

    __slots__ = ()
    name = "slots_process"

    def log_debug(self, message: str, **kwargs: Any) -> None:
        pass

    def log_info(self, message: str, **kwargs: Any) -> None:
        pass

    def log_warning(self, message: str, **kwargs: Any) -> None:
        pass

    def log_error(self, message: str, **kwargs: Any) -> None:
        pass

    def log_critical(self, message: str, **kwargs: Any) -> None:
        pass


class _ConstructionGate:
    """Считает входы в ``HealthState.__init__`` и сводит двоих внутри конструктора."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.constructed = 0
        self._count_lock = threading.Lock()
        self._barrier = threading.Barrier(2, timeout=_BARRIER_TIMEOUT_SEC)
        original_init = HealthState.__init__
        gate = self

        def gated_init(state: HealthState, *args: Any, **kwargs: Any) -> None:
            with gate._count_lock:
                gate.constructed += 1
            try:
                gate._barrier.wait()
            except threading.BrokenBarrierError:
                pass  # второй участник не пришёл: конструирование сериализовано
            original_init(state, *args, **kwargs)

        monkeypatch.setattr(HealthState, "__init__", gated_init)


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> _ConstructionGate:
    return _ConstructionGate(monkeypatch)


def _run_concurrently(*calls: Callable[[], Any]) -> list[Any]:
    """Выполнить вызовы в daemon-потоках; вернуть результаты в порядке аргументов."""
    results: list[Any] = [None] * len(calls)
    failures: list[BaseException] = []

    def runner(index: int, call: Callable[[], Any]) -> None:
        try:
            results[index] = call()
        except BaseException as exc:  # noqa: BLE001 - исключение потока должно дойти до теста
            failures.append(exc)

    threads = [threading.Thread(target=runner, args=(i, c), daemon=True) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(_JOIN_DEADLINE_SEC)

    assert [t.is_alive() for t in threads] == [False] * len(calls), "поток не завершился в дедлайн"
    assert failures == []
    return results


def test_h1_one_context_concurrent_first_report_builds_one_state(gate: _ConstructionGate) -> None:
    services = _Services()
    ctx = PluginContext(services)

    _run_concurrently(
        lambda: ctx.health.report_error(RuntimeError("first"), context="h1_a"),
        lambda: ctx.health.report_error(RuntimeError("second"), context="h1_b"),
    )

    stored = services._health_state
    observed = (gate.constructed, ctx.health.error_count, stored.error_count)
    assert observed == (1, 2, 2), "(constructed, ctx.health.error_count, stored.error_count)"

    # Состояние за ctx.health - то самое, что лежит на services: новый отчёт виден там.
    ctx.health.report_error(RuntimeError("third"), context="h1_c")
    assert stored.error_count == 3
    assert services._health_state is stored


def test_h2_concurrent_get_or_create_returns_the_stored_object(gate: _ConstructionGate) -> None:
    services = _Services()

    first, second = _run_concurrently(
        lambda: get_or_create_health_state(services),
        lambda: get_or_create_health_state(services),
    )

    stored = services._health_state
    observed = (gate.constructed, first is second, first is stored and second is stored)
    assert observed == (1, True, True), "(constructed, first is second, both are stored)"


def test_h3_two_contexts_concurrent_first_health_share_one_state(gate: _ConstructionGate) -> None:
    services = _Services()
    base = PluginContext(services)
    ctx_a = base.with_config({}, plugin_name="plugin_a")
    ctx_b = base.with_config({}, plugin_name="plugin_b")

    _run_concurrently(
        lambda: ctx_a.health.report_error(RuntimeError("from a"), context="h3_a"),
        lambda: ctx_b.health.report_error(RuntimeError("from b"), context="h3_b"),
    )

    observed = (
        gate.constructed,
        services._health_state.error_count,
        ctx_a.health.error_count,
        ctx_b.health.error_count,
    )
    assert observed == (1, 2, 2, 2), "(constructed, stored count, ctx_a count, ctx_b count)"


def test_h4_plugin_first_health_concurrent_with_core_lookup(gate: _ConstructionGate) -> None:
    services = _Services()
    ctx = PluginContext(services).with_config({}, plugin_name="plugin_a")

    _, core_state = _run_concurrently(
        lambda: ctx.health.report_error(RuntimeError("from plugin"), context="h4"),
        lambda: get_or_create_health_state(services),
    )

    observed = (gate.constructed, core_state.error_count)
    assert observed == (1, 1), "(constructed, error count visible to the core)"
    assert core_state is services._health_state


@pytest.mark.parametrize("services_class", [_SetattrRefusingServices, _SlotsServices])
def test_h5_immutable_services_still_give_working_reporter(services_class: type) -> None:
    services = services_class()
    ctx = PluginContext(services)

    def report_twice_and_look_up() -> tuple[int, int, bool]:
        ctx.health.report_error(RuntimeError("one"), context="h5")
        after_one = ctx.health.error_count
        ctx.health.report_error(RuntimeError("two"), context="h5")
        looked_up = get_or_create_health_state(services)
        return after_one, ctx.health.error_count, isinstance(looked_up, HealthState)

    (observed,) = _run_concurrently(report_twice_and_look_up)

    assert observed == (1, 2, True)
    assert hasattr(services, "_health_state") is False  # фейк действительно ничего не принял
