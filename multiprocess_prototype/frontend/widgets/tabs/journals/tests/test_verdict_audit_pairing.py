# -*- coding: utf-8 -*-
"""Разделы «Вердикты» и «Аудит» (задача 2.8): заголовок ведёт в свой журнал, раздел только читает.

Раздел выбирается так, как его выбирает оператор, — по тексту пункта дерева, а не по ключу.
Проверяется то, что видно в дереве виджетов показанной вкладки. Ожидаемые значения — литералы,
из кода вкладки они не берутся.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QWidget

from Services.journal.wiring import NullJournal


class _EmptySource:
    """Пустой RecordSource для разделов Логи/Ошибки/Статистика."""

    def list_records(self, kind=None, module=None, severity_in=None, offset=0, limit=100, newest_first=True):
        return []

    def count(self, kind=None):
        return 0

    def clear(self, kind=None):
        return 0


@pytest.fixture
def tabs(qtbot):
    """Настоящая вкладка «Наблюдаемость», показанная на экране (offscreen)."""
    from multiprocess_prototype.frontend.widgets.tabs.observability.observability_tabs import ObservabilityTabs

    widget = ObservabilityTabs(source=_EmptySource(), journal=NullJournal())
    qtbot.addWidget(widget)
    widget.show()
    return widget


def _choose(tabs, title):
    """Выбрать пункт дерева по его тексту; убедиться, что выбран именно он."""
    items = tabs.tree_nav.findItems(title, Qt.MatchFlag.MatchExactly)
    assert len(items) == 1, f"пунктов дерева с текстом {title!r}: {len(items)}"
    tabs.tree_nav.setCurrentItem(items[0])
    assert tabs.tree_nav.currentItem().text(0) == title


def _visible_journal_panels(tabs):
    return [
        w.objectName()
        for w in tabs.findChildren(QWidget)
        if w.objectName().startswith("journal_panel_") and w.isVisible()
    ]


def _visible_button_texts(tabs):
    """Все видимые кнопки вкладки любого класса, не только отданные разделом."""
    return sorted(b.text() for b in tabs.findChildren(QAbstractButton) if b.isVisible())


def test_title_opens_its_own_journal(tabs):
    _choose(tabs, "Вердикты")
    assert _visible_journal_panels(tabs) == ["journal_panel_verdict"]

    _choose(tabs, "Аудит")
    assert _visible_journal_panels(tabs) == ["journal_panel_audit"]


@pytest.mark.parametrize(
    ("title", "panel_name"),
    [("Вердикты", "journal_panel_verdict"), ("Аудит", "journal_panel_audit")],
    ids=["verdict", "audit"],
)
def test_section_offers_only_reading_buttons(tabs, title, panel_name):
    _choose(tabs, title)
    # Достижимость: без выбранного раздела «лишних кнопок нет» прошло бы впустую.
    assert _visible_journal_panels(tabs) == [panel_name]

    # Служебных кнопок, общих для всех разделов, во вкладке нет: undo/redo она не включает.
    assert _visible_button_texts(tabs) == ["Дальше", "Обновить"]
