"""Опасности политики срока (задача 1.5, тесты автора): гонка публикации с уборкой, отказ ``policy()``
посреди такта, отказ одного хранилища при уборке другого, память по своему паспорту.

Общие хранилища — настоящий SQL в ``tmp_path``; отказы — тот же ``DocumentStore`` с подменённым методом.
"""

from __future__ import annotations

import copy
import sqlite3
import threading
from contextlib import closing

import pytest

from Services.documents.wiring import make_journal_storage
from Services.journal import policy
from Services.journal.wiring import make_journal_sink, reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
MEMORY_FACTORY = "Services.journal.memory_storage:make"
_HERE = "Services.journal.tests.test_policy_hazards"

_NOW = 1_700_000_000.0
_HOUR = 3600

# Переключатель отказа ``policy()`` у двойника: ключ — путь файла.
_POLICY_RAISES: dict[str, bool] = {}
_PURGE_RAISES: dict[str, bool] = {}


def make_toggle_policy(config: dict):
    store = make_journal_storage(config)
    real = store.policy
    key = config["db_path"]

    def policy_():
        if _POLICY_RAISES.get(key):
            raise OSError("policy unreadable")
        return real()

    store.policy = policy_
    return store


def make_garbage_policy(config: dict):
    store = make_journal_storage(config)
    store.policy = lambda: ["not", "a", "dict"]
    return store


def make_toggle_purge(config: dict):
    store = make_journal_storage(config)
    real = store.purge
    key = config["db_path"]

    def purge(journal, **kw):
        if _PURGE_RAISES.get(key):
            raise OSError("disk gone")
        return real(journal, **kw)

    store.purge = purge
    return store


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    _POLICY_RAISES.clear()
    _PURGE_RAISES.clear()
    yield
    _POLICY_RAISES.clear()
    _PURGE_RAISES.clear()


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


def _count(path, kind: str) -> int:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute("SELECT COUNT(*) FROM documents WHERE kind = ?", (kind,)).fetchone()[0]


def _set_policy(path, value: dict) -> None:
    store = make_journal_storage({"db_path": str(path)})
    try:
        store.set_policy(value)
    finally:
        store.close()


def _config(journals: dict, storages: dict, default: str = "a") -> dict:
    return {"default_storage": default, "storages": storages, "journals": journals}


def _hour_policy(*names: str) -> dict:
    return {"rev": "r1", "journals": {n: {"retention_sec": float(_HOUR), "cap_rows": None} for n in names}}


# -- гонка: публикация и уборка из двух потоков --------------------------------


