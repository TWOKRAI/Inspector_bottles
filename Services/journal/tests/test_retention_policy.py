"""Одно разрешение срока на систему (задача 1.5, слепой RED).

Источник ожиданий — ``tasks/1.5.md`` и ``contract-v1.md`` («Дополнения поправки 65», часть
«Библиотека»; «Политика хранилища через порт») плана ``plans/2026-11-27_journal-unified-service``,
``design.md`` Д6, Д7. ``Services/journal/policy.py`` импортируется внутри тестов, после настройки:
пока модуля нет, каждый тест краснеет отдельно и настройка перед импортом уже проверена.

Общие хранилища — настоящий SQL в ``tmp_path`` (отказы изображает тот же ``DocumentStore`` с одним
подменённым методом). Наблюдение — сторонним соединением ``sqlite3``, портом и ``Journal``.
"""

from __future__ import annotations

import copy
import importlib
import logging
import os
import sqlite3
import threading
from contextlib import closing

import pytest

from Services.documents.wiring import make_journal_storage
from Services.journal.wiring import make_journal_sink, reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
FOREIGN_FACTORY = "Services.documents.wiring:make_document_sink"
SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
MEMORY_FACTORY = "Services.journal.memory_storage:make"
_HERE = "Services.journal.tests.test_retention_policy"

_TS = 1_700_000_000.0
_ONE_YEAR = 31_536_000
_TWO_YEARS = 63_072_000
_TS_PLUS_1_5_YEARS = 1_747_304_000.0
_TS_PLUS_2_5_YEARS = 1_778_840_000.0

# DDL файла до 1.4: «старый файл» строится литералом и сырым INSERT, а не сегодняшним писателем.
_OLD_DDL = """
CREATE TABLE IF NOT EXISTS "documents" ("doc_id" TEXT PRIMARY KEY, "kind" TEXT NOT NULL, "ts" REAL NOT NULL,
  "source" TEXT DEFAULT '', "summary" TEXT DEFAULT '', "payload_json" TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS "ix_documents_ts" ON "documents" ("ts");
CREATE INDEX IF NOT EXISTS "ix_documents_kind_ts" ON "documents" ("kind", "ts");
"""


# -- фабрики-двойники: настоящий SQL, подменён один метод ----------------------


def make_raising(config: dict):
    """Хранилище не открывается; сообщение исключения несёт «секрет», путь и url."""
    raise PermissionError(f"hunter2 {config!r}")


def make_no_retention(config: dict):
    store = make_journal_storage(config)
    caps = store.capabilities()
    store.capabilities = lambda: {**caps, "retention": False}
    return store


def make_caps_raise(config: dict):
    store = make_journal_storage(config)

    def capabilities():
        raise NotImplementedError("hunter2")

    store.capabilities = capabilities
    return store


def make_set_policy_raises(config: dict):
    store = make_journal_storage(config)

    def set_policy(policy, /):
        raise OSError("hunter2")

    store.set_policy = set_policy
    return store


def make_policy_raises(config: dict):
    store = make_journal_storage(config)

    def policy():
        raise OSError("policy unreadable")

    store.policy = policy
    return store


# -- инструменты --------------------------------------------------------------


@pytest.fixture(autouse=True)
def _own_cwd(tmp_path, monkeypatch):
    """Пустой cwd: путь по умолчанию ``data/documents.db`` не должен достать ``data/`` репозитория."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


@pytest.fixture
def build():
    journals = []

    def _build(config: dict):
        journal = make_journal_sink(copy.deepcopy(config))
        journals.append(journal)
        return journal

    yield _build
    for journal in journals:
        journal.close()
    reset_current_journal()


def _bounded(fn, timeout: float = 60.0):
    """Вызов в daemon-потоке с дедлайном: зависание — красный тест, а не вечный прогон."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box["value"]


