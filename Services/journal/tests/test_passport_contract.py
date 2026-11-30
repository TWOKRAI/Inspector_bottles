"""Приёмочные тесты задачи 1.1b (слепой RED): паспорт по полю, каталог, ревизия конфига, карта команд.

Источники ожиданий: ``plans/2026-11-27_journal-unified-service/tasks/1.1b.md`` и ``contract-v1.md``
(«Паспорт: разбор по полю», «Каталог», «Области и карта команд», «Дополнения поправки 13»,
«Дополнения поправки 14»). ``journal.py``, ``wiring.py``, ``memory_storage.py`` автор тестов не читал.
Новые имена из ``interfaces.py`` берутся внутри тестов: ошибка сбора сломала бы ``red_gate.py``.
Ожидаемые значения — литералы. Журнал собирается только фабрикой ``make_journal_sink``.
Всё, что может зависнуть, идёт в daemon-потоке с дедлайном.
"""

from __future__ import annotations

import json
import logging
import re
import threading

import pytest

from Services.journal import make_journal_sink
from Services.journal.memory_storage import make as make_memory
from Services.journal.wiring import reset_current_journal

MEMORY = {"factory": "Services.journal.memory_storage:make", "config": {}}
X_FACTORY = "Services.journal.tests.test_passport_contract:make_x"
X_BROKEN_FACTORY = "Services.journal.tests.test_passport_contract:make_x_broken"
X_NO_CAPS_FACTORY = "Services.journal.tests.test_passport_contract:make_x_no_caps"

PAGE_CAP = 1048576  # PAGE_MAX_BYTES по контракту

PASSPORT_DEFAULTS = {
    "title": "",
    "storage": "",
    "delivery": "sync",
    "queue": 1024,
    "retry": 3,
    "retention_sec": None,
    "cap_rows": None,
    "columns": [],
    "events": [],
    "protected": False,
    "enabled": True,
    "exclude_ops": [],
}

# ``storage`` разрешённого паспорта контракт не называет («» или имя default) — не сравнивается.
COMPARED_FIELDS = tuple(key for key in PASSPORT_DEFAULTS if key != "storage")

_X_STORAGES: list[XStorage] = []


class XStorage:
    """«Новое хранилище»: память внутри, ``shared=True`` в способностях, помнит конфиг фабрики."""

    def __init__(self, config: dict) -> None:
        self.config = dict(config)
        self._inner = make_memory({})
        self.written: list[dict] = []

    def write_batch(self, records: list[dict]) -> int:
        count = self._inner.write_batch(records)
        self.written.extend(dict(r) for r in records)
        return count

    def read(self, q: dict) -> dict:
        return self._inner.read(q)

    def capabilities(self) -> dict:
        return {**self._inner.capabilities(), "shared": True}

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return self._inner.purge(journal, older_than_ts=older_than_ts, keep_last=keep_last)

    def policy(self) -> dict:
        return {}

    def set_policy(self, policy: dict, /) -> None:
        return None

    def close(self) -> None:
        self._inner.close()


class XNoCapsStorage(XStorage):
    """Хранилище, у которого ``capabilities`` бросает."""

    def capabilities(self) -> dict:
        raise OSError("щуп: способности недоступны")


def make_x(config: dict) -> XStorage:
    storage = XStorage(config)
    _X_STORAGES.append(storage)
    return storage


def make_x_broken(config: dict) -> XStorage:
    raise OSError("щуп: фабрика хранилища отказала")


def make_x_no_caps(config: dict) -> XStorage:
    return XNoCapsStorage(config)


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
    """Фабрика журналов с уборкой."""
    made: list = []

    def _build(storages: dict, journals: dict, default_storage: str = "mem", **extra):
        journal = make_journal_sink(
            {"default_storage": default_storage, "storages": storages, "journals": journals, **extra}
        )
        made.append(journal)
        return journal

    yield _build
    for journal in made:
        _run_with_deadline(journal.close)
    reset_current_journal()
    _X_STORAGES.clear()


def _records(journal, name: str) -> list[dict]:
    page = _run_with_deadline(lambda: journal.read({"journal": name, "limit": 1000}))
    assert page["error"] is None, page["error"]
    return page["records"]


def _catalog(journal) -> dict:
    return _run_with_deadline(journal.journals)


def _messages(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records]


# --- паспорт: разбор по полю ------------------------------------------------------


