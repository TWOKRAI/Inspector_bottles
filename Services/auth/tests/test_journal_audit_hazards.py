# -*- coding: utf-8 -*-
"""Hazard-тесты ``JournalAuditWriter`` (задача 5.3): наивный ``ts``, гонка счёта потерь, сломанный logger.

Purpose: закрыть дыры слепой приёмки ``test_journal_audit.py`` — там ``ts`` всегда с поясом UTC, счёт
``dropped`` проверяется одним потоком, а сломанный ``logger`` не проверяется. Автор писателя, не слепой тестер.
Ожидаемые значения — литералы; журнал — дублёр с ``record`` (настоящий журнал отказа не даёт).

Запасной файл (задача 5.3a, разделы 7-13): оборванные строки, сбой дозаписи, потолок ``data`` с
``ts_original``, замки счётчиков и файла, гонка ``log`` с ``recover``, повторный вход из ``logger``. Там, где
нужен настоящий потолок журнала, — настоящий журнал на хранилищах в памяти. Вызов, который может зависнуть,
идёт в daemon-потоке с ``join`` по сроку.
"""

from __future__ import annotations

import builtins
import copy
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from Services.auth.journal_audit import JournalAuditWriter
from Services.auth.models import AuditEntry
from Services.journal.wiring import make_journal_sink, reset_current_journal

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


# ===========================================================================
# Запасной файл (задача 5.3a)
# ===========================================================================

_DEADLINE_SEC = 5.0
#: Сколько ждём, чтобы убедиться, что вызов СТОИТ на замке (без замка он кончается за миллисекунды).
_STILL_BLOCKED_SEC = 1.0
_SYSTEM_YAML = Path(__file__).resolve().parents[3] / "multiprocess_prototype" / "backend" / "config" / "system.yaml"


class _AnswerJournal:
    """``record`` отвечает ``answer(entry_id)``; запоминает ``data`` и отмечает первый вход."""

    def __init__(self, answer=lambda entry_id: 1) -> None:
        self.answer = answer
        self.data: list[dict] = []
        self.reached = threading.Event()

    def record(self, journal, event, /, **fields):
        self.data.append(dict(fields["data"]))
        self.reached.set()
        return self.answer(fields["data"]["entry_id"])


def _refusing() -> _AnswerJournal:
    return _AnswerJournal(lambda entry_id: 0)


def _entry_id(entry_id: str) -> AuditEntry:
    entry = _entry(_UTC_ENTRY_TS)
    entry.entry_id = entry_id
    return entry


def _stored_line(entry_id: str, **data) -> bytes:
    """Годная строка запасного файла без ``\\n``."""
    fields = {"ts": _TS_EPOCH, "subject": "u7", "subject_kind": "user", "op": "field_update", "summary": "s"}
    fields["data"] = {"entry_id": entry_id, **data}
    item = {"event": "field_update", "fields": fields}
    return json.dumps(item, ensure_ascii=False).encode("utf-8", "backslashreplace")


def _ids_in(path: Path) -> list[str]:
    return [json.loads(piece)["fields"]["data"]["entry_id"] for piece in path.read_bytes().split(b"\n") if piece]