def _sql(path, query: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute(query, params).fetchall()


def _ts_of(path, kind: str) -> list[float]:
    return [row[0] for row in _sql(path, "SELECT ts FROM documents WHERE kind = ? ORDER BY ts", (kind,))]


def _policy_of(path) -> dict:
    store = make_journal_storage({"db_path": str(path)})
    try:
        return store.policy()
    finally:
        store.close()


def _set_policy(path, policy: dict) -> None:
    store = make_journal_storage({"db_path": str(path)})
    try:
        store.set_policy(policy)
    finally:
        store.close()


def _sql_storage(path) -> dict:
    return {"factory": SQL_FACTORY, "config": {"db_path": str(path)}}


def _section(journals: dict, storages: dict, *, factory: str = SINK_FACTORY, **config) -> dict:
    return {
        "factory": factory,
        "config": {"default_storage": "main", "storages": storages, "journals": journals, **config},
    }


# -- уборка по политике хранилища ---------------------------------------------


def test_recipe_lengthens_retention_default_process_keeps(tmp_path, build):
    db = tmp_path / "documents.db"
    l1 = _section({"audit": {"delivery": "sync", "retention_sec": _ONE_YEAR}}, {"main": _sql_storage(db)})
    recipe = {"config": {"journals": {"audit": {"retention_sec": _TWO_YEARS}}}}
    process = build(l1["config"])  # процесс собран из своего конфига: у него 1 год
    assert process.record("audit", "set", ts=_TS) > 0
    assert _ts_of(db, "audit") == [_TS]

    from Services.journal import policy

    resolved = policy.resolve_journal_config(l1, recipe)
    assert _bounded(lambda: policy.publish_policy(resolved))["published"] == ["main"]

    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_1_5_YEARS)) == 0
    assert _ts_of(db, "audit") == [_TS]
    # КОНТРОЛЬ: уборка по политике идёт — за двумя годами запись удаляется.
    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_2_5_YEARS)) == 1
    assert _ts_of(db, "audit") == []


class _Clock:
    """Замена модуля ``time`` в ``Services.journal.journal`` (1.5f): часы возраста набираются тактами."""

    def __init__(self, wall: float, mono: float) -> None:
        self.wall, self.mono = wall, mono

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        return None


def test_recipe_shortens_retention_applies_next_sweep(tmp_path, build, monkeypatch):
    """Рецепт укоротил срок: у ``audit`` 2 года → 1 год, у ``verdict`` «без срока» → 1 год.

    Процесс пережил смену: его ревизия не та, что в файле (П3, 1.5f) — удаляется только то, что велят и
    политика, и свой паспорт сборки: старый паспорт (2 года, «без срока») не укорачивает, ``journal=`` — то же
    правило, ``sweep_policy_mismatch`` +1 за каждый вызов. КОНТРОЛЬ: процесс, собранный из того же разрешения,
    удаляет обе записи, когда часы возраста набрали год тактами.
    """
    db = tmp_path / "documents.db"
    l1 = _section(
        {"audit": {"delivery": "sync", "retention_sec": _TWO_YEARS}, "verdict": {"delivery": "sync"}},
        {"main": _sql_storage(db)},
    )
    recipe = {"config": {"journals": {"audit": {"retention_sec": _ONE_YEAR}, "verdict": {"retention_sec": _ONE_YEAR}}}}
    process = build(l1["config"])
    assert process.record("audit", "set", ts=_TS) > 0
    assert process.record("verdict", "set", ts=_TS) > 0

    from Services.journal import policy

    resolved = policy.resolve_journal_config(l1, recipe)
    _bounded(lambda: policy.publish_policy(resolved))
    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_1_5_YEARS, journal="audit")) == 0
    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_1_5_YEARS)) == 0
    assert (_ts_of(db, "audit"), _ts_of(db, "verdict")) == ([_TS], [_TS])
    assert process.stats()["sweep_policy_mismatch"] == 2

    # КОНТРОЛЬ: процесс из resolve(l1, recipe); часы возраста — тактами по 50 сут (шаг ≤ 60 сут).
    clock = _Clock(_TS, 1_000_000.0)
    monkeypatch.setattr(importlib.import_module("Services.journal.journal"), "time", clock)
    current = build(resolved["config"])
    removed = [_bounded(current.purge_expired)]
    for _ in range(8):
        clock.wall += 50 * 86_400
        clock.mono += 50 * 86_400
        removed.append(_bounded(current.purge_expired))
    assert removed == [0, 0, 0, 0, 0, 0, 0, 0, 2]
    assert (_ts_of(db, "audit"), _ts_of(db, "verdict")) == ([], [])
    assert current.stats()["sweep_policy_mismatch"] == 0


