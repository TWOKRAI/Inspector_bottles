# -*- coding: utf-8 -*-
"""Приёмочные тесты задачи 2.10: строка раздела «Аудит» называет процесс и изменённые ключи.

Написаны вслепую, до реализации. Источник — ``plans/2026-11-27_journal-unified-service/tasks/2.10.md``
(DESIGN 7 и ACCEPTANCE). Проверяется то, что видит оператор: заголовки и ячейки таблицы после «Обновить».

Объекты настоящие: ``ObservabilityAudit(sink=journal.append)`` пишет в ``make_journal_sink`` на конфиге из
``system.yaml``; памятью заменены только хранилища. Образец подъёма — ``test_verdict_audit_sections.py``.
"""

from __future__ import annotations

import copy
import time
from pathlib import Path

import pytest
import yaml
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableView

from multiprocess_framework.modules.process_module.configs.observability_audit import (
    ObservabilityAudit,
)
from Services.journal.wiring import make_journal_sink, reset_current_journal

_SYSTEM_YAML = Path(__file__).resolve().parents[5] / "backend" / "config" / "system.yaml"

#: Местное время 2026-03-05 14:07:09; литерал ниже не зависит от часового пояса машины.
_TS = time.mktime((2026, 3, 5, 14, 7, 9, 0, 0, -1))
_TS_TEXT = "2026-03-05 14:07:09"
_TS1_TEXT = "2026-03-05 14:07:10"  # _TS + 1 секунда


class _FakeSource:
    """Пустой RecordSource для разделов Логи/Ошибки/Статистика."""

    def list_records(self, kind=None, module=None, severity_in=None, offset=0, limit=100, newest_first=True):
        return []

    def count(self, kind=None):
        return 0

    def clear(self, kind=None):
        return 0


@pytest.fixture(autouse=True)
def _no_current_journal():
    """Журнал процесса не протекает между тестами."""
    reset_current_journal()
    yield
    reset_current_journal()


@pytest.fixture
def journal():
    """Настоящий журнал приложения на хранилищах в памяти, привязанный к процессу ``devices``."""
    raw = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
    cfg = copy.deepcopy(raw["observability"]["documents"]["config"])
    # Тесты пишут постоянное ``_TS``; окно ``ts`` держат тесты 1.5g (поправка 94).
    cfg.pop("ts_past_max_sec", None)
    cfg.pop("ts_future_max_sec", None)
    for name in list(cfg["storages"]):
        cfg["storages"][name] = {"factory": "Services.journal.memory_storage:make", "config": {}}
    sink = make_journal_sink(cfg)
    sink.bind_process("devices")  # без привязки колонка «Процесс» пуста
    yield sink
    sink.close()


def _audit_panel(qtbot, journal):
    from multiprocess_prototype.frontend.widgets.tabs.observability.observability_tabs import ObservabilityTabs

    tabs = ObservabilityTabs(source=_FakeSource(), journal=journal)
    qtbot.addWidget(tabs)
    tabs.select_tree_key("audit")
    panel = tabs.journal_panel("audit")
    assert panel is not None, "нет раздела журнала 'audit' во вкладке «Наблюдаемость»"
    return tabs, panel


def _model(panel):
    table = panel.findChild(QTableView, "journal_table_audit")
    assert table is not None, "нет таблицы journal_table_audit"
    return table.model()


def _headers(panel):
    model = _model(panel)
    return [model.headerData(i, Qt.Orientation.Horizontal) for i in range(model.columnCount())]


def _rows(panel):
    model = _model(panel)
    return [[model.index(r, c).data() for c in range(model.columnCount())] for r in range(model.rowCount())]


def test_audit_section_headers_are_time_process_summary(qtbot, journal):
    _tabs, panel = _audit_panel(qtbot, journal)

    assert _headers(panel) == ["Время", "Процесс", "Сводка"]


def test_audit_row_shows_process_and_changed_key(qtbot, journal):
    """Случай из ACCEPTANCE: ``config.reload`` даёт ``touch`` с ключом и ``rebuild`` без ключей."""
    now = [_TS]
    # ``source`` намеренно не равен имени процесса: колонка «Процесс» — из конверта журнала.
    audit = ObservabilityAudit(sink=journal.append, clock=lambda: now[0], source="source_probe")
    # Вкладку держим в локальной переменной: без ссылки виджеты удалит сборщик мусора.
    _tabs, panel = _audit_panel(qtbot, journal)

    touched = audit.record("touch", origin="command:config.reload", keys=["documents.config.purge_interval_sec"])
    now[0] = _TS + 1
    rebuilt = audit.record("rebuild", origin="command:config.reload", keys=["documents.config.purge_interval_sec"])
    assert "document_failed" not in touched, touched
    assert "document_failed" not in rebuilt, rebuilt
    assert journal.flush(10.0)["pending"] == 0, "предусловие теста: очередь журнала слита"
    panel.action_buttons()[0].click()  # «Обновить»

    assert _rows(panel) == [
        [_TS1_TEXT, "devices", "rebuild"],
        [_TS_TEXT, "devices", "touch documents.config.purge_interval_sec"],
    ]
