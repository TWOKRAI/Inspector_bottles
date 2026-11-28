"""Опасности 1.5c (авторские тесты исполнителя; приёмка — ``test_journal_launch_config.py``).

Все базы — в ``tmp_path``, текущий каталог — ``tmp_path``: относительные ``data/*.db`` из
``system.yaml`` не попадают в ``data/`` репозитория. Процессы не запускаются.
"""

from __future__ import annotations

import copy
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
    assert launcher.journal_documents == expected
    assert _proc_documents(launcher) == {"worker_probe": expected, "ProcessManager": expected}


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
    assert [p["config"]["journals"]["audit"]["retention_sec"] for p in published] == [5000]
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

    published = _fake_publish(monkeypatch)
    orchestrator = _switch_orchestrator(tmp_path)
    ok = lambda _bp: {"success": True, "rolled_back": False}  # noqa: E731
    bad = lambda _bp: {"success": False, "rolled_back": True}  # noqa: E731

    apply_topology_with_display_reload(orchestrator, _recipe(5000), ok)
    apply_topology_with_display_reload(orchestrator, _recipe(6000), bad)
    apply_topology_with_display_reload(orchestrator, _recipe(7000), bad)

    retention = [p["config"]["journals"]["audit"]["retention_sec"] for p in published]
    assert retention == [5000, 6000, 5000, 7000, 5000]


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
    assert published == [_documents(tmp_path)]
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
