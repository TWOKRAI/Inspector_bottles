"""Приёмочные тесты задачи 1.1d (слепой RED): схема конверта ``EnvelopeV1``, шкала важности, ``node``.

Источники ожиданий: ``plans/2026-11-27_journal-unified-service/tasks/1.1d.md`` и ``contract-v1.md``
(«Константы», «Разбор входа», «Схема конверта и шкала важности», «Конверт: node», «Дополнения
поправки 19»; расхождение решает поправка 19). ``journal.py``, ``wiring.py``, ``memory_storage.py``,
``command_events.py`` автор тестов не читал. Новые имена из ``interfaces.py`` берутся внутри тестов.
Ожидаемые значения — литералы. Журнал собирается только фабрикой ``make_journal_sink``.
Всё, что может зависнуть, идёт в daemon-потоке с дедлайном.
"""

from __future__ import annotations

import json
import logging
import threading

import pytest

from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

MEMORY = {"factory": "Services.journal.memory_storage:make", "config": {}}

# 28 полей конверта: имя → умолчание; порядок строк — порядок схемы (поправка 19).
EXPECTED_ENVELOPE: dict[str, object] = {
    "v": 0,
    "journal": "",
    "ts": 0.0,
    "process": "",
    "source": "",
    "boot": "",
    "seq": 0,
    "event": "",
    "level": "",
    "level_no": 0,
    "repeats": 1,
    "node": "",
    "summary": "",
    "origin": "",
    "author": "",
    "author_check": "",
    "author_verified": False,
    "subject": "",
    "subject_kind": "",
    "op": "",
    "job_id": "",
    "ref_seq": 0,
    "outcome": "",
    "reason_code": "",
    "reason": "",
    "dur_ms": 0.0,
    "data": {},
    "group": "",
}
EXPECTED_ORDER = list(EXPECTED_ENVELOPE)

EXPECTED_TYPES = {
    "v": "int",
    "journal": "str",
    "ts": "float",
    "process": "str",
    "source": "str",
    "boot": "str",
    "seq": "int",
    "event": "str",
    "level": "str",
    "level_no": "int",
    "repeats": "int",
    "node": "str",
    "summary": "str",
    "origin": "str",
    "author": "str",
    "author_check": "str",
    "author_verified": "bool",
    "subject": "str",
    "subject_kind": "str",
    "op": "str",
    "job_id": "str",
    "ref_seq": "int",
    "outcome": "str",
    "reason_code": "str",
    "reason": "str",
    "dur_ms": "float",
    "data": "dict",
    "group": "str",
}


class _Boom(Exception):
    """Отказ ``str()``: не ``TypeError`` и не ``ValueError`` — узкая ловля его пропустит."""


class _NoStr:
    """Значение или ключ, чей ``str()`` бросает."""

    def __str__(self) -> str:
        raise _Boom("щуп: str() бросает")


def _run_with_deadline(fn, timeout: float = 10.0):
    """Позвать ``fn`` в daemon-потоке; зависание — падение теста, исключение — наружу."""
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


@pytest.fixture
def build():
    """Фабрика журналов с уборкой; ``**extra`` — прочие ключи конфига стока."""
    made: list = []

    def _build(*names: str, **extra):
        config = {
            "default_storage": "mem",
            "storages": {"mem": MEMORY},
            "journals": {name: {} for name in names or ("j",)},
            **extra,
        }
        journal = _run_with_deadline(lambda: make_journal_sink(config))
        made.append(journal)
        return journal

    yield _build
    for journal in made:
        _run_with_deadline(journal.close)
    reset_current_journal()


def _append(journal, record: dict) -> bool:
    return _run_with_deadline(lambda: journal.append(record))


def _records(journal, name: str = "j") -> list[dict]:
    page = _run_with_deadline(lambda: journal.read({"journal": name, "limit": 1000}))
    assert page["error"] is None, page["error"]
    return page["records"]


def _counter(journal, key: str) -> int:
    return _run_with_deadline(journal.stats)[key]


def _envelope_schema():
    from Services.journal import interfaces

    schema = getattr(interfaces, "EnvelopeV1", None)
    assert schema is not None, "в interfaces.py нет EnvelopeV1"
    return schema


