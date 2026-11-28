"""Приёмочные тесты карточки сервиса со ``status_probe`` (задача 1.2a; поправки 46 и 47).

Запись ``journal`` в реестре не трогается: регистрируется своя, ``journal_card_probe``,
с тем же ``meta``. Адаптер, presenter и секция — настоящие.
"""

from __future__ import annotations

import faulthandler
import sys
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace

import pytest
from PySide6.QtWidgets import QLabel

from multiprocess_framework.modules.service_module import ServiceLifecycle
from multiprocess_framework.modules.service_module.registry import ServiceEntry, ServiceRegistry
from multiprocess_prototype.adapters import ServiceManagerFromRegistry
from multiprocess_prototype.domain.tests._fakes import FakeAuthFacade, FakeConfigStore
from multiprocess_prototype.domain.tests.conftest import make_test_app_services
from multiprocess_prototype.frontend.widgets.tabs.services import _sections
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


def test_card_survives_resolve_failure(qtbot, monkeypatch):
    """``resolve`` бросает: карточка остаётся с lifecycle, кнопки работают (ревью стадии 5)."""
    warnings: list = []
    monkeypatch.setattr(_sections, "logger", SimpleNamespace(warning=lambda *args: warnings.append(args)))

    def broken_resolve(self, service_id):
        raise _ProbeBrokenError("resolve")

    monkeypatch.setattr(ServiceManagerFromRegistry, "resolve", broken_resolve)

    with _card(qtbot, _META) as (section, _manager, text):
        assert text() == "<b>Статус:</b> ready"
        start, stop, _restart = section.action_buttons()

        section._on_start_click()
        assert text() == "<b>Статус:</b> running"
        assert (start.isEnabled(), stop.isEnabled()) == (False, True)

        section._on_stop_click()
        section.on_activated()
        assert text() == "<b>Статус:</b> stopped"
        assert (start.isEnabled(), stop.isEnabled()) == (True, False)

    assert warnings[0][1:] == (_NAME, "_ProbeBrokenError")


def test_card_shows_summary_markup_literally(qtbot, monkeypatch):
    """Разметка и ``&`` в summary видны дословно: лейбл несёт экранированный текст."""
    module = ModuleType("_journal_card_markup_probe")
    module.report = lambda: {"summary": "gui<b>x&amp;"}
    monkeypatch.setitem(sys.modules, "_journal_card_markup_probe", module)

    with _card(qtbot, {"status_probe": "_journal_card_markup_probe:report"}) as (_section, _manager, text):
        assert text() == "<b>Статус:</b> gui&lt;b&gt;x&amp;amp;"


@pytest.mark.parametrize("probe", [5, ["Services.journal.wiring:status_report"]])
def test_card_ignores_non_string_probe(qtbot, probe):
    """``status_probe`` не строка — карточка как без пробы."""
    with _card(qtbot, {"status_probe": probe}) as (section, _manager, text):
        assert text() == "<b>Статус:</b> ready"
        section.on_activated()
        assert text() == "<b>Статус:</b> ready"