def test_unknown_passport_key_counted_and_named(build, caplog):
    with caplog.at_level(logging.DEBUG, logger="Services.journal"):
        journal = build(
            {"mem": MEMORY},
            {"typo": {"retension_sec": "SECRET-VALUE-4d2b"}, "other": {"colour": 1, "title": "Т"}, "clean": {}},
        )
    assert journal.stats()["passport_unknown_keys"] == 2

    entries = _catalog(journal)["journals"]
    assert entries["typo"]["unknown_keys"] == ["retension_sec"]
    assert entries["other"]["unknown_keys"] == ["colour"]
    assert entries["clean"]["unknown_keys"] == []
    # неизвестный ключ — не «негодное значение»; известное поле того же паспорта действует
    assert journal.stats()["passport_bad_values"] == 0
    assert entries["other"]["passport"]["title"] == "Т"
    assert any("retension_sec" in m for m in _messages(caplog))
    assert "SECRET-VALUE-4d2b" not in caplog.text

    # несколько ключей одного паспорта названы все; не-строковый ключ отдаётся строкой
    second = build({"mem": MEMORY}, {"two": {"zz": 1, "aa": 2}, "odd": {True: 1}})
    named = _catalog(second)["journals"]
    assert sorted(named["two"]["unknown_keys"]) == ["aa", "zz"]
    assert len(named["odd"]["unknown_keys"]) == 1
    assert all(isinstance(key, str) for key in named["odd"]["unknown_keys"])


def test_bad_field_drops_only_that_field(build, caplog):
    journal = build(
        {"mem": MEMORY},
        {
            "off": {"enabled": False, "queue": "x", "title": "Выключен"},
            # паспорт не dict и хранилище не из storages счётчик не растят (поправка 14)
            "empty": None,
            "text": "мусор",
            "nowhere": {"storage": "nowhere"},
        },
    )

    assert journal.append({"kind": "off"}) is False
    assert journal.record("off", "tick") == 0
    assert journal.stats()["journals"]["off"]["disabled"] == 2
    passport = journal.passport("off")
    assert (passport["enabled"], passport["queue"], passport["title"]) == (False, 1024, "Выключен")
    assert journal.stats().get("passport_bad_values") == 1

    from Services.journal.interfaces import STATS_KEYS

    assert "passport_bad_values" in STATS_KEYS

    # строка лога называет «журнал.поле» и не несёт значения
    with caplog.at_level(logging.DEBUG, logger="Services.journal"):
        quiet = build({"mem": MEMORY}, {"s": {"retention_sec": "SECRET-VALUE-91af"}})
    assert quiet.stats()["passport_bad_values"] == 1
    assert any("s.retention_sec" in m for m in _messages(caplog))
    assert "SECRET-VALUE-91af" not in caplog.text

    # каждое негодное поле считается отдельно, и не только числовое
    twice = build({"mem": MEMORY}, {"a": {"delivery": "fast", "columns": 5, "title": "Живой"}})
    assert twice.stats()["passport_bad_values"] == 2
    passport = twice.passport("a")
    assert (passport["delivery"], passport["columns"], passport["title"]) == ("sync", [], "Живой")