# --- одна схема конверта ----------------------------------------------------------


def test_envelope_fields_derived_from_schema(build):
    from Services.journal.interfaces import ENVELOPE_V1_FIELDS

    assert ENVELOPE_V1_FIELDS == EXPECTED_ENVELOPE
    assert len(ENVELOPE_V1_FIELDS) == 28
    assert {k: type(v) for k, v in ENVELOPE_V1_FIELDS.items()} == {k: type(v) for k, v in EXPECTED_ENVELOPE.items()}

    from multiprocess_framework.modules.data_schema_module import SchemaBase

    schema = _envelope_schema()
    assert issubclass(schema, SchemaBase)
    assert list(schema.model_fields) == EXPECTED_ORDER
    assert list(ENVELOPE_V1_FIELDS) == EXPECTED_ORDER
    defaults = {name: field.get_default(call_default_factory=True) for name, field in schema.model_fields.items()}
    assert defaults == EXPECTED_ENVELOPE

    # запись на чтении несёт все поля схемы; изменяемое умолчание у каждой записи своё
    journal = build()
    assert _append(journal, {"kind": "j", "extra_key": 1}) is True
    assert _append(journal, {"kind": "j"}) is True
    first, second = _records(journal)
    assert set(first) == set(EXPECTED_ORDER) | {"pos", "cursor"}
    assert (first["data"], second["data"]) == ({"extra_key": 1}, {})
    assert ENVELOPE_V1_FIELDS["data"] == {}


def test_every_envelope_field_has_title_and_order():
    schema = _envelope_schema()
    meta = schema.get_all_fields_meta()
    assert sorted(meta) == sorted(EXPECTED_ORDER)  # FieldMeta есть у каждого из 28 полей

    untitled = [n for n, m in meta.items() if not (isinstance(m.description, str) and m.description.strip())]
    assert untitled == []

    orders = {name: meta[name].ui_order for name in EXPECTED_ORDER}
    assert [n for n, order in orders.items() if type(order) is not int] == []
    assert len(set(orders.values())) == 28
    assert sorted(orders, key=orders.__getitem__) == EXPECTED_ORDER


def test_journals_exposes_envelope_titles(build):
    journal = build()
    envelope = _run_with_deadline(journal.journals).get("envelope")
    assert envelope is not None, "в journals() нет ключа envelope"
    assert type(envelope) is list
    assert [item["field"] for item in envelope] == EXPECTED_ORDER  # по элементу на поле; без pos и cursor
    assert [sorted(item) for item in envelope] == [["field", "order", "title", "type"]] * 28
    assert {item["field"]: item["type"] for item in envelope} == EXPECTED_TYPES
    assert [item for item in envelope if not (type(item["title"]) is str and item["title"].strip())] == []

    orders = [item["order"] for item in envelope]
    assert [o for o in orders if type(o) is not int] == []
    assert orders == sorted(set(orders))  # уникальные, по возрастанию
    json.dumps(envelope)  # Dict at Boundary: каталог уходит командой

    # заголовки и порядок — из FieldMeta схемы, не из второго списка
    meta = _envelope_schema().get_all_fields_meta()
    assert {i["field"]: (i["title"], i["order"]) for i in envelope} == {
        name: (meta[name].description, meta[name].ui_order) for name in EXPECTED_ORDER
    }


# --- шкала важности ---------------------------------------------------------------


