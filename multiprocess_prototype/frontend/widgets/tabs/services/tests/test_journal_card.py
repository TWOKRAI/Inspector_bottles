"""Приёмочные тесты карточки сервиса со ``status_probe`` (задача 1.2a; поправки 46 и 47).

Запись ``journal`` в реестре не трогается: регистрируется своя, ``journal_card_probe``,
с тем же ``meta``. Адаптер, presenter и секция — настоящие.
"""

from __future__ import annotations

import faulthandler
import sys
from contextlib import contextmanager
from types import ModuleType

import pytest
from PySide6.QtWidgets import QLabel

from multiprocess_framework.modules.service_module import ServiceLifecycle
from multiprocess_framework.modules.service_module.registry import ServiceEntry, ServiceRegistry
from multiprocess_prototype.adapters import ServiceManagerFromRegistry
from multiprocess_prototype.domain.tests._fakes import FakeAuthFacade, FakeConfigStore
from multiprocess_prototype.domain.tests.conftest import make_test_app_services
from multiprocess_prototype.frontend.widgets.tabs.services._sections import _ServiceSection
from multiprocess_prototype.frontend.widgets.tabs.services.presenter import ServicesPresenter
from Services.journal.wiring import make_journal_sink, reset_current_journal

_NAME = "journal_card_probe"
_META = {"status_probe": "Services.journal.wiring:status_report"}
_CONFIG = {
    "default_storage": "m",
    "storages": {"m": {"factory": "Services.journal.memory_storage:make"}},
    "journals": {"a": {"delivery": "sync"}, "b": {"enabled": False}},
}
_NOT_WIRED = "<b>Статус:</b> не пишет: журнал процесса не сшит"
_WRITING = "<b>Статус:</b> пишет: процесс «p1», записано 0, потеряно 0"


class _ProbeService:
    name = _NAME

    def start(self, config: dict) -> bool:
        return True

    def stop(self) -> bool:
        return True

    def get_status(self) -> dict:
        return {}


class _ProbeBrokenError(Exception):
    pass


@pytest.fixture(autouse=True)
def _hang_guard():
    """Qt-вызовы идут только в главном потоке: вместо join — убить процесс через 60 с."""
    faulthandler.dump_traceback_later(60, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture
def wire():
    """Сшить журнал процесса ``p1``; после теста закрыть."""
    made: list = []

    def _wire() -> None:
        journal = make_journal_sink(_CONFIG)
        made.append(journal)
        journal.bind_process("p1")

    yield _wire
    for journal in made:
        journal.close()


@pytest.fixture(autouse=True)
def _no_current_journal():
    reset_current_journal()
    yield
    reset_current_journal()


@contextmanager
def _card(qtbot, meta: dict):
    """Секция сервиса ``journal_card_probe`` (lifecycle READY) на настоящем адаптере."""
    registry = ServiceRegistry()
    registry.register(ServiceEntry(name=_NAME, cls=_ProbeService, lifecycle=ServiceLifecycle.READY, meta=dict(meta)))
    try:
        manager = ServiceManagerFromRegistry(registry)
        services = make_test_app_services(
            services=manager, config=FakeConfigStore(), auth=FakeAuthFacade(all_permissions=True)
        )
        presenter = ServicesPresenter(services)
        section = _ServiceSection(services, _NAME, "Проба журнала", ServiceLifecycle.READY, presenter)

        def text() -> str:
            label = section.widget().findChild(QLabel, "service_status_journal_card_probe")
            assert label is not None
            return label.text()

        qtbot.addWidget(section.widget())
        yield section, manager, text
    finally:
        registry.unregister(_NAME)


def test_card_shows_summary_not_lifecycle(qtbot, monkeypatch):
    with _card(qtbot, _META) as (_section, manager, text):
        assert manager.get_lifecycle(_NAME) == ServiceLifecycle.READY
        assert text() == _NOT_WIRED  # слова ready в лейбле нет

    # второй случай: проба бросает
    broken = ModuleType("_journal_card_broken_probe")

    def report() -> dict:
        raise _ProbeBrokenError("сломано")

    broken.report = report
    monkeypatch.setitem(sys.modules, "_journal_card_broken_probe", broken)

    with _card(qtbot, {"status_probe": "_journal_card_broken_probe:report"}) as (_section, _manager, text):
        assert text() == "<b>Статус:</b> статус недоступен (_ProbeBrokenError)"


def test_card_writing_after_stop_click(qtbot, wire):
    with _card(qtbot, _META) as (section, manager, text):
        wire()  # после построения карточки и до клика: нужна повторная проба

        section._on_start_click()
        section._on_stop_click()

        assert manager.get_lifecycle(_NAME) == ServiceLifecycle.STOPPED
        assert text() == _WRITING


def test_card_refreshes_on_activated(qtbot, wire):
    with _card(qtbot, _META) as (section, _manager, text):
        assert text() == _NOT_WIRED
        wire()

        section.on_activated()

        assert text() == _WRITING