def test_no_policy_no_delete(tmp_path, build, caplog):
    """Политики нет → не удаляется ничего; счётчик — на хранилище за вызов, строка лога — раз.

    Два журнала в одном хранилище: счётчик растёт на 1, а не на 2. После ``set_policy`` с одним
    ``audit`` тот же такт удаляет его, а ``verdict`` (нет в политике) остаётся.
    """
    from Services.journal.interfaces import STATS_KEYS

    db = tmp_path / "documents.db"
    passport = {"delivery": "sync", "retention_sec": _ONE_YEAR}
    process = build(_section({"audit": passport, "verdict": passport}, {"main": _sql_storage(db)})["config"])
    assert process.record("audit", "set", ts=_TS) > 0
    assert process.record("verdict", "set", ts=_TS) > 0

    caplog.set_level(logging.INFO, logger="Services.journal")
    caplog.clear()
    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_2_5_YEARS)) == 0
    assert (_ts_of(db, "audit"), _ts_of(db, "verdict")) == ([_TS], [_TS])
    assert process.stats()["sweep_without_policy"] == 1
    assert "sweep_without_policy" in STATS_KEYS
    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_2_5_YEARS)) == 0
    assert process.stats()["sweep_without_policy"] == 2
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("Services.journal")]
    assert len(lines) == 1, lines

    _set_policy(db, {"rev": "r1", "journals": {"audit": {"retention_sec": 31536000.0, "cap_rows": None}}})
    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_2_5_YEARS)) == 1
    assert (_ts_of(db, "audit"), _ts_of(db, "verdict")) == ([], [_TS])
    assert process.stats()["sweep_without_policy"] == 2


def test_policy_raises_no_delete(tmp_path, build):
    """``policy()`` бросил → без удаления и ``sweep_without_policy`` +1; уборка не бросает."""
    db = tmp_path / "documents.db"
    storage = {"factory": f"{_HERE}:make_policy_raises", "config": {"db_path": str(db)}}
    process = build(_section({"audit": {"delivery": "sync", "retention_sec": 60}}, {"main": storage})["config"])
    assert process.record("audit", "set", ts=_TS) > 0

    assert _bounded(lambda: process.purge_expired(now=_TS_PLUS_2_5_YEARS)) == 0
    assert _ts_of(db, "audit") == [_TS]
    assert process.stats()["sweep_without_policy"] == 1


# -- публикация политики ------------------------------------------------------