def _beside(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _spawn(call):
    """Вызов в daemon-потоке; возвращает ``(поток, список с итогом)``."""
    outcome: list = []

    def run() -> None:
        try:
            outcome.append(("value", call()))
        except BaseException as exc:  # noqa: BLE001  # итог переносится в поток теста
            outcome.append(("error", exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def _result(thread, outcome):
    thread.join(_DEADLINE_SEC)
    assert not thread.is_alive(), f"вызов не вернулся за {_DEADLINE_SEC} с"
    kind, value = outcome[0]
    if kind == "error":
        raise value
    return value


# ---------------------------------------------------------------------------
# 7. Оборванные и испорченные строки
# ---------------------------------------------------------------------------


def test_line_torn_inside_cyrillic_letter_does_not_jam_recover(tmp_path):
    path = tmp_path / "fallback.jsonl"
    torn = '{"event": "x", "fields": {"reason": "Ёж'.encode("utf-8")[:-1]
    with pytest.raises(UnicodeDecodeError):
        torn.decode("utf-8")  # предусловие: обрыв внутри буквы
    path.write_bytes(_stored_line("e1") + b"\n" + torn)
    writer = JournalAuditWriter(_AnswerJournal(), _CountingLogger(), fallback_path=path)

    assert _result(*_spawn(writer.recover)) == 1
    assert _beside(path, ".bad").read_bytes() == torn + b"\n"
    assert not path.exists()
    assert not _beside(path, ".replaying").exists()


def test_torn_tail_is_not_glued_to_a_new_line(tmp_path):
    path = tmp_path / "fallback.jsonl"
    path.write_bytes(b'{"torn')
    writer = JournalAuditWriter(_refusing(), _CountingLogger(), fallback_path=path)

    writer.log(_entry_id("e1"))

    torn, added, rest = path.read_bytes().split(b"\n")
    assert torn == b'{"torn'
    assert json.loads(added)["fields"]["data"]["entry_id"] == "e1"
    assert rest == b""


def test_torn_tail_of_bad_file_is_not_glued(tmp_path):
    path = tmp_path / "fallback.jsonl"
    _beside(path, ".bad").write_bytes(b"old-torn")
    path.write_bytes(b"not json\n")
    writer = JournalAuditWriter(_AnswerJournal(), _CountingLogger(), fallback_path=path)

    writer.recover()

    assert _beside(path, ".bad").read_bytes() == b"old-torn\nnot json\n"


def test_deeply_nested_line_goes_to_bad(tmp_path):
    path = tmp_path / "fallback.jsonl"
    nested = b'{"event": "x", "fields": {"ts": 1, "data": {"k": ' + b"[" * 100000 + b"]" * 100000 + b"}}}"
    path.write_bytes(nested + b"\n" + _stored_line("e1") + b"\n")
    writer = JournalAuditWriter(_AnswerJournal(), _CountingLogger(), fallback_path=path)

    assert _result(*_spawn(writer.recover)) == 1
    assert _beside(path, ".bad").read_bytes() == nested + b"\n"
    assert not _beside(path, ".replaying").exists()


# ---------------------------------------------------------------------------
# 8. Сбой дозаписи: .replaying остаётся целиком
# ---------------------------------------------------------------------------


def test_failed_write_back_keeps_replaying_whole(tmp_path):
    path = tmp_path / "fallback.jsonl"
    blob = _stored_line("e1") + b"\n" + _stored_line("e2") + b"\n"
    path.write_bytes(blob)

    def answer(entry_id):
        if entry_id == "e1":
            path.mkdir()  # <path> уже переименован в .replaying: дозапись обратно теперь падает
            return 0
        return 1

    logger = _CountingLogger()
    writer = JournalAuditWriter(_AnswerJournal(answer), logger, fallback_path=path)

    assert writer.recover() == 1
    assert _beside(path, ".replaying").read_bytes() == blob
    assert path.is_dir()
    assert len(logger.warnings) == 1
    assert "не закончен" in logger.warnings[0]
    assert "u7" not in logger.warnings[0]


def test_unplaced_leftover_is_not_overwritten_by_path(tmp_path):
    """``.bad`` не пишется: остаток цел, ``<path>`` не берётся (иначе ``os.replace`` затёр бы остаток)."""
    path = tmp_path / "fallback.jsonl"
    replaying = _beside(path, ".replaying")
    replaying.write_bytes(b"not json\n")
    _beside(path, ".bad").mkdir()
    path.write_bytes(_stored_line("new") + b"\n")
    journal = _AnswerJournal()
    writer = JournalAuditWriter(journal, _CountingLogger(), fallback_path=path)

    assert writer.recover() == 0
    assert replaying.read_bytes() == b"not json\n"
    assert path.read_bytes() == _stored_line("new") + b"\n"
    assert journal.data == []


def test_recover_survives_unreadable_replaying(tmp_path):
    path = tmp_path / "fallback.jsonl"
    _beside(path, ".replaying").mkdir()  # открыть как файл нельзя
    path.write_bytes(_stored_line("new") + b"\n")
    journal = _AnswerJournal()
    logger = _CountingLogger()
    writer = JournalAuditWriter(journal, logger, fallback_path=path)

    assert writer.recover() == 0
    assert path.read_bytes() == _stored_line("new") + b"\n"
    assert journal.data == []
    assert len(logger.warnings) == 1
    assert "не закончен" in logger.warnings[0]


def test_recover_survives_undeletable_replaying(tmp_path, monkeypatch):
    path = tmp_path / "fallback.jsonl"
    replaying = _beside(path, ".replaying")
    path.write_bytes(_stored_line("e1") + b"\n")
    real_remove = os.remove

    def remove(target, *args, **kwargs):
        if str(target) == str(replaying):
            raise PermissionError("busy")
        return real_remove(target, *args, **kwargs)

    monkeypatch.setattr(os, "remove", remove)
    writer = JournalAuditWriter(_AnswerJournal(), _CountingLogger(), fallback_path=path)

    assert writer.recover() == 1
    assert replaying.read_bytes() == _stored_line("e1") + b"\n"

    path.write_bytes(_stored_line("new") + b"\n")
    assert writer.recover() == 1  # остаток повторён (повтор допустим), <path> не тронут
    assert path.read_bytes() == _stored_line("new") + b"\n"
    assert replaying.read_bytes() == _stored_line("e1") + b"\n"


# ---------------------------------------------------------------------------
# 9. Потолок data и ts_original
# ---------------------------------------------------------------------------

#: Столько байт добавляет к ``data`` пара ``, "ts_original": 1772719629.0``.
_TS_ORIGINAL_BYTES = 29


@pytest.fixture
def real_journal():
    """Настоящий журнал на хранилищах в памяти, ``auth_audit`` из ``system.yaml``, без окна ``ts``."""
    reset_current_journal()
    cfg = copy.deepcopy(
        yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))["observability"]["documents"]["config"]
    )
    cfg.pop("ts_past_max_sec", None)
    cfg.pop("ts_future_max_sec", None)
    for name in list(cfg["storages"]):
        cfg["storages"][name] = {"factory": "Services.journal.memory_storage:make", "config": {}}
    journal = make_journal_sink(cfg)
    yield journal
    journal.close()
    reset_current_journal()


def _padded_to_cap(pad_key: str, **parts) -> dict:
    """``data`` ровно в 8192 байта (без ``ts_original``): добивается ASCII в конец ``pad_key``."""
    data = {"entry_id": "e1", "username": "anna", "resource": None, **parts}
    short = 8192 - len(json.dumps(data, ensure_ascii=False).encode("utf-8", "surrogatepass"))
    data[pad_key] += "p" * short
    assert len(json.dumps(data, ensure_ascii=False).encode("utf-8", "surrogatepass")) == 8192
    return data


@pytest.mark.parametrize(
    ("pad_key", "parts"),
    [
        pytest.param("after", {"before": "b" * 3000, "after": ""}, id="after_cut"),
        pytest.param("after", {"before": "\ud800", "after": "\ud800"}, id="lone_surrogate"),
        pytest.param("before", {"before": "", "after": None}, id="after_not_a_string"),
        pytest.param("before", {"before": "", "after": "xy"}, id="after_too_small"),
    ],
)
def test_ts_original_at_data_cap_keeps_entry_id(tmp_path, real_journal, pad_key, parts):
    data = _padded_to_cap(pad_key, **parts)
    entry_id = data.pop("entry_id")
    path = tmp_path / "fallback.jsonl"
    path.write_bytes(_stored_line(entry_id, **data) + b"\n")
    writer = JournalAuditWriter(real_journal, _CountingLogger(), fallback_path=path)

    assert writer.recover() == 1

    (record,) = real_journal.read({"journal": "auth_audit"})["records"]
    stored = record["data"]
    assert "_truncated" not in stored
    assert stored["entry_id"] == "e1"
    assert stored["ts_original"] == _TS_EPOCH
    assert stored["username"] == "anna"
    if parts["after"] == "xy":
        assert stored["after"] == ""
        assert len(stored["before"]) == len(data["before"]) - (_TS_ORIGINAL_BYTES - 2)
    else:
        assert len(stored[pad_key]) == len(data[pad_key]) - _TS_ORIGINAL_BYTES
        assert data[pad_key].startswith(stored[pad_key].replace("?", "\ud800"))  # отрезан только хвост


def test_data_over_cap_without_string_parts_does_not_loop(tmp_path):
    path = tmp_path / "fallback.jsonl"
    path.write_bytes(_stored_line("e1", blob="x" * 10000, before=None, after=7) + b"\n")
    journal = _AnswerJournal()
    writer = JournalAuditWriter(journal, _CountingLogger(), fallback_path=path)

    assert _result(*_spawn(writer.recover)) == 1
    assert journal.data[0]["blob"] == "x" * 10000
    assert journal.data[0]["before"] is None
    assert journal.data[0]["after"] == 7


# ---------------------------------------------------------------------------
# 10. Замки настоящие
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("counter", "with_path"),
    [pytest.param("dropped", False, id="dropped"), pytest.param("deferred", True, id="deferred")],
)
def test_counter_lock_is_real(tmp_path, counter, with_path):
    """Пока тест держит ``_lock``, поток с непринятой записью не завершается."""
    journal = _refusing()
    path = tmp_path / "fallback.jsonl" if with_path else None
    writer = JournalAuditWriter(journal, _CountingLogger(), fallback_path=path)

    with writer._lock:
        thread, outcome = _spawn(lambda: writer.log(_entry_id("e1")))
        assert journal.reached.wait(_DEADLINE_SEC)
        thread.join(_STILL_BLOCKED_SEC)
        assert thread.is_alive(), "счётчик изменён без замка"

    assert _result(thread, outcome) is None
    assert getattr(writer, counter) == 1


