# -*- coding: utf-8 -*-
"""JournalPresenter — чтение страницы журнала, курсор и текст состояния. Без Qt.

Чтение синхронное (поток вызывающего). Литералы запроса и строки состояния —
``contract-v1.md`` плана журнала, «Дополнения поправки 70».

``NullJournal`` не отличается типом: он отдаёт страницу с ``error.code="not_wired"``,
а пустые ``passport()``/``journals()`` дают колонки и заголовки по умолчанию.

Группы (поправки 89 и 95): каталог берётся из того же ``journals()``, что даёт
заголовки колонок; выбранная группа читает своё поддерево ``prefix``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from Services.journal import IJournal

PAGE_LIMIT = 100


@dataclass(frozen=True)
class JournalView:
    """Что показать после одного чтения."""

    columns: list[str]
    titles: dict[str, str]
    records: list[dict[str, Any]]
    status: str
    has_next: bool
    groups: list[tuple[str, str]]  # (идентификатор, подпись с отступом), по идентификатору
    group: str | None  # выбранная группа; None — все группы
    group_titles: dict[str, str]  # идентификатор → заголовок без отступа


class JournalPresenter:
    """Состояние чтения одного журнала: колонки, выбор группы и курсор следующей страницы."""

    def __init__(self, journal: IJournal, name: str, default_columns: Sequence[str]) -> None:
        self._journal = journal
        self._name = name
        self._default_columns = list(default_columns)
        self._columns = list(default_columns)
        self._titles: dict[str, str] = {}
        self._groups: dict[str, str] = {}  # каталог последнего «Обновить»: идентификатор → заголовок
        self._group: str | None = None  # None — без отбора
        self._next: str | None = None  # None — следующей страницы нет

    def refresh(self) -> JournalView:
        """Первая страница; паспорт, заголовки и каталог групп читаются заново."""
        self._columns = list(self._journal.passport(self._name).get("columns") or self._default_columns)
        catalogue = self._journal.journals()
        self._titles = {item["field"]: item["title"] for item in catalogue.get("envelope", [])}
        self._groups = {
            group_id: item["title"]
            for group_id, item in catalogue.get("groups", {}).items()
            if isinstance(item, dict) and isinstance(item.get("title"), str)
        }
        self.set_group(self._group)  # группа пропала из каталога — «Все группы», ещё до чтения
        return self._read(after=None)

    def set_group(self, group: str | None) -> None:
        """Отбор следующих чтений; ``None`` или группа вне каталога — без отбора."""
        selected = group if group in self._groups else None
        if selected != self._group:
            self._group = selected
            self._next = None  # курсор принадлежит прежнему отбору, даже если новое чтение упадёт

    def next_page(self) -> JournalView | None:
        """Страница после показанной; ``None`` — читать нечего (``has_more`` не было)."""
        if self._next is None:
            return None
        return self._read(after=self._next)

    def _read(self, after: str | None) -> JournalView:
        query: dict[str, Any] = {"journal": self._name, "order": [["pos", "desc"]], "limit": PAGE_LIMIT}
        if after is not None:
            query["after"] = after
        if self._group is not None:
            query["where"] = {"group": {"prefix": self._group}}
        page = self._journal.read(query)
        error = page.get("error")
        records = [] if error else list(page.get("records") or [])
        has_next = not error and bool(page.get("has_more"))
        self._next = page.get("next") if has_next else None
        return JournalView(
            columns=self._columns,
            titles=self._titles,
            records=records,
            status=_status_text(error, bool(page.get("lost")), records),
            has_next=has_next,
            groups=[(gid, "  " * gid.count(".") + title) for gid, title in sorted(self._groups.items())],
            group=self._group,
            group_titles=dict(self._groups),
        )


def _status_text(error: dict[str, Any] | None, lost: bool, records: list[dict[str, Any]]) -> str:
    """Первое подходящее из списка поправки 70."""
    if error:
        code = error.get("code")
        if code == "not_wired":
            return "журнал не настроен в процессе GUI"
        if code == "denied":
            return "нет доступа"
        if code == "unsupported":
            return f"хранилище не умеет: {error.get('detail', '')}"
        return f"ошибка чтения журнала: {code}"
    if lost:
        return "часть записей потеряна"
    return "" if records else "записей нет"
