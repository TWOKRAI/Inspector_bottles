"""Приёмка задачи 1.8 (слепой RED): поле ``group``, каталог и правила в конфиге, сортировщик в журнале.

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.8.md`` (DESIGN, REDS) и ``contract-v1.md``
(«Дополнения поправки 86», «89», «90»; поздняя заменяет). Написано до реализации; ``classify.py``
автор тестов не видел и не импортирует. Журнал собирает ``make_journal_sink``, хранилище — настоящее в
памяти. Ожидаемые значения — литералы. Наблюдается только то, что видно снаружи: записи из
``journal.read``, ``stats()``, ``journals()``, запрос проверяющему, лог.

Поле читается через ``.get("group")``: пока поля нет, падает ассерт с видимым значением, а не ``KeyError``.
"""

from __future__ import annotations

import logging
from typing import Any

from Services.journal.tests import test_write_contract as write_contract
from Services.journal.tests.test_command_routes import _journal_log, _warnings
from Services.journal.tests.test_write_contract import MEMORY, FakeVerifier, _batch, _records, _verifier_spec

build = write_contract.build  # фикстура: фабрика журналов с закрытием после теста


def _catalog() -> dict:
    return {"a": {"title": "Группа А"}, "a.b": {"title": "Группа АБ"}, "c": {"title": "Группа В"}}


def _journal(build, *, classify: Any = None, groups: Any = None, passport: dict | None = None, **config):
    """Журнал ``j`` в памяти; ``groups`` не задан — каталог ``a``, ``a.b``, ``c``."""
    return build(
        {"mem": MEMORY},
        {"j": passport or {}},
        groups=_catalog() if groups is None else groups,
        classify=[] if classify is None else classify,
        **config,
    )


def _rule(group: str, **when: Any) -> dict:
    return {"when": when, "group": group}


def _put(journal, event: str = "tick", **fields: Any) -> int:
    seq = journal.record("j", event, **fields)
    assert seq > 0, f"запись не принята: {fields}"
    return seq


def _groups_of(journal) -> list:
    return [record.get("group") for record in _records(journal, "j")]


def _data_of(journal) -> list:
    return [record["data"] for record in _records(journal, "j")]


def _unclassified(journal) -> Any:
    return journal.stats()["journals"]["j"].get("unclassified")


# --- 1 --------------------------------------------------------------------------


def test_rule_beats_writer_hint(build):
    journal = _journal(build, classify=[_rule("a.b", op="x.*")])

    _put(journal, op="x.y", group="c")
    _put(journal, op="z", group="c")
    _put(journal, op="z")

    assert _groups_of(journal) == ["a.b", "c", ""]
    assert _data_of(journal) == [{}, {}, {}]  # подсказка писателя в data не уходит
    assert _unclassified(journal) == 1


# --- 2 --------------------------------------------------------------------------


def test_undeclared_hint_shortened(build):
    journal = _journal(build)

    def counted() -> tuple:
        stats = journal.stats()
        return (stats.get("group_hint_undeclared"), stats.get("bad_field_values"), _unclassified(journal))

    def last() -> Any:
        return _groups_of(journal)[-1]

    # счётчики: (group_hint_undeclared, bad_field_values, unclassified)
    _put(journal, group="a.b.q.r")
    assert last() == "a.b"
    assert counted() == (0, 0, 0)

    _put(journal, group="zz.y")
    assert last() == ""
    assert counted() == (1, 0, 1)

    _put(journal, group=5)
    assert last() == ""
    assert counted() == (1, 1, 2)

    _put(journal, group="a..b")
    assert last() == ""
    assert counted() == (1, 2, 3)

    # нет ключа, None, "" — подсказки нет, счётчиков подсказки нет (поправка 90, «Счётчики»)
    for no_hint in ({}, {"group": None}, {"group": ""}):
        _put(journal, **no_hint)
        assert last() == "", no_hint
    assert counted() == (1, 2, 6)

    # объявленная — как есть; предок берётся по границе сегмента, а не по приставке строки
    _put(journal, group="a.b")
    assert last() == "a.b"
    _put(journal, group="a.bx")
    assert last() == "a"
    assert counted() == (1, 2, 6)

    assert _data_of(journal) == [{}] * 9


# --- 3 --------------------------------------------------------------------------


def test_first_matching_rule_wins(build):
    journal = _journal(
        build,
        classify=[
            _rule("a", op="p", outcome="ok"),
            _rule("c", op="p"),
            _rule("a.b", op=["m", "n"]),
        ],
    )

    _put(journal, op="p", outcome="ok")
    _put(journal, op="p", outcome="fail")
    _put(journal, op="p", outcome="ok")  # повтор после чужого итога: ответ не перепутан
    _put(journal, op="n")
    _put(journal, op="m")
    _put(journal, op="o", outcome="ok")  # не все условия первого правила — не подходит

    assert _groups_of(journal) == ["a", "c", "a", "a.b", "a.b", ""]


# --- 4 --------------------------------------------------------------------------


