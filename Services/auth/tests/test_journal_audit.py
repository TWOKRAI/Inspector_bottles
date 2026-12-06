# -*- coding: utf-8 -*-
"""Приёмочные тесты ``JournalAuditWriter`` (задача 5.3), написаны вслепую, до реализации.

Purpose: закрепить контракт писателя аудита входа — запись ``AuditEntry`` в журнал ``auth_audit``
(поля конверта, ``data``), удаление секретов из ``before``/``after``, потолок размера, счёт потерь
(``dropped``), предупреждение один раз и то, что ``log`` не бросает.

Источник — ``plans/2026-11-27_journal-unified-service/tasks/5.3.md``: DESIGN, REDS, TRAPS.
Ожидаемые значения — литералы из карточки, из кода писателя они не вычисляются.

Журнал настоящий: ``make_journal_sink`` на конфиге из ``system.yaml`` (``auth_audit``: ``sync``, ``main``),
хранилища заменены памятью, окно ``ts`` убрано из конфига (тесты пишут постоянное ``ts`` из 2026-03-05).
Фейк журнала — только там, где настоящий не даёт отказа ``record`` (исключение, ``0``).
Класс импортируется внутри теста: каждый тест краснеет сам, а не весь файл одной ошибкой сбора.
"""

from __future__ import annotations

import copy
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from Services.auth.interfaces import IAuditWriter
from Services.auth.models import AuditEntry
from Services.journal.wiring import make_journal_sink, reset_current_journal

__all__: list[str] = []

_SYSTEM_YAML = Path(__file__).resolve().parents[3] / "multiprocess_prototype" / "backend" / "config" / "system.yaml"

_JOURNAL = "auth_audit"
#: 2026-03-05 14:07:09 UTC, секунды с эпохи — литерал из карточки.
_TS_DT = datetime(2026, 3, 5, 14, 7, 9, tzinfo=timezone.utc)
_TS_EPOCH = 1772719629.0
#: Потолок одной части (``before`` или ``after``): ``len(json.dumps(часть, ensure_ascii=False).encode()) - 2``.
_PART_CAP = 3000


# ---------------------------------------------------------------------------
# Импорт тестируемого — внутри теста
# ---------------------------------------------------------------------------


def _writer(journal, logger=None):
    from Services.auth.journal_audit import JournalAuditWriter

    if logger is None:
        return JournalAuditWriter(journal)
    return JournalAuditWriter(journal, logger=logger)


# ---------------------------------------------------------------------------
# Фейки (только отказ ``record`` и сбор предупреждений)
# ---------------------------------------------------------------------------


class FakeJournal:
    """``record`` отдаёт заданные исходы по очереди (последний повторяется): исключение или число."""

    def __init__(self, *outcomes):
        self._outcomes = list(outcomes)
        self.calls: list[tuple[str, str, dict]] = []

    def record(self, journal, event, /, **fields):
        self.calls.append((journal, event, dict(fields)))
        outcome = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeLogger:
    """Объект с ``warning(str)``: хранит готовые строки."""

    def __init__(self):
        self.warnings: list[str] = []

    def warning(self, msg, *args, **kwargs):
        self.warnings.append(str(msg) % args if args else str(msg))


class DiskFullError(Exception):
    """Исключение с собственным именем: предупреждение называет тип, а не слово ``RuntimeError``."""


# ---------------------------------------------------------------------------
# Фикстуры и чтение
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_current_journal():
    """Журнал процесса не протекает между тестами."""
    reset_current_journal()
    yield
    reset_current_journal()


