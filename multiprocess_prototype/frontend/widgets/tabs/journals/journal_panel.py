# -*- coding: utf-8 -*-
"""JournalPanel — виджет одного журнала: таблица, строка состояния, «Обновить»/«Дальше».

Конструктор журнал не трогает: читают только ``refresh()`` и ``next_page()``.
Чтение синхронное в потоке интерфейса (принято для 2.1): занятый файл держит окно
до ``busy_timeout`` хранилища. Из окна в журнал ничего не пишется.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtWidgets import QLabel, QPushButton, QTableView, QVBoxLayout, QWidget

from Services.journal import IJournal

from .journal_model import JournalModel
from .journal_presenter import JournalPresenter, JournalView


class JournalPanel(QWidget):
    """Панель журнала ``name``; кнопки отдаются наружу для action-колонки вкладки."""

    def __init__(
        self,
        journal: IJournal,
        name: str,
        default_columns: Sequence[str] = ("ts", "event", "subject", "summary"),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(f"journal_panel_{name}")
        self._presenter = JournalPresenter(journal, name, default_columns)
        self._loading = False

        self.model = JournalModel(list(default_columns), {}, self)

        table = QTableView()
        table.setObjectName(f"journal_table_{name}")
        table.setModel(self.model)
        table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setStretchLastSection(True)

        self._status = QLabel()
        self._status.setObjectName(f"journal_status_{name}")
        self._status.setWordWrap(True)
        self._status.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self._status)
        layout.addWidget(table, 1)

        # Без родителя: кнопки уезжают в action-колонку вкладки (как у RecordHistoryPanel).
        self._btn_refresh = QPushButton("Обновить")
        self._btn_refresh.clicked.connect(lambda _checked=False: self.refresh())
        self._btn_next = QPushButton("Дальше")
        self._btn_next.setEnabled(False)
        self._btn_next.clicked.connect(lambda _checked=False: self.next_page())

    def refresh(self) -> None:
        """Первая страница журнала."""
        self._load(self._presenter.refresh)

    def next_page(self) -> None:
        """Следующая страница заменяет таблицу; без ``has_more`` — ничего."""
        self._load(self._presenter.next_page)

    def status_text(self) -> str:
        return self._status.text()

    def action_buttons(self) -> list[QPushButton]:
        return [self._btn_refresh, self._btn_next]

    def _load(self, read: Callable[[], JournalView | None]) -> None:
        # Повторный вход (обработчик сброса модели, прокачка событий внутри read)
        # пропускается: иначе внешний вызов затрёт курсор и таблицу внутреннего.
        if self._loading:
            return
        self._loading = True
        try:
            view = read()
            if view is not None:
                self._show(view)
        finally:
            self._loading = False

    def _show(self, view: JournalView) -> None:
        self.model.set_columns(view.columns, view.titles)
        self.model.set_records(view.records)
        self._status.setText(view.status)
        self._status.setVisible(bool(view.status))
        self._btn_next.setEnabled(view.has_next)
