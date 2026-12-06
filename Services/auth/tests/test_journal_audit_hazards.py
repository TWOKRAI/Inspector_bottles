# -*- coding: utf-8 -*-
"""Hazard-тесты ``JournalAuditWriter`` (задача 5.3): наивный ``ts``, гонка счёта потерь, сломанный logger.

Purpose: закрыть дыры слепой приёмки ``test_journal_audit.py`` — там ``ts`` всегда с поясом UTC, счёт
``dropped`` проверяется одним потоком, а сломанный ``logger`` не проверяется. Автор писателя, не слепой тестер.
Ожидаемые значения — литералы; журнал — дублёр с ``record`` (настоящий журнал отказа не даёт).
"""

from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from Services.auth.journal_audit import JournalAuditWriter
from Services.auth.models import AuditEntry

__all__: list[str] = []

#: 2026-03-05 14:07:09 UTC, секунды с эпохи — литерал из карточки 5.3.
_TS_EPOCH = 1772719629.0
_JOIN_DEADLINE_SEC = 30.0


class _RecordingJournal:
    """``record`` запоминает поля и возвращает ``1`` (принято)."""

    def __init__(self) -> None:
        self.fields: list[dict] = []

    def record(self, journal, event, /, **fields):
        self.fields.append(dict(fields))
        return 1


class _FailingJournal:
    """``record`` отдаёт управление потоку и бросает ``RuntimeError`` (как сбой хранилища)."""

    def record(self, journal, event, /, **fields):
        time.sleep(0)
        raise RuntimeError("disk")


class _CountingLogger:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, msg, *args, **kwargs):
        self.warnings.append(str(msg))


class _BrokenLogger:
    def warning(self, msg, *args, **kwargs):
        raise OSError("log sink is gone")


class _NaiveAsMoscow(datetime):
    """Наивный ``datetime``, чей ``.timestamp()`` читает наивное время как местное UTC+3.

    Так ведёт себя настоящий ``datetime.timestamp()`` на машине в Москве; подкласс делает это
    на любой машине, поэтому тест краснеет и там, где местный пояс — UTC.
    """

    def timestamp(self) -> float:
        if self.tzinfo is None:
            as_utc = self.replace(tzinfo=timezone.utc) - timedelta(hours=3)
            return datetime.timestamp(as_utc)
        return super().timestamp()


def _entry(ts: datetime) -> AuditEntry:
    # ``model_construct``: без проверки схемы pydantic объект ``ts`` остаётся тем, что передали.
    return AuditEntry.model_construct(
        entry_id="e1",
        ts=ts,
        user_id="u7",
        username="anna",
        action_type="field_update",
        resource="speed",
        before_json='{"v": 1}',
        after_json='{"v": 2}',
        comment="c",
    )


# ---------------------------------------------------------------------------
# 1. Наивный ts — UTC
# ---------------------------------------------------------------------------


def test_naive_ts_is_utc():
    """Настоящий наивный ``datetime``: краснеет на машине с местным поясом не UTC."""
    journal = _RecordingJournal()

    JournalAuditWriter(journal).log(_entry(datetime(2026, 3, 5, 14, 7, 9)))

    assert journal.fields[0]["ts"] == _TS_EPOCH


def test_naive_ts_is_utc_regardless_of_local_timezone():
    """Дублёр читает наивное время как местное UTC+3: писатель обязан сначала сделать его aware (UTC)."""
    journal = _RecordingJournal()

    JournalAuditWriter(journal).log(_entry(_NaiveAsMoscow(2026, 3, 5, 14, 7, 9)))

    assert journal.fields[0]["ts"] == _TS_EPOCH


def test_aware_ts_keeps_its_offset():
    """Aware ``ts`` с поясом +03:00 (17:07:09) — тот же момент, пояс писатель не затирает."""
    journal = _RecordingJournal()
    moment = datetime(2026, 3, 5, 17, 7, 9, tzinfo=timezone(timedelta(hours=3)))

    JournalAuditWriter(journal).log(_entry(moment))

    assert journal.fields[0]["ts"] == _TS_EPOCH


