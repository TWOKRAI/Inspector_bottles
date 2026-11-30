# -*- coding: utf-8 -*-
"""Тесты автора на опасные места панели журнала (задачи 2.1 и 2.1a): объём, повторный вход,
курсор после конца и после смены группы, отказ чтения, негодное значение в записи и каталоге."""

from __future__ import annotations

import copy

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox

from multiprocess_prototype.frontend.widgets.tabs.journals.journal_model import JournalModel
from multiprocess_prototype.frontend.widgets.tabs.journals.journal_panel import JournalPanel
from multiprocess_prototype.frontend.widgets.tabs.observability.observability_tabs import ObservabilityTabs
from Services.journal import make_journal_sink
from Services.journal.wiring import NullJournal


def _page(events=(), *, next_cursor="", has_more=False, error=None, records=None):
    return {
        "v": 1,
        "records": records if records is not None else [{"event": e} for e in events],
        "next": next_cursor,
        "has_more": has_more,
        "lost": False,
        "dropped": 0,
        "error": error,
    }


class _Journal:
    """Страницы по очереди (последняя повторяется); ``on_read`` зовётся внутри ``read``."""

    def __init__(self, *pages):
        self._pages = list(pages)
        self.queries: list[dict] = []
        self.on_read = None

    def passport(self, name):
        return {"columns": ["event"]}

    def journals(self):
        return {"envelope": []}

    def read(self, q):
        self.queries.append(copy.deepcopy(q))
        if self.on_read is not None:
            self.on_read()
        page = self._pages.pop(0) if len(self._pages) > 1 else self._pages[0]
        if isinstance(page, Exception):
            raise page
        return copy.deepcopy(page)


def _panel(qtbot, journal, name="any_log"):
    panel = JournalPanel(journal, name)
    qtbot.addWidget(panel)
    return panel


def _cells(panel, column=0):
    model = panel.model
    return [model.index(row, column).data() for row in range(model.rowCount())]


def _next_enabled(panel):
    return panel.action_buttons()[1].isEnabled()