def test_publish_sets_policy_writes_no_record(tmp_path, build):
    """Каждое общее хранилище получает ВСЕ журналы; записей нет; память и ``retention=False`` — мимо.

    ``main`` и ``alias`` — два имени одного файла: вторая публикация не затирает журналы первой.
    Негодное поле паспорта (срок строкой) сбрасывается само, ``cap_rows`` рядом остаётся.
    """
    db = tmp_path / "documents.db"
    noret = tmp_path / "noret.db"
    probe = make_no_retention({"db_path": str(noret)})
    assert (probe.capabilities()["retention"], probe.policy()) == (False, {})
    probe.close()
    resolved = _section(
        {
            "audit": {"storage": "main", "retention_sec": _ONE_YEAR},
            "verdict": {"storage": "alias", "cap_rows": 10},
            "broken": {"storage": "main", "retention_sec": "3600", "cap_rows": 7},
            "memo": {"storage": "mem", "retention_sec": 60},
        },
        {
            "main": _sql_storage(db),
            "alias": _sql_storage(db),
            "noret": {"factory": f"{_HERE}:make_no_retention", "config": {"db_path": str(noret)}},
            "mem": {"factory": MEMORY_FACTORY, "config": {}},
        },
    )

    from Services.journal import policy
    from Services.journal.wiring import config_revision

    result = _bounded(lambda: policy.publish_policy(resolved))

    assert result == {"published": ["alias", "main"], "failed": {}, "bad_routes": []}
    stored = _policy_of(db)
    assert stored["journals"] == {
        "audit": {"retention_sec": 31536000.0, "cap_rows": None},
        "verdict": {"retention_sec": None, "cap_rows": 10},
        "broken": {"retention_sec": None, "cap_rows": 7},
        "memo": {"retention_sec": 60.0, "cap_rows": None},
    }
    assert sorted(stored) == ["journals", "rev"]
    assert isinstance(stored["rev"], str)
    assert len(stored["rev"]) == 12
    assert stored["rev"] == config_revision(copy.deepcopy(resolved["config"]))
    assert _policy_of(noret) == {}
    assert _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = '_policy'") == [(0,)]
    assert _sql(db, "SELECT COUNT(*) FROM documents") == [(0,)]
    page = build(resolved["config"]).read({"journal": "_policy"})
    assert (page["records"], page["error"]) == ([], None)


def test_publish_failure_is_reported_and_others_published(tmp_path, caplog):
    """Отказы открытия, ``capabilities`` и ``set_policy`` — в ``failed``; последнее по порядку хранилище публикуется."""
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"this is not a sqlite database " * 200)
    with pytest.raises(Exception):  # noqa: B017 — настройка: файл действительно не открывается
        make_journal_storage({"db_path": str(garbage)})
    db = tmp_path / "documents.db"
    secret_url = "sqlite:///" + (tmp_path / "hunter2.db").as_posix()
    resolved = _section(
        {"audit": {"retention_sec": _ONE_YEAR}},
        {
            "a_open": {"factory": f"{_HERE}:make_raising", "config": {"url": secret_url, "password": "hunter2"}},
            "b_garbage": _sql_storage(garbage),
            "c_caps": {"factory": f"{_HERE}:make_caps_raise", "config": {"db_path": str(tmp_path / "c.db")}},
            "d_set": {"factory": f"{_HERE}:make_set_policy_raises", "config": {"db_path": str(tmp_path / "d.db")}},
            "main": _sql_storage(db),
        },
    )

    from Services.journal import policy

    caplog.set_level(logging.DEBUG, logger="Services.journal")
    caplog.clear()
    result = _bounded(lambda: policy.publish_policy(resolved))

    assert result["published"] == ["main"]
    assert sorted(result["failed"]) == ["a_open", "b_garbage", "c_caps", "d_set"]
    assert result["failed"]["a_open"] == "PermissionError"
    assert result["failed"]["c_caps"] == "NotImplementedError"
    assert result["failed"]["d_set"] == "OSError"
    assert result["failed"]["b_garbage"] == "DatabaseError SQLITE_NOTADB"
    assert result["bad_routes"] == []
    assert _policy_of(db)["journals"] == {"audit": {"retention_sec": 31536000.0, "cap_rows": None}}

    formatter = logging.Formatter()
    lines = [formatter.format(r) for r in caplog.records if r.name.startswith("Services.journal")]
    assert any("a_open" in line and "PermissionError" in line for line in lines), lines
    text = "\n".join(lines)
    assert "hunter2" not in text
    assert "sqlite:" not in text
    assert tmp_path.name not in text  # ни пути, ни repr пути (имя каталога теста есть в обоих)


def test_publish_foreign_factory_touches_nothing(tmp_path, _own_cwd):
    target = tmp_path / "foreign"
    config = _section(
        {"audit": {"retention_sec": _ONE_YEAR}},
        {"main": _sql_storage(target / "documents.db")},
        db_path=str(target / "legacy.db"),
        retention_sec={"audit": _ONE_YEAR},
        commands={"default": "nope"},
    )["config"]

    from Services.journal import policy

    result = _bounded(lambda: policy.publish_policy({"factory": FOREIGN_FACTORY, "config": config}))

    assert result == {"published": [], "failed": {}, "bad_routes": []}
    assert not target.exists()
    assert list(_own_cwd.iterdir()) == []
    # КОНТРОЛЬ: тот же конфиг с фабрикой журнала файл создаёт.
    own = _bounded(lambda: policy.publish_policy({"factory": SINK_FACTORY, "config": config}))
    assert own["published"] == ["main"]
    assert (target / "documents.db").exists()