@pytest.fixture
def make_journal():
    """Настоящий журнал приложения на хранилищах в памяти (``auth_audit`` из ``system.yaml``)."""
    built = []

    def _make():
        raw = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
        cfg = copy.deepcopy(raw["observability"]["documents"]["config"])
        # Тесты пишут постоянное ``ts`` из прошлого; окно ``ts`` держат тесты 1.5g.
        cfg.pop("ts_past_max_sec", None)
        cfg.pop("ts_future_max_sec", None)
        for name in list(cfg["storages"]):
            cfg["storages"][name] = {"factory": "Services.journal.memory_storage:make", "config": {}}
        journal = make_journal_sink(cfg)
        built.append(journal)
        return journal

    yield _make
    for journal in built:
        try:
            journal.close()
        except Exception:  # noqa: BLE001  # закрытый тестом журнал закрывается второй раз
            pass


def _entry(**over) -> AuditEntry:
    base = {
        "entry_id": "e1",
        "ts": _TS_DT,
        "user_id": "u7",
        "username": "anna",
        "action_type": "field_update",
        "resource": "speed",
        "before_json": '{"v": 1}',
        "after_json": '{"v": 2}',
        "comment": "c",
    }
    base.update(over)
    return AuditEntry(**base)


def _records(journal) -> list[dict]:
    page = journal.read({"journal": _JOURNAL})
    assert page["error"] is None, f"предусловие теста: журнал читается, ответ {page['error']!r}"
    return page["records"]


def _only_record(journal) -> dict:
    records = _records(journal)
    assert len(records) == 1, f"ждали одну запись в {_JOURNAL}, пришло {len(records)}"
    return records[0]


