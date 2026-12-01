# -*- coding: utf-8 -*-
"""Приёмочные тесты задачи 2.1a (выбор группы в разделе журнала), написаны вслепую, до реализации.

Источник — ``plans/2026-11-27_journal-unified-service``: ``tasks/2.1a.md`` (RED 1–10) и
``contract-v1.md`` «Дополнения поправки 89» («Выбор группы в окне») и «Дополнения поправки 95»
(главнее карточки). Проверяется то, что видит оператор (пункты списка, строки таблицы, строка
состояния), и запросы, дошедшие до журнала.

Настоящий журнал — ``make_journal_sink`` на конфиге из ``system.yaml``: каждое хранилище заменено
на память, каталог групп — на каталог из карточки, правила ``classify`` сняты (группу ставит
подсказка ``group`` писателя). Фейковый журнал — там, где нужен каталог, меняющийся на ходу, или
группа вне каталога (настоящий журнал пишет такую подсказку как ``""``).
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from PySide6.QtWidgets import QComboBox, QLabel, QTableView

from multiprocess_prototype.frontend.widgets.tabs.journals.journal_panel import JournalPanel
from multiprocess_prototype.frontend.widgets.tabs.observability.observability_tabs import ObservabilityTabs
from Services.journal.memory_storage import MemoryStorage
from Services.journal.wiring import NullJournal, make_journal_sink, reset_current_journal

_SYSTEM_YAML = Path(__file__).resolve().parents[5] / "backend" / "config" / "system.yaml"

#: Каталог из карточки; порядок ключей намеренно не по идентификатору — список обязан упорядочить сам.
_CATALOGUE = {
    "system.config": {"title": "Настройка"},
    "system": {"title": "Система"},
    "devices": {"title": "Приборы"},
}

_NO_PREFIX_DETAIL = "операция prefix над полем group"
_NO_PREFIX_FACTORY = f"{__name__}:make_storage_without_prefix"


def _query(journal, *, group=None, after=None):
    """Запрос чтения по поправке 70; ``group`` добавляет отбор поддерева (поправка 89)."""
    query = {"journal": journal, "order": [["pos", "desc"]], "limit": 100}
    if group is not None:
        query["where"] = {"group": {"prefix": group}}
    if after is not None:
        query["after"] = after
    return query


# ---------------------------------------------------------------------------
# Хранилище без ``prefix`` (RED 8): настоящая память, отказ только на запрос с ``where``
# ---------------------------------------------------------------------------


class _StorageWithoutPrefix(MemoryStorage):
    def read(self, q):
        if "where" in q:
            return {
                "v": 1,
                "records": [],
                "next": "",
                "has_more": False,
                "lost": False,
                "error": {"code": "unsupported", "detail": _NO_PREFIX_DETAIL},
            }
        return super().read(q)


def make_storage_without_prefix(config):
    return _StorageWithoutPrefix()


# ---------------------------------------------------------------------------
# Фейки
# ---------------------------------------------------------------------------


class _EmptySource:
    """Пустой RecordSource для разделов Логи/Ошибки/Статистика."""

    def list_records(self, kind=None, module=None, severity_in=None, offset=0, limit=100, newest_first=True):
        return []

    def count(self, kind=None):
        return 0

    def clear(self, kind=None):
        return 0


class _FakeJournal:
    """Паспорт с колонкой ``group``, каталог ``groups`` меняется на ходу; помнит все обращения."""

    def __init__(self, groups, records=()):
        self.groups = {gid: {"title": title} for gid, title in groups.items()}
        self.records = [dict(r) for r in records]
        self.calls: list[str] = []
        self.queries: list[dict] = []

    def read(self, q):
        self.calls.append("read")
        self.queries.append(copy.deepcopy(q))
        return {
            "v": 1,
            "records": copy.deepcopy(self.records),
            "next": "",
            "has_more": False,
            "lost": False,
            "dropped": 0,
            "error": None,
        }

    def passport(self, journal):
        self.calls.append("passport")
        return {"columns": ["group"]}

    def journals(self, q=None, /):
        self.calls.append("journals")
        return {"v": 1, "envelope": [{"field": "group", "title": "Группа"}], "groups": copy.deepcopy(self.groups)}


# ---------------------------------------------------------------------------
# Фикстуры настоящего журнала
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_current_journal():
    """Журнал процесса не протекает между тестами."""
    reset_current_journal()
    yield
    reset_current_journal()


@pytest.fixture
def make_journal():
    """Настоящий журнал приложения на хранилищах в памяти.

    ``columns`` — колонки паспорта ``user_action``; ``groups`` — каталог групп вместо боевого;
    ``factory`` — фабрика всех хранилищ.
    """
    built = []

    def _make(*, columns=None, groups=_CATALOGUE, factory="Services.journal.memory_storage:make"):
        raw = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
        cfg = copy.deepcopy(raw["observability"]["documents"]["config"])
        for name in list(cfg["storages"]):
            cfg["storages"][name] = {"factory": factory, "config": {}}
        cfg["groups"] = copy.deepcopy(groups)
        cfg["classify"] = []
        if columns is not None:
            cfg["journals"]["user_action"]["columns"] = list(columns)
        journal = make_journal_sink(cfg)
        built.append(journal)
        return journal

    yield _make
    for journal in built:
        journal.close()


def _write(journal, event, group):
    assert journal.record("user_action", event, group=group) > 0, "предусловие теста: запись принята журналом"


def _flush(journal):
    assert journal.flush(10.0)["pending"] == 0, "предусловие теста: очередь журнала слита"


def _spy_reads(journal):
    """Запросы и страницы настоящего журнала в порядке вызовов ``read``."""
    seen: list[tuple[dict, dict]] = []
    real_read = journal.read

    def read(q):
        query = copy.deepcopy(q)
        page = real_read(q)
        seen.append((query, page))
        return page

    journal.read = read
    return seen


# ---------------------------------------------------------------------------
# То, что видит и делает оператор
# ---------------------------------------------------------------------------


def _panel(qtbot, journal, name):
    panel = JournalPanel(journal, name)
    qtbot.addWidget(panel)
    return panel


def _tabs(qtbot, journal):
    tabs = ObservabilityTabs(source=_EmptySource(), journal=journal)
    qtbot.addWidget(tabs)
    return tabs


def _combo(panel, name):
    combo = panel.findChild(QComboBox, f"journal_group_{name}")
    assert combo is not None, f"нет списка групп journal_group_{name}"
    return combo


def _choose(combo, group_id):
    """Выбор оператора по данным пункта; ``None`` — «Все группы»."""
    index = combo.findData(group_id)
    assert index >= 0, f"в списке нет пункта с данными {group_id!r}"
    combo.setCurrentIndex(index)


def _items(combo):
    return [combo.itemText(i) for i in range(combo.count())]


def _item_data(combo):
    return [combo.itemData(i) for i in range(combo.count())]


def _column(panel, name, column=0):
    table = panel.findChild(QTableView, f"journal_table_{name}")
    assert table is not None, f"нет таблицы journal_table_{name}"
    model = table.model()
    return [model.index(row, column).data() for row in range(model.rowCount())]


def _assert_status(panel, name, text):
    assert panel.status_text() == text
    label = panel.findChild(QLabel, f"journal_status_{name}")
    assert label is not None, f"нет метки journal_status_{name}"
    if text:
        assert label.text() == text
        assert not label.isHidden()
    else:
        assert label.isHidden() or label.text() == ""


def _refresh_button(panel):
    return panel.action_buttons()[0]


def _next_button(panel):
    return panel.action_buttons()[1]


# ---------------------------------------------------------------------------
# RED 1–2: что в списке
# ---------------------------------------------------------------------------


def test_selector_lists_catalogue(qtbot, make_journal):
    """RED 1: настоящие вкладка, панель и журнал; после активации раздела — каталог по идентификатору."""
    tabs = _tabs(qtbot, make_journal())

    tabs.select_tree_key("command_refusal")

    combo = _combo(tabs.journal_panel("command_refusal"), "command_refusal")
    assert _items(combo) == ["Все группы", "Приборы", "Система", "  Настройка"]
    assert _item_data(combo) == [None, "devices", "system", "system.config"]
    assert combo.currentIndex() == 0


def test_constructor_reads_nothing(qtbot):
    """RED 2: конструктор журнал не трогает, в списке одно «Все группы»."""
    journal = _FakeJournal({"devices": "Приборы", "system": "Система"})

    panel = _panel(qtbot, journal, "any_log")

    assert journal.calls == []
    combo = _combo(panel, "any_log")
    assert _items(combo) == ["Все группы"]
    assert _item_data(combo) == [None]
    assert journal.calls == []


# ---------------------------------------------------------------------------
# RED 3–4: выбор и запрос
# ---------------------------------------------------------------------------


def test_choosing_group_reads_subtree(qtbot, make_journal):
    """RED 3: «Система» — один ``read`` с поддеревом; «Все группы» — один ``read`` без ``where``."""
    journal = make_journal(columns=["event"])
    _write(journal, "e_system", "system")
    _write(journal, "e_config", "system.config")
    _write(journal, "e_devices", "devices")
    _flush(journal)
    subtree = journal.read(_query("user_action", group="system"))
    assert [r["event"] for r in subtree["records"]] == ["e_config", "e_system"], "предусловие теста"
    seen = _spy_reads(journal)
    panel = _panel(qtbot, journal, "user_action")
    panel.refresh()
    combo = _combo(panel, "user_action")
    seen.clear()

    _choose(combo, "system")

    assert [q for q, _ in seen] == [_query("user_action", group="system")]
    assert _column(panel, "user_action") == ["e_config", "e_system"]
    _assert_status(panel, "user_action", "")
    seen.clear()

    _choose(combo, None)

    assert combo.currentText() == "Все группы"
    assert [q for q, _ in seen] == [_query("user_action")]
    assert _column(panel, "user_action") == ["e_devices", "e_config", "e_system"]


def test_group_change_resets_cursor(qtbot, make_journal):
    """RED 4 (поправка 95): «Дальше» держит ``where``; смена группы читает с первой страницы.

    Записи ``devices`` лежат и среди старых ``system``: вторая страница без ``where`` дала бы 52 строки.
    """
    journal = make_journal(columns=["event"])
    _write(journal, "d0", "devices")
    for i in range(25):
        _write(journal, f"s{i}", "system")
    _write(journal, "d1", "devices")
    for i in range(25, 150):
        _write(journal, f"s{i}", "system")
    _write(journal, "d2", "devices")
    _flush(journal)
    page1 = journal.read(_query("user_action", group="system"))
    page2 = journal.read(_query("user_action", group="system", after=page1["next"]))
    unfiltered = journal.read(_query("user_action", after=page1["next"]))
    assert (len(page1["records"]), page1["has_more"]) == (100, True), "предусловие теста"
    assert (len(page2["records"]), page2["has_more"]) == (50, False), "предусловие теста"
    assert len(unfiltered["records"]) == 52, "предусловие теста"
    seen = _spy_reads(journal)
    panel = _panel(qtbot, journal, "user_action")
    panel.refresh()
    combo = _combo(panel, "user_action")
    seen.clear()

    _choose(combo, "system")

    first = _column(panel, "user_action")
    assert (len(first), first[0], first[-1]) == (100, "s149", "s50")
    assert _next_button(panel).isEnabled()
    cursor = seen[-1][1]["next"]
    assert cursor, "предусловие теста: у первой страницы есть курсор"
    seen.clear()

    _next_button(panel).click()

    assert [q for q, _ in seen] == [_query("user_action", group="system", after=cursor)]
    second = _column(panel, "user_action")
    assert (len(second), second[0], second[-1]) == (50, "s49", "s0")
    seen.clear()

    _choose(combo, "devices")

    assert [q for q, _ in seen] == [_query("user_action", group="devices")]
    assert _column(panel, "user_action") == ["d2", "d1", "d0"]
    assert not _next_button(panel).isEnabled()

    # смена группы при ещё не прочитанной следующей странице: курсор тоже не переезжает
    _choose(combo, "system")
    assert _next_button(panel).isEnabled()
    seen.clear()

    _choose(combo, "devices")

    assert [q for q, _ in seen] == [_query("user_action", group="devices")]
    assert _column(panel, "user_action") == ["d2", "d1", "d0"]


# ---------------------------------------------------------------------------
# RED 5: ячейка
# ---------------------------------------------------------------------------


def test_group_cell_shows_title(qtbot):
    """RED 5: заголовок из каталога без отступа; вне каталога — идентификатор; ``""`` — пусто."""
    journal = _FakeJournal(
        {"devices": "Приборы", "system": "Система", "system.config": "Настройка"},
        [{"group": "system.config"}, {"group": "x.y"}, {"group": ""}],
    )
    panel = _panel(qtbot, journal, "any_log")

    panel.refresh()

    assert _column(panel, "any_log") == ["Настройка", "x.y", ""]


# ---------------------------------------------------------------------------
# RED 6–7: каталог изменился между чтениями
# ---------------------------------------------------------------------------


def test_selection_kept_on_refresh(qtbot):
    """RED 6 (поправка 95): новая группа встала раньше — выбор держится по идентификатору, не по месту."""
    journal = _FakeJournal({"devices": "Приборы", "system": "Система", "system.config": "Настройка"})
    panel = _panel(qtbot, journal, "any_log")
    panel.refresh()
    combo = _combo(panel, "any_log")
    _choose(combo, "system")
    journal.groups["cameras"] = {"title": "Камеры"}
    journal.queries.clear()

    _refresh_button(panel).click()

    assert _items(combo) == ["Все группы", "Камеры", "Приборы", "Система", "  Настройка"]
    assert combo.currentData() == "system"
    assert combo.currentText() == "Система"
    assert journal.queries == [_query("any_log", group="system")]


def test_selected_group_gone(qtbot):
    """RED 7 (поправка 95): пропавшая группа — «Все группы» без ``where``; вернулась — выбор не воскресает."""
    journal = _FakeJournal({"devices": "Приборы", "system": "Система", "system.config": "Настройка"})
    panel = _panel(qtbot, journal, "any_log")
    panel.refresh()
    combo = _combo(panel, "any_log")
    _choose(combo, "system")
    del journal.groups["system"]
    journal.queries.clear()

    _refresh_button(panel).click()

    # отступ дочерней группы остаётся и без объявленного предка
    assert _items(combo) == ["Все группы", "Приборы", "  Настройка"]
    assert combo.currentIndex() == 0
    assert combo.currentText() == "Все группы"
    assert combo.currentData() is None
    assert journal.queries == [_query("any_log")]

    journal.groups["system"] = {"title": "Система"}
    journal.queries.clear()

    _refresh_button(panel).click()

    assert _items(combo) == ["Все группы", "Приборы", "Система", "  Настройка"]
    assert combo.currentIndex() == 0
    assert combo.currentText() == "Все группы"
    assert journal.queries == [_query("any_log")]


# ---------------------------------------------------------------------------
# RED 8–10: хранилище без prefix, несшитый журнал, title_i18n
# ---------------------------------------------------------------------------


def test_unsupported_prefix_status(qtbot, make_journal):
    """RED 8: отказ хранилища назван в строке состояния, выбор остаётся."""
    journal = make_journal(columns=["event"], factory=_NO_PREFIX_FACTORY)
    _write(journal, "e_system", "system")
    _flush(journal)
    refused = journal.read(_query("user_action", group="system"))
    assert refused["error"] == {"code": "unsupported", "detail": _NO_PREFIX_DETAIL}, "предусловие теста"
    seen = _spy_reads(journal)
    panel = _panel(qtbot, journal, "user_action")
    panel.refresh()
    assert _column(panel, "user_action") == ["e_system"]
    combo = _combo(panel, "user_action")
    seen.clear()

    _choose(combo, "system")

    assert [q for q, _ in seen] == [_query("user_action", group="system")]
    _assert_status(panel, "user_action", "хранилище не умеет: операция prefix над полем group")
    assert _column(panel, "user_action") == []
    assert combo.currentData() == "system"
    assert combo.currentText() == "Система"


def test_null_journal_selector(qtbot):
    """RED 9: несшитый журнал — одно «Все группы» и причина словами."""
    tabs = _tabs(qtbot, NullJournal())

    tabs.select_tree_key("command_refusal")

    panel = tabs.journal_panel("command_refusal")
    combo = _combo(panel, "command_refusal")
    assert _items(combo) == ["Все группы"]
    assert _item_data(combo) == [None]
    _assert_status(panel, "command_refusal", "журнал не настроен в процессе GUI")


def test_title_i18n_ignored(qtbot, make_journal):
    """RED 10 (поправка 95): ``title_i18n`` не влияет ни на пункт списка, ни на ячейку."""
    journal = make_journal(columns=["group"], groups={"devices": {"title": "Приборы", "title_i18n": {"en": "Devices"}}})
    assert journal.journals()["groups"]["devices"]["title_i18n"] == {"en": "Devices"}, "предусловие теста"
    _write(journal, "e_devices", "devices")
    _flush(journal)
    panel = _panel(qtbot, journal, "user_action")

    panel.refresh()

    assert _column(panel, "user_action") == ["Приборы"]
    assert _items(_combo(panel, "user_action")) == ["Все группы", "Приборы"]