def test_publish_and_purge_race_deletes_exactly_old_rows(tmp_path, build):
    """Публикация и уборка одного файла из двух потоков: ни исключения, ни зависания, ни лишнего удаления.

    20 старых записей (старше часа) и 5 свежих. Пока политики нет, уборка не удаляет; после неё —
    только старые. Сумма удалённых по всем тактам — ровно 20: ``DELETE`` идемпотентен, свежие целы.
    """
    db = tmp_path / "documents.db"
    section = {
        "factory": SINK_FACTORY,
        "config": _config(
            {"audit": {"delivery": "sync", "retention_sec": _HOUR}},
            {"a": {"factory": SQL_FACTORY, "config": {"db_path": str(db)}}},
        ),
    }
    process = build(section["config"])
    for i in range(20):
        assert process.record("audit", "old", ts=_NOW - 2 * _HOUR - i) > 0
    for i in range(5):
        assert process.record("audit", "fresh", ts=_NOW - i) > 0

    removed: list[int] = []
    results: list[dict] = []
    errors: list[BaseException] = []
    start = threading.Barrier(2)

    def publisher():
        try:
            start.wait(10)
            for _ in range(15):
                results.append(policy.publish_policy(section))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def sweeper():
        try:
            start.wait(10)
            for _ in range(40):
                removed.append(process.purge_expired(now=_NOW))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=publisher, daemon=True), threading.Thread(target=sweeper, daemon=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(t.is_alive() for t in threads), "поток не вернулся за 60 с"
    assert errors == []
    assert all(r == {"published": ["a"], "failed": {}, "bad_routes": []} for r in results), results
    removed.append(_bounded(lambda: process.purge_expired(now=_NOW)))
    assert sum(removed) == 20
    assert (_count(db, "audit"), process.read({"journal": "audit"})["records"][0]["event"]) == (5, "fresh")


# -- policy() бросает посреди такта --------------------------------------------


def test_policy_raises_mid_sweep_other_storage_still_purged(tmp_path, build):
    """``a`` убирается первым, у ``b`` ``policy()`` бросает: удалённое в ``a`` засчитано, такт не бросает.

    Следующий такт читает политику заново (кэша между вызовами нет): ``b`` починилось — убирается.
    """
    db_a, db_b = tmp_path / "a.db", tmp_path / "b.db"
    process = build(
        _config(
            # П3 (1.5f): ревизия r1 не своя — берётся больший из (политика, паспорт): срок нужен и паспорту.
            {
                "first": {"storage": "a", "delivery": "sync", "retention_sec": _HOUR},
                "second": {"storage": "b", "delivery": "sync", "retention_sec": _HOUR},
            },
            {
                "a": {"factory": SQL_FACTORY, "config": {"db_path": str(db_a)}},
                "b": {"factory": f"{_HERE}:make_toggle_policy", "config": {"db_path": str(db_b)}},
            },
        )
    )
    assert process.record("first", "x", ts=_NOW - 2 * _HOUR) > 0
    assert process.record("second", "x", ts=_NOW - 2 * _HOUR) > 0
    _set_policy(db_a, _hour_policy("first", "second"))
    _set_policy(db_b, _hour_policy("first", "second"))
    _POLICY_RAISES[str(db_b)] = True

    assert _bounded(lambda: process.purge_expired(now=_NOW)) == 1
    assert (_count(db_a, "first"), _count(db_b, "second")) == (0, 1)
    assert process.stats()["sweep_without_policy"] == 1
    assert process.stats()["storages"]["b"]["policy_rev"] == ""

    _POLICY_RAISES[str(db_b)] = False
    assert _bounded(lambda: process.purge_expired(now=_NOW)) == 1
    assert _count(db_b, "second") == 0
    assert process.stats()["sweep_without_policy"] == 1
    assert process.stats()["storages"]["b"]["policy_rev"] == "r1"


def test_narrowed_sweep_reads_only_its_storage_policy(tmp_path, build):
    """Суженный ``journal=``: счётчик растёт только за хранилище этого журнала, соседнее не читается."""
    db_a, db_b = tmp_path / "a.db", tmp_path / "b.db"
    process = build(
        _config(
            # П3 (1.5f): ревизия r1 не своя — берётся больший из (политика, паспорт): срок нужен и паспорту.
            {
                "first": {"storage": "a", "delivery": "sync", "retention_sec": _HOUR},
                "second": {"storage": "b", "delivery": "sync", "retention_sec": _HOUR},
            },
            {
                "a": {"factory": SQL_FACTORY, "config": {"db_path": str(db_a)}},
                "b": {"factory": f"{_HERE}:make_toggle_policy", "config": {"db_path": str(db_b)}},
            },
        )
    )
    assert process.record("first", "x", ts=_NOW - 2 * _HOUR) > 0
    _set_policy(db_a, _hour_policy("first"))
    _POLICY_RAISES[str(db_b)] = True

    assert _bounded(lambda: process.purge_expired(now=_NOW, journal="first")) == 1
    assert process.stats()["sweep_without_policy"] == 0
    assert _bounded(lambda: process.purge_expired(now=_NOW, journal="second")) == 0
    assert process.stats()["sweep_without_policy"] == 1


# -- отказ одного хранилища не мешает уборке другого --------------------------


def test_purge_failure_of_one_storage_does_not_stop_other(tmp_path, build):
    db_a, db_b = tmp_path / "a.db", tmp_path / "b.db"
    # П3 (1.5f): процесс той же ревизии, что опубликованная политика.
    process = build(process_config(db_a, db_b))
    assert process.record("first", "x", ts=_NOW - 2 * _HOUR) > 0
    assert process.record("second", "x", ts=_NOW - 2 * _HOUR) > 0
    section = {"factory": SINK_FACTORY, "config": process_config(db_a, db_b)}
    assert _bounded(lambda: policy.publish_policy(section))["published"] == ["a", "b"]
    _PURGE_RAISES[str(db_a)] = True

    assert _bounded(lambda: process.purge_expired(now=_NOW)) == 1
    assert (_count(db_a, "first"), _count(db_b, "second")) == (1, 0)
    assert process.stats()["sweep_without_policy"] == 0


def process_config(db_a, db_b) -> dict:
    return _config(
        {
            "first": {"storage": "a", "delivery": "sync", "retention_sec": _HOUR},
            "second": {"storage": "b", "delivery": "sync", "retention_sec": _HOUR},
        },
        {
            "a": {"factory": f"{_HERE}:make_toggle_purge", "config": {"db_path": str(db_a)}},
            "b": {"factory": SQL_FACTORY, "config": {"db_path": str(db_b)}},
        },
    )


def test_garbage_or_bad_policy_deletes_nothing(tmp_path, build):
    """``policy()`` не dict — как «политики нет»; негодные значения в политике — «без срока», не «всё»."""
    db_a, db_b = tmp_path / "a.db", tmp_path / "b.db"
    process = build(
        _config(
            {"first": {"storage": "a", "delivery": "sync"}, "second": {"storage": "b", "delivery": "sync"}},
            {
                "a": {"factory": f"{_HERE}:make_garbage_policy", "config": {"db_path": str(db_a)}},
                "b": {"factory": SQL_FACTORY, "config": {"db_path": str(db_b)}},
            },
        )
    )
    assert process.record("first", "x", ts=_NOW - 2 * _HOUR) > 0
    assert process.record("second", "x", ts=_NOW - 2 * _HOUR) > 0
    _set_policy(db_b, {"rev": "r", "journals": {"second": {"retention_sec": "3600", "cap_rows": True}}})

    assert _bounded(lambda: process.purge_expired(now=_NOW)) == 0
    assert (_count(db_a, "first"), _count(db_b, "second")) == (1, 1)
    assert process.stats()["sweep_without_policy"] == 1


# -- память — свой паспорт, как до 1.5 -----------------------------------------


def test_memory_storage_purges_by_own_passport_without_policy(build):
    process = build(
        _config(
            {"memo": {"storage": "m", "delivery": "sync", "retention_sec": _HOUR}},
            {"m": {"factory": MEMORY_FACTORY, "config": {}}},
            default="m",
        )
    )
    assert process.record("memo", "old", ts=_NOW - 2 * _HOUR) > 0
    assert process.record("memo", "fresh", ts=_NOW) > 0

    assert _bounded(lambda: process.purge_expired(now=_NOW)) == 1
    assert [r["event"] for r in process.read({"journal": "memo"})["records"]] == ["fresh"]
    assert process.stats()["sweep_without_policy"] == 0


# -- чистота разрешения --------------------------------------------------------


def test_resolve_result_shares_no_objects_with_inputs():
    l1 = {"factory": SINK_FACTORY, "config": {"storages": {"a": {"factory": SQL_FACTORY, "config": {"db_path": "x"}}}}}
    recipe = {"config": {"journals": {"j": {"columns": ["c"]}}}}
    l1_copy, recipe_copy = copy.deepcopy(l1), copy.deepcopy(recipe)

    resolved = policy.resolve_journal_config(l1, recipe)
    resolved["config"]["storages"]["a"]["config"]["db_path"] = "changed"
    resolved["config"]["journals"]["j"]["columns"].append("d")

    assert (l1, recipe) == (l1_copy, recipe_copy)
    assert policy.resolve_journal_config("not a dict", None) == {}


def test_old_form_recipe_changes_only_retention(tmp_path):
    """Рецепт старой формы поверх непустого L1 меняет только названное в нём (поправка 71).

    Срок журнала из L1 не переводит его в ``main``/``sync``; новое имя — паспорт перевода;
    ``db_path`` — только ``storages.main.config.db_path``, фабрика L1 прежняя.
    """
    main_db, hot_db = str(tmp_path / "main.db"), str(tmp_path / "hot.db")
    l1 = {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {
                "main": {"factory": SQL_FACTORY, "config": {"db_path": main_db}},
                "hot": {"factory": SQL_FACTORY, "config": {"db_path": hot_db}},
            },
            "journals": {"device_command": {"storage": "hot", "delivery": "queued", "retention_sec": 7776000}},
        },
    }

    config = policy.resolve_journal_config(l1, {"config": {"retention_sec": {"device_command": 100, "newkind": 50}}})[
        "config"
    ]
    assert config["journals"] == {
        "device_command": {"storage": "hot", "delivery": "queued", "retention_sec": 100.0},
        "newkind": {"storage": "main", "delivery": "sync", "retention_sec": 50.0},
    }
    assert config["storages"] == {
        "main": {"factory": SQL_FACTORY, "config": {"db_path": main_db}},
        "hot": {"factory": SQL_FACTORY, "config": {"db_path": hot_db}},
    }
    assert config["default_storage"] == "main"

    config = policy.resolve_journal_config(l1, {"config": {"db_path": "x.db"}})["config"]
    assert config["storages"]["main"] == {"factory": SQL_FACTORY, "config": {"db_path": "x.db"}}
    assert config["storages"]["hot"] == {"factory": SQL_FACTORY, "config": {"db_path": hot_db}}
    assert config["journals"] == {
        "device_command": {"storage": "hot", "delivery": "queued", "retention_sec": 7776000},
    }
    assert config["default_storage"] == "main"