def test_dot_star_on_dot_boundary(build):
    journal = _journal(build, classify=[_rule("a", op="config.*")])

    for op in ("config", "config.reload", "config.reload.all", "configX", "xconfig.reload"):
        _put(journal, op=op)

    assert _groups_of(journal) == ["a", "a", "a", "", ""]


# --- 5 --------------------------------------------------------------------------


def test_bad_rules_dropped_one_by_one(build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    groups = {
        **_catalog(),
        "a b": {"title": "секрет"},  # bad_group_id
        "d": {"title": 3, "title_i18n": {"ru": "секрет"}},  # bad_title
    }
    rules = [
        _rule("a", data="секрет"),  # bad_field
        _rule("a", source="секрет", op=5),  # bad_value
        _rule("a", source="секрет", op="*"),  # bad_value
        _rule("zz", op="секрет"),  # undeclared_group
        {"when": {}, "group": "a"},  # bad_when
        _rule("c", op="good"),  # годное
    ]

    journal = _journal(build, groups=groups, classify=rules)

    stats = journal.stats()
    assert stats.get("group_rule_bad") == 7
    assert stats.get("group_unknown_keys") == 0
    lines = _warnings(caplog)
    assert len(lines) == 7, lines
    codes = ("bad_group_id", "bad_title", "bad_field", "bad_value", "undeclared_group", "bad_when")
    assert {code: sum(code in line for line in lines) for code in codes} == {
        "bad_group_id": 1,
        "bad_title": 1,
        "bad_field": 1,
        "bad_value": 2,
        "undeclared_group": 1,
        "bad_when": 1,
    }, lines
    assert "секрет" not in _journal_log(caplog)

    catalogue = journal.journals()
    assert sorted(catalogue["groups"]) == ["a", "a.b", "c"]
    assert catalogue["classify"] == [{"when": {"op": "good"}, "group": "c"}]
    _put(journal, op="good")
    _put(journal, op="other")  # принятое {"when": {}} забрало бы и эту запись
    assert _groups_of(journal) == ["c", ""]
    assert len(_warnings(caplog)) == 7  # брак говорится при сборке, а не на каждой записи


# --- 6 --------------------------------------------------------------------------


def test_ascii_ids_any_depth(build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    deep = "a.b.c.d.e.f.g.h.i.j"
    longest = "a" * 128
    good = [deep, longest, "device.robot_1.motion", "0"]
    bad = [
        "устройство.робот",
        "Commands",
        "ａ.ｂ",  # полноширинные латинские
        "a\n",
        "a" * 129,
        "a..b",
        ".a",
        "a.",
        "a b",
        "a-b",
    ]

    journal = _journal(build, groups={gid: {"title": "t"} for gid in good + bad})

    assert sorted(journal.journals().get("groups", {})) == sorted(good)
    assert journal.stats().get("group_rule_bad") == 10
    lines = _warnings(caplog)
    assert len(lines) == 10, lines
    assert all("bad_group_id" in line for line in lines), lines

    # та же форма у подсказки писателя; негодная не укорачивается до объявленного предка
    _put(journal, group=deep)
    _put(journal, group=longest)
    _put(journal, group="a\n")
    _put(journal, group="a" * 129)
    _put(journal, group=deep + "." + "x" * 120)
    assert _groups_of(journal) == [deep, longest, "", "", ""]
    assert journal.stats()["bad_field_values"] == 3
    assert journal.stats().get("group_hint_undeclared") == 0


# --- 7 --------------------------------------------------------------------------


def test_journals_catalogue_rules_unknown(build, caplog):
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    rules = [_rule("a", op="p"), {"when": {"op": ["m", "n"], "source": "s"}, "group": "c"}]
    journal = _journal(
        build,
        groups={
            "a": {"title": "А", "title_i18n": {"en": "A"}, "note": "лишнее"},
            "a.b": {"title": "АБ", "title_i18n": 5},
            "c": {"title": "В"},
        },
        classify=rules,
        commands={"default": "d", "unknown": "u"},
    )
    expected_groups = {
        "a": {"title": "А", "title_i18n": {"en": "A"}},
        "a.b": {"title": "АБ", "title_i18n": {}},
        "c": {"title": "В", "title_i18n": {}},
    }
    expected_classify = [
        {"when": {"op": "p"}, "group": "a"},
        {"when": {"op": ["m", "n"], "source": "s"}, "group": "c"},
    ]

    catalogue = journal.journals()
    assert catalogue.get("groups") == expected_groups
    assert catalogue.get("classify") == expected_classify
    assert catalogue["commands"] == {"default": "d", "routes": {}, "unknown": "u"}
    assert journal.stats().get("group_unknown_keys") == 1
    assert journal.stats().get("group_rule_bad") == 1
    assert sum("bad_title_i18n" in line for line in _warnings(caplog)) == 1, _warnings(caplog)

    # свежие обычные копии на каждый вызов: правка ответа не меняет ни каталог, ни сортировку (поправка 90)
    assert type(catalogue["groups"]) is dict
    assert type(catalogue["classify"]) is list
    catalogue["groups"]["a"]["title"] = "подмена"
    catalogue["groups"]["a"]["title_i18n"]["en"] = "подмена"
    del catalogue["groups"]["c"]
    catalogue["classify"][1]["when"]["op"].append("zzz")
    catalogue["classify"][0]["group"] = "c"
    catalogue["classify"].append({"when": {"op": "q"}, "group": "a"})
    again = journal.journals()
    assert again["groups"] == expected_groups
    assert again["classify"] == expected_classify
    _put(journal, op="p")
    _put(journal, op="zzz", source="s")
    assert _groups_of(journal) == ["a", ""]

    # title_i18n с ключом или значением не str — отбрасывается один; негодное правило не сдвигает порядок
    partial = _journal(
        build,
        groups={"a": {"title": "t", "title_i18n": {"en": 5}}, "c": {"title": "t", "title_i18n": {5: "x"}}},
        classify=[_rule("c", op="2"), _rule("a", data="x"), _rule("a", op="1")],
    )
    assert partial.journals()["groups"] == {
        "a": {"title": "t", "title_i18n": {}},
        "c": {"title": "t", "title_i18n": {}},
    }
    assert partial.journals()["classify"] == [
        {"when": {"op": "2"}, "group": "c"},
        {"when": {"op": "1"}, "group": "a"},
    ]
    assert partial.stats()["group_rule_bad"] == 3

    # негодный тип самих секций: фабрика заменяет пустыми, пишет типы, счётчика нет
    caplog.clear()
    broken = build({"mem": MEMORY}, {"j": {}}, groups=None, classify="x")
    assert broken.record("j", "tick") == 1
    assert broken.journals()["groups"] == {}
    assert broken.journals()["classify"] == []
    lines = _warnings(caplog)
    assert len(lines) == 2, lines
    assert any("NoneType" in line for line in lines), lines
    assert any("str" in line for line in lines), lines
    assert broken.stats()["group_rule_bad"] == 0
    assert _groups_of(broken) == [""]


# --- 8 --------------------------------------------------------------------------


def test_verify_sees_hint_not_result(build):
    verifier = FakeVerifier(lambda request: {"check": "ok"})
    journal = _journal(
        build,
        classify=[_rule("a.b", op="x.*")],
        author_verifier=_verifier_spec("groups-verify", verifier),
    )

    _put(journal, op="x.y", group="c")
    _put(journal, op="x.y")
    _put(journal, op="x.y", group="a.b.q")  # до укорочения: проверяющий видит слово писателя

    assert [request.get("group") for request in verifier.requests] == ["c", "", "a.b.q"]
    assert set(verifier.requests[0]) == {
        "credential",
        "author",
        "origin",
        "journal",
        "event",
        "op",
        "subject",
        "ts",
        "group",
    }
    assert _groups_of(journal) == ["a.b", "a.b", "a.b"]


# --- 9 --------------------------------------------------------------------------


def test_series_split_by_group(build):
    journal = _journal(
        build,
        passport={"collapse_events": ["refuse"]},
        classify=[_rule("a", subject_kind="p"), _rule("c", subject_kind="q")],
    )

    def refuse(kind: str) -> int:
        return journal.record("j", "refuse", op="o", subject="s", reason_code="r", subject_kind=kind)

    def rows() -> list[tuple]:
        return [(record.get("group"), record["repeats"]) for record in _records(journal, "j")]

    # равный ключ серии, разные группы: обе записи — первые своих серий и записаны сразу
    assert (refuse("p"), refuse("q")) == (1, 2)
    assert rows() == [("a", 1), ("c", 1)]
    assert journal.stats()["journals"]["j"]["collapsed"] == 0

    # повторы сходятся каждый в свою серию
    assert (refuse("p"), refuse("q")) == (1, 2)
    assert journal.stats()["journals"]["j"]["collapsed"] == 2
    assert rows() == [("a", 1), ("c", 1)]

    # запись без группы: unclassified считает и повтор серии (поправка 90, «Счётчики»)
    assert (refuse("z"), refuse("z")) == (3, 3)
    assert _unclassified(journal) == 2

    journal.flush(timeout=4.0)  # сводки несут группу своей серии
    assert rows() == [("a", 1), ("c", 1), ("", 1), ("a", 1), ("c", 1), ("", 1)]


# --- 10 -------------------------------------------------------------------------


def test_batch_and_filter_by_group(build):
    journal = _journal(build, classify=[_rule("a.b", op="x.*"), _rule("a", op="p")])

    written = _batch(
        journal,
        [
            {"journal": "j", "op": "x.y"},
            {"journal": "j", "op": "p", "group": "c"},  # правило сильнее подсказки и в пачке
            {"journal": "j", "op": "z", "group": "c.x"},  # подсказка укорочена и в пачке
        ],
    )

    assert written == 3
    assert _groups_of(journal) == ["a.b", "a", "c"]
    assert _data_of(journal) == [{}, {}, {}]

    page = journal.read({"journal": "j", "where": {"group": "a.b"}})
    assert page["error"] is None, page["error"]
    assert [(record["op"], record["group"]) for record in page["records"]] == [("x.y", "a.b")]
