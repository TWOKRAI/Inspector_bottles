# -*- coding: utf-8 -*-
"""Приёмочные тесты разделов «Вердикты» и «Аудит» (задача 2.8), написаны вслепую, до реализации.

Источник — ``plans/2026-11-27_journal-unified-service/tasks/2.8.md`` (REDS, «Литералы для tester»).
Проверяется то, что видит оператор: названия разделов дерева, ``objectName`` панелей, заголовки и
ячейки таблицы после «Обновить», строка состояния. Класс панели не проверяется.

Журнал настоящий: ``make_journal_sink`` на конфиге из ``system.yaml``, каждое хранилище заменено
памятью (настоящие ``data/*.db`` не открываются). Образец — фикстура ``make_journal`` в
``test_journal_panel.py``.
"""

from __future__ import annotations

import copy
import time
from pathlib import Path

import pytest
import yaml
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QTableView

from Services.journal.wiring import NullJournal, make_journal_sink, reset_current_journal

_SYSTEM_YAML = Path(__file__).resolve().parents[5] / "backend" / "config" / "system.yaml"

#: Местное время 2026-03-05 14:07:09; литерал ниже не зависит от часового пояса машины.
_TS = time.mktime((2026, 3, 5, 14, 7, 9, 0, 0, -1))
_TS_TEXT = "2026-03-05 14:07:09"
_TS1_TEXT = "2026-03-05 14:07:10"  # _TS + 1 секунда

_HEADERS = ["Время", "Событие", "Объект", "Сводка"]
_AUDIT_HEADERS = ["Время", "Процесс", "Сводка"]
_NULL_REASON = "журнал не настроен в процессе GUI"


# ---------------------------------------------------------------------------
# Фейки и фикстуры
# ---------------------------------------------------------------------------


class _FakeSource:
    """Пустой RecordSource для разделов Логи/Ошибки/Статистика."""

    def list_records(self, kind=None, module=None, severity_in=None, offset=0, limit=100, newest_first=True):
        return []

    def count(self, kind=None):
        return 0

    def clear(self, kind=None):
        return 0


class _CountingJournal:
    """Считает обращения; страниц не отдаёт. Нужен только для «конструктор журнал не читает»."""

    def __init__(self):
        self.calls: list[str] = []

    def read(self, q):
        self.calls.append("read")
        return {"v": 1, "records": [], "next": "", "has_more": False, "lost": False, "dropped": 0, "error": None}

    def passport(self, journal):
        self.calls.append("passport")
        return {"columns": []}

    def journals(self, q=None, /):
        self.calls.append("journals")
        return {"v": 1, "envelope": [], "journals": {}}


@pytest.fixture(autouse=True)
def _no_current_journal():
    """Журнал процесса не протекает между тестами."""
    reset_current_journal()
    yield
    reset_current_journal()


@pytest.fixture
def make_journal():
    """Настоящий журнал приложения на хранилищах в памяти."""
    built = []

    def _make():
        raw = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
        cfg = copy.deepcopy(raw["observability"]["documents"]["config"])
        # Тесты пишут постоянное ``_TS``; окно ``ts`` держат тесты 1.5g (поправка 94).
        cfg.pop("ts_past_max_sec", None)
        cfg.pop("ts_future_max_sec", None)
        for name in list(cfg["storages"]):
            cfg["storages"][name] = {"factory": "Services.journal.memory_storage:make", "config": {}}
        journal = make_journal_sink(cfg)
        built.append(journal)
        return journal

    yield _make
    for journal in built:
        journal.close()


def _flush(journal):
    assert journal.flush(10.0)["pending"] == 0, "предусловие теста: очередь журнала слита"


# ---------------------------------------------------------------------------
# Чтение того, что видит оператор
# ---------------------------------------------------------------------------


def _tabs(qtbot, journal=None):
    from multiprocess_prototype.frontend.widgets.tabs.observability.observability_tabs import ObservabilityTabs

    if journal is None:
        tabs = ObservabilityTabs(source=_FakeSource())
    else:
        tabs = ObservabilityTabs(source=_FakeSource(), journal=journal)
    qtbot.addWidget(tabs)
    return tabs


def _section_panel(tabs, name):
    """Панель раздела; её отсутствие — отдельное, ясное падение (причина красного: раздела нет)."""
    panel = tabs.journal_panel(name)
    assert panel is not None, f"нет раздела журнала {name!r} во вкладке «Наблюдаемость»"
    return panel


def _table(panel, name):
    table = panel.findChild(QTableView, f"journal_table_{name}")
    assert table is not None, f"нет таблицы journal_table_{name}"
    return table


def _headers(panel, name):
    model = _table(panel, name).model()
    return [model.headerData(i, Qt.Orientation.Horizontal) for i in range(model.columnCount())]


def _rows(panel, name):
    model = _table(panel, name).model()
    if model is None:
        return []
    return [[model.index(r, c).data() for c in range(model.columnCount())] for r in range(model.rowCount())]