def test_log_writes_the_file_only_under_file_lock(tmp_path):
    path = tmp_path / "fallback.jsonl"
    journal = _refusing()
    writer = JournalAuditWriter(journal, _CountingLogger(), fallback_path=path)

    with writer._file_lock:
        thread, outcome = _spawn(lambda: writer.log(_entry_id("e1")))
        assert journal.reached.wait(_DEADLINE_SEC)
        thread.join(_STILL_BLOCKED_SEC)
        assert thread.is_alive()
        assert not path.exists()

    assert _result(thread, outcome) is None
    assert _ids_in(path) == ["e1"]


def test_recover_renames_only_under_file_lock(tmp_path):
    path = tmp_path / "fallback.jsonl"
    path.write_bytes(_stored_line("e1") + b"\n")
    writer = JournalAuditWriter(_AnswerJournal(), _CountingLogger(), fallback_path=path)

    with writer._file_lock:
        thread, outcome = _spawn(writer.recover)
        thread.join(_STILL_BLOCKED_SEC)
        assert thread.is_alive()
        assert path.is_file()
        assert not _beside(path, ".replaying").exists()

    assert _result(thread, outcome) == 1


def test_recover_writes_back_only_under_file_lock(tmp_path):
    path = tmp_path / "fallback.jsonl"
    _beside(path, ".replaying").write_bytes(_stored_line("e1") + b"\n")
    journal = _refusing()
    writer = JournalAuditWriter(journal, _CountingLogger(), fallback_path=path)

    with writer._file_lock:
        thread, outcome = _spawn(writer.recover)
        assert journal.reached.wait(_DEADLINE_SEC)
        thread.join(_STILL_BLOCKED_SEC)
        assert thread.is_alive()
        assert not path.exists()

    assert _result(thread, outcome) == 0
    assert _ids_in(path) == ["e1"]


