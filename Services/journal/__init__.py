"""Единый сервис журнала (``Services/journal``): конверт v1, запись, чтение, уборка.

План: ``plans/2026-11-27_journal-unified-service``. Контракт — ``interfaces.py``;
литералы — ``contract-v1.md`` плана.
"""

from .interfaces import (
    AUTHOR_CHECK_VERIFIER_FAILED,
    IAgeClock,
    IAuthorVerifier,
    IJournal,
    IJournalStorage,
    ISweepStamp,
    ISyncWait,
    JournalPassport,
)
from .wiring import current_journal, journal_of, make_journal_sink

__all__ = [
    "AUTHOR_CHECK_VERIFIER_FAILED",
    "IAgeClock",
    "IAuthorVerifier",
    "IJournal",
    "IJournalStorage",
    "ISweepStamp",
    "ISyncWait",
    "JournalPassport",
    "current_journal",
    "journal_of",
    "make_journal_sink",
]