def test_level_no_derived_from_level(build):
    cases = {
        # метка: (ключи писателя в этом порядке, ожидаемый level_no)
        "debug": ({"level": "DEBUG"}, 5),
        "info": ({"level": "INFO"}, 9),
        "warning": ({"level": "WARNING"}, 13),
        "error": ({"level": "ERROR"}, 17),
        "critical": ({"level": "CRITICAL"}, 21),
        "lower_case": ({"level": "warning"}, 13),
        "explicit_wins": ({"level": "ERROR", "level_no": 5}, 5),
        "explicit_before_level": ({"level_no": 5, "level": "ERROR"}, 5),
        "none_before_level": ({"level_no": None, "level": "ERROR"}, 17),
        "none_after_level": ({"level": "ERROR", "level_no": None}, 17),
        "unknown_name": ({"level": "LOUD"}, 0),
        "alias_warn": ({"level": "WARN"}, 0),
        "alias_fatal": ({"level": "FATAL"}, 0),
        "no_level": ({}, 0),
        "level_none": ({"level": None}, 0),
        "level_empty": ({"level": ""}, 0),
    }
    journal = build()
    for label, (keys, _) in cases.items():
        assert _append(journal, {"kind": "j", **keys, "summary": label}) is True, label

    got = {r["summary"]: r["level_no"] for r in _records(journal)}
    assert got == {label: expected for label, (_, expected) in cases.items()}

    # то же на двух других путях записи
    assert _run_with_deadline(lambda: journal.record("j", "e", level="WARNING", summary="via_record")) > 0
    assert _run_with_deadline(lambda: journal.append_records([{"kind": "j", "level": "ERROR"}])) == 1
    assert [r["level_no"] for r in _records(journal)][-2:] == [13, 17]
    assert _counter(journal, "bad_field_values") == 0  # отсутствие и незнакомое имя — не негодное значение


def test_level_no_out_of_scale_derived_from_level(build):
    cases = {
        # метка: (level_no писателя, level, ожидаемый level_no, прирост bad_field_values)
        "99": (99, "ERROR", 17, 1),
        "True": (True, "ERROR", 17, 1),
        "False": (False, "ERROR", 17, 1),
        "-1": (-1, "ERROR", 17, 1),
        "25": (25, "ERROR", 17, 1),
        "10**5000": (10**5000, "ERROR", 17, 1),
        "float 5.0": (5.0, "ERROR", 17, 1),
        "str 5": ("5", "ERROR", 17, 1),
        "99 unknown level": (99, "LOUD", 0, 1),
        "99 no level": (99, None, 0, 1),
        "0 is kept": (0, "ERROR", 0, 0),
        "24 is kept": (24, "ERROR", 24, 0),
        "24 no level": (24, None, 24, 0),
    }
    names = [f"c{i}" for i in range(len(cases))]
    journal = build(*names)
    got: dict = {}
    for name, (label, (level_no, level, _, _)) in zip(names, cases.items(), strict=True):
        before = _counter(journal, "bad_field_values")
        assert _append(journal, {"kind": name, "level": level, "level_no": level_no}) is True, label
        (stored,) = _records(journal, name)
        value = stored["level_no"]
        # огромное целое нельзя печатать в сообщении падения (предел str() для int)
        shown = value if type(value) is int and -1000 < value < 1000 else f"<{type(value).__name__} не из шкалы>"
        got[label] = (shown, _counter(journal, "bad_field_values") - before, stored["data"])

    assert got == {label: (expected, bad, {}) for label, (_, _, expected, bad) in cases.items()}


# --- repeats и node ----------------------------------------------------------------


def test_repeats_default_one_node_from_sink_config(build, caplog):
    journal = build(node="line-3")
    assert _run_with_deadline(lambda: journal.record("j", "plain")) > 0
    assert _append(journal, {"kind": "j", "node": "x", "repeats": 7}) is True
    assert _run_with_deadline(lambda: journal.record("j", "e", node="x", repeats=7)) > 0
    assert _run_with_deadline(lambda: journal.append_records([{"kind": "j", "node": "x", "repeats": 7}])) == 1
    # молча: негодный тип у писателя тоже не считается
    assert _append(journal, {"kind": "j", "node": None, "repeats": "many"}) is True

    got = [(r.get("node"), r.get("repeats"), r["data"]) for r in _records(journal)]
    assert got == [("line-3", 1, {})] * 5
    assert (_counter(journal, "bad_field_values"), _counter(journal, "data_normalized")) == (0, 0)

    from Services.journal.interfaces import JournalSinkConfig

    assert JournalSinkConfig().node == ""
    unnamed = build()
    assert _append(unnamed, {"kind": "j", "node": "x"}) is True
    assert [(r["node"], r["repeats"], r["data"]) for r in _records(unnamed)] == [("", 1, {})]

    # пустой `node:` в YAML и прочие не-строки: "", строка лога без значения, сборка не бросает
    for bad in (None, 987654321, ["SECRET-NODE-VALUE"]):
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="Services.journal"):
            broken = build(node=bad)
        assert any("node" in r.getMessage() for r in caplog.records), type(bad).__name__
        assert "987654321" not in caplog.text
        assert "SECRET-NODE-VALUE" not in caplog.text
        assert _append(broken, {"kind": "j"}) is True
        assert [r["node"] for r in _records(broken)] == [""], type(bad).__name__