def test_ten_thousand_rows_one_read_one_page(qtbot):
    """Настоящий журнал: на «Обновить» один ``read``, в модели одна страница, а не вся история."""
    journal = make_journal_sink(
        {
            "default_storage": "main",
            "storages": {"main": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": {"big": {"delivery": "sync"}},
        }
    )
    try:
        for i in range(10_000):
            assert journal.record("big", f"r{i}") > 0
        reads = []
        real_read = journal.read
        journal.read = lambda q: reads.append(q) or real_read(q)
        panel = _panel(qtbot, journal, "big")

        panel.refresh()

        assert len(reads) == 1
        assert panel.model.rowCount() == 100
        events = _cells(panel, column=1)  # колонки по умолчанию: ts, event, subject, summary
        assert (events[0], events[-1]) == ("r9999", "r9900")
        assert _next_enabled(panel)
    finally:
        journal.close()


def test_refresh_from_inside_read_is_ignored(qtbot):
    journal = _Journal(_page(["a"], next_cursor="c1", has_more=True))
    panel = _panel(qtbot, journal)
    journal.on_read = lambda: len(journal.queries) < 3 and panel.refresh()

    panel.refresh()

    assert len(journal.queries) == 1
    assert _cells(panel) == ["a"]
    assert _next_enabled(panel)


def test_refresh_from_model_reset_handler_is_ignored(qtbot):
    journal = _Journal(_page(["a"]))
    panel = _panel(qtbot, journal)
    # Обработчик ограничен: без защиты тест краснеет по счётчику, а не роняет процесс рекурсией.
    panel.model.modelReset.connect(lambda: len(journal.queries) < 3 and panel.refresh())

    panel.refresh()

    assert len(journal.queries) == 1
    assert _cells(panel) == ["a"]


def test_raising_read_does_not_leave_the_panel_stuck(qtbot):
    journal = _Journal(RuntimeError("boom"), _page(["a"]))
    panel = _panel(qtbot, journal)

    with pytest.raises(RuntimeError):
        panel.refresh()
    panel.refresh()

    assert _cells(panel) == ["a"]


def test_next_page_without_a_next_page_reads_nothing(qtbot):
    """До первого чтения и после конца курсора таблица не меняется и журнал не зовётся."""
    journal = _Journal(_page(["a"], next_cursor="c1", has_more=True), _page(["b"], next_cursor="c2"))
    panel = _panel(qtbot, journal)

    panel.next_page()
    assert journal.queries == []

    panel.refresh()
    panel.next_page()
    panel.next_page()

    assert [q.get("after") for q in journal.queries] == [None, "c1"]
    assert _cells(panel) == ["b"]
    assert panel.status_text() == ""
    assert not _next_enabled(panel)


def test_error_on_next_page_clears_table_and_drops_the_cursor(qtbot):
    journal = _Journal(
        _page(["a"], next_cursor="c1", has_more=True),
        _page(error={"code": "storage_error", "detail": "OperationalError"}, next_cursor="c1"),
        _page(["a"], next_cursor="c1", has_more=True),
    )
    panel = _panel(qtbot, journal)
    # Чтение в конструкторе сдвинуло бы очередь страниц, и проверки ниже совпали бы случайно.
    assert journal.queries == []
    panel.refresh()

    panel.next_page()

    assert _cells(panel) == []
    assert panel.status_text() == "ошибка чтения журнала: storage_error"
    assert not _next_enabled(panel)
    panel.next_page()
    assert len(journal.queries) == 2

    panel.refresh()

    assert "after" not in journal.queries[-1]
    assert _cells(panel) == ["a"]
    assert panel.status_text() == ""
    assert _next_enabled(panel)


def test_repeats_without_a_value_reads_as_one(qtbot):
    """Настоящий журнал всегда кладёт ``repeats``; запись без поля и с ``None`` — только фейком."""
    journal = _Journal(_page(records=[{"event": "a"}, {"event": "b", "repeats": None}]))
    journal.passport = lambda name: {"columns": ["repeats"]}
    panel = _panel(qtbot, journal)

    panel.refresh()

    assert _cells(panel) == ["1", "1"]


class _EmptySource:
    """Пустой стор для разделов «Логи»/«Ошибки»/«Статистика»."""

    def list_records(self, kind=None, module=None, severity_in=None, offset=0, limit=100, newest_first=True):
        return []

    def count(self, kind=None):
        return 0

    def clear(self, kind=None):
        return 0


def test_selecting_a_section_again_reads_the_journal_again(qtbot):
    journal = _Journal(_page(["first"]), _page(["other"]), _page(["again"]))
    tabs = ObservabilityTabs(source=_EmptySource(), journal=journal)
    qtbot.addWidget(tabs)

    tabs.select_tree_key("device_command")
    tabs.select_tree_key("command_refusal")
    tabs.select_tree_key("device_command")

    assert [q["journal"] for q in journal.queries] == ["device_command", "command_refusal", "device_command"]
    assert _cells(tabs.journal_panel("device_command")) == ["again"]


def test_unknown_commands_section_present(qtbot):
    """1.5k: раздел «Неизвестные команды» есть и без настроенного журнала называет причину."""
    tabs = ObservabilityTabs(source=_EmptySource(), journal=NullJournal())
    qtbot.addWidget(tabs)
    tree = tabs.tree_nav

    assert [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())] == [
        "Логи",
        "Ошибки",
        "Статистика",
        "Команды приборов",
        "Отказы команд",
        "Неизвестные команды",
    ]
    panel = tabs.journal_panel("command_unknown")
    assert panel is not None
    tabs.select_tree_key("command_unknown")
    assert panel.status_text() == "журнал не настроен в процессе GUI"
    assert _cells(panel) == []


def test_second_refresh_reads_columns_and_titles_again(qtbot):
    """Поправка 70: ``refresh()`` спрашивает паспорт и каталог каждый раз."""
    columns = ["event"]
    envelope = [{"field": "event", "title": "Событие"}]
    journal = _Journal(_page(records=[{"event": "a", "op": "go"}]))
    journal.passport = lambda name: {"columns": list(columns)}
    journal.journals = lambda: {"envelope": list(envelope)}
    panel = _panel(qtbot, journal)

    def headers():
        return [panel.model.headerData(i, Qt.Orientation.Horizontal) for i in range(panel.model.columnCount())]

    panel.refresh()
    assert headers() == ["Событие"]

    columns[:] = ["op", "event"]
    envelope[:] = [{"field": "op", "title": "Операция"}, {"field": "event", "title": "Что было"}]
    panel.refresh()

    assert headers() == ["Операция", "Что было"]
    assert _cells(panel, column=0) == ["go"]


