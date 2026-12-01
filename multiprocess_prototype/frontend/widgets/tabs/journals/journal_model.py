# -*- coding: utf-8 -*-
"""JournalModel — таблица одной страницы журнала.

Держит записи конверта как есть и форматирует ячейку на запрос вида. Литералы
ячеек и заголовков — ``contract-v1.md`` плана журнала, «Дополнения поправки 70/76»;
ячейка колонки ``group`` — поправки 89 и 95.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, QPersistentModelIndex, Qt

_TS_TITLE = "Время"


class JournalModel(QAbstractTableModel):
    """Read-only модель: колонки — поля записи, строки — записи страницы."""

    def __init__(self, columns: list[str], titles: dict[str, str], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._columns = list(columns)
        self._titles = dict(titles)
        self._group_titles: dict[str, str] = {}
        self._records: list[dict[str, Any]] = []

    def set_columns(
        self, columns: list[str], titles: dict[str, str], group_titles: dict[str, str] | None = None
    ) -> None:
        """Заменить колонки, заголовки и названия групп (читаются на каждом «Обновить»)."""
        self.beginResetModel()
        self._columns = list(columns)
        self._titles = dict(titles)
        self._group_titles = dict(group_titles or {})
        self.endResetModel()

    def set_records(self, records: list[dict[str, Any]]) -> None:
        """Заменить содержимое таблицы страницей."""
        self.beginResetModel()
        self._records = list(records)
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._records)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._columns)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> str | None:
        if role != Qt.ItemDataRole.DisplayRole or orientation != Qt.Orientation.Horizontal:
            return None
        if not 0 <= section < len(self._columns):
            return None
        field = self._columns[section]
        return _TS_TITLE if field == "ts" else self._titles.get(field, field)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> str | None:
        if role != Qt.ItemDataRole.DisplayRole or not index.isValid():
            return None
        return _cell(self._records[index.row()], self._columns[index.column()], self._group_titles)


def _cell(record: dict[str, Any], field: str, group_titles: dict[str, str]) -> str:
    value = record.get(field)
    if field == "ts":
        return _time_text(value)
    if value is None:
        # repeats всегда числом: запись без поля — один раз (поправка 76).
        return "1" if field == "repeats" else ""
    if field == "group" and isinstance(value, str):
        return group_titles.get(value, value)  # вне каталога — идентификатор как есть
    return str(value)


def _time_text(value: Any) -> str:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return ""
    try:
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        # Конечное, но вне диапазона платформы (на Windows и отрицательное).
        return ""
