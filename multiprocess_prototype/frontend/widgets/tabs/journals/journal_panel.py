# -*- coding: utf-8 -*-
"""JournalPanel — виджет одного журнала: список групп, таблица, строка состояния, «Обновить»/«Дальше».

Конструктор журнал не трогает: читают только ``refresh()``, ``next_page()`` и выбор
группы оператором.
Чтение синхронное в потоке интерфейса (принято для 2.1): занятый файл держит окно
до ``busy_timeout`` хранилища. Из окна в журнал ничего не пишется.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtWidgets import QComboBox, QLabel, QPushButton, QTableView, QVBoxLayout, QWidget

from Services.journal import IJournal

from .journal_model import JournalModel
from .journal_presenter import JournalPresenter, JournalView

_ALL_GROUPS = "Все группы"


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

        # До первого чтения — один пункт: каталог приходит только с «Обновить».
        self._group_box = QComboBox()
        self._group_box.setObjectName(f"journal_group_{name}")
        # Колесо не меняет отбор, даже при фокусе: каждый шаг — синхронное чтение (как у ползунков фреймворка).
        self._group_box.wheelEvent = lambda event: event.ignore()  # type: ignore[method-assign]
        self._group_box.addItem(_ALL_GROUPS, None)
        self._group_box.currentIndexChanged.connect(self._on_group_chosen)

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
        layout.addWidget(self._group_box)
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

    def _on_group_chosen(self, index: int) -> None:
        group = self._group_box.itemData(index)

        def read() -> JournalView:
            # Выбор и чтение — один вызов под _load: смена во время чтения не трогает presenter.
            self._presenter.set_group(group)
            return self._presenter.refresh()

        self._load(read)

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
        self.model.set_columns(view.columns, view.titles, view.group_titles)
        self.model.set_records(view.records)
        self._status.setText(view.status)
        self._status.setVisible(bool(view.status))
        self._btn_next.setEnabled(view.has_next)
        # Последним: смена списка из обработчика сброса модели пропущена, и список надо вернуть.
        self._show_groups(view)

    def _show_groups(self, view: JournalView) -> None:
        box = self._group_box
        box.blockSignals(True)
        box.clear()
        box.addItem(_ALL_GROUPS, None)
        for group_id, label in view.groups:
            box.addItem(label, group_id)
        box.setCurrentIndex(0 if view.group is None else box.findData(view.group))
        box.blockSignals(False)