def test_bad_numbers_counted(build):
    journal = build(
        {"mem": MEMORY},
        {
            "neg_ttl": {"retention_sec": -1},
            "neg_cap": {"cap_rows": -1},
            "zero_queue": {"queue": 0},
            "neg_retry": {"retry": -1},
            "bool_queue": {"queue": True},
        },
    )
    assert journal.passport("neg_ttl")["retention_sec"] is None
    assert journal.passport("neg_cap")["cap_rows"] is None
    assert journal.passport("zero_queue")["queue"] == 1024
    assert journal.passport("neg_retry")["retry"] == 3
    assert journal.passport("bool_queue")["queue"] == 1024
    assert journal.stats()["passport_bad_values"] == 5

    # числа строгие: строка и bool негодны для всех четырёх полей
    strict = build(
        {"mem": MEMORY},
        {
            "a": {"queue": "5"},
            "b": {"retry": True},
            "c": {"retry": "2"},
            "d": {"retention_sec": "5"},
            "e": {"retention_sec": True},
            "f": {"cap_rows": True},
            "g": {"cap_rows": "2"},
        },
    )
    assert strict.passport("a")["queue"] == 1024
    assert strict.passport("b")["retry"] == 3
    assert strict.passport("c")["retry"] == 3
    assert strict.passport("d")["retention_sec"] is None
    assert strict.passport("e")["retention_sec"] is None
    assert strict.passport("f")["cap_rows"] is None
    assert strict.passport("g")["cap_rows"] is None
    assert strict.stats()["passport_bad_values"] == 7

    # годные края: не считаются и сохраняются
    edges = build(
        {"mem": MEMORY},
        {
            "q": {"queue": 1, "retry": 0},
            "int_ttl": {"retention_sec": 10},
            "float_ttl": {"retention_sec": 2.5},
            "none": {"retention_sec": None, "cap_rows": None},
            "zero_ttl": {"retention_sec": 0},
            "zero_cap": {"cap_rows": 0},
        },
    )
    assert edges.stats()["passport_bad_values"] == 0
    assert (edges.passport("q")["queue"], edges.passport("q")["retry"]) == (1, 0)
    assert edges.passport("int_ttl")["retention_sec"] == 10
    assert edges.passport("float_ttl")["retention_sec"] == 2.5
    assert edges.passport("zero_ttl")["retention_sec"] == 0
    assert edges.passport("zero_cap")["cap_rows"] == 0

    # 0 сохраняет смысл: retention_sec=0 удаляет всё с ts < now, cap_rows=0 не оставляет ни одной
    assert edges.append({"kind": "zero_ttl", "ts": 100.0}) is True
    assert edges.append({"kind": "zero_cap", "ts": 100.0}) is True
    assert _run_with_deadline(lambda: edges.purge_expired(now=200.0)) == 2
    assert _records(edges, "zero_ttl") == []
    assert _records(edges, "zero_cap") == []


# --- расширение конфигом и каталог ------------------------------------------------


def test_new_journal_is_one_passport_entry(build):
    journal = build({"mem": MEMORY}, {"brand_new": {"title": "Новый"}})
    journal.bind_process("proc_a")

    assert journal.record("brand_new", "tick", summary="первая") == 1
    (stored,) = _records(journal, "brand_new")
    assert (stored["journal"], stored["event"], stored["summary"], stored["seq"]) == ("brand_new", "tick", "первая", 1)

    catalog = _catalog(journal)
    assert catalog["v"] == 1
    assert catalog["process"] == "proc_a"
    assert catalog["boot"] == stored["boot"]
    assert catalog["default_storage"] == "mem"
    assert re.fullmatch(r"[0-9a-f]{12}", catalog["config_rev"])
    assert catalog["config_rev"] == journal.stats()["config_rev"]

    entry = catalog["journals"]["brand_new"]
    assert set(entry) == {"declared", "passport", "storage", "capabilities", "unknown_keys"}
    assert entry["declared"] is True
    assert entry["unknown_keys"] == []
    expected_passport = {**PASSPORT_DEFAULTS, "title": "Новый"}
    assert set(PASSPORT_DEFAULTS) <= set(entry["passport"])
    assert {key: entry["passport"][key] for key in COMPARED_FIELDS} == {
        key: expected_passport[key] for key in COMPARED_FIELDS
    }
    # способности хранилища журнала: поля, которые у памяти не меняются никогда
    capabilities = entry["capabilities"]
    always = {
        "shared": False,
        "durable": False,
        "text": False,
        "data_filter": False,
        "count": False,
        "cap": True,
        "retention": True,
    }
    assert {key: capabilities[key] for key in always} == always
    assert {"filter", "filter_ops", "sort"} <= set(capabilities)
    assert catalog["storages"]["mem"] == {
        "factory": "Services.journal.memory_storage:make",
        "status": "ok",
        "shared": False,
    }
    # каталог переживает границу процессов (Dict at Boundary)
    assert json.loads(json.dumps(catalog, ensure_ascii=False)) == catalog