# ---------------------------------------------------------------------------
# 2. Счёт потерь точен при гонке потоков
# ---------------------------------------------------------------------------

_THREADS = 8
_FAILURES_PER_THREAD = 400


def test_dropped_is_exact_under_threads():
    writer = JournalAuditWriter(_FailingJournal(), _CountingLogger())
    entry = _entry(datetime(2026, 3, 5, 14, 7, 9, tzinfo=timezone.utc))
    start = threading.Barrier(_THREADS)

    def work() -> None:
        start.wait(timeout=_JOIN_DEADLINE_SEC)
        for _ in range(_FAILURES_PER_THREAD):
            writer.log(entry)

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=work, daemon=True) for _ in range(_THREADS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=_JOIN_DEADLINE_SEC)
    finally:
        sys.setswitchinterval(old_interval)

    assert not any(thread.is_alive() for thread in threads), "потоки не завершились за дедлайн"
    assert writer.dropped == 3200  # 8 потоков x 400 сбоев


def test_one_warning_under_threads():
    logger = _CountingLogger()
    writer = JournalAuditWriter(_FailingJournal(), logger)
    entry = _entry(datetime(2026, 3, 5, 14, 7, 9, tzinfo=timezone.utc))
    start = threading.Barrier(_THREADS)

    def work() -> None:
        start.wait(timeout=_JOIN_DEADLINE_SEC)
        for _ in range(50):
            writer.log(entry)

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=work, daemon=True) for _ in range(_THREADS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=_JOIN_DEADLINE_SEC)
    finally:
        sys.setswitchinterval(old_interval)

    assert not any(thread.is_alive() for thread in threads), "потоки не завершились за дедлайн"
    assert len(logger.warnings) == 1


def test_dropped_updates_are_serialized_by_lock():
    """Детерминированная защита от потери замка: каждый сбой входит в замок писателя.

    Завязан на приватное имя ``_lock``: гонку ``+= 1`` в CPython 3.12 потоками поймать трудно
    (переключение потоков между байткодами счётчика почти не случается), поэтому замок проверен напрямую.
    """
    writer = JournalAuditWriter(_FailingJournal(), _CountingLogger())
    entries: list[str] = []

    class _SpyLock:
        def __init__(self, inner) -> None:
            self._inner = inner

        def __enter__(self):
            entries.append("enter")
            return self._inner.__enter__()

        def __exit__(self, *exc_info):
            entries.append("exit")
            return self._inner.__exit__(*exc_info)

    writer._lock = _SpyLock(writer._lock)
    entry = _entry(datetime(2026, 3, 5, 14, 7, 9, tzinfo=timezone.utc))

    writer.log(entry)
    writer.log(entry)

    assert entries == ["enter", "exit", "enter", "exit"]


# ---------------------------------------------------------------------------
# 3. Сломанный logger
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("failing_logger", [_BrokenLogger()], ids=["warning_raises_oserror"])
def test_broken_logger_does_not_raise(failing_logger):
    writer = JournalAuditWriter(_FailingJournal(), failing_logger)
    entry = _entry(datetime(2026, 3, 5, 14, 7, 9, tzinfo=timezone.utc))

    assert writer.log(entry) is None
    assert writer.dropped == 1


# ---------------------------------------------------------------------------
# 4. Секреты: \uXXXX в ключе, вложенность, имена со словом-секретом внутри
# ---------------------------------------------------------------------------

_UTC_ENTRY_TS = datetime(2026, 3, 5, 14, 7, 9, tzinfo=timezone.utc)