def _assert_status(panel, name, text):
    """Строка состояния: и текст панели, и то, что написано в метке на экране."""
    assert panel.status_text() == text
    label = panel.findChild(QLabel, f"journal_status_{name}")
    assert label is not None, f"нет метки journal_status_{name}"
    if text:
        assert label.text() == text
        assert not label.isHidden()
    else:
        assert label.isHidden() or label.text() == ""


def _click_refresh(panel):
    panel.action_buttons()[0].click()  # «Обновить»


# ---------------------------------------------------------------------------
# Раздел дерева, панель, заголовки
# ---------------------------------------------------------------------------


def test_journal_sections_order_ends_with_verdict_and_audit(qtbot):
    tabs = _tabs(qtbot, NullJournal())

    tree = tabs.tree_nav
    titles = [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())]

    assert titles == [
        "Логи",
        "Ошибки",
        "Статистика",
        "Команды приборов",
        "Отказы команд",
        "Неизвестные команды",
        "Вердикты",
        "Аудит",
    ]


@pytest.mark.parametrize("name", ["verdict", "audit"])
def test_verdict_and_audit_use_journal_panel(qtbot, make_journal, name):
    journal = make_journal()
    tabs = _tabs(qtbot, journal)

    tabs.select_tree_key(name)

    panel = _section_panel(tabs, name)
    assert panel.objectName() == f"journal_panel_{name}"
    assert panel.isVisibleTo(tabs)
    assert [button.text() for button in panel.action_buttons()] == ["Обновить", "Дальше"]
    assert _headers(panel, name) == (_AUDIT_HEADERS if name == "audit" else _HEADERS)


# ---------------------------------------------------------------------------
# Строки после «Обновить»
# ---------------------------------------------------------------------------


def test_verdict_rows_after_refresh(qtbot, make_journal):
    journal = make_journal()
    tabs = _tabs(qtbot, journal)
    tabs.select_tree_key("verdict")
    panel = _section_panel(tabs, "verdict")
    _assert_status(panel, "verdict", "записей нет")

    assert journal.record("verdict", "reject", ts=_TS, subject="item-42", summary="брак, 0.91") > 0
    assert journal.record("verdict", "pass", ts=_TS + 1, subject="item-43", summary="годно, 0.99") > 0
    _flush(journal)
    _click_refresh(panel)

    _assert_status(panel, "verdict", "")
    assert _rows(panel, "verdict") == [
        [_TS1_TEXT, "pass", "item-43", "годно, 0.99"],
        [_TS_TEXT, "reject", "item-42", "брак, 0.91"],
    ]


def test_audit_rows_after_refresh(qtbot, make_journal):
    journal = make_journal()
    tabs = _tabs(qtbot, journal)
    tabs.select_tree_key("audit")
    panel = _section_panel(tabs, "audit")
    _assert_status(panel, "audit", "записей нет")

    # Настоящий писатель пишет по старому пути: ``event`` и ``subject`` у записи пусты.
    assert journal.append({"kind": "audit", "ts": _TS, "source": "camera_0", "summary": "set_level gui"}) is True
    _flush(journal)
    _click_refresh(panel)

    _assert_status(panel, "audit", "")
    assert _rows(panel, "audit") == [[_TS_TEXT, "", "set_level gui"]]


def test_audit_source_is_not_a_visible_column(qtbot, make_journal):
    journal = make_journal()
    tabs = _tabs(qtbot, journal)
    tabs.select_tree_key("audit")
    panel = _section_panel(tabs, "audit")

    assert journal.append({"kind": "audit", "ts": _TS, "source": "camera_0", "summary": "set_level gui"}) is True
    _flush(journal)
    _click_refresh(panel)

    assert "camera_0" not in [cell for row in _rows(panel, "audit") for cell in row]
    assert len(_rows(panel, "audit")) == 1  # запись дошла до таблицы, а не потерялась


# ---------------------------------------------------------------------------
# Пустой журнал, журнал не настроен, конструктор
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["verdict", "audit"])
def test_verdict_and_audit_empty_journal_says_no_records(qtbot, make_journal, name):
    journal = make_journal()
    tabs = _tabs(qtbot, journal)

    tabs.select_tree_key(name)

    panel = _section_panel(tabs, name)
    _assert_status(panel, name, "записей нет")
    assert _rows(panel, name) == []
    assert not panel.action_buttons()[1].isEnabled()  # «Дальше» без страницы недоступна


@pytest.mark.parametrize("name", ["verdict", "audit"])
def test_verdict_and_audit_null_journal_shows_reason(qtbot, name):
    tabs = _tabs(qtbot, NullJournal())

    tabs.select_tree_key(name)

    panel = _section_panel(tabs, name)
    _assert_status(panel, name, _NULL_REASON)
    assert _rows(panel, name) == []


@pytest.mark.parametrize("name", ["verdict", "audit"])
def test_verdict_and_audit_constructor_does_not_read_journal(qtbot, name):
    journal = _CountingJournal()

    tabs = _tabs(qtbot, journal)

    # без панели проверка «журнал не трогали» прошла бы и сейчас: раздел обязан существовать
    _section_panel(tabs, name)
    assert journal.calls == []
