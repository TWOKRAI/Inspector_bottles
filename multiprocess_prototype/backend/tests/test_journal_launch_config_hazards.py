"""Опасности 1.5c (авторские тесты исполнителя; приёмка — ``test_journal_launch_config.py``).

Все базы — в ``tmp_path``, текущий каталог — ``tmp_path``: относительные ``data/*.db`` из
``system.yaml`` не попадают в ``data/`` репозитория. Процессы не запускаются.
"""

from __future__ import annotations

import copy
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
APP_YAML = PROJECT_ROOT / "multiprocess_prototype" / "app.yaml"
JOURNAL_FACTORY = "Services.journal.wiring:make_journal_sink"
STORE_FACTORY = "Services.documents.wiring:make_journal_storage"


@pytest.fixture(autouse=True)
def _isolation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("MPF_APP_NAME", "INSPECTOR_LOG_DIR"):
        monkeypatch.setenv(key, "probe")
        monkeypatch.delenv(key)


def _fake_publish(monkeypatch, report: dict | None = None) -> list:
    calls: list = []

    def fake(resolved):
        calls.append(copy.deepcopy(resolved))
        return report or {"published": [], "failed": {}, "bad_routes": []}

    monkeypatch.setattr("Services.journal.policy.publish_policy", fake)
    return calls


def _no_fallback(section: Any) -> Any:
    """Секция ``documents`` без ``config.l1_fallback``: его кладёт разрешение при любом рецепте поверх L1 (1.5a)."""
    if not isinstance(section, dict) or not isinstance(section.get("config"), dict):
        return section
    return {**section, "config": {k: v for k, v in section["config"].items() if k != "l1_fallback"}}


def _documents(tmp_path: Path, audit_retention: int = 1000) -> dict:
    data = tmp_path / "data"
    return {
        "factory": JOURNAL_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {
                "main": {"factory": STORE_FACTORY, "config": {"db_path": str(data / "documents.db")}},
                "hot": {"factory": STORE_FACTORY, "config": {"db_path": str(data / "journal_hot.db")}},
            },
            "journals": {
                "audit": {"storage": "main", "delivery": "sync", "retention_sec": audit_retention, "cap_rows": 10},
                "device_command": {"storage": "hot", "delivery": "queued", "retention_sec": 2000, "cap_rows": 20},
            },
            "purge_interval_sec": 3600,
        },
    }