# --- негодные значения не роняют запись --------------------------------------------


def test_field_str_raising_never_drops_record(build):
    expected_defaults = {
        "subject": "",
        "source": "proc_a",  # умолчание source — process
        "event": "",
        "level": "",
        "summary": "",
        "origin": "",
        "author": "",
        "subject_kind": "",
        "op": "",
        "job_id": "",
        "outcome": "",
        "reason_code": "",
        "reason": "",
    }
    names = list(expected_defaults)
    journal = build(*names, "positional", "batch")
    _run_with_deadline(lambda: journal.bind_process("proc_a"))

    got: dict = {}
    for field in names:
        before = _counter(journal, "data_normalized")
        accepted = _append(journal, {"kind": field, field: _NoStr()})
        stored = [(r[field], r["data"], r["level_no"]) for r in _records(journal, field)]
        got[field] = (accepted, stored, _counter(journal, "data_normalized") - before)
    assert got == {field: (True, [(default, {}, 0)], 1) for field, default in expected_defaults.items()}

    # позиционный event у record
    before = _counter(journal, "data_normalized")
    assert _run_with_deadline(lambda: journal.record("positional", _NoStr())) == 1
    assert [(r["event"], r["data"]) for r in _records(journal, "positional")] == [("", {})]
    assert _counter(journal, "data_normalized") - before == 1

    # в пачке негодное поле не роняет ни свою запись, ни соседнюю
    batch = [{"kind": "batch", "subject": _NoStr()}, {"kind": "batch", "subject": "ok"}]
    assert _run_with_deadline(lambda: journal.append_records(batch)) == 2
    assert [r["subject"] for r in _records(journal, "batch")] == ["", "ok"]
    assert (_counter(journal, "bad_records"), _counter(journal, "bad_field_values")) == (0, 0)
    assert _run_with_deadline(lambda: journal.dropped) == 0


def test_key_str_raising_never_drops_record(build):
    key = _NoStr()
    cases = {
        # метка: (запись писателя без kind, ожидаемый data, прирост data_normalized)
        "top_only": ({key: 1}, {"None": 1}, 1),
        "top_then_data": ({key: 1, "data": {key: 2}}, {"None": 2, "extra.None": 1}, 2),
        "data_then_top": ({"data": {key: 2}, key: 1}, {"None": 2, "extra.None": 1}, 2),
    }
    journal = build(*cases, "batch")
    got: dict = {}
    for name, (record, _, _) in cases.items():
        before = _counter(journal, "data_normalized")
        accepted = _append(journal, {"kind": name, **record})
        stored = [r["data"] for r in _records(journal, name)]
        got[name] = (accepted, stored, _counter(journal, "data_normalized") - before)
    assert got == {name: (True, [data], grown) for name, (_, data, grown) in cases.items()}

    batch = [{"kind": "batch", key: 1}, {"kind": "batch", "summary": "ok"}]
    assert _run_with_deadline(lambda: journal.append_records(batch)) == 2
    assert [(r["data"], r["summary"]) for r in _records(journal, "batch")] == [({"None": 1}, ""), ({}, "ok")]
    assert _counter(journal, "bad_records") == 0


# --- сторож: зелёный уже сегодня --------------------------------------------------


def test_bad_value_never_drops_record(build):
    """Негодное значение запись не роняет: схема конверта — описание, а не фильтр."""
    journal = build()
    assert _append(journal, {"kind": "j", "subject": object(), "ref_seq": "x"}) is True
    (stored,) = _records(journal)
    assert stored["subject"].startswith("<object object")
    assert stored["ref_seq"] == 0
    assert _counter(journal, "bad_field_values") == 1
