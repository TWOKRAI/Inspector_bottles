# -*- coding: utf-8 -*-
"""Приёмочные тесты запасного файла ``JournalAuditWriter`` (задача 5.3a), написаны вслепую, до реализации.

Purpose: закрепить контракт запасного файла аудита входа — непринятая журналом запись уходит в JSONL
(только очищенные поля), счётчики ``deferred``/``dropped``, ``recover()`` дописывает позже, испорченные
строки уходят в ``.bad``, одновременный ``recover`` не повторяет записи, секрет под повторяющимся ключом
не проходит чистку.

Источник — ``plans/2026-11-27_journal-unified-service/contract/audit_fallback.md`` и раздел REDS
карточки ``tasks/5.3a.md``. Ожидаемые значения — литералы оттуда, из кода писателя они не вычисляются.

Проверяется только наблюдаемое: файлы и их байты, вызовы ``record``, записи настоящего журнала,
счётчики, тексты предупреждений. Класс импортируется внутри теста: каждый тест краснеет сам.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from Services.auth.models import AuditEntry
from Services.journal.wiring import make_journal_sink, reset_current_journal

__all__: list[str] = []

_SYSTEM_YAML = Path(__file__).resolve().parents[3] / "multiprocess_prototype" / "backend" / "config" / "system.yaml"

#: 2026-03-05 14:07:09 UTC, секунды с эпохи — литерал из карточки 5.3.
_TS_DT = datetime(2026, 3, 5, 14, 7, 9, tzinfo=timezone.utc)
_TS_EPOCH = 1772719629.0
#: Срок ожидания потока: дольше — вызов завис.
_DEADLINE_SEC = 5.0

_DEFERRED_WORDS = "в запасной файл"
_DROPPED_WORDS = "потеряна"
_BAD_WORDS = "испорчен"


# ---------------------------------------------------------------------------
# Импорт тестируемого — внутри теста
# ---------------------------------------------------------------------------


def _writer(journal, logger=None, **kwargs):
    from Services.auth import JournalAuditWriter

    return JournalAuditWriter(journal, logger=logger, **kwargs)


# ---------------------------------------------------------------------------
# Дублёры
# ---------------------------------------------------------------------------


class FakeJournal:
    """``record`` отдаёт исход по ``entry_id`` из ``data``; без правила — ``default``.

    Исход: экземпляр исключения (бросается) или число (возвращается).
    """

    def __init__(self, default=1, by_entry: dict | None = None):
        self.default = default
        self.by_entry = dict(by_entry or {})
        self.calls: list[tuple[str, str, dict]] = []

    def record(self, journal, event, /, **fields):
        self.calls.append((journal, event, copy.deepcopy(fields)))
        outcome = self.by_entry.get(fields.get("data", {}).get("entry_id"), self.default)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def entry_ids(self) -> list[str]:
        return [fields["data"]["entry_id"] for _, _, fields in self.calls]


class FakeLogger:
    """Объект с ``warning(str)``: хранит готовые строки."""

    def __init__(self):
        self.warnings: list[str] = []

    def warning(self, msg, *args, **kwargs):
        self.warnings.append(str(msg) % args if args else str(msg))


# ---------------------------------------------------------------------------
# Фикстуры и помощники
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_current_journal():
    """Журнал процесса не протекает между тестами."""
    reset_current_journal()
    yield
    reset_current_journal()


@pytest.fixture
def make_journal():
    """Настоящий журнал приложения на хранилищах в памяти (``auth_audit`` из ``system.yaml``).

    ``ts_window=True`` оставляет боевое окно ``ts`` (``ts_past_max_sec``, ``ts_future_max_sec``).
    """
    built = []

    def _make(*, ts_window: bool = False):
        raw = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
        cfg = copy.deepcopy(raw["observability"]["documents"]["config"])
        if ts_window:
            assert cfg["ts_past_max_sec"] == 604800, "предусловие: боевое окно прошлого — 7 суток"
            assert cfg["ts_future_max_sec"] == 300, "предусловие: боевое окно будущего — 5 минут"
        else:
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
        except Exception:  # noqa: BLE001  # повторное закрытие не ошибка теста
            pass


def _records(journal) -> list[dict]:
    page = journal.read({"journal": "auth_audit"})
    assert page["error"] is None, f"предусловие теста: журнал читается, ответ {page['error']!r}"
    return page["records"]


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


def _line(entry_id: str) -> bytes:
    """Годная строка запасного файла без ``\\n`` — формат контракта."""
    text = (
        '{"event": "field_update", "fields": {"ts": 1772719629.0, "subject": "u7", "subject_kind": "user", '
        '"op": "field_update", "summary": "anna: field_update", "reason": "c", '
        '"data": {"entry_id": "' + entry_id + '", "username": "anna", "resource": null, '
        '"before": null, "after": null}}}'
    )
    return text.encode("utf-8")


def _sibling(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _file_lines(path: Path) -> list[dict]:
    """Строки запасного файла как объекты; заодно: файл кончается ``\\n`` и без ``\\r``."""
    raw = path.read_bytes()
    assert b"\r" not in raw, "в файле не должно быть байтов \\r"
    assert raw.endswith(b"\n"), "каждая строка закрыта \\n"
    return [json.loads(piece.decode("utf-8")) for piece in raw[:-1].split(b"\n")]


def _start(func):
    """Вызов в daemon-потоке; возвращает (поток, словарь с итогом)."""
    outcome: dict = {}

    def _run():
        try:
            outcome["value"] = func()
        except BaseException as exc:  # noqa: BLE001  # итог переносится в поток теста
            outcome["error"] = exc

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread, outcome


def _finish(thread, outcome, what: str):
    thread.join(_DEADLINE_SEC)
    assert not thread.is_alive(), f"{what}: вызов не вернулся за {_DEADLINE_SEC} с"
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


# ---------------------------------------------------------------------------
# 1. Непринятая запись уходит в файл
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "refusal",
    [pytest.param(RuntimeError("msg-leak-91"), id="raise"), pytest.param(0, id="zero")],
)
def test_rejected_record_goes_to_file(tmp_path, refusal):
    path = tmp_path / "sub" / "fallback.jsonl"
    journal = FakeJournal(default=refusal)
    logger = FakeLogger()
    writer = _writer(journal, logger, fallback_path=path)

    assert not path.parent.exists(), "конструктор файлов и каталогов не создаёт"
    assert (writer.deferred, writer.dropped) == (0, 0)

    assert writer.log(_entry(username="Анна", comment="причина-leak-91")) is None

    assert writer.deferred == 1
    assert writer.dropped == 0
    assert "Анна".encode("utf-8") in path.read_bytes(), "utf-8, без \\uXXXX (ensure_ascii=False)"
    expected_fields = {
        "ts": _TS_EPOCH,
        "subject": "u7",
        "subject_kind": "user",
        "op": "field_update",
        "summary": "Анна: field_update speed",
        "reason": "причина-leak-91",
        "data": {
            "entry_id": "e1",
            "username": "Анна",
            "resource": "speed",
            "before": '{"v": 1}',
            "after": '{"v": 2}',
        },
    }
    assert _file_lines(path) == [{"event": "field_update", "fields": expected_fields}]
    assert journal.calls == [("auth_audit", "field_update", expected_fields)], "в файле тот же словарь, что в record"
    assert len(logger.warnings) == 1
    assert _DEFERRED_WORDS in logger.warnings[0]

    # Вторая непринятая запись (с одиноким суррогатом после чистки): новая строка, предупреждение всё то же одно.
    assert writer.log(_entry(entry_id="e2", after_json='{"password": "x", "v": "\\ud800"}')) is None
    assert (writer.deferred, writer.dropped) == (2, 0)
    lines = _file_lines(path)
    assert [line["fields"]["data"]["entry_id"] for line in lines] == ["e1", "e2"]
    assert b"password" not in path.read_bytes()
    assert len(logger.warnings) == 1
    joined = " ".join(logger.warnings)
    for leaked in ("msg-leak-91", "причина-leak-91", "Анна", "u7", "speed"):
        assert leaked not in joined, f"в предупреждении нет значений записи и текста исключения: {leaked}"

    # Журнал ожил: писатель сам ``recover`` не зовёт.
    before = path.read_bytes()
    journal.default = 5
    assert writer.log(_entry(entry_id="e3")) is None
    assert path.read_bytes() == before
    assert journal.entry_ids() == ["e1", "e2", "e3"]
    assert (writer.deferred, writer.dropped) == (2, 0)


# ---------------------------------------------------------------------------
# 2. Секреты не доходят до файла
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "raw", "stored"),
    [
        pytest.param("after_json", '{"password": "s3cret", "v": 2}', '{"v": 2}', id="card_after"),
        pytest.param("before_json", '{"password": "s3cret", "v": 2}', '{"v": 2}', id="card_before"),
        pytest.param("after_json", '[{"k": {"password": "s3cret"}}]', '[{"k": {}}]', id="nested"),
        pytest.param("before_json", '{"password": "s3cret', "<redacted>", id="unparsed"),
        pytest.param("after_json", '{"a": {"password": "s3cret"}, "a": 1}', '{"a": 1}', id="duplicate_key"),
    ],
)
def test_secrets_never_reach_file(tmp_path, side, raw, stored):
    path = tmp_path / "fallback.jsonl"
    writer = _writer(FakeJournal(default=RuntimeError("boom")), FakeLogger(), fallback_path=path)

    writer.log(_entry(**{side: raw}))

    assert writer.deferred == 1, "строка легла — иначе проверка отсутствия секрета пуста"
    blob = path.read_bytes()
    assert b"s3cret" not in blob
    assert b"password" not in blob
    assert _file_lines(path)[0]["fields"]["data"][side.removesuffix("_json")] == stored

    # Упала подготовка полей (у записи нет ``ts``): в файл не идёт ничего, исходные строки тоже.
    broken_path = tmp_path / "broken.jsonl"
    broken_writer = _writer(FakeJournal(default=1), FakeLogger(), fallback_path=broken_path)
    broken = SimpleNamespace(
        entry_id="e9",
        user_id="u7",
        username="anna",
        action_type="field_update",
        resource="speed",
        before_json=raw,
        after_json=raw,
        comment="c",
    )
    assert broken_writer.log(broken) is None
    assert (broken_writer.deferred, broken_writer.dropped) == (0, 1)
    assert not broken_path.exists()


# ---------------------------------------------------------------------------
# 3. Без пути — поведение 5.3
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "refusal", "named"),
    [
        pytest.param({}, RuntimeError("boom"), "RuntimeError", id="default_raise"),
        pytest.param({}, 0, "record вернул 0", id="default_zero"),
        pytest.param({"fallback_path": None}, RuntimeError("boom"), "RuntimeError", id="explicit_none"),
    ],
)
def test_no_path_keeps_old_behaviour(tmp_path, monkeypatch, kwargs, refusal, named):
    monkeypatch.chdir(tmp_path)
    journal = FakeJournal(default=refusal)
    logger = FakeLogger()
    writer = _writer(journal, logger, **kwargs)

    assert writer.log(_entry()) is None
    assert writer.log(_entry()) is None

    assert writer.dropped == 2
    assert writer.deferred == 0
    assert len(logger.warnings) == 1
    assert named in logger.warnings[0]
    assert _DROPPED_WORDS in logger.warnings[0]
    assert writer.recover() == 0
    assert len(journal.calls) == 2, "recover без пути record не зовёт"
    assert (writer.deferred, writer.dropped) == (0, 2)
    assert list(tmp_path.iterdir()) == [], "без пути файлы не создаются"


# ---------------------------------------------------------------------------
# 4. Файл не пишется — запись потеряна
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["path_is_directory", "parent_is_file"])
def test_unwritable_file_counts_dropped(tmp_path, kind):
    if kind == "path_is_directory":
        path = tmp_path / "fallback.jsonl"
        path.mkdir()
        (path / "sentinel").write_bytes(b"keep")
    else:
        (tmp_path / "plain").write_bytes(b"keep")
        path = tmp_path / "plain" / "fallback.jsonl"
    journal = FakeJournal(default=RuntimeError("boom"))
    logger = FakeLogger()
    writer = _writer(journal, logger, fallback_path=path)

    assert writer.log(_entry()) is None

    assert writer.dropped == 1
    assert writer.deferred == 0
    assert len(logger.warnings) == 1
    assert _DROPPED_WORDS in logger.warnings[0]

    assert writer.recover() == 0
    assert len(journal.calls) == 1
    assert (writer.deferred, writer.dropped) == (0, 1)
    assert not _sibling(path, ".replaying").exists()
    if kind == "path_is_directory":
        assert path.is_dir(), "каталог не переименован"
        assert (path / "sentinel").read_bytes() == b"keep"
    else:
        assert (tmp_path / "plain").read_bytes() == b"keep"

    # Предупреждения — по одному на исход: сначала «в запасной файл», потом отдельно «потеряна».
    other = tmp_path / "other.jsonl"
    logger2 = FakeLogger()
    writer2 = _writer(FakeJournal(default=0), logger2, fallback_path=other)
    writer2.log(_entry())
    other.unlink()
    other.mkdir()
    writer2.log(_entry())
    writer2.log(_entry())
    assert (writer2.deferred, writer2.dropped) == (1, 2)
    assert len(logger2.warnings) == 2, f"по одному на исход, пришло {logger2.warnings!r}"
    assert _DEFERRED_WORDS in logger2.warnings[0]
    assert _DROPPED_WORDS in logger2.warnings[1]


# ---------------------------------------------------------------------------
# 5. recover в настоящий журнал с окном ts
# ---------------------------------------------------------------------------


class _SwitchJournal:
    """Пока ``target`` нет — отказ; потом всё уходит в настоящий журнал."""

    def __init__(self):
        self.target = None

    def record(self, journal, event, /, **fields):
        if self.target is None:
            raise RuntimeError("journal is not ready")
        return self.target.record(journal, event, **fields)


def test_recover_into_real_journal(tmp_path, make_journal):
    original_ts = float(int(time.time()) - 30 * 86400)

    # Предусловие: боевое окно действительно заменяет ``ts`` 30-суточной давности.
    probe = make_journal(ts_window=True)
    probe.record("auth_audit", "probe", ts=original_ts, subject="p", subject_kind="user", op="probe", data={})
    (probed,) = [r for r in _records(probe) if r["event"] == "probe"]
    assert probed["ts"] != original_ts, "предусловие: окно ts работает"

    path = tmp_path / "fallback.jsonl"
    switch = _SwitchJournal()
    writer = _writer(switch, FakeLogger(), fallback_path=str(path))
    writer.log(_entry(ts=datetime.fromtimestamp(original_ts, tz=timezone.utc)))
    assert writer.deferred == 1
    assert path.is_file()

    journal = make_journal(ts_window=True)
    switch.target = journal
    started = time.time()

    assert writer.recover() == 1

    (record,) = [r for r in _records(journal) if r["event"] == "field_update"]
    assert record["data"]["ts_original"] == original_ts
    assert record["data"]["entry_id"] == "e1"
    assert record["ts"] != original_ts
    assert record["ts"] >= started - 60.0, "ts заменён временем приёма"
    assert record["subject"] == "u7"
    assert record["subject_kind"] == "user"
    assert record["op"] == "field_update"
    assert record["summary"] == "anna: field_update speed"
    assert record["reason"] == "c"
    assert record["data"]["username"] == "anna"
    assert record["data"]["resource"] == "speed"
    assert record["data"]["before"] == '{"v": 1}'
    assert record["data"]["after"] == '{"v": 2}'
    assert not path.exists()
    assert not _sibling(path, ".replaying").exists()
    assert not _sibling(path, ".bad").exists()
    assert (writer.deferred, writer.dropped) == (1, 0), "recover счётчики не меняет"
    assert writer.recover() == 0
    assert len([r for r in _records(journal) if r["event"] == "field_update"]) == 1


# ---------------------------------------------------------------------------
# 6. Непринятые при recover строки остаются в файле байт в байт
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "refusal",
    [pytest.param(RuntimeError("boom"), id="raise"), pytest.param(0, id="zero")],
)
def test_recover_keeps_rejected_lines(tmp_path, refusal):
    path = tmp_path / "fallback.jsonl"
    # Вторая строка намеренно «неканонична» (порядок ключей, пробелы) и несёт U+2028 внутри строки JSON:
    # пересборка или деление по splitlines() изменили бы её байты.
    second = ('{"fields":{"data":{"entry_id":"e2",   "note":"Ёж х"},"ts":1772719630}, "event":"field_update"}').encode(
        "utf-8"
    )
    assert " ".encode("utf-8") in second, "предусловие: в строке настоящий U+2028"
    path.write_bytes(_line("e1") + b"\n" + second + b"\n" + _line("e3") + b"\n")
    journal = FakeJournal(default=1, by_entry={"e2": refusal})
    logger = FakeLogger()
    writer = _writer(journal, logger, fallback_path=path)

    assert writer.recover() == 2

    assert path.read_bytes() == second + b"\n"
    assert not _sibling(path, ".replaying").exists()
    assert not _sibling(path, ".bad").exists()
    assert journal.entry_ids() == ["e1", "e2", "e3"], "после отказа разбор продолжается"
    assert [(name, event) for name, event, _ in journal.calls] == [("auth_audit", "field_update")] * 3
    assert journal.calls[0][2]["ts"] == 1772719629.0
    assert journal.calls[0][2]["subject"] == "u7"
    assert journal.calls[0][2]["data"]["ts_original"] == 1772719629.0
    assert journal.calls[1][2]["data"]["ts_original"] == 1772719630
    assert journal.calls[1][2]["data"]["note"] == "Ёж х"
    assert (writer.deferred, writer.dropped) == (0, 0), "recover счётчики не меняет"

    # Повторный отказ не размножает строку.
    assert writer.recover() == 0
    assert path.read_bytes() == second + b"\n"


# ---------------------------------------------------------------------------
# 7. Сначала остаток .replaying, затем <path> — одним вызовом
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("leftover", "current", "refused", "accepted", "remaining"),
    [
        pytest.param("old", "new", (), 2, None, id="card_both"),
        pytest.param("old", None, (), 1, None, id="leftover_only"),
        pytest.param("old", "new", ("old",), 1, "old", id="leftover_rejected"),
    ],
)
def test_recover_replaying_then_path(tmp_path, leftover, current, refused, accepted, remaining):
    path = tmp_path / "fallback.jsonl"
    replaying = _sibling(path, ".replaying")
    replaying.write_bytes(_line(leftover) + b"\n")
    if current is not None:
        path.write_bytes(_line(current) + b"\n")
    journal = FakeJournal(default=1, by_entry={name: 0 for name in refused})
    writer = _writer(journal, FakeLogger(), fallback_path=path)

    assert writer.recover() == accepted

    assert journal.entry_ids()[0] == "old", "остаток прошлого запуска разбирается первым"
    if current is not None:
        assert "new" in journal.entry_ids()
        assert journal.entry_ids().count("new") == 1
    assert not replaying.exists()
    if remaining is None:
        assert not path.exists()
    else:
        assert path.read_bytes() == _line(remaining) + b"\n"


# ---------------------------------------------------------------------------
# 8. Испорченная строка уходит в .bad и не мешает соседним
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(b"not json", id="card_not_json"),
        pytest.param(b'{"event": "x", "fields": {"ts": 1, "data": {"k": "\xff\xfe"}}}', id="not_utf8"),
        pytest.param(b'["LEAKMARK"]', id="not_object"),
        pytest.param(b'{"event": 7, "fields": {"ts": 1, "data": {"k": "LEAKMARK"}}}', id="event_not_str"),
        pytest.param(b'{"event": "LEAKMARK", "fields": [1]}', id="fields_not_dict"),
        pytest.param(b'{"event": "LEAKMARK", "fields": {"data": {}}}', id="ts_missing"),
        pytest.param(b'{"event": "LEAKMARK", "fields": {"ts": true, "data": {}}}', id="ts_bool"),
        pytest.param(b'{"event": "LEAKMARK", "fields": {"ts": "1", "data": {}}}', id="ts_str"),
        pytest.param(b'{"event": "LEAKMARK", "fields": {"ts": 1, "data": "x"}}', id="data_not_dict"),
        pytest.param(b'{"event": "LEAKMARK", "fields": {"ts": 1}}', id="data_missing"),
    ],
)
def test_recover_isolates_bad_line(tmp_path, bad):
    path = tmp_path / "fallback.jsonl"
    # Пустой кусок между строками пропускается и в .bad не идёт.
    path.write_bytes(_line("e1") + b"\n" + bad + b"\n\n" + _line("e3") + b"\n")
    journal = FakeJournal(default=1)
    logger = FakeLogger()
    writer = _writer(journal, logger, fallback_path=path)

    assert writer.recover() == 2

    assert _sibling(path, ".bad").read_bytes() == bad + b"\n"
    assert journal.entry_ids() == ["e1", "e3"]
    assert not path.exists()
    assert not _sibling(path, ".replaying").exists()
    assert len(logger.warnings) == 1
    assert _BAD_WORDS in logger.warnings[0]
    assert "LEAKMARK" not in logger.warnings[0]
    assert "not json" not in logger.warnings[0]
    assert (writer.deferred, writer.dropped) == (0, 0)

    # Две испорченные за один вызов — в .bad обе (дозаписью), предупреждение на вызов одно.
    path.write_bytes(bad + b"\n" + b"second bad\n")
    logger.warnings.clear()
    assert writer.recover() == 0
    assert _sibling(path, ".bad").read_bytes() == bad + b"\n" + bad + b"\n" + b"second bad\n"
    assert len(logger.warnings) == 1
    assert _BAD_WORDS in logger.warnings[0]
    assert not path.exists()


# ---------------------------------------------------------------------------
# 9. Одновременные recover: второй сразу 0, строки пишутся один раз
# ---------------------------------------------------------------------------


class _GatedJournal:
    """Первый ``record`` ждёт на ``release`` ВНУТРИ вызова; запись ``new`` отклоняется, пока не разрешена."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.released_in_time: bool | None = None
        self.accept_new = False
        self.accepted: list[str] = []
        self._guard = threading.Lock()
        self._gated = False

    def record(self, journal, event, /, **fields):
        entry_id = fields["data"]["entry_id"]
        if entry_id == "new" and not self.accept_new:
            raise RuntimeError("busy")
        with self._guard:
            gate_here = not self._gated
            self._gated = True
        if gate_here:
            self.entered.set()
            self.released_in_time = self.release.wait(4 * _DEADLINE_SEC)
        self.accepted.append(entry_id)
        return 1