# -- поправка 72: публикация и рецепт старой формы ------------------------------

_YEAR = 31_536_000


def _stored_policy(path) -> dict:
    store = make_journal_storage({"db_path": str(path)})
    try:
        return store.policy()
    finally:
        store.close()


def test_infinite_retention_does_not_cancel_publish(tmp_path, build):
    """Срок ``.inf`` уходит в политику как «без срока», а не отменяет всю публикацию (поправка 72).

    Иначе ``set_policy`` (``allow_nan=False``) бросает, остаётся прежняя политика (1 год), и уборка
    удаляет ``audit``, который велено хранить без срока.
    """
    db = tmp_path / "documents.db"
    storages = {"main": {"factory": SQL_FACTORY, "config": {"db_path": str(db)}}}
    first = {
        "factory": SINK_FACTORY,
        "config": _config(
            {
                "audit": {"delivery": "sync", "retention_sec": _YEAR},
                "verdict": {"delivery": "sync", "retention_sec": _YEAR},
            },
            storages,
            default="main",
        ),
    }
    second = {
        "factory": SINK_FACTORY,
        "config": _config(
            {
                "audit": {"delivery": "sync", "retention_sec": float("inf")},
                "verdict": {"delivery": "sync", "retention_sec": 10 * _YEAR},
            },
            storages,
            default="main",
        ),
    }
    assert _bounded(lambda: policy.publish_policy(first))["published"] == ["main"]
    process = build(second["config"])
    assert process.record("audit", "set", ts=_NOW) > 0
    assert process.record("verdict", "set", ts=_NOW) > 0

    assert _bounded(lambda: policy.publish_policy(second)) == {"published": ["main"], "failed": {}, "bad_routes": []}
    assert _stored_policy(db)["journals"] == {
        "audit": {"retention_sec": None, "cap_rows": None},
        "verdict": {"retention_sec": 315360000.0, "cap_rows": None},
    }
    assert _bounded(lambda: process.purge_expired(now=_NOW + 2 * _YEAR)) == 0
    assert (_count(db, "audit"), _count(db, "verdict")) == (1, 1)


