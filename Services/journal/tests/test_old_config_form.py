"""Старая форма конфига журнала ``{db_path, retention_sec: {род: с}}`` (задача 1.4b).

Правило — ``contract-v1.md``, «Старая форма конфига журнала (1.4b)», «Дополнения поправки 51» и поправка 61.
Хранилище настоящее (SQL-файл под ``tmp_path``). Каждый тест уходит в ``tmp_path``: старая форма
без ``db_path`` открывает ``data/documents.db`` относительно рабочего каталога.
"""

from __future__ import annotations

import ast
import copy
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from Services.documents import wiring as documents_wiring
from Services.journal import wiring
from Services.journal.wiring import make_journal_sink

SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
MEMORY_FACTORY = "Services.journal.memory_storage:make"
VERIFIER_FACTORY = "Services.journal.tests.test_old_config_form:make_ok_verifier"


class OkVerifier:
    """Проверяющий автора: любую запись признаёт."""

    def verify(self, request: dict, /) -> dict:
        return {"check": "ok"}


def make_ok_verifier(config: dict) -> OkVerifier:
    return OkVerifier()


def _wiring_warnings(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == "Services.journal.wiring" and r.levelno == logging.WARNING
    ]


@pytest.fixture(autouse=True)
def _cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def build():
    """Собрать журнал и закрыть его после теста."""
    made = []

    def _build(config: dict):
        journal = make_journal_sink(config)
        made.append(journal)
        return journal

    yield _build
    for journal in made:
        journal.close()


@pytest.fixture
def factory_configs(monkeypatch):
    """``config``, с которым позвана настоящая фабрика SQL-хранилища."""
    seen: list[dict] = []
    real = documents_wiring.make_journal_storage

    def _spy(config):
        seen.append(dict(config))
        return real(config)

    monkeypatch.setattr(documents_wiring, "make_journal_storage", _spy)
    return seen


def _retention(journal) -> dict:
    return {name: entry["passport"]["retention_sec"] for name, entry in journal.journals()["journals"].items()}


def test_old_form_maps_to_main_sync_journals(tmp_path, build):
    journal = build(
        {
            "db_path": str(tmp_path / "documents.db"),
            "retention_sec": {"audit": 31536000, "verdict": 315360000},
            "purge_interval_sec": 3600,
        }
    )

    catalog = journal.journals()
    assert catalog["default_storage"] == "main"
    assert sorted(catalog["storages"]) == ["main"]
    assert catalog["storages"]["main"]["status"] == "ok"
    assert sorted(catalog["journals"]) == ["audit", "verdict"]
    for name, seconds in (("audit", 31536000), ("verdict", 315360000)):
        entry = catalog["journals"][name]
        assert entry["declared"] is True
        assert entry["storage"] == "main"
        assert entry["unknown_keys"] == []
        assert entry["passport"]["storage"] == "main"
        assert entry["passport"]["delivery"] == "sync"
        assert entry["passport"]["retention_sec"] == seconds
        assert entry["passport"]["protected"] is False
    stats = journal.stats()
    assert stats["passport_unknown_keys"] == 0
    assert stats["passport_bad_values"] == 0


def test_zero_and_negative_retention_become_none(build):
    # срок 0 старого стора — «не удалять никогда»; паспорт понимает 0 как «удалить всё»
    journal = build(
        {
            "retention_sec": {
                "verdict": 0,
                "audit": -1,
                "empty": None,
                "flag": True,
                "nan": float("nan"),
                "short": 0.5,
            }
        }
    )

    assert _retention(journal) == {
        "verdict": None,
        "audit": None,
        "empty": None,
        "flag": None,
        "nan": None,
        "short": 0.5,
    }
    # замена сделана на входе, а не отказом паспорта
    assert journal.stats()["passport_bad_values"] == 0
    # 'retention_sec' пустой или не dict — журналов паспорта нет, сборка не падает
    for retention in (None, 5):
        assert build({"retention_sec": retention}).journals()["journals"] == {}