def _logged_fields(**over) -> tuple[dict, JournalAuditWriter]:
    """Одна запись писателем на дублёре; возвращает (поля ``record``, писатель)."""
    journal = _RecordingJournal()
    writer = JournalAuditWriter(journal)
    entry = _entry(_UTC_ENTRY_TS)
    for name, value in over.items():
        setattr(entry, name, value)
    assert writer.log(entry) is None
    assert len(journal.fields) == 1
    return journal.fields[0], writer


@pytest.mark.parametrize("side", ["before_json", "after_json"])
def test_unicode_escaped_secret_key_in_truncated_string(side):
    """Усечённая строка не разбирается; ключ ``\\u0070assword`` — это ``password``."""
    fields, _ = _logged_fields(**{side: '{"v": 1, "\\u0070assword": "LEAKVAL'})

    assert fields["data"][side.removesuffix("_json")] == "<redacted>"
    assert "LEAKVAL" not in repr(fields)


@pytest.mark.parametrize("side", ["before_json", "after_json"])
def test_unicode_escaped_secret_key_under_deep_nesting(side):
    """Глубина 1001 не разбирается (``RecursionError``): секрет-ключ в записи ``\\u0070assword``."""
    raw = '{"\\u0070assword": "LEAKVAL", "z": ' + '{"a":' * 1000 + "1" + "}" * 1000 + "}"
    fields, _ = _logged_fields(**{side: raw})

    assert fields["data"][side.removesuffix("_json")] == "<redacted>"
    assert "LEAKVAL" not in repr(fields)


@pytest.mark.parametrize("key", ["new_password", "access_token", "passwordHash", "hashed_password", "client_secret"])
def test_prefixed_secret_keys_stripped(key):
    raw = '{"%s": "LEAKVAL", "v": 1, "nested": [{"%s": "LEAKVAL", "k": 2}]}' % (key, key)
    fields, _ = _logged_fields(before_json=raw, after_json=raw)

    expected = '{"v": 1, "nested": [{"k": 2}]}'
    assert fields["data"]["before"] == expected
    assert fields["data"]["after"] == expected
    assert "LEAKVAL" not in repr(fields)


# ---------------------------------------------------------------------------
# 5. Длинные entry_id / username / resource режутся до 256 символов
# ---------------------------------------------------------------------------


def test_long_identity_fields_clipped():
    fields, writer = _logged_fields(
        entry_id="i" * 3000,
        username="u" * 100000,
        resource="r" * 2150,
        before_json='{"v": 1}',
        after_json='{"v": 2}',
    )
    data = fields["data"]

    assert data["entry_id"] == "i" * 256
    assert data["username"] == "u" * 256
    assert data["resource"] == "r" * 256
    assert data["before"] == '{"v": 1}'
    assert data["after"] == '{"v": 2}'
    assert set(data) == {"entry_id", "username", "resource", "before", "after"}
    assert fields["summary"] == "u" * 256 + ": field_update " + "r" * 256
    assert writer.dropped == 0


def test_identity_fields_up_to_cap_kept_whole():
    fields, _ = _logged_fields(username="u" * 256, resource="r" * 255, entry_id="i" * 256)

    assert fields["data"]["username"] == "u" * 256
    assert fields["data"]["resource"] == "r" * 255
    assert fields["data"]["entry_id"] == "i" * 256


# ---------------------------------------------------------------------------
# 6. Враждебный JSON: log не бросает, потерь нет, before/after — строки
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        pytest.param({"before_json": "[" * 100000}, id="nesting_too_deep_for_json"),
        pytest.param({"after_json": '{"password": "x", "v": "\\ud800"}'}, id="lone_surrogate_after_cleanup"),
        pytest.param(
            {"before_json": '{"password": "x", "v": "\\ud800"}', "after_json": "[" * 100000}, id="both_hostile"
        ),
    ],
)
def test_hostile_json_is_written_not_dropped(over):
    fields, writer = _logged_fields(**over)

    assert writer.dropped == 0
    assert isinstance(fields["data"]["before"], str)
    assert isinstance(fields["data"]["after"], str)