# ---------------------------------------------------------------------------
# 11. Гонка log и recover
# ---------------------------------------------------------------------------


def test_log_during_recover_loses_and_duplicates_nothing(tmp_path):
    """``record`` дозаписи ждёт на ``Event``; ``log`` идёт во время ожидания и во время дозаписи обратно."""
    path = tmp_path / "fallback.jsonl"
    ok = [f"ok{i}" for i in range(40)]
    keep = [f"keep{i}" for i in range(40)]
    path.write_bytes(b"".join(_stored_line(a) + b"\n" + _stored_line(b) + b"\n" for a, b in zip(ok, keep)))

    entered, release = threading.Event(), threading.Event()
    accepted: list[str] = []

    def answer(entry_id):
        if not entry_id.startswith("ok"):
            return 0
        if not entered.is_set():
            entered.set()
            release.wait(4 * _DEADLINE_SEC)
        accepted.append(entry_id)
        return 1

    writer = JournalAuditWriter(_AnswerJournal(answer), _CountingLogger(), fallback_path=path)
    early = [f"early{i}" for i in range(20)]
    late = [[f"late{n}_{i}" for i in range(50)] for n in range(4)]

    def log_all(ids):
        for entry_id in ids:
            writer.log(_entry_id(entry_id))

    recovering = _spawn(writer.recover)
    try:
        assert entered.wait(_DEADLINE_SEC)
        _result(*_spawn(lambda: log_all(early)))  # record ждёт, а log не ждёт
    finally:
        release.set()
    loggers = [_spawn(lambda ids=ids: log_all(ids)) for ids in late]
    for thread, outcome in loggers:
        _result(thread, outcome)

    assert _result(*recovering) == 40
    assert sorted(accepted) == sorted(ok)
    assert sorted(_ids_in(path)) == sorted(keep + early + [entry_id for ids in late for entry_id in ids])
    assert not _beside(path, ".replaying").exists()
    assert writer.deferred == 220