def test_unformattable_ts_does_not_hurt_the_neighbours(qtbot):
    bad = [1e20, float("nan"), float("inf"), "2026-03-05", True, None]
    journal = _Journal(_page(records=[{"ts": value, "event": "e"} for value in bad]))
    journal.passport = lambda name: {"columns": ["ts", "event"]}
    panel = _panel(qtbot, journal)

    panel.refresh()

    assert _cells(panel, column=0) == [""] * len(bad)
    assert _cells(panel, column=1) == ["e"] * len(bad)


# ---------------------------------------------------------------------------
# Выбор группы (задача 2.1a; поправки 89 и 95)
# ---------------------------------------------------------------------------

_GROUPS = {"devices": {"title": "Приборы"}, "system": {"title": "Система"}}
_SYSTEM = {"group": {"prefix": "system"}}


class _GroupJournal(_Journal):
    """``_Journal`` с каталогом групп; считает обращения к ``journals()``."""

    def __init__(self, groups, *pages):
        super().__init__(*(pages or (_page(["a"]),)))
        self.groups = groups
        self.catalogue_reads = 0

    def journals(self):
        self.catalogue_reads += 1
        return {"envelope": [], "groups": copy.deepcopy(self.groups)}


def _combo(panel, name="any_log"):
    return panel.findChild(QComboBox, f"journal_group_{name}")


def _choose(combo, group_id):
    index = combo.findData(group_id)
    assert index >= 0, f"в списке нет пункта с данными {group_id!r}"
    combo.setCurrentIndex(index)


def _sent(journal):
    return [(q.get("where"), q.get("after")) for q in journal.queries]


def test_group_change_from_inside_read_is_ignored(qtbot):
    """Смена из ``read``: выбор прежний, «Дальше» шлёт прежний ``where``."""
    journal = _GroupJournal(_GROUPS, _page(["a"], next_cursor="c1", has_more=True))
    panel = _panel(qtbot, journal)
    panel.refresh()
    combo = _combo(panel)
    _choose(combo, "system")
    journal.queries.clear()

    def change_once():
        journal.on_read = None
        _choose(combo, "devices")

    journal.on_read = change_once
    panel.refresh()

    assert len(journal.queries) == 1
    assert combo.currentData() == "system"

    panel.next_page()

    assert _sent(journal) == [(_SYSTEM, None), (_SYSTEM, "c1")]


def test_group_change_while_the_page_is_shown_is_ignored(qtbot):
    """Смена из обработчика сброса модели: чтения нет, список возвращается к выбору presenter."""
    journal = _GroupJournal(_GROUPS)
    panel = _panel(qtbot, journal)
    panel.refresh()
    combo = _combo(panel)
    _choose(combo, "system")
    journal.queries.clear()
    # Обработчик ограничен: без защиты тест краснеет по счётчику, а не уходит в рекурсию.
    panel.model.modelReset.connect(lambda: len(journal.queries) < 3 and _choose(combo, "devices"))

    panel.refresh()

    assert len(journal.queries) == 1
    assert combo.currentData() == "system"

    panel.refresh()

    assert _sent(journal) == [(_SYSTEM, None), (_SYSTEM, None)]


def test_five_hundred_groups_one_catalogue_read_per_refresh(qtbot):
    journal = _GroupJournal({f"g{i:03d}": {"title": f"Группа {i}"} for i in range(500)})
    panel = _panel(qtbot, journal)

    panel.refresh()

    assert journal.catalogue_reads == 1
    assert _combo(panel).count() == 501

    panel.action_buttons()[0].click()

    assert journal.catalogue_reads == 2
    assert len(journal.queries) == 2


