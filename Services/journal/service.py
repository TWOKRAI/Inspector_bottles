"""Сервис ``journal`` в учёте ``ServiceHost``: журнал виден во вкладке «Сервисы» (ADR-JRN-008).

Purpose:
    Показать журнал среди сервисов и сказать, пишет ли он. Жизненным циклом журнала сервис не владеет:
    журнал строит и закрывает только фреймворк.

Public API:
    ``JournalService`` — ``start``, ``stop``, ``get_status``.

Stability: lite

Модуль грузит только сканер сервисов (по пути файла, без пакета). Поэтому импорт здесь абсолютный, а сам
``Services.journal.service`` не импортирует никто: второй импорт — вторая регистрация и ``ValueError``.
"""

from __future__ import annotations

from typing import Any

from multiprocess_framework.modules.service_module import register_service
from Services.journal.wiring import status_report

__all__ = ["JournalService"]


@register_service(name="journal", meta={"status_probe": "Services.journal.wiring:status_report"})
class JournalService:
    """Витрина журнала процесса: запуск и остановка ничего не делают, статус читается из журнала."""

    name: str = "journal"

    def start(self, config: dict) -> bool:
        """Принять команду «Запустить».

        Pre: ``config`` — любой dict, он не читается.
        Post: всегда ``True``; журнал не строится и не меняется.
        """
        return True

    def stop(self) -> bool:
        """Принять команду «Остановить».

        Pre: нет.
        Post: всегда ``True``; журнал не закрывается и пишет дальше.
        """
        return True

    def get_status(self) -> dict[str, Any]:
        """Правда о записи журнала своего процесса.

        Pre: нет.
        Post: dict из девяти ключей ``status_report()``; исключений нет.
        """
        return status_report()