def test_new_storage_is_one_factory_string(build):
    journal = build(
        {
            "mem": MEMORY,
            "mine": {"factory": X_FACTORY, "config": {"dsn": "x://1"}},
            "dead": {"factory": X_BROKEN_FACTORY, "config": {}},
        },
        {"here": {}, "there": {"storage": "mine"}, "lost": {"storage": "dead"}},
    )

    assert journal.record("there", "tick", summary="в новое") == 1
    assert [r["summary"] for r in _records(journal, "there")] == ["в новое"]
    (storage,) = _X_STORAGES
    assert storage.config == {"dsn": "x://1"}
    assert [(r["journal"], r["summary"]) for r in storage.written] == [("there", "в новое")]

    catalog = _catalog(journal)
    assert set(catalog["storages"]) == {"mem", "mine", "dead"}
    assert catalog["storages"]["mine"] == {"factory": X_FACTORY, "status": "ok", "shared": True}
    assert catalog["storages"]["mem"] == {
        "factory": "Services.journal.memory_storage:make",
        "status": "ok",
        "shared": False,
    }
    dead = catalog["storages"]["dead"]
    assert set(dead) == {"factory", "status", "shared"}
    assert (dead["factory"], dead["status"]) == (X_BROKEN_FACTORY, "failed")
    assert isinstance(dead["shared"], bool)
    assert catalog["journals"]["there"]["storage"] == "mine"
    assert catalog["journals"]["there"]["capabilities"]["shared"] is True
    assert catalog["journals"]["here"]["capabilities"]["shared"] is False
    assert catalog["journals"]["lost"]["declared"] is True

    # journals() не бросает, даже когда бросает capabilities() хранилища
    broken = build(
        {"mem": MEMORY, "nocaps": {"factory": X_NO_CAPS_FACTORY, "config": {}}},
        {"ok": {}, "bad": {"storage": "nocaps"}},
    )
    catalog = _catalog(broken)
    assert set(catalog["journals"]) == {"ok", "bad"}
    assert catalog["journals"]["ok"]["declared"] is True
    assert catalog["storages"]["mem"]["status"] == "ok"


def test_journals_declared_and_seen(build):
    journal = build({"mem": MEMORY}, {"quiet": {}, "loud": {}, "off": {"enabled": False}, "_policy": {}})

    journal.record("loud", "tick")
    journal.record("seen_record", "tick")
    journal.append({"kind": "seen_append"})
    journal.append_records([{"kind": "seen_batch"}])
    # не входят: пустое имя, запись без имени, служебное имя, имена, виденные только на чтении
    journal.record("", "tick")
    journal.append({"kind": ""})
    journal.append({"summary": "без журнала"})
    journal.record("_hidden", "tick")
    assert journal.passport("nope") == journal.passport("never_seen_either")
    journal.capabilities("nope")
    journal.read({"journal": "nope"})

    entries = _catalog(journal)["journals"]
    assert {name: entry["declared"] for name, entry in entries.items()} == {
        "quiet": True,
        "loud": True,
        "off": True,
        "seen_record": False,
        "seen_append": False,
        "seen_batch": False,
    }
    seen = entries["seen_record"]
    assert set(seen) == {"declared", "passport", "storage", "capabilities", "unknown_keys"}
    assert set(PASSPORT_DEFAULTS) <= set(seen["passport"])
    assert {key: seen["passport"][key] for key in COMPARED_FIELDS} == {
        key: PASSPORT_DEFAULTS[key] for key in COMPARED_FIELDS
    }
    assert seen["unknown_keys"] == []

    _run_with_deadline(journal.close)
    assert _catalog(journal)["v"] == 1  # не бросает и после close

    from Services.journal.wiring import NullJournal

    assert NullJournal().journals() == {}


# --- ревизия конфига --------------------------------------------------------------


def _rev_config(*, retention: int = 10, note: str = "a\ud800b", reordered: bool = False) -> dict:
    """Конфиг с краями канонизации: не-строковые ключи (и внутри списка), кириллица, суррогат."""
    config = {
        "default_storage": "mem",
        "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
        "journals": {"verdict": {"title": "Брак", "retention_sec": retention}},
        # ключи верхнего уровня вне схемы входят в ревизию
        "extra": {2: "два", 10: "десять", "list": [{2: 0, 10: 1, True: 3}]},
        "note": note,
    }
    if reordered:
        config = dict(reversed(list(config.items())))
        config["journals"] = {"verdict": {"retention_sec": retention, "title": "Брак"}}
        config["extra"] = {"list": [{True: 3, 10: 1, 2: 0}], 10: "десять", 2: "два"}
    return config