def test_bad_catalogue_items_are_skipped(qtbot):
    """Элемент не dict или без ``str`` title пропущен, ячейка показывает идентификатор;
    title ``""`` берётся как есть."""
    catalogue = {
        "bare": "Приборы",
        "none": None,
        "no_title": {},
        "number": {"title": 5},
        "empty": {"title": ""},
        "ok": {"title": "Годная"},
    }
    records = [{"group": group_id} for group_id in catalogue]
    journal = _GroupJournal(catalogue, _page(records=records))
    journal.passport = lambda name: {"columns": ["group"]}
    panel = _panel(qtbot, journal)

    panel.refresh()

    combo = _combo(panel)
    assert [combo.itemText(i) for i in range(combo.count())] == ["Все группы", "", "Годная"]
    assert [combo.itemData(i) for i in range(combo.count())] == [None, "empty", "ok"]
    assert _cells(panel) == ["bare", "none", "no_title", "number", "", "Годная"]


def test_next_page_does_not_read_the_catalogue(qtbot):
    journal = _GroupJournal(dict(_GROUPS), _page(["a"], next_cursor="c1", has_more=True))
    panel = _panel(qtbot, journal)
    panel.refresh()
    _choose(_combo(panel), "system")
    assert journal.catalogue_reads == 2
    journal.groups = {}  # перечитанный каталог снял бы отбор
    journal.queries.clear()

    panel.next_page()

    assert journal.catalogue_reads == 2
    assert _sent(journal) == [(_SYSTEM, "c1")]


def test_set_columns_none_group_titles_means_empty():
    model = JournalModel(["group"], {})
    model.set_records([{"group": "system"}])
    model.set_columns(["group"], {}, {"system": "Система"})
    assert model.index(0, 0).data() == "Система"

    model.set_columns(["group"], {}, None)

    assert model.index(0, 0).data() == "system"


def test_each_section_keeps_its_own_group(qtbot):
    journal = _GroupJournal(_GROUPS)
    tabs = ObservabilityTabs(source=_EmptySource(), journal=journal)
    qtbot.addWidget(tabs)
    tabs.select_tree_key("device_command")
    first = _combo(tabs.journal_panel("device_command"), "device_command")
    second = _combo(tabs.journal_panel("command_refusal"), "command_refusal")
    _choose(first, "system")

    tabs.select_tree_key("command_refusal")

    assert second.currentData() is None
    assert "where" not in journal.queries[-1]
    _choose(second, "devices")

    tabs.select_tree_key("device_command")

    assert first.currentData() == "system"
    assert (journal.queries[-1]["journal"], journal.queries[-1]["where"]) == ("device_command", _SYSTEM)

    tabs.select_tree_key("command_refusal")

    assert second.currentData() == "devices"
    assert journal.queries[-1]["where"] == {"group": {"prefix": "devices"}}


def test_failed_read_after_group_change_drops_the_old_cursor(qtbot):
    """Курсор прежнего отбора не уходит с новым ``where``, даже если первое чтение упало."""
    journal = _GroupJournal(
        _GROUPS,
        _page(["a"], next_cursor="c1", has_more=True),
        RuntimeError("boom"),
        _page(["b"]),
    )
    panel = _panel(qtbot, journal)
    panel.refresh()
    with qtbot.captureExceptions() as raised:
        _choose(_combo(panel), "system")
    assert len(raised) == 1

    panel.next_page()

    assert len(journal.queries) == 2

    panel.refresh()

    assert _sent(journal)[-1] == (_SYSTEM, None)
    assert _cells(panel) == ["b"]


def _wheel_down(widget):
    """Один шаг колеса вниз над виджетом; возвращает событие после доставки."""
    centre = QPointF(widget.rect().center())
    event = QWheelEvent(
        centre,
        widget.mapToGlobal(centre),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)
    return event


@pytest.mark.parametrize("focused", [False, True])
def test_wheel_over_the_group_list_does_not_change_the_selection(qtbot, focused):
    """Колесо не меняет отбор и не читает журнал; событие уходит дальше (``ignore``).

    ``WheelGuard`` приложения здесь не стоит: проверяется сам список.
    """
    journal = _GroupJournal(_GROUPS)
    panel = _panel(qtbot, journal)
    panel.show()
    panel.refresh()
    combo = _combo(panel)
    if focused:
        panel.activateWindow()
        combo.setFocus()
        qtbot.waitUntil(combo.hasFocus, timeout=2000)
    journal.queries.clear()

    events = [_wheel_down(combo), _wheel_down(combo)]

    assert journal.queries == []
    assert combo.currentData() is None
    assert [event.isAccepted() for event in events] == [False, False]