def test_concurrent_recover_no_duplicates(tmp_path):
    path = tmp_path / "fallback.jsonl"
    path.write_bytes(_line("e1") + b"\n" + _line("e2") + b"\n")
    journal = _GatedJournal()
    writer = _writer(journal, FakeLogger(), fallback_path=path)

    first = _start(writer.recover)
    try:
        assert journal.entered.wait(_DEADLINE_SEC), "первый recover не дошёл до record"

        assert _finish(*_start(writer.recover), "второй recover") == 0

        # ``record`` зовётся вне файлового замка: ``log`` во время ``recover`` не ждёт.
        assert _finish(*_start(lambda: writer.log(_entry(entry_id="new"))), "log во время recover") is None
        assert writer.deferred == 1
    finally:
        journal.release.set()

    assert _finish(*first, "первый recover") == 2
    assert journal.released_in_time is True, "record ждал дольше срока — проверки шли не внутри первого recover"
    assert journal.accepted == ["e1", "e2"], "каждая строка записана ровно один раз"
    assert not _sibling(path, ".replaying").exists()
    assert [line["fields"]["data"]["entry_id"] for line in _file_lines(path)] == ["new"]

    # Замок recover отпущен: следующий вызов дописывает пришедшее во время первого.
    journal.accept_new = True
    assert _finish(*_start(writer.recover), "следующий recover") == 1
    assert journal.accepted == ["e1", "e2", "new"]
    assert not path.exists()


# ---------------------------------------------------------------------------
# 10. Секрет под повторяющимся ключом (дефект 5.3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("side", ["before_json", "after_json"])
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param('{"a": {"password": "s3cret"}, "a": 1}', '{"a": 1}', id="card"),
        pytest.param('{"o": {"a": {"password": "s3cret"}, "a": 1}}', '{"o": {"a": 1}}', id="nested_level"),
        pytest.param('[{"k": {"token": "s3cret"}, "k": 0}]', '[{"k": 0}]', id="inside_list"),
        pytest.param('{"имя":"s3cret",  "имя": "Ёж"}', '{"имя": "Ёж"}', id="no_secret_words"),
    ],
)
def test_duplicate_key_secret_stripped(make_journal, side, raw, expected):
    journal = make_journal()
    writer = _writer(journal, FakeLogger())

    writer.log(_entry(**{side: raw}))

    (record,) = _records(journal)
    assert record["data"][side.removesuffix("_json")] == expected
    assert "s3cret" not in json.dumps(record, ensure_ascii=False)