# ---------------------------------------------------------------------------
# 12. logger.warning вне замков
# ---------------------------------------------------------------------------


class _ReentrantLogger:
    """Первое ``warning`` зовёт ``action`` (как sink, который сам пишет в аудит)."""

    def __init__(self) -> None:
        self.action = None
        self.warnings: list[str] = []
        self.inner: list = []

    def warning(self, msg, *args, **kwargs):
        self.warnings.append(str(msg))
        if len(self.warnings) == 1:
            self.inner.append(self.action())


@pytest.mark.parametrize(
    ("with_path", "counter"),
    [pytest.param(True, "deferred", id="deferred"), pytest.param(False, "dropped", id="dropped")],
)
def test_log_warning_may_call_log(tmp_path, with_path, counter):
    logger = _ReentrantLogger()
    path = tmp_path / "fallback.jsonl" if with_path else None
    writer = JournalAuditWriter(_refusing(), logger, fallback_path=path)
    logger.action = lambda: writer.log(_entry_id("inner"))

    assert _result(*_spawn(lambda: writer.log(_entry_id("outer")))) is None
    assert logger.inner == [None], "вложенный log не прошёл"
    assert getattr(writer, counter) == 2


def test_recover_warning_may_call_log(tmp_path):
    path = tmp_path / "fallback.jsonl"
    path.write_bytes(b"not json\n")
    logger = _ReentrantLogger()
    writer = JournalAuditWriter(_refusing(), logger, fallback_path=path)
    logger.action = lambda: writer.log(_entry_id("inner"))

    assert _result(*_spawn(writer.recover)) == 0
    assert logger.inner == [None]
    assert _ids_in(path) == ["inner"]


def test_recover_warning_that_calls_recover_does_not_recurse(tmp_path):
    path = tmp_path / "fallback.jsonl"
    _beside(path, ".replaying").mkdir()
    logger = _ReentrantLogger()
    writer = JournalAuditWriter(_AnswerJournal(), logger, fallback_path=path)
    logger.action = writer.recover

    assert _result(*_spawn(writer.recover)) == 0
    assert logger.inner == [0]
    assert len(logger.warnings) == 1


# ---------------------------------------------------------------------------
# 13. Из исключения в предупреждение идёт только имя типа
# ---------------------------------------------------------------------------


def test_file_failure_warning_names_the_exception_type_only(tmp_path, monkeypatch):
    """Дозапись бросает ``OSError``: в тексте исключения бывают путь и значения, в предупреждение он не идёт."""
    folder = tmp_path / "sub"
    real_makedirs = os.makedirs

    def makedirs(target, *args, **kwargs):
        if str(target) == str(folder):
            raise OSError("LEAKMARK-53a")
        return real_makedirs(target, *args, **kwargs)

    monkeypatch.setattr(os, "makedirs", makedirs)
    logger = _CountingLogger()
    writer = JournalAuditWriter(_refusing(), logger, fallback_path=folder / "fallback.jsonl")

    writer.log(_entry_id("e1"))

    assert (writer.deferred, writer.dropped) == (0, 1)
    (message,) = logger.warnings
    assert "OSError" in message
    assert "LEAKMARK-53a" not in message


@pytest.mark.parametrize("step", ["rename", "read", "write_back", "remove"])
def test_recover_failure_warning_names_the_exception_type_only(tmp_path, monkeypatch, step):
    """То же правило на каждом шаге ``recover``, где сбой файла уходит в предупреждение."""
    path = tmp_path / "fallback.jsonl"
    replaying = _beside(path, ".replaying")
    (replaying if step == "read" else path).write_bytes(_stored_line("e1") + b"\n")
    owner, name, target = {
        "rename": (os, "replace", path),
        "read": (builtins, "open", replaying),
        "write_back": (os, "makedirs", tmp_path),
        "remove": (os, "remove", replaying),
    }[step]
    real = getattr(owner, name)

    def failing(first, *args, **kwargs):
        if str(first) == str(target):
            raise OSError("LEAKMARK-53a")
        return real(first, *args, **kwargs)

    journal = _refusing() if step == "write_back" else _AnswerJournal()
    logger = _CountingLogger()
    writer = JournalAuditWriter(journal, logger, fallback_path=path)

    with monkeypatch.context() as patched:
        patched.setattr(owner, name, failing)
        writer.recover()

    (message,) = logger.warnings
    assert "OSError" in message
    assert "LEAKMARK-53a" not in message
