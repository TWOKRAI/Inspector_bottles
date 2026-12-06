# -*- coding: utf-8 -*-
"""Приёмочные тесты окна «Журналы» (задача 2.1), написаны вслепую, до реализации.

Источник — ``plans/2026-11-27_journal-unified-service``: ``tasks/2.1.md`` и ``contract-v1.md``
«Дополнения поправки 70». Проверяется то, что видит оператор: заголовки и ячейки таблицы,
строка состояния, доступность кнопок.

Настоящий журнал — ``make_journal_sink`` на конфиге из ``system.yaml``, где каждое хранилище
заменено на память (настоящие ``data/*.db`` не открываются). Фейковый журнал — только там, где
нужен ответ, которого настоящий не даёт (``denied``, ``lost``), или подсчёт обращений.
"""

from __future__ import annotations

import copy
import time
from pathlib import Path

import pytest
import yaml
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QTableView

from Services.journal.wiring import make_journal_sink, reset_current_journal

_SYSTEM_YAML = Path(__file__).resolve().parents[5] / "backend" / "config" / "system.yaml"

#: Местное время 2026-03-05 14:07:09: литерал ниже не зависит от часового пояса машины.
_TS = time.mktime((2026, 3, 5, 14, 7, 9, 0, 0, -1))
_TS_TEXT = "2026-03-05 14:07:09"


# ---------------------------------------------------------------------------
# Импорт тестируемого — внутри тестов: каждый тест краснеет сам, а не весь модуль разом
# ---------------------------------------------------------------------------


def _panel_class():
    from multiprocess_prototype.frontend.widgets.tabs.journals.journal_panel import JournalPanel

    return JournalPanel


# ---------------------------------------------------------------------------
# Фейки
# ---------------------------------------------------------------------------


class FakeSource:
    """Пустой RecordSource для разделов Логи/Ошибки/Статистика."""

    def list_records(self, kind=None, module=None, severity_in=None, offset=0, limit=100, newest_first=True):
        return []

    def count(self, kind=None):
        return 0

    def clear(self, kind=None):
        return 0


def _page(records=(), *, next_cursor="", has_more=False, lost=False, error=None):
    return {
        "v": 1,
        "records": [dict(r) for r in records],
        "next": next_cursor,
        "has_more": has_more,
        "lost": lost,
        "dropped": 0,
        "error": error,
    }


class FakeJournal:
    """Отдаёт заданные страницы по очереди (последняя повторяется) и помнит все обращения."""

    def __init__(self, pages=None, *, columns=None, envelope=None):
        self._pages = list(pages) if pages else [_page()]
        self._columns = list(columns or [])
        self._envelope = list(envelope or [])
        self.calls: list[str] = []
        self.queries: list[dict] = []

    def read(self, q):
        self.calls.append("read")
        self.queries.append(copy.deepcopy(q))
        return self._pages.pop(0) if len(self._pages) > 1 else copy.deepcopy(self._pages[0])

    def passport(self, journal):
        self.calls.append("passport")
        return {"columns": list(self._columns)}

    def journals(self, q=None, /):
        self.calls.append("journals")
        return {"v": 1, "envelope": [dict(item) for item in self._envelope], "journals": {}}


# ---------------------------------------------------------------------------
# Фикстуры
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_current_journal():
    """Журнал процесса не протекает между тестами."""
    reset_current_journal()
    yield
    reset_current_journal()


@pytest.fixture
def make_journal():
    """Настоящий журнал приложения на хранилищах в памяти; ``passports`` — правки паспортов."""
    built = []

    def _make(passports=None):
        raw = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
        cfg = copy.deepcopy(raw["observability"]["documents"]["config"])
        # Тесты пишут постоянное ``_TS``; окно ``ts`` держат тесты 1.5g (поправка 94).
        cfg.pop("ts_past_max_sec", None)
        cfg.pop("ts_future_max_sec", None)
        for name in list(cfg["storages"]):
            cfg["storages"][name] = {"factory": "Services.journal.memory_storage:make", "config": {}}
        for name, patch in (passports or {}).items():
            cfg["journals"][name].update(patch)
        journal = make_journal_sink(cfg)
        built.append(journal)
        return journal

    yield _make
    for journal in built:
        journal.close()


def _write(journal, name, event, **fields):
    assert journal.record(name, event, **fields) > 0, "предусловие теста: запись принята журналом"


def _flush(journal):
    assert journal.flush(10.0)["pending"] == 0, "предусловие теста: очередь журнала слита"