def test_old_form_recipe_explicit_passport_keeps_recipe_retention():
    """Явный паспорт рецепта без срока не отменяет ``retention_sec.<имя>`` того же рецепта (поправка 72)."""
    l1 = {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {"main": {"factory": SQL_FACTORY, "config": {"db_path": "m.db"}}},
            "journals": {"audit": {"storage": "main", "delivery": "sync", "retention_sec": _YEAR, "title": "Аудит"}},
        },
    }

    recipe = {"config": {"retention_sec": {"audit": 63072000}, "journals": {"audit": {"cap_rows": 1000}}}}
    journals = policy.resolve_journal_config(l1, recipe)["config"]["journals"]
    assert journals == {
        "audit": {
            "storage": "main",
            "delivery": "sync",
            "retention_sec": 63072000.0,
            "cap_rows": 1000,
            "title": "Аудит",
        },
    }

    # Явный паспорт сам задаёт срок — действует он.
    recipe = {"config": {"retention_sec": {"audit": 63072000}, "journals": {"audit": {"retention_sec": 100}}}}
    journals = policy.resolve_journal_config(l1, recipe)["config"]["journals"]
    assert journals["audit"] == {"storage": "main", "delivery": "sync", "retention_sec": 100, "title": "Аудит"}

    # Имени нет в L1 — явный паспорт заменяет порождённый, как раньше.
    recipe = {"config": {"retention_sec": {"newkind": 50}, "journals": {"newkind": {"cap_rows": 5}}}}
    journals = policy.resolve_journal_config(l1, recipe)["config"]["journals"]
    assert journals["newkind"] == {"cap_rows": 5}