def test_publish_reports_bad_routes(tmp_path):
    """Плохая цель — не объявлена или не ``queued``; ``""``, ``false`` и выключенный ``queued`` — не плохие."""
    resolved = _section(
        {
            "verdict": {"delivery": "sync"},
            "implicit": {},  # delivery не задана — sync
            "refusals": {"delivery": "queued"},
            "muted": {"delivery": "queued", "enabled": False},
        },
        {"main": _sql_storage(tmp_path / "documents.db")},
        commands={
            "default": "nope",
            "routes": {
                "a.one": "verdict",
                "a.two": "refusals",
                "a.three": "",
                "a.four": False,
                "a.five": "muted",
                "a.six": "nope",
                "a.seven": "absent",
                "a.eight": "implicit",
                "a.nine": "verdict",
            },
        },
    )

    from Services.journal import policy

    result = _bounded(lambda: policy.publish_policy(resolved))

    assert result == {"published": ["main"], "failed": {}, "bad_routes": ["absent", "implicit", "nope", "verdict"]}


# -- чистое разрешение --------------------------------------------------------


def test_resolve_is_pure_and_merges(_own_cwd):
    l1 = {
        "factory": SINK_FACTORY,
        "config": {
            "db_path": "d/documents.db",
            "retention_sec": {"audit": 31536000},
            "purge_interval_sec": 600,
            "node": "line1",
            "journals": {"extra": {"columns": ["a", "b"], "title": "Extra"}},
            "commands": {"default": "refusals", "routes": {"a.one": "refusals", "a.two": "refusals"}},
        },
    }
    recipe = {
        "config": {
            "journals": {"audit": {"retention_sec": 63072000}, "extra": {"columns": ["c"]}},
            "commands": {"routes": {"a.two": "verdict", "a.three": False}},
        }
    }
    l1_copy, recipe_copy = copy.deepcopy(l1), copy.deepcopy(recipe)

    from Services.journal import policy

    resolved = policy.resolve_journal_config(l1, recipe)

    assert {**resolved, "config": {k: v for k, v in resolved["config"].items() if k != "l1_fallback"}} == {
        "factory": "Services.journal.wiring:make_journal_sink",
        "config": {
            "default_storage": "main",
            "storages": {
                "main": {
                    "factory": "Services.documents.wiring:make_journal_storage",
                    "config": {"db_path": "d/documents.db"},
                }
            },
            "journals": {
                "audit": {"storage": "main", "delivery": "sync", "retention_sec": 63072000},
                "extra": {"columns": ["c"], "title": "Extra"},
            },
            "node": "line1",
            "purge_interval_sec": 600,
            "commands": {
                "default": "refusals",
                "routes": {"a.one": "refusals", "a.two": "verdict", "a.three": False},
            },
        },
    }
    assert l1 == l1_copy
    assert recipe == recipe_copy
    assert policy.resolve_journal_config(None, None) == {}
    assert list(_own_cwd.iterdir()) == []  # чистая функция: файлов нет


def test_resolve_foreign_factory_keeps_config():
    config = {"db_path": "d/x.db", "retention_sec": {"audit": 31536000}, "purge_interval_sec": 600}
    section = {"factory": FOREIGN_FACTORY, "config": config}

    from Services.journal import policy

    assert policy.resolve_journal_config(copy.deepcopy(section), None) == {
        "factory": "Services.documents.wiring:make_document_sink",
        "config": {"db_path": "d/x.db", "retention_sec": {"audit": 31536000}, "purge_interval_sec": 600},
    }
    # Фабрика результата берётся у рецепта: чужая в рецепте — config слоя L1 не переводится.
    journal_l1 = {"factory": SINK_FACTORY, "config": copy.deepcopy(config)}
    assert policy.resolve_journal_config(journal_l1, {"factory": FOREIGN_FACTORY}) == {
        "factory": "Services.documents.wiring:make_document_sink",
        "config": {"db_path": "d/x.db", "retention_sec": {"audit": 31536000}, "purge_interval_sec": 600},
    }