def _manifest(tmp_path: Path, documents: dict | None, recipe_observability: dict | None) -> Path:
    observability: dict[str, Any] = {"log_level": "INFO"}
    if documents is not None:
        observability["documents"] = documents
    (tmp_path / "system.yaml").write_text(
        yaml.safe_dump(
            {
                "system": {"log_dir": str(tmp_path / "logs")},
                "discovery": {"auto_discover": False},
                "observability": observability,
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    recipe: dict[str, Any] = {
        "name": "probe_recipe",
        "blueprint": {
            "processes": [
                {
                    "process_name": "worker_probe",
                    "process_class": "multiprocess_prototype.generic_process_app.GenericProcessApp",
                    "plugins": [],
                }
            ]
        },
    }
    if recipe_observability is not None:
        recipe["observability"] = recipe_observability
    (tmp_path / "probe_recipe.yaml").write_text(yaml.safe_dump(recipe, allow_unicode=True), encoding="utf-8")
    manifest = tmp_path / "app.yaml"
    manifest.write_text(
        "name: Probe\nsystem: system.yaml\npipeline: probe_recipe.yaml\nrecipes: recipes\n", encoding="utf-8"
    )
    return manifest


def _proc_documents(launcher) -> dict[str, Any]:
    out = {name: proc["config"]["observability_app"].get("documents") for name, proc in launcher._processes}
    out["ProcessManager"] = launcher._orchestrator_config["observability_app"].get("documents")
    return out


# ---------------------------------------------------------------------------
# Фабрика launcher'а: настоящие объекты
# ---------------------------------------------------------------------------


def test_real_app_every_process_and_pm_get_what_factory_publishes(monkeypatch) -> None:
    """Настоящий ``app.yaml`` и ``system.yaml``: опубликовано ровно то, что получил каждый процесс и PM.

    Опасность: фабрика публикует одно, процессы получают другое (две сборки секции) — уборка
    по политике разойдётся с тем, что процесс показывает в ``introspect``.
    """
    from multiprocess_prototype.main import _prototype_launcher_factory

    published = _fake_publish(monkeypatch)
    launcher = _prototype_launcher_factory(SimpleNamespace(source=APP_YAML), "phone_sketch", headless=True)

    assert len(published) == 1
    assert published[0]["factory"] == JOURNAL_FACTORY
    assert sorted(published[0]["config"]["storages"]) == ["hot", "main"]
    docs = _proc_documents(launcher)
    assert len(docs) > 2
    assert {name: value == published[0] for name, value in docs.items()} == {name: True for name in docs}
    for name, proc in launcher._processes:
        assert "documents" not in proc["config"].get("observability_override", {}), name


def test_real_publish_does_not_change_what_processes_get(tmp_path) -> None:
    """Настоящая публикация в ``tmp_path`` не меняет секцию, которую процессы унесут при spawn.

    ``journal_documents`` и ``observability_app.documents`` процессов — один объект; публикация,
    мутирующая вход (перевод старой формы на месте), дала бы процессам не тот конфиг.
    """
    from multiprocess_prototype.main import _prototype_launcher_factory

    manifest = _manifest(
        tmp_path, _documents(tmp_path), {"documents": {"config": {"journals": {"audit": {"retention_sec": 5000}}}}}
    )
    launcher = _prototype_launcher_factory(SimpleNamespace(source=manifest), None, headless=True)

    expected = _documents(tmp_path, audit_retention=5000)
    assert (tmp_path / "data" / "documents.db").exists()
    assert _no_fallback(launcher.journal_documents) == expected
    assert {name: _no_fallback(d) for name, d in _proc_documents(launcher).items()} == {
        "worker_probe": expected,
        "ProcessManager": expected,
    }


def test_factory_without_journal_section_creates_no_files(tmp_path) -> None:
    """Секции журнала нет ни в L1, ни в рецепте: ``journal_documents == {}``, на диске ничего."""
    from multiprocess_prototype.main import _prototype_launcher_factory

    manifest = _manifest(tmp_path, None, None)
    launcher = _prototype_launcher_factory(SimpleNamespace(source=manifest), None, headless=True)

    assert launcher.journal_documents == {}
    assert not (tmp_path / "data").exists()


# ---------------------------------------------------------------------------
# Смена топологии
# ---------------------------------------------------------------------------


class _Orchestrator:
    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config
        self.warnings: list[str] = []

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._config.get(key, default)

    def _log_info(self, *args: Any, **kwargs: Any) -> None: ...

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        self.warnings.append(message)


def _switch_orchestrator(tmp_path: Path) -> _Orchestrator:
    return _Orchestrator(
        {
            "sys_config": {"observability": {"documents": _documents(tmp_path)}},
            "observability_app": {"documents": _documents(tmp_path)},
        }
    )


def _recipe(retention: int) -> dict:
    return {
        "name": "r",
        "blueprint": {"processes": []},
        "observability": {"documents": {"config": {"journals": {"audit": {"retention_sec": retention}}}}},
    }


def test_switch_publish_refusals_are_logged_and_apply_proceeds(tmp_path, monkeypatch) -> None:
    """Отказ хранилища и плохая цель — строки лога с именем и классом; смена топологии идёт."""
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    published = _fake_publish(
        monkeypatch, {"published": ["main"], "failed": {"hot_probe": "PermissionError"}, "bad_routes": ["ghost_target"]}
    )
    orchestrator = _switch_orchestrator(tmp_path)
    applied: list = []

    result = apply_topology_with_display_reload(
        orchestrator, _recipe(5000), lambda bp: applied.append(bp) or {"success": True, "rolled_back": False}
    )

    assert result == {"success": True, "rolled_back": False}
    assert len(applied) == 1
    assert [p["config"]["journals"]["audit"]["retention_sec"] for p in published] == [5000, 5000]
    joined = "\n".join(orchestrator.warnings)
    assert "hot_probe" in joined and "PermissionError" in joined
    assert "ghost_target" in joined


def test_switch_interrupt_still_restores_previous_policy(tmp_path, monkeypatch) -> None:
    """Не только ``Exception``: прерванная смена (``KeyboardInterrupt``) тоже возвращает прежнюю политику."""
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    published = _fake_publish(monkeypatch)
    orchestrator = _switch_orchestrator(tmp_path)

    def interrupted(_bp):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        apply_topology_with_display_reload(orchestrator, _recipe(5000), interrupted)

    assert [p["config"]["journals"]["audit"]["retention_sec"] for p in published] == [5000, 1000]


def test_failed_switch_does_not_become_previous(tmp_path, monkeypatch) -> None:
    """Неудачная смена не становится «прежней»: следующий откат возвращает последнюю УСПЕШНУЮ."""
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    published = _fake_publish(monkeypatch, {"published": ["main"], "failed": {}, "bad_routes": []})
    orchestrator = _switch_orchestrator(tmp_path)
    ok = lambda _bp: {"success": True, "rolled_back": False}  # noqa: E731
    bad = lambda _bp: {"success": False, "rolled_back": True}  # noqa: E731

    apply_topology_with_display_reload(orchestrator, _recipe(5000), ok)
    apply_topology_with_display_reload(orchestrator, _recipe(6000), bad)
    apply_topology_with_display_reload(orchestrator, _recipe(7000), bad)

    retention = [p["config"]["journals"]["audit"]["retention_sec"] for p in published]
    assert retention == [5000, 5000, 6000, 5000, 7000, 5000]


# ---------------------------------------------------------------------------
# Дыры матрицы поломок (M21, M22): слой приложения смены — только из sys_config
# ---------------------------------------------------------------------------


def test_switch_without_sys_config_publishes_nothing_even_with_full_recipe_section(tmp_path, monkeypatch) -> None:
    """Нет ``sys_config`` → публикации нет, даже если рецепт несёт полную секцию с фабрикой (M21).

    Опасность: без слоя приложения политикой стал бы рецепт сам по себе — его хранилища и сроки,
    без паспортов приложения, и уборка удалила бы по ним то, что приложение велит хранить.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    published = _fake_publish(monkeypatch)
    orchestrator = _Orchestrator({"observability_app": {"documents": _documents(tmp_path)}})
    recipe = {
        "name": "r",
        "blueprint": {"processes": []},
        "observability": {"documents": _documents(tmp_path, audit_retention=5000)},
    }

    result = apply_topology_with_display_reload(
        orchestrator, recipe, lambda _bp: {"success": True, "rolled_back": False}
    )

    assert result == {"success": True, "rolled_back": False}
    assert published == []


def test_switch_takes_app_layer_from_sys_config_not_boot_resolved(tmp_path, monkeypatch) -> None:
    """Старт с рецептом, добавившим журнал и срок → смена на рецепт без ``documents`` (M22).

    ``observability_app.documents`` у PM — уже слитый с рецептом СТАРТА ``resolved``. Возьми смена
    слой приложения оттуда, журнал и срок рецепта старта жили бы во всех следующих сменах.
    Ожидание: у нового процесса и в опубликованной политике — только слой приложения.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _boot, _engine, _patch
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _recipe as _accept_recipe

    boot_extra = {"storage": "hot", "delivery": "queued", "retention_sec": 33, "cap_rows": 3}
    boot_recipe = _accept_recipe({"documents": _patch(audit={"retention_sec": 5000}, boot_extra=boot_extra)})
    launcher = _boot(tmp_path, boot_recipe, _documents(tmp_path))
    pm_config = dict(launcher._orchestrator_config)
    # Предусловие: слой PM действительно несёт рецепт старта (иначе тест ничего не различает).
    assert pm_config["observability_app"]["documents"]["config"]["journals"]["boot_extra"] == boot_extra

    published = _fake_publish(monkeypatch)
    orchestrator = _engine(pm_config)
    plain = _accept_recipe(name="plain_recipe")
    switched = orchestrator._full_replace_planner._proc_dicts_fn(plain)
    result = apply_topology_with_display_reload(
        orchestrator, plain, lambda _bp: {"success": True, "rolled_back": False}
    )

    assert result == {"success": True, "rolled_back": False}
    # Поправка 80: сперва переходная (срок `audit` рецепта старта ещё держится — 5000), затем точная новая.
    assert [p["config"]["journals"]["audit"]["retention_sec"] for p in published] == [5000, 1000]
    assert published[-1] == _documents(tmp_path)
    assert switched["worker_probe"]["config"]["observability_app"]["documents"] == _documents(tmp_path)


def test_switch_does_not_strip_documents_from_callers_topology(tmp_path, monkeypatch) -> None:
    """Плоская топология (``processes`` сверху): ``unwrap_recipe`` отдаёт её саму, без копии (M24).

    Опасность: разрешение, вынимающее ``documents`` из ВХОДА, срезало бы секцию у топологии, которую
    хук дальше отдаёт ``super_apply``: политика опубликована по рецепту, а пересобранные процессы
    получают слой приложения без него.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    _fake_publish(monkeypatch)
    recipe_documents = {"config": {"journals": {"audit": {"retention_sec": 5000}}}}
    topology = {
        "processes": [],
        "observability": {
            "documents": recipe_documents,
            "defaults": {"documents": recipe_documents},
            "processes": {"worker_probe": {"documents": recipe_documents}},
        },
    }
    sent = copy.deepcopy(topology)
    seen: list = []

    apply_topology_with_display_reload(
        _switch_orchestrator(tmp_path), sent, lambda bp: seen.append(copy.deepcopy(bp)) or {"success": True}
    )

    assert seen == [topology]
    assert sent == topology


# ---------------------------------------------------------------------------
# Поправка 80: переходная политика до super_apply (настоящие publish_policy, make_journal_sink, SQLite)
# ---------------------------------------------------------------------------

VERDICT_L1 = {"storage": "main", "delivery": "sync", "retention_sec": 315360000}


def _l1(tmp_path: Path, **journals: dict) -> dict:
    """Слой приложения: ``audit`` 1000 с / 10 строк, ``device_command`` и названные журналы."""
    documents = _documents(tmp_path)
    documents["config"]["journals"].update(copy.deepcopy(journals))
    return documents


def _journal_recipe(**journals: dict) -> dict:
    return {
        "name": "r",
        "blueprint": {"processes": []},
        "observability": {"documents": {"config": {"journals": journals}}},
    }


def _real_orchestrator(documents: dict) -> _Orchestrator:
    return _Orchestrator(
        {"sys_config": {"observability": {"documents": documents}}, "observability_app": {"documents": documents}}
    )


def _file_policy(tmp_path: Path, filename: str = "documents.db") -> dict:
    from Services.documents.wiring import make_journal_storage

    store = make_journal_storage({"db_path": str(tmp_path / "data" / filename)})
    try:
        return store.policy()
    finally:
        store.close()


def _sink(documents: dict):
    from Services.journal.wiring import make_journal_sink

    return make_journal_sink(copy.deepcopy(documents["config"]))


def _rows(journal, name: str) -> int:
    return len(journal.read({"journal": name, "limit": 100})["records"])


def _boot_publish(documents: dict) -> None:
    from Services.journal import policy

    assert policy.publish_policy(documents)["published"] == ["hot", "main"]


@pytest.mark.parametrize("failure", ["rolled-back", "raises"])
def test_rolled_back_switch_deletes_nothing(tmp_path, failure: str) -> None:
    """Отвергнутый рецепт со сроком 1 с не успевает удалить запись ``verdict`` возрастом 100 с."""
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    documents = _l1(tmp_path, verdict=VERDICT_L1)
    _boot_publish(documents)
    journal = _sink(documents)
    try:
        journal.record("verdict", "ok", subject="bottle-1")
        journal.flush()
        sweep_at = time.time() + 100
        inside: list = []

        def failing_apply(_bp):
            inside.append((journal.purge_expired(now=sweep_at), _file_policy(tmp_path)["journals"]["verdict"]))
            if failure == "raises":
                raise RuntimeError("apply broke")
            return {"success": False, "rolled_back": True}

        orchestrator = _real_orchestrator(documents)
        recipe = _journal_recipe(verdict={"retention_sec": 1})
        if failure == "raises":
            with pytest.raises(RuntimeError, match="apply broke"):
                apply_topology_with_display_reload(orchestrator, recipe, failing_apply)
        else:
            apply_topology_with_display_reload(orchestrator, recipe, failing_apply)

        assert inside == [(0, {"retention_sec": 315360000.0, "cap_rows": None})]
        assert _rows(journal, "verdict") == 1
        assert _file_policy(tmp_path)["journals"]["verdict"] == {"retention_sec": 315360000.0, "cap_rows": None}
    finally:
        journal.close()


def test_rolled_back_switch_keeps_rows_over_new_cap(tmp_path) -> None:
    """Отвергнутый рецепт с потолком 1 строка не срезает три записи ``audit`` (потолок прежний — 10)."""
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    documents = _l1(tmp_path)
    _boot_publish(documents)
    journal = _sink(documents)
    try:
        for n in range(3):
            journal.record("audit", "set", subject=f"key-{n}")
        journal.flush()
        inside: list = []

        def failing_apply(_bp):
            inside.append((journal.purge_expired(), _file_policy(tmp_path)["journals"]["audit"]))
            return {"success": False, "rolled_back": True}

        apply_topology_with_display_reload(
            _real_orchestrator(documents), _journal_recipe(audit={"cap_rows": 1}), failing_apply
        )

        assert inside == [(0, {"retention_sec": 1000.0, "cap_rows": 10})]
        assert _rows(journal, "audit") == 3
    finally:
        journal.close()


def test_successful_switch_shortens_on_next_sweep(tmp_path) -> None:
    """Принятое укорочение (срок и потолок) — не внутри ``super_apply``, а со следующего такта пересобранного процесса.

    Процесс, переживший смену, собран со старой ревизией: по П3 (1.5f) он не удаляет больше, чем велит его паспорт
    сборки, и укорочение не применяет (ограничение 1.0 — до перезапуска). Укорочение делает процесс из нового
    разрешения.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import (
        apply_topology_with_display_reload,
        resolve_recipe_journal,
    )
    from Services.journal.wiring import config_revision

    documents = _l1(tmp_path, verdict=VERDICT_L1)
    _boot_publish(documents)
    journal = _sink(documents)
    try:
        journal.record("verdict", "ok", subject="bottle-1")
        for n in range(3):
            journal.record("audit", "set", subject=f"key-{n}")
        journal.flush()
        sweep_at = time.time() + 100
        inside: list = []
        recipe = _journal_recipe(verdict={"retention_sec": 1}, audit={"cap_rows": 1})

        def ok_apply(_bp):
            inside.append(journal.purge_expired(now=sweep_at))
            return {"success": True, "rolled_back": False}

        apply_topology_with_display_reload(_real_orchestrator(documents), recipe, ok_apply)

        resolved = resolve_recipe_journal(documents, recipe["observability"])[0]
        after = _file_policy(tmp_path)
        assert inside == [0]
        assert after["journals"]["verdict"] == {"retention_sec": 1.0, "cap_rows": None}
        assert after["journals"]["audit"] == {"retention_sec": 1000.0, "cap_rows": 1}
        assert after["rev"] == config_revision(resolved["config"])
        # Переживший смену процесс (старая ревизия, П3): укорочение не действует, записи на месте.
        assert journal.purge_expired(now=sweep_at) == 0
        assert {"audit": _rows(journal, "audit"), "verdict": _rows(journal, "verdict")} == {"audit": 3, "verdict": 1}
        rebuilt = _sink(resolved)
        try:
            assert rebuilt.purge_expired(now=sweep_at) == 3
            assert rebuilt.stats()["storages"]["main"]["policy_current"] is True
            assert {"audit": _rows(rebuilt, "audit"), "verdict": _rows(rebuilt, "verdict")} == {
                "audit": 1,
                "verdict": 0,
            }
        finally:
            rebuilt.close()
    finally:
        journal.close()


def test_transitional_none_new_journal_and_lengthening(tmp_path) -> None:
    """Прежнее «без срока» и новый журнал — внутри без срока; удлинение рецепта внутри уже действует."""
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    documents = _l1(tmp_path, verdict={"storage": "main", "delivery": "sync"})
    _boot_publish(documents)
    orchestrator = _real_orchestrator(documents)
    inside: list = []

    def ok_apply(_bp):
        inside.append(_file_policy(tmp_path)["journals"])
        return {"success": True, "rolled_back": False}

    extra = {"storage": "main", "delivery": "sync", "retention_sec": 22, "cap_rows": 2}
    apply_topology_with_display_reload(
        orchestrator, _journal_recipe(verdict={"retention_sec": 1}, extra=extra), ok_apply
    )
    first_inside = inside.pop()
    assert first_inside["verdict"] == {"retention_sec": None, "cap_rows": None}
    assert first_inside["extra"] == {"retention_sec": None, "cap_rows": None}
    assert _file_policy(tmp_path)["journals"]["extra"] == {"retention_sec": 22.0, "cap_rows": 2}

    apply_topology_with_display_reload(
        orchestrator, _journal_recipe(audit={"retention_sec": 5000, "cap_rows": 50}), ok_apply
    )
    assert inside.pop()["audit"] == {"retention_sec": 5000.0, "cap_rows": 50}


# ---------------------------------------------------------------------------
# Находки 2 и 3 ревью стадии 5 (поправка 80, п. 4–5)
# ---------------------------------------------------------------------------

FIVE_YEARS = 157680000


@pytest.mark.parametrize("shape", ["flat-topology", "v2-data"])
def test_switch_without_recipe_section_keeps_applied_journal(tmp_path, shape: str) -> None:
    """Вход без раздела рецепта («Перезапустить» редактора, старая форма v2) журнал не меняет.

    После рецепта с ``audit`` 5 лет: политика ``audit`` в файле прежняя, у нового процесса те же ``documents``.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _hook_engine, _patch
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _recipe as _accept_recipe

    orchestrator = _hook_engine(tmp_path)
    ok = lambda _bp: {"success": True, "rolled_back": False}  # noqa: E731
    recipe_a = _accept_recipe({"documents": _patch(audit={"retention_sec": FIVE_YEARS})}, name="recipe_a")
    built_a = orchestrator._full_replace_planner._proc_dicts_fn(recipe_a)["worker_probe"]["config"]
    apply_topology_with_display_reload(orchestrator, recipe_a, ok)
    assert _file_policy(tmp_path)["journals"]["audit"]["retention_sec"] == float(FIVE_YEARS)

    flat = copy.deepcopy(_accept_recipe()["blueprint"])  # ровно ключи graph_to_blueprint: processes (+wires)
    restart = flat if shape == "flat-topology" else {"data": {"blueprint": flat}}
    apply_topology_with_display_reload(orchestrator, restart, ok)

    assert _file_policy(tmp_path)["journals"]["audit"] == {"retention_sec": float(FIVE_YEARS), "cap_rows": 10}
    if shape == "flat-topology":
        rebuilt = orchestrator._full_replace_planner._proc_dicts_fn(flat)["worker_probe"]["config"]
        assert rebuilt["observability_app"]["documents"] == built_a["observability_app"]["documents"]


def test_previous_is_last_success_with_nonempty_published(tmp_path) -> None:
    """A успех → B успех с чужой фабрикой (ничего не опубликовано) → C отказ: в файле политика A, а не C."""
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    documents = _l1(tmp_path)
    _boot_publish(documents)
    orchestrator = _real_orchestrator(documents)
    ok = lambda _bp: {"success": True, "rolled_back": False}  # noqa: E731
    bad = lambda _bp: {"success": False, "rolled_back": True}  # noqa: E731

    apply_topology_with_display_reload(orchestrator, _journal_recipe(audit={"retention_sec": 5000}), ok)
    foreign = {
        "name": "b",
        "blueprint": {"processes": []},
        "observability": {"documents": {"factory": "probe.other:make"}},
    }
    apply_topology_with_display_reload(orchestrator, foreign, ok)
    apply_topology_with_display_reload(orchestrator, _journal_recipe(audit={"retention_sec": 6000}), bad)

    assert _file_policy(tmp_path)["journals"]["audit"] == {"retention_sec": 5000.0, "cap_rows": 10}


# ---------------------------------------------------------------------------
# Ревью круга 2: «прежняя» и «применённый» — разные значения (поправка 80, п. 4 и п. 5)
# ---------------------------------------------------------------------------


def test_rejected_switch_widens_from_last_applied_not_boot_layer(tmp_path) -> None:
    """Переходная считается от ПОСЛЕДНЕЙ ПРИМЕНЁННОЙ, а не от слоя старта PM.

    Успешная смена на ``audit`` 5000 с → отвергнутая смена на ``audit`` 1 с. Строка возрастом 2000 с внутри
    ``super_apply`` не удаляется: переходная держит 5000 с. От слоя старта (1000 с) строка была бы удалена.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    documents = _l1(tmp_path)
    _boot_publish(documents)
    orchestrator = _real_orchestrator(documents)
    journal = _sink(documents)
    try:
        apply_topology_with_display_reload(
            orchestrator, _journal_recipe(audit={"retention_sec": 5000}), lambda _bp: {"success": True}
        )
        journal.record("audit", "set", subject="key-0")
        journal.flush()
        sweep_at = time.time() + 2000
        inside: list = []

        def rejected(_bp):
            inside.append((journal.purge_expired(now=sweep_at), _file_policy(tmp_path)["journals"]["audit"]))
            return {"success": False, "rolled_back": True}

        apply_topology_with_display_reload(orchestrator, _journal_recipe(audit={"retention_sec": 1}), rejected)

        assert inside == [(0, {"retention_sec": 5000.0, "cap_rows": 10})]
        assert _rows(journal, "audit") == 1
    finally:
        journal.close()


@pytest.mark.parametrize("factory", ["", "Services.documents.wiring:make_document_sink"])
def test_flat_restart_after_switch_without_published_keeps_applied_documents(tmp_path, factory: str) -> None:
    """Успешная смена на секцию без журнала (``published`` пуст) → «Перезапустить» (плоский вход).

    «Применённый» обновляется при каждом успехе: пересобранные процессы получают те же ``documents``,
    что у работающих, а не секцию слоя старта.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _hook_engine
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _recipe as _accept_recipe

    orchestrator = _hook_engine(tmp_path)
    build = orchestrator._full_replace_planner._proc_dicts_fn
    recipe = _accept_recipe({"defaults": {"documents": {"factory": factory}}}, name="no_journal")
    running = build(recipe)["worker_probe"]["config"]["observability_app"]["documents"]
    assert running["factory"] == factory  # предусловие: рецепт действительно снял фабрику журнала
    apply_topology_with_display_reload(orchestrator, recipe, lambda _bp: {"success": True, "rolled_back": False})

    flat = copy.deepcopy(_accept_recipe()["blueprint"])
    apply_topology_with_display_reload(orchestrator, flat, lambda _bp: {"success": True, "rolled_back": False})
    rebuilt = build(flat)["worker_probe"]["config"]["observability_app"]["documents"]

    assert rebuilt == running


@pytest.mark.parametrize("failure", ["rolled-back", "raises"])
def test_flat_restart_after_rejected_switch_keeps_applied_documents(tmp_path, failure: str) -> None:
    """Применён рецепт A (``audit`` 5 лет) → отвергнутая смена B (``audit`` 1 с) → «Перезапустить» (плоский вход).

    Отвергнутая смена «применённый» не меняет: пересобранный процесс получает ``documents`` A, как у
    работающих; ни внутри отказа, ни внутри «Перезапустить» уборка строку возрастом 2000 с не удаляет.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _hook_engine, _patch
    from multiprocess_prototype.backend.tests.test_journal_launch_config import _recipe as _accept_recipe

    documents = _documents(tmp_path)
    _boot_publish(documents)
    orchestrator = _hook_engine(tmp_path)
    build = orchestrator._full_replace_planner._proc_dicts_fn
    journal = _sink(documents)
    try:
        recipe_a = _accept_recipe({"documents": _patch(audit={"retention_sec": FIVE_YEARS})}, name="recipe_a")
        running = build(recipe_a)["worker_probe"]["config"]["observability_app"]["documents"]
        apply_topology_with_display_reload(orchestrator, recipe_a, lambda _bp: {"success": True, "rolled_back": False})
        journal.record("audit", "set", subject="key-0")
        journal.flush()
        sweep_at = time.time() + 2000
        inside: list = []

        def rejected(_bp):
            inside.append((journal.purge_expired(now=sweep_at), _file_policy(tmp_path)["journals"]["audit"]))
            if failure == "raises":
                raise RuntimeError("apply broke")
            return {"success": False, "rolled_back": True}

        recipe_b = _accept_recipe({"documents": _patch(audit={"retention_sec": 1})}, name="recipe_b")
        if failure == "raises":
            with pytest.raises(RuntimeError, match="apply broke"):
                apply_topology_with_display_reload(orchestrator, recipe_b, rejected)
        else:
            apply_topology_with_display_reload(orchestrator, recipe_b, rejected)

        flat = copy.deepcopy(_accept_recipe()["blueprint"])
        restart_inside: list = []

        def restart(_bp):
            restart_inside.append(journal.purge_expired(now=sweep_at))
            return {"success": True, "rolled_back": False}

        apply_topology_with_display_reload(orchestrator, flat, restart)
        rebuilt = build(flat)["worker_probe"]["config"]["observability_app"]["documents"]

        five_years = {"retention_sec": float(FIVE_YEARS), "cap_rows": 10}
        assert inside == [(0, five_years)]
        assert restart_inside == [0]
        assert rebuilt == running
        assert _file_policy(tmp_path)["journals"]["audit"] == five_years
        assert (journal.purge_expired(now=sweep_at), _rows(journal, "audit")) == (0, 1)
    finally:
        journal.close()