def _escaped_len(text: str) -> int:
    """Длина части по правилу карточки: JSON-экранирование, UTF-8, без внешних кавычек."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def _log_and_read(make_journal, **over) -> tuple[dict, object]:
    """Одна запись настоящим писателем; возвращает (запись журнала, писатель)."""
    journal = make_journal()
    writer = _writer(journal)
    assert writer.log(_entry(**over)) is None
    return _only_record(journal), writer


# ---------------------------------------------------------------------------
# 1. Запись ложится в журнал auth_audit
# ---------------------------------------------------------------------------


def test_entry_lands_as_auth_audit(make_journal):
    record, writer = _log_and_read(make_journal)

    assert record["journal"] == "auth_audit"
    assert record["seq"] == 1
    assert record["subject"] == "u7"
    assert record["subject_kind"] == "user"
    assert record["op"] == "field_update"
    assert record["event"] == "field_update"
    assert record["reason"] == "c"
    assert record["summary"] == "anna: field_update speed"
    assert record["ts"] == _TS_EPOCH
    assert record["data"] == {
        "entry_id": "e1",
        "username": "anna",
        "resource": "speed",
        "before": '{"v": 1}',
        "after": '{"v": 2}',
    }
    assert writer.dropped == 0
    assert isinstance(writer.dropped, int) and not isinstance(writer.dropped, bool)
    assert isinstance(writer, IAuditWriter)


# ---------------------------------------------------------------------------
# 2. before/after в data: ничего не убрано — исходная строка байт в байт
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param('{"v": 1}', '{"v": 2}', id="plain"),
        pytest.param('{"a":1,   "b":"Ёж"}', "[1,2 , 3]", id="irregular_spacing_and_non_ascii"),
        pytest.param('{"note": "password and token in text"}', '{"note": "password_hash"}', id="words_in_values"),
        pytest.param("42", '"just a string"', id="scalar_json"),
        pytest.param('{"v": 1', '{"v": 2, "w": [1', id="unparsed_without_secret_words"),
    ],
)
def test_before_after_in_data(make_journal, before, after):
    record, _ = _log_and_read(make_journal, before_json=before, after_json=after)

    assert record["data"]["before"] == before
    assert record["data"]["after"] == after


# ---------------------------------------------------------------------------
# 3. log не бросает
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param(RuntimeError("boom"), id="runtime_error"),
        pytest.param(ValueError("boom"), id="value_error"),
        pytest.param(OSError("disk"), id="os_error"),
        pytest.param(KeyError("k"), id="key_error"),
        pytest.param(0, id="record_returns_zero"),
    ],
)
def test_writer_never_raises(outcome):
    journal = FakeJournal(outcome)
    writer = _writer(journal, FakeLogger())

    assert writer.log(_entry()) is None
    assert writer.log(_entry()) is None


def test_writer_never_raises_with_default_logger():
    writer = _writer(FakeJournal(RuntimeError("boom")))

    assert writer.log(_entry()) is None
    assert writer.dropped == 1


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
def test_writer_never_raises_on_hostile_json(make_journal, over):
    journal = make_journal()
    writer = _writer(journal)

    assert writer.log(_entry(**over)) is None


# ---------------------------------------------------------------------------
# 4. Секреты не идут в журнал
# ---------------------------------------------------------------------------

_SIDES = pytest.mark.parametrize("side", ["before_json", "after_json"])
_SIDE_KEY = {"before_json": "before", "after_json": "after"}


@_SIDES
@pytest.mark.parametrize(
    "key",
    [
        "password",
        "password_hash",
        "hash",
        "salt",
        "token",
        "PASSWORD",
        "Password_Hash",
        "HASH",
        "Salt",
        "Token",
    ],
)
def test_secrets_stripped_from_before_after(make_journal, side, key):
    record, _ = _log_and_read(make_journal, **{side: json.dumps({key: "SECRETVAL", "v": 1})})

    assert record["data"][_SIDE_KEY[side]] == '{"v": 1}'
    assert "SECRETVAL" not in json.dumps(record, ensure_ascii=False)


@_SIDES
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param('{"password_hash": "x", "v": 2}', '{"v": 2}', id="card_password_hash"),
        pytest.param('{"Token": "t", "v": 1}', '{"v": 1}', id="card_token_capital"),
        pytest.param('{"v": 1, "token": "SECRETVAL"}', '{"v": 1}', id="secret_key_last"),
        pytest.param('{"name": "Ёж", "password": "SECRETVAL"}', '{"name": "Ёж"}', id="non_ascii_kept_not_escaped"),
        pytest.param('{"password": "p', "<redacted>", id="card_unparsed_password"),
        pytest.param('{"v": 1, "salt": "SECRETVAL', "<redacted>", id="unparsed_salt"),
        pytest.param('[{"token": "SECRETVAL', "<redacted>", id="unparsed_token_in_list"),
        pytest.param('{"hash": "SECRETVAL', "<redacted>", id="unparsed_hash"),
    ],
)
def test_secrets_stripped_forms(make_journal, side, raw, expected):
    record, _ = _log_and_read(make_journal, **{side: raw})

    assert record["data"][_SIDE_KEY[side]] == expected
    assert "SECRETVAL" not in json.dumps(record, ensure_ascii=False)


@_SIDES
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param('{"value": {"password": "s3cret"}}', '{"value": {}}', id="card_one_level"),
        pytest.param(
            '{"a": {"b": {"c": {"Token": "s3cret", "k": 1}}}}', '{"a": {"b": {"c": {"k": 1}}}}', id="four_levels"
        ),
        pytest.param(
            '{"items": [{"token": "s3cret", "k": 1}, {"salt": "s3cret", "k": 2}]}',
            '{"items": [{"k": 1}, {"k": 2}]}',
            id="inside_list_of_dicts",
        ),
        pytest.param('[{"hash": "s3cret", "a": 1}]', '[{"a": 1}]', id="top_level_list"),
        pytest.param('[[{"password": "s3cret"}]]', "[[{}]]", id="list_in_list"),
        pytest.param(
            '{"password": "s3cret", "inner": {"password_hash": "s3cret", "v": 1}}',
            '{"inner": {"v": 1}}',
            id="top_and_nested",
        ),
        pytest.param('{"password": {"deep": "s3cret"}, "v": 1}', '{"v": 1}', id="secret_key_holds_dict"),
    ],
)
def test_nested_secret_stripped(make_journal, side, raw, expected):
    record, _ = _log_and_read(make_journal, **{side: raw})

    assert record["data"][_SIDE_KEY[side]] == expected
    assert "s3cret" not in json.dumps(record, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 5. Потолок before/after: режется часть, остальные ключи data целы
# ---------------------------------------------------------------------------

_BIG_OBJECT = '{"v": "' + "x" * 4000 + '"}'
_BIG_WITH_SECRET = '{"password": "S3CR3T", "v": "' + "x" * 4000 + '"}'


@pytest.mark.parametrize(
    ("before", "after", "before_head", "after_head"),
    [
        # Часть-голова: ждём, что результат начинается с неё; ``None`` — часть не режется, строка прежняя.
        pytest.param('"' * 5000, '"' * 5000, '"' * 50, '"' * 50, id="card_quotes_5000"),
        pytest.param(_BIG_OBJECT, _BIG_OBJECT, '{"v": "' + "x" * 40, '{"v": "' + "x" * 40, id="card_object_4000"),
        pytest.param("Ё" * 4000, "Ё" * 4000, "Ё" * 50, "Ё" * 50, id="two_byte_chars"),
        pytest.param(_BIG_WITH_SECRET, '{"v": 2}', '{"v": "' + "x" * 40, None, id="cleaned_before_cut"),
        pytest.param('{"v": 1}', _BIG_OBJECT, None, '{"v": "' + "x" * 40, id="only_after_big"),
        pytest.param("x" * 3000, "x" * 3001, None, "x" * 50, id="edge_plain_3000_kept_3001_cut"),
        pytest.param('"' * 1500, '"' * 1501, None, '"' * 50, id="edge_escaped_3000_kept_3002_cut"),
    ],
)
def test_oversized_before_after_keep_other_keys(make_journal, before, after, before_head, after_head):
    record, writer = _log_and_read(make_journal, before_json=before, after_json=after)
    data = record["data"]

    assert data["entry_id"] == "e1"
    assert data["username"] == "anna"
    assert data["resource"] == "speed"
    assert "_truncated" not in data
    assert record["seq"] == 1
    assert writer.dropped == 0
    for key, raw, head in (("before", before, before_head), ("after", after, after_head)):
        stored = data[key]
        assert isinstance(stored, str)
        if head is None:
            assert stored == raw, f"{key}: часть в пределах {_PART_CAP} не режется"
        else:
            assert _escaped_len(stored) <= _PART_CAP, f"{key}: часть длиннее {_PART_CAP} после экранирования"
            assert stored.startswith(head), f"{key}: режется хвост, голова остаётся"
            assert len(stored) >= 1000, f"{key}: режется до предела, а не выбрасывается"
    assert "S3CR3T" not in json.dumps(record, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 6. None остаётся None
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "summary", "expected"),
    [
        pytest.param(
            {"before_json": None, "after_json": None, "resource": None},
            "anna: field_update",
            {"before": None, "after": None, "resource": None},
            id="card_all_none",
        ),
        pytest.param(
            {"before_json": None},
            "anna: field_update speed",
            {"before": None, "after": '{"v": 2}', "resource": "speed"},
            id="only_before_none",
        ),
        pytest.param(
            {"after_json": None},
            "anna: field_update speed",
            {"before": '{"v": 1}', "after": None, "resource": "speed"},
            id="only_after_none",
        ),
        pytest.param(
            {"resource": None},
            "anna: field_update",
            {"before": '{"v": 1}', "after": '{"v": 2}', "resource": None},
            id="only_resource_none",
        ),
    ],
)
def test_none_fields_kept(make_journal, over, summary, expected):
    record, writer = _log_and_read(make_journal, **over)
    data = record["data"]

    for key, value in expected.items():
        assert key in data, f"ключ {key} остаётся в data"
        assert data[key] == value
        assert (data[key] is None) == (value is None), f"{key}: None не заменён на строку"
    assert record["summary"] == summary
    assert data["entry_id"] == "e1"
    assert data["username"] == "anna"
    assert writer.dropped == 0


# ---------------------------------------------------------------------------
# 7. Сбой record: dropped, одно предупреждение
# ---------------------------------------------------------------------------

_LEAK = "leak-77"


def _leaky_entry() -> AuditEntry:
    return _entry(
        user_id=f"uid-{_LEAK}",
        username=f"zoya-{_LEAK}",
        resource=f"res-{_LEAK}",
        before_json=f'{{"k": "before-{_LEAK}"}}',
        after_json=f'{{"k": "after-{_LEAK}"}}',
        comment=f"comment-{_LEAK}",
    )


@pytest.mark.parametrize(
    ("outcomes", "calls", "dropped", "type_name"),
    [
        pytest.param([RuntimeError("boom")], 1, 1, "RuntimeError", id="card_one_failure"),
        pytest.param([RuntimeError("boom")], 2, 2, "RuntimeError", id="card_two_failures_one_warning"),
        pytest.param([RuntimeError("boom")], 3, 3, "RuntimeError", id="three_failures"),
        pytest.param([DiskFullError("boom")], 1, 1, "DiskFullError", id="warning_names_the_type"),
        pytest.param([RuntimeError("boom"), 5], 2, 1, "RuntimeError", id="failure_then_success"),
        pytest.param([5, RuntimeError("boom")], 2, 1, "RuntimeError", id="success_then_failure"),
    ],
)
def test_dropped_counts_failed_record(outcomes, calls, dropped, type_name):
    journal = FakeJournal(*outcomes)
    logger = FakeLogger()
    writer = _writer(journal, logger)
    assert writer.dropped == 0

    results = [writer.log(_leaky_entry()) for _ in range(calls)]

    assert results == [None] * calls
    assert len(journal.calls) == calls, "после сбоя писатель продолжает писать, а не отключается"
    assert writer.dropped == dropped
    assert len(logger.warnings) == 1, f"предупреждение одно за всё время, пришло {logger.warnings!r}"
    assert type_name in logger.warnings[0]
    assert _LEAK not in logger.warnings[0], "значения записи в предупреждение не идут"


def test_dropped_counts_failed_record_default_logger(caplog):
    journal = FakeJournal(RuntimeError("boom"))
    writer = _writer(journal)

    with caplog.at_level(logging.WARNING):
        writer.log(_leaky_entry())
        writer.log(_leaky_entry())

    warnings = [r for r in caplog.records if r.name == "Services.auth.journal_audit" and r.levelno == logging.WARNING]
    assert writer.dropped == 2
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0].getMessage()
    assert _LEAK not in warnings[0].getMessage()


@pytest.mark.parametrize("calls", [pytest.param(1, id="card_one_zero"), pytest.param(2, id="two_zeros_one_warning")])
def test_dropped_counts_record_returning_zero(calls):
    journal = FakeJournal(0)
    logger = FakeLogger()
    writer = _writer(journal, logger)

    results = [writer.log(_leaky_entry()) for _ in range(calls)]

    assert results == [None] * calls
    assert writer.dropped == calls
    assert len(logger.warnings) == 1
    assert "record вернул 0" in logger.warnings[0]
    assert _LEAK not in logger.warnings[0]


def test_dropped_counts_record_returning_zero_on_closed_real_journal(make_journal):
    journal = make_journal()
    logger = FakeLogger()
    writer = _writer(journal, logger)
    journal.close()

    assert writer.log(_entry()) is None
    assert writer.dropped == 1
    assert len(logger.warnings) == 1


# ---------------------------------------------------------------------------
# 8. Метода очистки и удаления нет
# ---------------------------------------------------------------------------

_DESTRUCTIVE_PREFIXES = ("clear", "delete", "purge", "remove", "wipe", "truncate", "erase")


def test_no_clear_audit_method():
    writer = _writer(FakeJournal(1), FakeLogger())

    assert not hasattr(writer, "clear_audit")
    public = [name for name in dir(writer) if not name.startswith("_")]
    assert [name for name in public if name.startswith(_DESTRUCTIVE_PREFIXES)] == []