# ---------------------------------------------------------------------------
# Чтение того, что видит оператор
# ---------------------------------------------------------------------------


def _panel(qtbot, journal, name):
    panel = _panel_class()(journal, name)
    qtbot.addWidget(panel)
    return panel


def _tabs(qtbot, journal=None):
    from multiprocess_prototype.frontend.widgets.tabs.observability.observability_tabs import ObservabilityTabs

    if journal is None:
        tabs = ObservabilityTabs(source=FakeSource())
    else:
        tabs = ObservabilityTabs(source=FakeSource(), journal=journal)
    qtbot.addWidget(tabs)
    return tabs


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


def _column(panel, name, header):
    index = _headers(panel, name).index(header)
    return [row[index] for row in _rows(panel, name)]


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


def _next_button(panel):
    return panel.action_buttons()[1]


# ---------------------------------------------------------------------------
# Колонки и заголовки
# ---------------------------------------------------------------------------


def test_columns_from_passport(qtbot, make_journal):
    journal = make_journal({"user_action": {"columns": ["reason_code", "event", "ts"]}})
    _write(journal, "user_action", "clicked", ts=_TS, reason_code="busy", subject="btn_start")
    _flush(journal)
    panel = _panel(qtbot, journal, "user_action")

    panel.refresh()

    assert _headers(panel, "user_action") == ["Код причины", "Событие", "Время"]
    assert _rows(panel, "user_action") == [["busy", "clicked", _TS_TEXT]]


def test_default_columns_without_passport(qtbot, make_journal):
    journal = make_journal()  # у user_action в system.yaml нет columns
    _write(journal, "user_action", "clicked", ts=_TS, subject="btn_start", summary="нажата кнопка", op="press")
    _flush(journal)
    panel = _panel(qtbot, journal, "user_action")

    panel.refresh()

    assert _headers(panel, "user_action") == ["Время", "Событие", "Объект", "Сводка"]
    assert _rows(panel, "user_action") == [[_TS_TEXT, "clicked", "btn_start", "нажата кнопка"]]


def test_titles_from_envelope_schema(qtbot, make_journal):
    columns = ["ts", "process", "reason_code", "origin", "repeats", "job_id", "nonfield"]
    journal = make_journal({"user_action": {"columns": columns}})
    journal.bind_process("gui_probe")
    _write(journal, "user_action", "clicked", ts=_TS, reason_code="busy", origin="gui", nonfield="x")
    _flush(journal)
    panel = _panel(qtbot, journal, "user_action")

    panel.refresh()

    assert _headers(panel, "user_action") == [
        "Время",
        "Процесс",
        "Код причины",
        "Откуда пришло",
        "Повторов",
        "Задание",
        "nonfield",
    ]
    # поле вне конверта на верхнем уровне записи отсутствует → пустая ячейка
    assert _rows(panel, "user_action") == [[_TS_TEXT, "gui_probe", "busy", "gui", "1", "", ""]]


def test_titles_follow_catalog_of_the_journal(qtbot):
    """Заголовки берутся из ``journals()["envelope"]``, а не из своей таблицы панели; ``ts`` — всегда «Время»."""
    journal = FakeJournal(
        [_page([{"ts": _TS, "event": "e1", "subject": None, "repeats": 3}])],
        columns=["ts", "event", "subject", "summary", "repeats"],
        envelope=[
            {"field": "ts", "title": "Время, epoch-с"},
            {"field": "event", "title": "Своё событие"},
        ],
    )
    panel = _panel(qtbot, journal, "any_log")

    panel.refresh()

    assert _headers(panel, "any_log") == ["Время", "Своё событие", "subject", "summary", "repeats"]
    # None и отсутствующее поле → "", число → строкой
    assert _rows(panel, "any_log") == [[_TS_TEXT, "e1", "", "", "3"]]


# ---------------------------------------------------------------------------
# Страницы
# ---------------------------------------------------------------------------


def test_next_page_uses_cursor(qtbot, make_journal):
    journal = make_journal()
    for i in range(150):
        _write(journal, "user_action", f"r{i}")
    _flush(journal)
    panel = _panel(qtbot, journal, "user_action")
    panel.refresh()
    btn_refresh, btn_next = panel.action_buttons()

    first = _column(panel, "user_action", "Событие")
    assert len(first) == 100
    assert (first[0], first[-1]) == ("r149", "r50")
    assert btn_next.isEnabled()

    # новые записи между страницами не сдвигают вторую: это курсор, а не смещение
    for i in range(5):
        _write(journal, "user_action", f"late{i}")
    _flush(journal)
    btn_next.click()

    second = _column(panel, "user_action", "Событие")
    assert len(second) == 50  # страница заменяет таблицу, а не дописывается
    assert (second[0], second[-1]) == ("r49", "r0")
    assert not btn_next.isEnabled()

    btn_refresh.click()  # «Обновить» возвращает первую страницу

    again = _column(panel, "user_action", "Событие")
    assert len(again) == 100
    assert again[0] == "late4"
    assert btn_next.isEnabled()