def test_old_form_recipe_over_app_without_storages_is_whole(build):
    """L1 без ``storages`` после перевода — «пуст»: рецепт старой формы переводится целиком (поправка 72)."""
    l1 = {"factory": SINK_FACTORY, "config": {"node": "line1"}}
    recipe = {"config": {"retention_sec": {"audit": _YEAR}}}

    resolved = policy.resolve_journal_config(l1, recipe)

    assert {**resolved, "config": {k: v for k, v in resolved["config"].items() if k != "l1_fallback"}} == {
        "factory": SINK_FACTORY,
        "config": {
            "node": "line1",
            "default_storage": "main",
            "storages": {"main": {"factory": SQL_FACTORY, "config": {}}},
            "journals": {"audit": {"storage": "main", "delivery": "sync", "retention_sec": 31536000.0}},
        },
    }
    journal = build(resolved["config"])  # cwd — временный каталог теста: путь по умолчанию data/documents.db там
    assert journal.passport("audit")["storage"] == "main"
    assert journal.record("audit", "set", ts=_NOW) > 0
    assert _count("data/documents.db", "audit") == 1


def test_old_form_recipe_over_app_without_main_storage():
    """L1 без ``storages.main``: ключи SQL рецепта добавляют ``main`` целиком; один ``retention_sec`` — нет."""
    l1 = {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "hot",
            "storages": {"hot": {"factory": SQL_FACTORY, "config": {"db_path": "hot.db"}}},
            "journals": {"device_command": {"storage": "hot", "delivery": "queued"}},
        },
    }

    config = policy.resolve_journal_config(l1, {"config": {"db_path": "x.db"}})["config"]
    assert config["storages"] == {
        "hot": {"factory": SQL_FACTORY, "config": {"db_path": "hot.db"}},
        "main": {"factory": SQL_FACTORY, "config": {"db_path": "x.db"}},
    }
    assert config["default_storage"] == "hot"

    config = policy.resolve_journal_config(l1, {"config": {"retention_sec": {"newkind": 50}}})["config"]
    assert config["storages"] == {"hot": {"factory": SQL_FACTORY, "config": {"db_path": "hot.db"}}}
    assert config["default_storage"] == "hot"
    assert config["journals"]["newkind"] == {"storage": "main", "delivery": "sync", "retention_sec": 50.0}