# -- stats и миграция ---------------------------------------------------------


def test_stats_storages_path_and_policy_rev(tmp_path, _own_cwd, build):
    secret_url = "sqlite:///" + (tmp_path / "hunter2.db").as_posix()
    process = build(
        _section(
            {"audit": {"delivery": "sync"}},
            {
                "main": {"factory": SQL_FACTORY, "config": {"db_path": "rel/documents.db"}},
                "byurl": {"factory": SQL_FACTORY, "config": {"url": secret_url}},
                "mem": {"factory": MEMORY_FACTORY, "config": {}},
            },
        )["config"]
    )
    absolute = os.path.join(str(_own_cwd), "rel", "documents.db")
    assert os.path.isfile(absolute)
    assert (tmp_path / "hunter2.db").is_file()

    stats = process.stats()
    empty = {"policy_current": False, "age": None, "age_lag_sec": None}  # пять ключей (поправка 78)
    assert stats["storages"] == {
        "main": {"path": absolute, "policy_rev": "", **empty},
        "byurl": {"path": "", "policy_rev": "", **empty},
        "mem": {"path": "", "policy_rev": "", **empty},
    }
    assert "hunter2" not in repr(stats)

    _set_policy(absolute, {"rev": "abc123", "journals": {}})
    assert process.stats()["storages"]["main"] == {"path": absolute, "policy_rev": "abc123", **empty}


def test_publish_migrates_old_documents_file(tmp_path, build):
    db = tmp_path / "documents.db"
    rows = [
        ("old-1", "audit", 100.0, "gui", "a-first", '{"n": 1}'),
        ("old-2", "audit", 200.0, "cli", "a-second", "{}"),
        ("old-3", "audit", 300.0, "cli", "a-third", "{}"),
        ("old-4", "verdict", 150.0, "cam", "v-first", "{}"),
        ("old-5", "verdict", 250.0, "cam", "v-second", "{}"),
    ]
    with closing(sqlite3.connect(str(db))) as conn:
        conn.executescript(_OLD_DDL)
        conn.executemany("INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
    assert "pos" not in [row[1] for row in _sql(db, 'PRAGMA table_info("documents")')]
    old_form = {
        "factory": SINK_FACTORY,
        "config": {"db_path": str(db), "retention_sec": {"audit": 31536000, "verdict": 315360000}},
    }

    from Services.journal import policy

    resolved = policy.resolve_journal_config(old_form, None)
    result = _bounded(lambda: policy.publish_policy(resolved))

    assert result == {"published": ["main"], "failed": {}, "bad_routes": []}
    # Проверки до сборки журнала: миграцию сделала публикация, а не следующее открытие.
    assert "pos" in [row[1] for row in _sql(db, 'PRAGMA table_info("documents")')]
    assert _sql(db, "SELECT COUNT(*) FROM documents") == [(5,)]
    assert _sql(db, "PRAGMA integrity_check") == [("ok",)]
    stored = _policy_of(db)
    assert isinstance(stored["rev"], str)
    assert len(stored["rev"]) == 12
    assert stored["journals"] == {
        "audit": {"retention_sec": 31536000.0, "cap_rows": None},
        "verdict": {"retention_sec": 315360000.0, "cap_rows": None},
    }

    process = build(resolved["config"])
    audit = process.read({"journal": "audit"})
    verdict = process.read({"journal": "verdict"})
    assert (audit["error"], verdict["error"]) == (None, None)
    assert [r["summary"] for r in audit["records"]] == ["a-first", "a-second", "a-third"]
    assert [r["summary"] for r in verdict["records"]] == ["v-first", "v-second"]