def test_next_page_sends_previous_cursor_in_query(qtbot):
    journal = FakeJournal(
        [
            _page([{"ts": _TS, "event": "a"}], next_cursor="cur-1", has_more=True),
            _page([{"ts": _TS, "event": "b"}], next_cursor="cur-2", has_more=False),
            _page([{"ts": _TS, "event": "c"}], next_cursor="cur-3", has_more=False),
        ]
    )
    panel = _panel(qtbot, journal, "any_log")

    panel.refresh()
    panel.next_page()
    panel.refresh()

    first = {"journal": "any_log", "order": [["pos", "desc"]], "limit": 100}
    assert journal.queries == [first, {**first, "after": "cur-1"}, first]
    assert _column(panel, "any_log", "event") == ["c"]


# ---------------------------------------------------------------------------
# Строка состояния
# ---------------------------------------------------------------------------

_ONE = [{"ts": _TS, "event": "a"}]


@pytest.mark.parametrize(
    ("page_kwargs", "text", "row_count"),
    [
        pytest.param(
            {"error": {"code": "not_wired", "detail": "x"}},
            "журнал не настроен в процессе GUI",
            0,
            id="not_wired",
        ),
        pytest.param(
            {"error": {"code": "unsupported", "detail": "поиск по тексту"}},
            "хранилище не умеет: поиск по тексту",
            0,
            id="unsupported",
        ),
        pytest.param(
            {"error": {"code": "storage_error", "detail": "OperationalError"}},
            "ошибка чтения журнала: storage_error",
            0,
            id="storage_error",
        ),
        pytest.param(
            {"error": {"code": "bad_query", "detail": "x"}},
            "ошибка чтения журнала: bad_query",
            0,
            id="bad_query",
        ),
        # ошибка сильнее lost; при ошибке таблица пуста и «Дальше» выключена, что бы ни несла страница
        pytest.param(
            {"records": _ONE, "has_more": True, "lost": True, "error": {"code": "storage_error", "detail": "x"}},
            "ошибка чтения журнала: storage_error",
            0,
            id="error_beats_lost_and_clears_table",
        ),
        pytest.param({"records": _ONE, "lost": True}, "часть записей потеряна", 1, id="lost"),
        pytest.param({"lost": True}, "часть записей потеряна", 0, id="lost_beats_empty"),
        pytest.param({}, "записей нет", 0, id="empty"),
        pytest.param({"records": _ONE}, "", 1, id="normal"),
    ],
)
def test_lost_and_error_shown_in_words(qtbot, page_kwargs, text, row_count):
    kwargs = dict(page_kwargs)
    records = kwargs.pop("records", [])
    journal = FakeJournal([_page(records, **kwargs)])
    panel = _panel(qtbot, journal, "any_log")

    panel.refresh()

    _assert_status(panel, "any_log", text)
    assert len(_rows(panel, "any_log")) == row_count
    assert not _next_button(panel).isEnabled()


def test_denied_read_says_no_access(qtbot):
    journal = FakeJournal(
        [
            _page(_ONE, next_cursor="cur-1", has_more=True),
            _page(error={"code": "denied", "detail": "нет права"}),
        ]
    )
    panel = _panel(qtbot, journal, "any_log")
    panel.refresh()
    assert len(_rows(panel, "any_log")) == 1
    assert _next_button(panel).isEnabled()

    panel.refresh()

    _assert_status(panel, "any_log", "нет доступа")
    assert _rows(panel, "any_log") == []  # прошлая страница не остаётся на экране
    assert not _next_button(panel).isEnabled()


def test_empty_journal_says_why(qtbot, make_journal):
    journal = make_journal()
    panel = _panel(qtbot, journal, "command_refusal")
    btn_refresh, btn_next = panel.action_buttons()

    panel.refresh()

    _assert_status(panel, "command_refusal", "записей нет")
    assert _rows(panel, "command_refusal") == []
    assert _headers(panel, "command_refusal")[0] == "Время"
    assert not btn_next.isEnabled()

    _write(journal, "command_refusal", "refused", ts=_TS, op="no_such_command", reason_code="no_handler")
    _flush(journal)
    btn_refresh.click()

    _assert_status(panel, "command_refusal", "")
    assert _column(panel, "command_refusal", "Операция") == ["no_such_command"]


