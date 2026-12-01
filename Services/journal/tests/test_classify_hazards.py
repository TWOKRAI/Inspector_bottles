"""Края исполнителя задачи 1.8: кэш сортировщика, потоки, сбой ``assign``, пути, которые не держит приёмка.

Источники: ``tasks/1.8.md`` (FILES 7) и ``contract-v1.md`` («Дополнения поправки 86», «90»: «Горячий путь»,
«Счётчики», «Каталог»). Ожидаемые значения — литералы. Вызовы, которые могут зависнуть (потоки, ``flush``), идут в
daemon-потоке со сроком. Размер кэша читается из ``Table._cache``: снаружи потолок виден только как память.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from Services.journal import classify
from Services.journal import journal as journal_module
from Services.journal.tests import test_write_contract as write_contract
from Services.journal.tests.test_command_routes import _journal_log, _warnings
from Services.journal.tests.test_write_contract import MEMORY, _records, _run_with_deadline

build = write_contract.build  # фикстура: фабрика журналов с закрытием после теста

_CATALOG = {"a": {"title": "А"}, "a.b": {"title": "АБ"}, "c": {"title": "В"}}


def _envelope(**fields: Any) -> dict:
    base = dict.fromkeys(classify.CLASSIFY_FIELDS, "")
    base["group"] = ""
    base.update(fields)
    return base


def _journal(build, rules: list, passport: dict | None = None, **config: Any):
    return build({"mem": MEMORY}, {"j": passport or {}, "k": {}}, groups=dict(_CATALOG), classify=rules, **config)


def _groups_of(journal, name: str = "j") -> list:
    return [record["group"] for record in _records(journal, name)]


# --- кэш: потолок и длинные значения (поправка 90, «Горячий путь») -------------------------


def test_cache_capped_in_one_thread():
    table = classify.build_table(_CATALOG, [{"when": {"op": "x.*"}, "group": "a"}])
    largest = 0
    wrong = []
    for index in range(20_000):
        op = f"x.{index}" if index % 2 else f"y.{index}"
        expected = ("a", "rule") if index % 2 else ("", "none")
        if table.assign(_envelope(op=op)) != expected:
            wrong.append(op)
        largest = max(largest, len(table._cache))
    assert wrong == []
    assert largest == 4096  # дошёл до потолка и не вышел за него
    assert len(table._cache) <= 4096


def test_long_key_value_not_cached():
    table = classify.build_table(_CATALOG, [{"when": {"subject": "s" * 300}, "group": "c"}])
    assert table.assign(_envelope(subject="s" * 300)) == ("c", "rule")
    assert table.assign(_envelope(subject="t" * 257)) == ("", "none")
    assert len(table._cache) == 0  # значения длиннее 256 знаков в кэш не идут
    assert table.assign(_envelope(subject="t" * 256)) == ("", "none")
    assert len(table._cache) == 1


def test_empty_rules_build_no_key_and_hint_still_works():
    table = classify.build_table(_CATALOG, [])
    assert table.assign(_envelope(op="x", group="a.b.z")) == ("a.b", "hint")
    assert table.assign(_envelope(op="x", group="zz")) == ("", "none")
    assert len(table._cache) == 0


def test_two_threads_share_cache_without_errors():
    table = classify.build_table(_CATALOG, [{"when": {"op": "x.*"}, "group": "a"}, {"when": {"op": "y"}, "group": "c"}])
    errors: list = []
    wrong: list = []
    start = threading.Barrier(2)

    def worker(seed: int) -> None:
        try:
            start.wait(5.0)
            for index in range(20_000):
                op = (f"x.{seed}.{index}", "y", f"z.{seed}.{index}")[index % 3]
                expected = ("a", "c", "")[index % 3]
                if table.assign(_envelope(op=op))[0] != expected:
                    wrong.append(op)
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(seed,), daemon=True) for seed in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60.0)
    assert [thread.is_alive() for thread in threads] == [False, False]
    assert errors == []
    assert wrong == []
    assert len(table._cache) <= 4097  # в двух потоках — без исключений; ровно 4096 обещано одному потоку


# --- сбой сортировщика -----------------------------------------------------------------------


def test_assign_failure_keeps_record(build, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    journal = _journal(build, [{"when": {"op": "x.*"}, "group": "a"}])

    def boom(self, envelope):
        raise RuntimeError("секрет")

    monkeypatch.setattr(classify.Table, "assign", boom)
    assert journal.record("j", "tick", op="x.y", group="c") == 1
    assert journal.record("j", "tick", op="x.y") == 2
    assert journal.record("k", "tick", op="x.y") == 1

    assert _groups_of(journal) == ["", ""]
    assert _groups_of(journal, "k") == [""]
    stats = journal.stats()
    assert stats["classify_failed"] == 3
    assert (stats["journals"]["j"]["unclassified"], stats["journals"]["k"]["unclassified"]) == (0, 0)
    assert (stats["bad_field_values"], stats["group_hint_undeclared"]) == (0, 0)
    lines = [line for line in _warnings(caplog) if "classify_failed" in line]
    assert len(lines) == 2, lines  # по строке на журнал за жизнь журнала
    assert all("RuntimeError" in line for line in lines), lines
    assert "секрет" not in _journal_log(caplog)


def test_log_handler_writing_back_gets_one_line(build, caplog, monkeypatch):
    """Обработчик строки classify_failed пишет в тот же журнал: флаг — до строки, строка — вне замка (ревью 1.8)."""
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    journal = _journal(build, [{"when": {"op": "x.*"}, "group": "a"}])

    def boom(self, envelope):
        raise RuntimeError("сбой")

    monkeypatch.setattr(classify.Table, "assign", boom)
    nested: list = []
    stuck: list = []

    class WriteBack(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            return None

        def handle(self, record: logging.LogRecord) -> bool:
            # Без замка обработчика: строка из вложенного потока не ждёт этот обработчик (иначе «не вернулся»
            # был бы и у второй строки, а не только у строки под _stats_lock).
            if "classify_failed" not in record.getMessage() or nested:
                return True
            nested.append(None)  # до вызова: вторая строка (если будет) назад не пишет
            # Вызов — в daemon-потоке со сроком: строка под замком дала бы взаимную блокировку навсегда,
            # а с join(срок) обработчик выходит, замок отпускается, прогон не виснет.
            box: dict = {}
            helper = threading.Thread(
                target=lambda: box.setdefault("seq", journal.record("j", "nested", op="x.z")), daemon=True
            )
            helper.start()
            helper.join(2.0)
            if helper.is_alive():
                stuck.append("nested record() не вернулся за 2 с")
            nested[0] = box.get("seq")
            return True

    handler = WriteBack(logging.WARNING)
    logger = logging.getLogger("Services.journal")
    logger.addHandler(handler)
    try:
        outer = _run_with_deadline(lambda: journal.record("j", "outer", op="x.y"), 5.0)
    finally:
        logger.removeHandler(handler)

    assert stuck == []  # строка лога — вне _stats_lock
    assert (outer, nested) == (2, [1])  # вложенная запись принята раньше внешней
    assert [(record["event"], record["group"]) for record in _records(journal, "j")] == [("nested", ""), ("outer", "")]
    assert len([line for line in _warnings(caplog) if "classify_failed" in line]) == 1
    assert journal.stats()["classify_failed"] == 2


def test_raising_log_line_keeps_record(build, caplog, monkeypatch):
    """Сортировщик бросает и фильтр лога бросает на его строке: запись всё равно пишется (поправка 86)."""
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    journal = _journal(build, [{"when": {"op": "x.*"}, "group": "a"}])

    def boom(self, envelope):
        raise RuntimeError("сбой")

    monkeypatch.setattr(classify.Table, "assign", boom)

    class Raising(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            if "classify_failed" in record.getMessage():
                raise ValueError("фильтр")
            return True

    class Quiet(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            return None

    handler = Quiet(logging.WARNING)
    handler.addFilter(Raising())
    logger = logging.getLogger("Services.journal")
    logger.addHandler(handler)
    try:
        seq = _run_with_deadline(lambda: journal.record("j", "tick", op="x.y"), 5.0)
    finally:
        logger.removeHandler(handler)

    assert seq == 1
    stats = journal.stats()
    assert (stats["classify_failed"], stats["bad_records"]) == (1, 0)
    assert _groups_of(journal) == [""]


# --- пути, которых не держит приёмка ---------------------------------------------------------


def test_queued_journal_gets_group(build):
    journal = _journal(build, [{"when": {"op": "x.*"}, "group": "a.b"}], passport={"delivery": "queued"})
    assert journal.record("j", "tick", op="x.y") == 1
    assert journal.record("j", "tick", op="z", group="c.q") == 2
    _run_with_deadline(lambda: journal.flush(timeout=4.0))
    assert _groups_of(journal) == ["a.b", "c"]


def test_append_dict_path(build):
    journal = _journal(build, [{"when": {"op": "x.*"}, "group": "a.b"}])
    assert journal.append({"journal": "j", "op": "x.y", "group": "c"}) is True
    assert journal.append({"kind": "j", "group": "c"}) is True
    assert journal.append({"kind": "j", "group": 5}) is True
    assert _groups_of(journal) == ["a.b", "c", ""]
    assert [record["data"] for record in _records(journal, "j")] == [{}, {}, {}]
    assert journal.stats()["bad_field_values"] == 1


def test_node_and_level_conditions(build):
    journal = _journal(build, [{"when": {"node": "line1", "level": "warning"}, "group": "c"}], node="line1")
    journal.record("j", "tick", level="warning")
    journal.record("j", "tick", level="info")
    other = _journal(build, [{"when": {"node": "line1"}, "group": "c"}], node="line2")
    other.record("j", "tick", level="warning")
    assert _groups_of(journal) == ["c", ""]
    assert _groups_of(other) == [""]


def test_bad_field_empty_list_and_dot_star(build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    rules = [
        {"when": {"group": "a"}, "group": "a"},  # bad_field
        {"when": {"op": []}, "group": "a"},  # bad_value
        {"when": {"op": ".*"}, "group": "a"},  # bad_value
        {"when": {"op": ["*"]}, "group": "a"},  # bad_value
        {"when": {"op": [".*"]}, "group": "a"},  # bad_value
        {"when": {"op": ["x", 5]}, "group": "a"},  # bad_value
        {"when": {"op": "x"}, "group": "c", "note": 1},  # bad_when: лишний ключ правила
        {"when": {"op": "x"}, "group": 7},  # bad_group_id
        {"when": {"op": ["config.*", "y"]}, "group": "c"},  # годное: .* в элементе списка действует
    ]
    journal = _journal(build, rules)
    assert journal.stats()["group_rule_bad"] == 8
    lines = _warnings(caplog)
    codes = ("bad_field", "bad_value", "bad_when", "bad_group_id")
    assert {code: sum(code in line for line in lines) for code in codes} == {
        "bad_field": 1,
        "bad_value": 5,
        "bad_when": 1,
        "bad_group_id": 1,
    }, lines
    for op in ("config", "config.reload", "configX", "y", "x"):
        journal.record("j", "tick", op=op)
    assert _groups_of(journal) == ["c", "c", "", "c", ""]
    assert journal.journals()["classify"] == [{"when": {"op": ["config.*", "y"]}, "group": "c"}]


def test_rule_match_counts_no_hint_counters(build):
    journal = _journal(build, [{"when": {"op": "p"}, "group": "a"}])
    journal.record("j", "tick", op="p", group="zz.y")  # годная форма, не объявлена
    journal.record("j", "tick", op="p", group="a..b")  # негодная форма
    assert _groups_of(journal) == ["a", "a"]
    stats = journal.stats()
    assert (stats["group_hint_undeclared"], stats["bad_field_values"], stats["journals"]["j"]["unclassified"]) == (
        0,
        0,
        0,
    )


def test_journals_head_keeps_groups_when_catalogue_fails(build, monkeypatch):
    journal = _journal(build, [{"when": {"op": "p"}, "group": "a"}], commands={"unknown": "u"})

    def broken(storage):
        raise RuntimeError("каталог")

    monkeypatch.setattr(journal_module, "_storage_caps", broken)
    catalogue = journal.journals()
    assert catalogue["journals"] == {}
    assert catalogue["groups"] == {
        "a": {"title": "А", "title_i18n": {}},
        "a.b": {"title": "АБ", "title_i18n": {}},
        "c": {"title": "В", "title_i18n": {}},
    }
    assert catalogue["classify"] == [{"when": {"op": "p"}, "group": "a"}]
    assert catalogue["commands"] == {"default": "", "routes": {}, "unknown": "u"}


def test_writer_data_group_stays_in_data(build):
    journal = _journal(build, [])
    journal.record("j", "tick", data={"group": "x"})
    journal.record("j", "tick", data={"group": "x"}, group="c")
    records = _records(journal, "j")
    assert [(record["group"], record["data"]) for record in records] == [("", {"group": "x"}), ("c", {"group": "x"})]