def test_config_rev_same_for_same_config(build):
    """Литералы — sha256 канонической строки из поправки 14, посчитанные вне кода журнала.

    Каноническая строка первого конфига (суррогат после ``encode(..., "replace")`` — «?»):
    ``{"default_storage":"mem","extra":{"10":"десять","2":"два","list":[{"10":1,"2":0,"True":3}]},``
    ``"journals":{"verdict":{"retention_sec":10,"title":"Брак"}},"note":"a?b",``
    ``"storages":{"mem":{"config":{},"factory":"Services.journal.memory_storage:make"}}}``
    """
    made = []
    try:
        for config in (_rev_config(), _rev_config(reordered=True)):
            made.append(make_journal_sink(config))
        first, same = made
        assert first.stats().get("config_rev") == "88a1186be512"
        assert same.stats()["config_rev"] == "88a1186be512"
        assert _catalog(first)["config_rev"] == "88a1186be512"

        for config in (_rev_config(retention=11), _rev_config(note="другая")):
            made.append(make_journal_sink(config))
        assert made[2].stats()["config_rev"] == "baef821cbb00"  # другой паспорт
        assert made[3].stats()["config_rev"] == "5a5ab2fcb04f"  # другой только ключ вне схемы
        assert _catalog(made[2])["config_rev"] == "baef821cbb00"
    finally:
        for journal in made:
            _run_with_deadline(journal.close)
        reset_current_journal()

    from Services.journal.interfaces import STATS_KEYS

    assert "config_rev" in STATS_KEYS

    # reconfigure той же секцией отвечает текущей ревизией и ничего не меняет
    def section() -> dict:
        return {"default_storage": "mem", "storages": {"mem": dict(MEMORY)}, "journals": {"verdict": {}}}

    plain = build(section()["storages"], section()["journals"])
    rev = plain.stats()["config_rev"]
    assert _run_with_deadline(lambda: plain.reconfigure(section())) == {
        "applied": [],
        "needs_restart": [],
        "rejected": {},
        "config_rev": rev,
    }


# --- метки полей паспорта ---------------------------------------------------------


def test_passport_fields_declare_apply_mode():
    from Services.journal.interfaces import JournalPassport

    live = ("title", "columns", "events", "enabled", "exclude_ops")
    policy = ("retention_sec", "cap_rows")
    restart = ("storage", "delivery", "queue", "retry", "protected")
    expected = {**dict.fromkeys(live, "live"), **dict.fromkeys(policy, "config"), **dict.fromkeys(restart, "restart")}

    meta = JournalPassport.get_all_fields_meta()
    assert set(meta) >= set(expected)
    assert {name: meta[name].apply for name in expected} == expected
    for name, field_meta in meta.items():
        assert isinstance(field_meta.description, str) and field_meta.description.strip(), name

    from Services.journal import interfaces

    lists = {
        "live": interfaces.PASSPORT_LIVE_FIELDS,
        "config": interfaces.PASSPORT_POLICY_FIELDS,
        "restart": interfaces.PASSPORT_RESTART_FIELDS,
    }
    assert all(isinstance(names, tuple) for names in lists.values())
    assert set(interfaces.PASSPORT_LIVE_FIELDS) >= set(live)  # 1.1c добавит свои горячие поля
    assert sorted(interfaces.PASSPORT_POLICY_FIELDS) == sorted(policy)
    assert sorted(interfaces.PASSPORT_RESTART_FIELDS) == sorted(restart)
    listed = [name for names in lists.values() for name in names]
    # каждое поле паспорта — ровно в одном списке, и метка поля совпадает со списком
    assert sorted(listed) == sorted(JournalPassport.model_fields)
    for mode, names in lists.items():
        assert {name: meta[name].apply for name in names} == dict.fromkeys(names, mode)

    # метка не меняет поведения: умолчания прежние
    defaults = JournalPassport().model_dump()
    assert {key: defaults[key] for key in PASSPORT_DEFAULTS} == PASSPORT_DEFAULTS


# --- карта «член IJournal -> команда» ---------------------------------------------