# ---------------------------------------------------------------------------
# Разделы вкладки «Наблюдаемость»
# ---------------------------------------------------------------------------


def test_null_journal_section_shows_reason(qtbot):
    reset_current_journal()
    tabs = _tabs(qtbot)  # journal не передан → current_journal() → NullJournal

    for name in ("device_command", "command_refusal"):
        tabs.select_tree_key(name)
        panel = tabs.journal_panel(name)
        _assert_status(panel, name, "журнал не настроен в процессе GUI")
        assert _rows(panel, name) == []
        assert not _next_button(panel).isEnabled()


def test_default_journal_is_current_journal(qtbot, make_journal):
    journal = make_journal()
    journal.bind_process("gui_probe")
    _write(journal, "command_refusal", "refused", ts=_TS, op="start_x", reason_code="no_handler")
    _flush(journal)
    tabs = _tabs(qtbot)

    tabs.select_tree_key("command_refusal")

    assert _column(tabs.journal_panel("command_refusal"), "command_refusal", "Операция") == ["start_x"]


def test_device_command_section_columns_from_yaml(qtbot, make_journal):
    journal = make_journal()
    _write(
        journal,
        "device_command",
        "accept",
        ts=_TS,
        subject="robot_1",
        op="move_to",
        origin="gui",
        author="ivanov",
        outcome="done",
        reason_code="ok",
        reason="выполнено",
    )
    _flush(journal)
    tabs = _tabs(qtbot, journal)

    tabs.select_tree_key("device_command")

    panel = tabs.journal_panel("device_command")
    assert panel.objectName() == "journal_panel_device_command"
    assert panel.isVisibleTo(tabs)
    assert all(button.isVisibleTo(tabs) for button in panel.action_buttons())
    assert [button.text() for button in panel.action_buttons()] == ["Обновить", "Дальше"]
    assert _headers(panel, "device_command") == [
        "Время",
        "Событие",
        "Объект",
        "Операция",
        "Откуда пришло",
        "Автор",
        "Исход",
        "Код причины",
        "Причина",
        "Повторов",
        "Группа",
    ]
    assert _rows(panel, "device_command") == [
        [_TS_TEXT, "accept", "robot_1", "move_to", "gui", "ivanov", "done", "ok", "выполнено", "1", "Приборы"]
    ]


def test_refusal_section_columns_from_yaml(qtbot, make_journal):
    journal = make_journal()
    journal.bind_process("camera_0")
    _write(
        journal,
        "command_refusal",
        "refused",
        ts=_TS,
        op="start",
        reason_code="no_handler",
        origin="backend_ctl",
        author="camera_1",
        subject="camera_0",
    )
    _flush(journal)
    tabs = _tabs(qtbot, journal)

    tabs.select_tree_key("command_refusal")

    panel = tabs.journal_panel("command_refusal")
    assert panel.objectName() == "journal_panel_command_refusal"
    assert panel.isVisibleTo(tabs)
    assert _headers(panel, "command_refusal") == [
        "Время",
        "Процесс",
        "Операция",
        "Код причины",
        "Откуда пришло",
        "Автор",
        "Объект",
        "Повторов",
        "Группа",
    ]
    assert _rows(panel, "command_refusal") == [
        [_TS_TEXT, "camera_0", "start", "no_handler", "backend_ctl", "camera_1", "camera_0", "1", ""]
    ]


def test_journal_sections_follow_stats(qtbot):
    tabs = _tabs(qtbot, FakeJournal())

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


def test_no_read_until_section_activated(qtbot):
    journal = FakeJournal([_page(_ONE)])
    tabs = _tabs(qtbot, journal)
    assert journal.calls == []  # конструктор журнал не трогает

    # живой хвост наблюдаемости журнальных разделов не касается
    tabs.on_observability_records({"records": [{"kind": "log", "message": "m", "ts": _TS}]})
    tabs.select_tree_key("error")
    assert journal.calls == []

    tabs.select_tree_key("device_command")
    assert journal.queries == [{"journal": "device_command", "order": [["pos", "desc"]], "limit": 100}]

    tabs.select_tree_key("command_refusal")
    assert journal.queries[1:] == [{"journal": "command_refusal", "order": [["pos", "desc"]], "limit": 100}]