def test_storage_factory_is_sql_string(tmp_path, build, factory_configs):
    db_path = str(tmp_path / "all.db")
    full = build(
        {
            "db_path": db_path,
            "url": f"sqlite:///{db_path}",
            "dialect": "sqlite",
            "busy_timeout_sec": 1.5,
            "purge_interval_sec": 60,
        }
    )
    only_path = build({"db_path": str(tmp_path / "one.db")})
    only_retention = build({"retention_sec": {"verdict": 60}})

    for journal in (full, only_path, only_retention):
        assert journal.journals()["storages"]["main"]["factory"] == SQL_FACTORY
    assert factory_configs == [
        {"db_path": db_path, "url": f"sqlite:///{db_path}", "dialect": "sqlite", "busy_timeout_sec": 1.5},
        {"db_path": str(tmp_path / "one.db")},
        {},
    ]
    assert only_path.journals()["journals"] == {}

    # строка фабрики, а не импорт: сшивка журнала не тянет Services.documents статически
    tree = ast.parse(Path(wiring.__file__).read_bytes())
    imported = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
    imported += [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert [name for name in imported if name.startswith("Services.documents")] == []


def test_empty_config_still_raises(tmp_path):
    for config in (
        {},
        {"purge_interval_sec": 3600},
        # ключ 'storages' есть — это новая форма, db_path её не спасает
        {"storages": {}, "db_path": str(tmp_path / "documents.db")},
    ):
        with pytest.raises(ValueError, match="'storages' пуст"):
            make_journal_sink(config)
    assert list(tmp_path.iterdir()) == []


def test_new_form_untouched(tmp_path, build):
    config = {
        "default_storage": "mem",
        "storages": {"mem": {"factory": MEMORY_FACTORY, "config": {}}},
        "journals": {"audit": {"delivery": "sync", "retention_sec": 0}},
        "db_path": str(tmp_path / "ignored.db"),
        "retention_sec": {"verdict": 5},
    }
    before = copy.deepcopy(config)

    catalog = build(config).journals()

    assert catalog["default_storage"] == "mem"
    assert sorted(catalog["storages"]) == ["mem"]
    assert catalog["storages"]["mem"]["factory"] == MEMORY_FACTORY
    assert sorted(catalog["journals"]) == ["audit"]
    assert catalog["journals"]["audit"]["passport"]["retention_sec"] == 0  # 0 новой формы не подменяется
    assert config == before
    assert not (tmp_path / "ignored.db").exists()


def test_old_form_writes_to_file(tmp_path, build):
    db_path = tmp_path / "documents.db"
    journal = build({"db_path": str(db_path), "retention_sec": {"verdict": 315360000}})

    assert journal.append({"kind": "verdict", "ts": 1.0, "summary": "брак"}) is True

    with closing(sqlite3.connect(str(db_path), timeout=10.0)) as conn:
        rows = conn.execute("SELECT kind, summary FROM documents").fetchall()
    assert rows == [("verdict", "брак")]


def test_config_revision_is_of_the_passed_old_form(build):
    # поправка 51: ревизия — по переданному dict, а не по переведённому
    journal = build({"retention_sec": {"verdict": 60}, "purge_interval_sec": 3600})

    # sha256 от {"purge_interval_sec":3600,"retention_sec":{"verdict":60}}, первые 12 hex
    assert journal.journals()["config_rev"] == "adca1b865c3c"


def test_retention_is_parsed_like_old_store(build):
    # старый стор делал float(v): число строкой — тоже срок (YAML 1.1 читает 3e7 строкой)
    journal = build(
        {
            "retention_sec": {
                "text": "3600",
                "exp": "3e7",
                "int": 60,
                "float": 0.5,
                "zero_text": "0",
                "neg_text": "-5",
            }
        }
    )

    assert _retention(journal) == {
        "text": 3600.0,
        "exp": 30000000.0,
        "int": 60.0,
        "float": 0.5,
        "zero_text": None,
        "neg_text": None,
    }
    assert journal.stats()["passport_bad_values"] == 0


def test_bad_retention_warns_once_with_kind_and_type_only(build, caplog):
    retention = {
        "k_bool": True,
        "k_word": "SECRET-week",
        "k_nan": float("nan"),
        "k_inf": "inf",
        "k_neg_inf": float("-inf"),
        "k_list": [987654],
        "k_huge": 10**400,
        "ok_none": None,
        "ok_zero": 0,
        "ok_neg": -1,
        "ok": 60,
    }
    with caplog.at_level(logging.DEBUG, logger="Services.journal"):
        journal = build({"retention_sec": retention})

    assert _retention(journal) == {**dict.fromkeys(retention, None), "ok": 60.0}
    assert journal.stats()["passport_bad_values"] == 0
    warnings = _wiring_warnings(caplog)
    assert len(warnings) == 7, warnings
    for kind, type_name in (
        ("k_bool", "bool"),
        ("k_word", "str"),
        ("k_nan", "float"),
        ("k_inf", "str"),
        ("k_neg_inf", "float"),
        ("k_list", "list"),
        ("k_huge", "int"),
    ):
        named = [m for m in warnings if f"'{kind}'" in m]
        assert len(named) == 1 and f"({type_name})" in named[0], (kind, warnings)
    assert "SECRET" not in caplog.text
    assert "987654" not in caplog.text


def test_node_next_to_db_path_reaches_records(tmp_path, build):
    journal = build(
        {
            "db_path": str(tmp_path / "documents.db"),
            "retention_sec": {"verdict": 60},
            "node": "line-1",
            "default_storage": "mem",  # перекрывается: хранилище старой формы — main
        }
    )

    assert journal.journals()["default_storage"] == "main"
    assert journal.append({"kind": "verdict", "ts": 1.0, "summary": "брак"}) is True
    page = journal.read({"journal": "verdict"})
    assert page["error"] is None
    assert [record["node"] for record in page["records"]] == ["line-1"]


def test_author_verifier_next_to_db_path_reaches_journal(tmp_path, build):
    journal = build(
        {
            "db_path": str(tmp_path / "documents.db"),
            "retention_sec": {"verdict": 60},
            "author_verifier": {"factory": VERIFIER_FACTORY, "config": {}},
        }
    )

    assert journal.record("verdict", "reject", author="operator") > 0
    page = journal.read({"journal": "verdict"})
    assert page["error"] is None
    assert [(r["author_check"], r["author_verified"]) for r in page["records"]] == [("ok", True)]


def test_explicit_journals_win_over_generated(tmp_path, build):
    config = {
        "db_path": str(tmp_path / "documents.db"),
        "retention_sec": {"audit": 60, "verdict": 120},
        "journals": {"verdict": {"title": "своё"}, "extra": {"retention_sec": 5}},
    }
    before = copy.deepcopy(config)

    catalog = build(config).journals()

    assert sorted(catalog["journals"]) == ["audit", "extra", "verdict"]
    passports = {name: entry["passport"] for name, entry in catalog["journals"].items()}
    assert passports["audit"]["retention_sec"] == 60.0
    assert passports["extra"]["retention_sec"] == 5
    # явный паспорт заменяет порождённый целиком, а не дополняет его
    assert passports["verdict"]["title"] == "своё"
    assert passports["verdict"]["retention_sec"] is None
    assert {entry["storage"] for entry in catalog["journals"].values()} == {"main"}
    assert config == before


def test_non_dict_journals_keeps_generated_and_warns(tmp_path, build, caplog):
    db_path = str(tmp_path / "documents.db")
    with caplog.at_level(logging.DEBUG, logger="Services.journal"):
        silent = build({"db_path": db_path, "retention_sec": {"audit": 60}, "journals": None})
        assert _wiring_warnings(caplog) == []
        journal = build({"db_path": db_path, "retention_sec": {"audit": 60}, "journals": ["SECRET-name"]})

    for built in (silent, journal):
        assert sorted(built.journals()["journals"]) == ["audit"]
    warnings = _wiring_warnings(caplog)
    assert len(warnings) == 1, warnings
    assert "'journals'" in warnings[0] and "(list)" in warnings[0]
    assert "SECRET" not in caplog.text
