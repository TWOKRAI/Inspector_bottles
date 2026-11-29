# -*- coding: utf-8 -*-
"""Окно «Журналы» (задача 2.1): общая панель одного журнала ``Services.journal``."""

from .journal_model import JournalModel
from .journal_panel import JournalPanel
from .journal_presenter import JournalPresenter, JournalView

__all__ = ["JournalModel", "JournalPanel", "JournalPresenter", "JournalView"]
