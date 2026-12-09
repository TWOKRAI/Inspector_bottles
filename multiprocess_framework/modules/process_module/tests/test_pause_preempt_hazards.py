# -*- coding: utf-8 -*-
"""Хазард-тесты автора F1p-R: такт П-ПАУЗА ред. 2 в ``PluginOrchestrator`` (ADR-PM-072).

Проверяют то, чего не видят литералы R1-R19:

- одна ERROR на серию сбоев перечня исполнителей / ``hold``, в тексте только тип исключения; серия кончается
  тактом, в котором перечень и все ``hold`` прошли;
- порядок в ветке «событие взведено»: ``release()`` всем исполнителям ДО первого ``resume()``; каждый
  ``release()`` под своим ``try`` (сбой одного не оставляет соседа закрытым и не отменяет ``resume()``);
- бросивший ``release()`` остаётся в списке и повторяется каждый такт, одна ERROR на серию (ревью этапа 5, п.2);
- ``request_stop()`` изнутри ``pause()`` на подтверждающем такте не открывает приём (ревью этапа 5, п.1;
  решение лида 7).

Двойники — исполнители (журнал вызовов) и менеджер исполнителей; оркестратор, плагин и сервисы настоящие.
Настоящие исполнители на 4 рабочих — в ``Plugins/hub/device_hub/tests/test_pause_preempt.py``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.process_module.plugins.base import (
    PluginContext,
    PluginState,
    ProcessModulePlugin,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager

CALL_S = 5.0
SECRET = "текст-исключения-не-для-лога"

#: Журнал порядка текущего теста: исполнители пишут ``release:<имя>``, плагин — ``resume``.
_JOURNAL: list[str] = []


def bounded(fn: Callable[[], Any], timeout: float = CALL_S) -> Any:
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["ret"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["exc"] = exc

    thread = threading.Thread(target=target, name="f1pr-hz-orch", daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


class HzPlugin(ProcessModulePlugin):
    name = "hz_hub"
    category = "hub"

    def __init__(self) -> None:
        super().__init__()
        self.pause_calls = 0
        self.resume_calls = 0
        self.inside_pause: Callable[[], Any] | None = None  # зовётся изнутри pause() (стоп процесса)

    def configure(self, ctx: PluginContext) -> None:
        pass

    def pause(self, ctx: PluginContext) -> None:
        self.pause_calls += 1
        if self.inside_pause is not None:
            self.inside_pause()

    def resume(self, ctx: PluginContext) -> None:
        self.resume_calls += 1
        _JOURNAL.append("resume")


class FakeExecutor:
    """Двойник меченого исполнителя: ``hold`` отвечает «занято» (пауза не подтверждается), журнал ``release``."""

    def __init__(self, name: str, *, busy: bool = True) -> None:
        self.name = name
        self.busy = busy
        self.hold_raises = False
        self.release_raises = False
        self.holds = 0
        self.releases = 0

    def hold(self) -> tuple[int, bool]:
        self.holds += 1
        if self.hold_raises:
            raise RuntimeError(SECRET)
        return 0, self.busy

    def release(self) -> None:
        self.releases += 1
        _JOURNAL.append(f"release:{self.name}")
        if self.release_raises:
            raise RuntimeError(SECRET)


class FakeExecutorManager:
    def __init__(self, executors: list[FakeExecutor]) -> None:
        self.executors = executors
        self.listing_raises = False

    def preempt_on_pause(self) -> list[FakeExecutor]:
        if self.listing_raises:
            raise ValueError(SECRET)
        return list(self.executors)


class Stand:
    def __init__(self, executors: list[FakeExecutor]) -> None:
        _JOURNAL.clear()
        self.event = threading.Event()
        self.event.set()
        self.manager = FakeExecutorManager(executors)
        self.services = MockProcessServices(name="hz")
        self.services._current_process_status = "running"
        self.services._run_event = self.event
        self.services._run_watch_enabled = lambda: True
        self.services.executor_manager = self.manager
        self.orch = PluginOrchestrator(self.services)
        self.orch.load_and_configure_managers([{"plugin_class": f"{__name__}.HzPlugin", "plugin_name": "hz_hub"}])
        bounded(self.orch.boot)
        assert self.plugin.state is PluginState.RUNNING

    @property
    def plugin(self) -> HzPlugin:
        return self.orch.plugins[0]

    def tick(self) -> None:
        bounded(self.orch.reconcile_run_event)

    def errors(self, needle: str) -> list[str]:
        return [e["msg"] for e in self.services.logs if e["level"] == "ERROR" and needle in e["msg"]]

    def close(self) -> None:
        self.event.set()
        bounded(self.orch.shutdown, 10.0)


@pytest.fixture
def make_stand() -> Any:
    stands: list[Stand] = []

    def make(executors: list[FakeExecutor]) -> Stand:
        stand = Stand(executors)
        stands.append(stand)
        return stand

    yield make
    for stand in stands:
        stand.close()


def test_listing_failure_logs_one_error_per_series_with_type_only(make_stand: Any) -> None:
    stand = make_stand([FakeExecutor("io")])
    stand.manager.listing_raises = True
    stand.event.clear()
    for _ in range(4):
        stand.tick()
    assert len(stand.errors("перечень исполнителей упал: ValueError")) == 1
    assert not [e for e in stand.services.logs if SECRET in e["msg"]], "текст исключения попал в лог"

    stand.manager.listing_raises = False
    stand.tick()  # перечень и hold прошли — серия окончена
    assert len(stand.errors("перечень исполнителей упал")) == 1

    stand.manager.listing_raises = True
    stand.tick()
    stand.tick()
    assert len(stand.errors("перечень исполнителей упал: ValueError")) == 2


def test_hold_failure_logs_one_error_per_series_and_keeps_stop(make_stand: Any) -> None:
    broken = FakeExecutor("aux")
    broken.hold_raises = True
    stand = make_stand([FakeExecutor("io"), broken])
    stand.event.clear()
    for _ in range(3):
        stand.tick()
    assert len(stand.errors("hold исполнителя упал: RuntimeError")) == 1
    assert not [e for e in stand.services.logs if SECRET in e["msg"]], "текст исключения попал в лог"
    assert stand.plugin.pause_calls == 1, "сбой hold отменил стоп"
    assert stand.plugin.state is PluginState.RUNNING

    broken.hold_raises = False
    stand.tick()
    broken.hold_raises = True
    stand.tick()
    assert len(stand.errors("hold исполнителя упал")) == 2


def test_work_target_releases_every_executor_before_first_resume(make_stand: Any) -> None:
    first, second = FakeExecutor("io"), FakeExecutor("aux")
    first.release_raises = True
    stand = make_stand([first, second])
    stand.event.clear()
    stand.tick()
    assert stand.plugin.pause_uncommitted is True
    assert (first.releases, second.releases) == (0, 0)

    stand.event.set()
    stand.tick()
    assert _JOURNAL == ["release:io", "release:aux", "resume"]
    assert stand.plugin.resume_calls == 1
    assert stand.plugin.pause_uncommitted is False
    assert len(stand.errors("release исполнителя упал: RuntimeError")) == 1


def test_failed_release_is_retried_every_tick_with_one_error_per_series(make_stand: Any) -> None:
    executor = FakeExecutor("io")
    executor.release_raises = True
    stand = make_stand([executor])
    stand.event.clear()
    stand.tick()
    stand.event.set()
    for _ in range(3):
        stand.tick()
    assert executor.releases == 3, "бросивший release() не повторяется на следующих тактах"
    assert len(stand.errors("release исполнителя упал: RuntimeError")) == 1
    assert not [e for e in stand.services.logs if SECRET in e["msg"]], "текст исключения попал в лог"
    assert stand.plugin.resume_calls == 1

    executor.release_raises = False
    stand.tick()
    stand.tick()
    assert executor.releases == 4, "открытый исполнитель открывается повторно"

    stand.event.clear()
    stand.tick()
    executor.release_raises = True
    stand.event.set()
    stand.tick()
    assert len(stand.errors("release исполнителя упал: RuntimeError")) == 2, "новая серия без своей ERROR"


def test_stop_requested_inside_confirming_pause_keeps_intake_closed(make_stand: Any) -> None:
    """Незанятый такт: ``pause()`` зовёт ``request_stop()`` — приём закрыт, команда получает ``preempted``."""
    wm = WorkerManager("f1pr-hz-orch-wm")
    wm.initialize()
    em = ExecutorManager("f1pr-hz-orch-executors", worker_manager=wm)
    em.initialize()
    try:
        io = em.create("io", {"max_workers": 4, "preempt_on_pause": True})
        stand = make_stand([])
        stand.services.executor_manager = em
        stand.plugin.inside_pause = stand.orch.request_stop
        stand.event.clear()
        stand.tick()
        assert stand.plugin.pause_calls == 1
        assert em.describe()["executors"]["io"]["held"] is True, "приём открыт после request_stop() внутри такта"

        replies: list[Any] = []
        ran: list[str] = []
        submitted = bounded(lambda: io.submit(lambda: ran.append("op") or "op", frozenset({"p1"}), replies.append))
        assert submitted is False
        assert replies == [{"success": False, "error": "preempted"}]
        assert ran == []
    finally:
        bounded(em.shutdown, 10.0)
        bounded(wm.shutdown, 10.0)


def test_stopping_process_neither_releases_nor_resumes(make_stand: Any) -> None:
    executor = FakeExecutor("io")
    stand = make_stand([executor])
    stand.event.clear()
    stand.tick()
    bounded(stand.orch.request_stop)
    stand.event.set()
    stand.tick()
    assert executor.releases == 0
    assert stand.plugin.resume_calls == 0
    assert _JOURNAL == []