def test_every_ijournal_member_has_command_and_scope(build):
    from Services.journal.interfaces import IJournal

    members = {
        name
        for name, value in vars(IJournal).items()
        if not name.startswith("_") and (callable(value) or isinstance(value, property))
    }
    assert members >= {
        "dropped",
        "append",
        "record",
        "append_records",
        "read",
        "capabilities",
        "passport",
        "purge_expired",
        "flush",
        "close",
        "bind_process",
        "stats",
        "journals",
        "reconfigure",
        "command_observer",
    }

    from Services.journal import interfaces
    from Services.journal.wiring import NullJournal

    command_map = interfaces.JOURNAL_COMMAND_MAP
    exclusions = interfaces.JOURNAL_COMMAND_EXCLUSIONS
    scopes = interfaces.JOURNAL_COMMAND_SCOPES

    # сторож: правило по всем членам протокола, чтобы новый метод без команды краснил
    homeless = sorted(m for m in members if (m in command_map) + (m in exclusions) != 1)
    assert homeless == [], "член IJournal обязан быть ровно в карте или в исключениях"
    assert sorted(set(command_map.values()) - set(scopes)) == [], "команда карты без области"

    assert command_map == {
        "read": "journal.read",
        "journals": "journal.journals",
        "passport": "journal.journals",
        "capabilities": "journal.journals",
        "stats": "introspect.observability",
        "dropped": "introspect.observability",
        "flush": "journal.flush",
        "purge_expired": "journal.purge",
        "reconfigure": "config.reload",
        "record": "journal.record",
        "append": "journal.record",
    }
    assert set(exclusions) == {"append_records", "close", "bind_process", "command_observer"}
    assert all(isinstance(reason, str) for reason in exclusions.values())
    assert scopes == {
        "journal.purge": "storage",
        "journal.read": "by_storage",
        "journal.journals": "process",
        "journal.flush": "process",
        "journal.record": "process",
        "introspect.observability": "process",
        "config.reload": "process",
    }

    # объявленные члены есть у обоих журналов
    assert isinstance(build({"mem": MEMORY}, {}), IJournal)
    assert isinstance(NullJournal(), IJournal)


# --- предел страницы --------------------------------------------------------------


def _measure(records: list[dict]) -> int:
    """Мера страницы из поправки 14."""
    return len(json.dumps(records, ensure_ascii=False, default=str).encode("utf-8"))


def _read_page(journal, name: str, after: str = "") -> dict:
    page = _run_with_deadline(lambda: journal.read({"journal": name, "limit": 1000, "after": after}), 20.0)
    assert page["error"] is None, page["error"]
    return page


def test_page_capped_by_bytes(build):
    journal = build({"mem": MEMORY}, {"p": {}})
    blob = "ж" * 4000  # data = 8012 байт utf-8 (<= 8192, не режется); в символах вдвое меньше

    def fill() -> int:
        return sum(journal.append({"kind": "p", "ts": 1.0, "data": {"blob": blob}}) for _ in range(1000))

    assert _run_with_deadline(fill, 30.0) == 1000

    page = _read_page(journal, "p")
    assert _measure(page["records"]) <= PAGE_CAP
    assert page["has_more"] is True
    assert page["records"][0]["data"] == {"blob": blob}

    pages = [page]
    while pages[-1]["has_more"]:
        assert len(pages) < 1000, "дочитка не сходится"
        pages.append(_read_page(journal, "p", pages[-1]["next"]))
    for current, following in zip(pages, pages[1:]):
        assert current["records"], "пустая страница при has_more"
        assert _measure(current["records"]) <= PAGE_CAP
        assert current["next"] == current["records"][-1]["cursor"]
        # режется только то, что не влезло: следующая запись превысила бы предел
        assert _measure(current["records"] + following["records"][:1]) > PAGE_CAP
    assert _measure(pages[-1]["records"]) <= PAGE_CAP
    assert [r["seq"] for p in pages for r in p["records"]] == list(range(1, 1001))

    # минимум одна запись: запись больше предела отдаётся одна
    wide = build({"mem": MEMORY}, {"big": {}})
    assert wide.append({"kind": "big", "summary": "s" * 2_000_000}) is True
    assert wide.append({"kind": "big", "summary": "хвост"}) is True
    first = _read_page(wide, "big")
    assert [len(r["summary"]) for r in first["records"]] == [2_000_000]
    assert first["has_more"] is True
    assert first["next"] == first["records"][0]["cursor"]
    second = _read_page(wide, "big", first["next"])
    assert [r["summary"] for r in second["records"]] == ["хвост"]
    assert second["has_more"] is False

    # граница: ровно предел не режется, на байт больше — режется
    edge = build({"mem": MEMORY}, {"e1": {}, "e2": {}, "e3": {}})

    def pair(name: str, extra: int) -> dict:
        for length in (500_000, 500_000 + extra):
            assert edge.append({"kind": name, "ts": 1.0, "summary": "a" * length}) is True
        return _read_page(edge, name)

    spare = PAGE_CAP - _measure(pair("e1", 0)["records"])
    assert spare > 0
    exact = pair("e2", spare)
    assert len(exact["records"]) == 2
    assert _measure(exact["records"]) == 1048576
    assert exact["has_more"] is False
    over = pair("e3", spare + 1)
    assert len(over["records"]) == 1
    assert over["has_more"] is True

    from Services.journal import interfaces

    assert interfaces.PAGE_MAX_BYTES == 1048576
