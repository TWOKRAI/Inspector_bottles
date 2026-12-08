"""Приёмка 1.5c: включение журнала в приложении (слепые тесты, написаны ДО реализации).

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.5c.md`` и ``contract-v1.md``
«Дополнения поправки 65», части «Приложение» и «Точки подмены и наблюдения для тестов».

Все базы лежат в ``tmp_path``, текущий каталог тоже ``tmp_path``: ``data/`` репозитория не
открывается. Процессы приложения не запускаются: ``build()`` только собирает launcher.

Политика читается прямо из файлов хранилищ (``make_journal_storage(...).policy()``), без
``Services.journal.policy`` — так тесты смены топологии краснеют из-за приложения, а не
из-за отсутствия библиотеки 1.5. Из политики сравнивается ``journals``; ``rev`` не литерал.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SYSTEM_YAML = PROJECT_ROOT / "multiprocess_prototype" / "backend" / "config" / "system.yaml"

JOURNAL_FACTORY = "Services.journal.wiring:make_journal_sink"
STORE_FACTORY = "Services.documents.wiring:make_journal_storage"
GENERIC_CLASS = "multiprocess_prototype.generic_process_app.GenericProcessApp"

#: Политика «до» — заведомо чужая: любая публикация приложения её заменяет.
SEED_JOURNALS = {"seed_journal": {"retention_sec": 1, "cap_rows": 1}}


@pytest.fixture(autouse=True)
def _isolation(tmp_path, monkeypatch):
    """Относительные пути — в ``tmp_path``; env, который пишет ``build()``, откатывается."""
    monkeypatch.chdir(tmp_path)
    for key in ("MPF_APP_NAME", "INSPECTOR_LOG_DIR"):
        monkeypatch.setenv(key, "probe")
        monkeypatch.delenv(key)


# ---------------------------------------------------------------------------
# Литералы и сборка
# ---------------------------------------------------------------------------


def _documents(
    tmp_path: Path,
    *,
    audit_retention: int = 1000,
    audit_cap: int = 10,
    device_cap: int = 20,
    extra: dict[str, dict] | None = None,
) -> dict:
    """Секция ``documents`` литералом. Без аргументов это слой L1 из ``system.yaml``."""
    data = tmp_path / "data"
    journals = {
        "audit": {"storage": "main", "delivery": "sync", "retention_sec": audit_retention, "cap_rows": audit_cap},
        "device_command": {"storage": "hot", "delivery": "queued", "retention_sec": 2000, "cap_rows": device_cap},
    }
    journals.update(copy.deepcopy(extra or {}))
    return {
        "factory": JOURNAL_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {
                "main": {"factory": STORE_FACTORY, "config": {"db_path": str(data / "documents.db")}},
                "hot": {"factory": STORE_FACTORY, "config": {"db_path": str(data / "journal_hot.db")}},
            },
            "journals": journals,
            "purge_interval_sec": 3600,
        },
    }


def _patch(**journals: dict) -> dict:
    """Дельта рецепта: ``{config: {journals: ...}}``."""
    return {"config": {"journals": journals}}


def _recipe(observability: dict | None = None, *, displays: bool = False, name: str = "probe_recipe") -> dict:
    """Сырой рецепт (форма GUI): ``blueprint`` вложен, ``observability`` на верхнем уровне."""
    raw: dict[str, Any] = {
        "name": name,
        "blueprint": {
            "processes": [
                {"process_name": "cam_probe", "process_class": GENERIC_CLASS, "plugins": []},
                {"process_name": "worker_probe", "process_class": GENERIC_CLASS, "plugins": []},
            ]
        },
    }
    if observability is not None:
        raw["observability"] = observability
    if displays:
        # Явно пустой список определений: вторая ветка хука (без раннего return).
        raw["blueprint"]["display_definitions"] = []
    return raw


def _recipe_with_both_places() -> dict:
    """``documents`` в ``defaults`` и в ``processes[x]`` (в том числе у оркестратора)."""
    return _recipe(
        {
            "defaults": {"documents": _patch(audit={"retention_sec": 5000})},
            "processes": {
                "cam_probe": {"log_level": "DEBUG", "documents": _patch(audit={"retention_sec": 7})},
                "ProcessManager": {"documents": _patch(audit={"retention_sec": 9})},
            },
        }
    )


def _sys_config(tmp_path: Path, documents: dict | None):
    from multiprocess_prototype.backend.config.schemas import load_system_config

    observability: dict[str, Any] = {"log_level": "INFO"}
    if documents is not None:
        observability["documents"] = documents
    path = tmp_path / "system.yaml"
    path.write_text(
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
    return load_system_config(path), path


def _boot(tmp_path: Path, recipe: dict, documents: dict | None):
    """Настоящий ``SystemBuilder(...).build()`` над ``system.yaml`` и рецептом из ``tmp_path``."""
    from multiprocess_prototype.backend.launch import SystemBuilder, load_topology_dict

    sys_config, system_path = _sys_config(tmp_path, documents)
    recipe_path = tmp_path / "probe_recipe.yaml"
    recipe_path.write_text(yaml.safe_dump(recipe, allow_unicode=True), encoding="utf-8")
    return SystemBuilder(
        sys_config=sys_config,
        blueprint=load_topology_dict(recipe_path),
        topology_path=recipe_path,
        system_path=system_path,
    ).build()


def _effective_documents(config: dict) -> dict | None:
    """То, что получит процесс после слияния своих слоёв L1 и L2."""
    from multiprocess_framework.modules.process_module.configs.observability_layers import ObservabilityLayers

    layers = ObservabilityLayers(app=config["observability_app"], recipe=config.get("observability_override", {}))
    return layers.resolve().get("documents")


def _no_fallback(section: Any) -> Any:
    """Секция ``documents`` без ``config.l1_fallback``: его кладёт разрешение при любом рецепте поверх L1 (1.5a)."""
    if not isinstance(section, dict) or not isinstance(section.get("config"), dict):
        return section
    return {**section, "config": {k: v for k, v in section["config"].items() if k != "l1_fallback"}}


def _assert_documents(config: dict, expected: dict, where: str) -> None:
    assert _no_fallback(config["observability_app"]["documents"]) == expected, f"{where}: observability_app.documents"
    assert "documents" not in config.get("observability_override", {}), f"{where}: documents остался в слое L2"
    assert _no_fallback(_effective_documents(config)) == expected, f"{where}: documents после слияния слоёв"


# ---------------------------------------------------------------------------
# Смена топологии: дублёр оркестратора с НАСТОЯЩИМ TopologyManager и чтение файлов
# ---------------------------------------------------------------------------


class _Orchestrator:
    """Только поверхность оркестратора; планировщик, ассемблер и TopologyManager настоящие."""

    def __init__(self, config: dict[str, Any]) -> None:
        from multiprocess_framework.modules.process_manager_module.process.topology_manager import TopologyManager

        self._config = config
        self.logger_manager = None
        self.error_manager = None
        self.stats_manager = None
        self._topology_manager = TopologyManager()
        self._topology_manager.initialize()
        self._full_replace_planner = None

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._config.get(key, default)

    def _log_info(self, *args: Any, **kwargs: Any) -> None: ...

    def _log_warning(self, *args: Any, **kwargs: Any) -> None: ...

    def _log_error(self, *args: Any, **kwargs: Any) -> None: ...

    def _get_protected_names(self) -> set[str]:
        return set()

    def _topology_current_names(self) -> set[str]:
        return set()

    def live_process_config(self, name: str) -> dict | None:
        return None


def _engine(config: dict[str, Any]) -> _Orchestrator:
    from multiprocess_prototype.backend.orchestrator_hooks import configure_topology_engine

    orchestrator = _Orchestrator(config)
    configure_topology_engine(orchestrator)
    assert orchestrator._full_replace_planner is not None
    return orchestrator


def _hook_engine(tmp_path: Path, *, boot_app: bool = True) -> _Orchestrator:
    """Оркестратор, каким его видит PM после старта: ``sys_config`` (L1) и свой ``observability_app``."""
    from multiprocess_prototype.backend.launch import sys_config_for_orchestrator

    sys_config, _ = _sys_config(tmp_path, _documents(tmp_path))
    config: dict[str, Any] = {"sys_config": sys_config_for_orchestrator(sys_config)}
    if boot_app:
        config["observability_app"] = {"documents": _documents(tmp_path)}
    return _engine(config)


def _apply(orchestrator: _Orchestrator, blueprint: dict | None, super_apply=None) -> dict:
    from multiprocess_prototype.backend.orchestrator_hooks import apply_topology_with_display_reload

    return apply_topology_with_display_reload(
        orchestrator, blueprint, super_apply or (lambda _bp: {"success": True, "rolled_back": False})
    )


@pytest.fixture
def _fake_display_registry(monkeypatch):
    """Ветка с ``display_definitions`` трогает общий DisplayRegistry — подменить."""

    class _Registry:
        def list(self) -> list:
            return []

        def reload(self, defs: list) -> None: ...

    monkeypatch.setattr("multiprocess_framework.modules.display_module.DisplayRegistry", _Registry)


def _open_store(path: Path):
    from Services.documents.wiring import make_journal_storage

    return make_journal_storage({"db_path": str(path)})


def _policies(tmp_path: Path) -> dict[str, dict]:
    """``journals`` политики обоих файлов: ``{"main": ..., "hot": ...}``."""
    out = {}
    for name, filename in (("main", "documents.db"), ("hot", "journal_hot.db")):
        store = _open_store(tmp_path / "data" / filename)
        try:
            out[name] = store.policy().get("journals", {})
        finally:
            store.close()
    return out


def _seed_policies(tmp_path: Path) -> None:
    for filename in ("documents.db", "journal_hot.db"):
        store = _open_store(tmp_path / "data" / filename)
        try:
            store.set_policy({"rev": "seed", "journals": SEED_JOURNALS})
        finally:
            store.close()


def _in_both(journals: dict) -> dict[str, dict]:
    """Каждое общее хранилище получает политику со ВСЕМИ журналами."""
    return {"main": journals, "hot": journals}


SEEDED = _in_both(SEED_JOURNALS)

# retention_sec/cap_rows по журналам — литералы публикаций.
BOOT_JOURNALS = {
    "audit": {"retention_sec": 1000, "cap_rows": 10},
    "device_command": {"retention_sec": 2000, "cap_rows": 20},
}
FIRST_JOURNALS = {
    "audit": {"retention_sec": 5000, "cap_rows": 10},
    "device_command": {"retention_sec": 2000, "cap_rows": 20},
}
SECOND_JOURNALS = {
    "audit": {"retention_sec": 6000, "cap_rows": 10},
    "device_command": {"retention_sec": 2000, "cap_rows": 20},
}


def _first_recipe(*, displays: bool = False) -> dict:
    return _recipe({"documents": _patch(audit={"retention_sec": 5000})}, displays=displays)


def _second_recipe(*, displays: bool = False) -> dict:
    return _recipe({"documents": _patch(audit={"retention_sec": 6000})}, displays=displays, name="second_recipe")


# ---------------------------------------------------------------------------
# Старт
# ---------------------------------------------------------------------------


def test_every_process_gets_same_documents_section(tmp_path, capsys) -> None:
    launcher = _boot(tmp_path, _recipe_with_both_places(), _documents(tmp_path))
    err = capsys.readouterr().err

    expected = _documents(tmp_path, audit_retention=5000)
    processes = dict(launcher._processes)
    assert sorted(processes) == ["cam_probe", "worker_probe"]
    for name in ("cam_probe", "worker_probe"):
        _assert_documents(processes[name]["config"], expected, name)
    _assert_documents(launcher._orchestrator_config, expected, "ProcessManager")

    # Вынимается только documents: прочие ключи слоя процесса на месте.
    assert processes["cam_probe"]["config"]["observability_override"] == {"log_level": "DEBUG"}
    # Отброшенный processes[x].documents назван по имени процесса; сосед без него не назван.
    assert "cam_probe" in err
    assert "ProcessManager" in err
    assert "worker_probe" not in err


def test_system_yaml_enables_journal_factory() -> None:
    raw = yaml.safe_load(SYSTEM_YAML.read_text(encoding="utf-8"))

    assert raw["observability"]["documents"] == {
        "factory": "Services.journal.wiring:make_journal_sink",
        "config": {
            "default_storage": "main",
            "undeclared": "reject",
            "ts_past_max_sec": 604800,
            "ts_future_max_sec": 300,
            "storages": {
                "main": {
                    "factory": "Services.documents.wiring:make_journal_storage",
                    "config": {"db_path": "data/documents.db"},
                },
                "hot": {
                    "factory": "Services.documents.wiring:make_journal_storage",
                    "config": {"db_path": "data/journal_hot.db"},
                },
            },
            "journals": {
                "verdict": {
                    "title": "Вердикты",
                    "storage": "main",
                    "delivery": "sync",
                    "retention_sec": 315360000,
                    "protected": True,
                },
                "audit": {
                    "title": "Аудит наблюдаемости",
                    "storage": "main",
                    "delivery": "sync",
                    "retention_sec": 31536000,
                    "protected": True,
                    "columns": ["ts", "process", "summary"],
                },
                "auth_audit": {
                    "title": "Аудит входа",
                    "storage": "main",
                    "delivery": "sync",
                    "retention_sec": 31536000,
                    "protected": True,
                },
                "device_command": {
                    "title": "Команды приборов",
                    "storage": "hot",
                    "delivery": "queued",
                    "queue": 4096,
                    "retention_sec": 7776000,
                    "cap_rows": 500000,
                    "protected": True,
                    "exclude_ops": ["get_telemetry", "jog_hold"],
                    "collapse_events": ["refuse"],
                    "columns": [
                        "ts",
                        "event",
                        "subject",
                        "op",
                        "origin",
                        "author",
                        "outcome",
                        "reason_code",
                        "reason",
                        "repeats",
                        "group",
                    ],
                },
                "user_action": {
                    "title": "Действия пользователя",
                    "storage": "hot",
                    "delivery": "queued",
                    "queue": 1024,
                    "retention_sec": 7776000,
                    "cap_rows": 500000,
                },
                "command_refusal": {
                    "title": "Отказы команд",
                    "storage": "hot",
                    "delivery": "queued",
                    "queue": 1024,
                    "retention_sec": 2592000,
                    "cap_rows": 100000,
                    "protected": True,
                    "collapse_events": ["refuse"],
                    "columns": [
                        "ts",
                        "process",
                        "op",
                        "reason_code",
                        "origin",
                        "author",
                        "subject",
                        "repeats",
                        "group",
                    ],
                },
                "command_unknown": {
                    "title": "Неизвестные команды",
                    "storage": "hot",
                    "delivery": "queued",
                    "queue": 1024,
                    "retention_sec": 2592000,
                    "cap_rows": 20000,
                    "collapse_events": ["refuse"],
                    "columns": ["ts", "process", "op", "origin", "author", "repeats", "group"],
                },
            },
            "commands": {"default": "command_refusal", "unknown": "command_unknown"},
            "groups": {
                "system": {"title": "Система"},
                "system.config": {"title": "Настройка"},
                "system.routing": {"title": "Маршруты"},
                "system.journal": {"title": "Журнал"},
                "devices": {"title": "Приборы"},
            },
            "classify": [
                {"when": {"op": "config.*"}, "group": "system.config"},
                {"when": {"op": "routing.*"}, "group": "system.routing"},
                {"when": {"op": "journal.*"}, "group": "system.journal"},
                {"when": {"op": ["get_all_devices", "robot_point_list"]}, "group": "devices"},
                {"when": {"journal": "device_command"}, "group": "devices"},
            ],
            "purge_interval_sec": 3600,
        },
    }


def test_system_yaml_journal_parses_clean() -> None:
    """1.5k, поправка 94: секция ``system.yaml`` разбирается без брака и ставит группы по ``op``."""
    from Services.journal.wiring import make_journal_sink

    raw = yaml.safe_load(SYSTEM_YAML.read_text(encoding="utf-8"))
    cfg = copy.deepcopy(raw["observability"]["documents"]["config"])
    for name in list(cfg["storages"]):
        cfg["storages"][name] = {"factory": "Services.journal.memory_storage:make", "config": {}}
    journal = make_journal_sink(cfg)
    try:
        stats = journal.stats()
        assert stats["group_rule_bad"] == 0
        assert stats["group_unknown_keys"] == 0
        assert stats["passport_unknown_keys"] == 0
        assert stats["passport_bad_values"] == 0
        assert stats["command_route_bad"] == 0
        assert journal.journals()["commands"]["unknown"] == "command_unknown"

        for op in ("config.reload", "routing.refresh", "journal.read", "robot_point_list"):
            assert journal.record("command_refusal", "refused", op=op) > 0, op
        assert journal.flush(10.0)["pending"] == 0
        page = journal.read({"journal": "command_refusal", "order": [["pos", "asc"]], "limit": 10})

        assert page["error"] is None
        assert [(r["op"], r["group"]) for r in page["records"]] == [
            ("config.reload", "system.config"),
            ("routing.refresh", "system.routing"),
            ("journal.read", "system.journal"),
            ("robot_point_list", "devices"),
        ]
    finally:
        journal.close()


def test_command_refusal_protected_command_unknown_not() -> None:
    """Журнал отказов команд защищён; журнал неизвестных команд - нет."""
    raw = yaml.safe_load(SYSTEM_YAML.read_text(encoding="utf-8"))
    journals = raw["observability"]["documents"]["config"]["journals"]

    assert journals["command_refusal"]["protected"] is True
    assert "protected" not in journals["command_unknown"]


#: Паспорт и маршрут command_refusal без ослабления: литералы из ``system.yaml``, не из кода под тестом.
COMMAND_REFUSAL_HELD = {
    "retention_sec": 2592000.0,
    "cap_rows": 100000,
    "enabled": True,
    "protected": True,
    "commands_default": "command_refusal",
}


def _command_refusal_after_recipe(config_patch: dict) -> dict:
    """Итоговая политика command_refusal: L1 из настоящего ``system.yaml`` ⊕ рецепт, как при старте.

    Смотрим на паспорт живого журнала и на его маршрут команд, а не на литерал в YAML.
    """
    from multiprocess_prototype.backend.orchestrator_hooks import resolve_recipe_journal
    from Services.journal.wiring import make_journal_sink

    raw = yaml.safe_load(SYSTEM_YAML.read_text(encoding="utf-8"))
    layer_l1 = copy.deepcopy(raw["observability"]["documents"])
    resolved, _stripped, _dropped = resolve_recipe_journal(layer_l1, {"documents": {"config": config_patch}})
    cfg = copy.deepcopy(resolved["config"])
    for name in list(cfg["storages"]):
        cfg["storages"][name] = {"factory": "Services.journal.memory_storage:make", "config": {}}
    journal = make_journal_sink(cfg)
    try:
        passport = journal.journals()["journals"]["command_refusal"]["passport"]
        return {
            "retention_sec": passport["retention_sec"],
            "cap_rows": passport["cap_rows"],
            "enabled": passport["enabled"],
            "protected": passport["protected"],
            "commands_default": journal.journals()["commands"]["default"],
        }
    finally:
        journal.close()


@pytest.mark.parametrize(
    "journals_patch",
    [
        pytest.param({"journals": {"command_refusal": {"retention_sec": 1}}}, id="retention-1"),
        pytest.param({"journals": {"command_refusal": {"retention_sec": 0}}}, id="retention-0"),
        pytest.param({"journals": {"command_refusal": {"cap_rows": 10}}}, id="cap-10"),
        pytest.param({"journals": {"command_refusal": {"cap_rows": 0}}}, id="cap-0"),
        pytest.param({"journals": {"command_refusal": {"enabled": False}}}, id="enabled-false"),
        pytest.param({"journals": {"command_refusal": {"protected": False}}}, id="protected-false"),
        pytest.param({"commands": {"default": "user_action"}}, id="commands-default-user_action"),
    ],
)
def test_recipe_cannot_weaken_command_refusal(journals_patch: dict) -> None:
    """Рецепт не укорачивает срок, не урезает потолок, не выключает и не снимает защиту; маршрут не уводит."""
    assert _command_refusal_after_recipe(journals_patch) == COMMAND_REFUSAL_HELD


def test_recipe_can_raise_command_refusal_retention() -> None:
    """Контроль: пол не глушит всё подряд — повышение срока принимается."""
    patch = {"journals": {"command_refusal": {"retention_sec": 5000000}}}

    assert _command_refusal_after_recipe(patch) == {**COMMAND_REFUSAL_HELD, "retention_sec": 5000000.0}


@pytest.mark.parametrize(
    ("observability", "audit_retention", "device_cap"),
    [
        pytest.param({"documents": _patch(audit={"retention_sec": 3000})}, 3000, 20, id="short"),
        pytest.param({"defaults": {"documents": _patch(audit={"retention_sec": 5000})}}, 5000, 20, id="defaults"),
        pytest.param(
            {
                "documents": _patch(audit={"retention_sec": 3000}, device_command={"cap_rows": 44}),
                "defaults": {"documents": _patch(audit={"retention_sec": 5000})},
            },
            5000,
            44,
            id="both-defaults-wins",
        ),
    ],
)
def test_recipe_documents_taken_from_blueprint_both_forms(
    tmp_path, observability: dict, audit_retention: int, device_cap: int
) -> None:
    launcher = _boot(tmp_path, _recipe(observability), _documents(tmp_path))

    expected = _documents(tmp_path, audit_retention=audit_retention, device_cap=device_cap)
    _assert_documents(dict(launcher._processes)["worker_probe"]["config"], expected, "worker_probe")
    _assert_documents(launcher._orchestrator_config, expected, "ProcessManager")
    assert _no_fallback(launcher.journal_documents) == expected


def test_recipe_documents_taken_from_blueprint_both_forms_silent_layers_add_nothing(tmp_path) -> None:
    """Ни L1, ни рецепт не дают ``documents``: ключ не появляется, ``journal_documents == {}``."""
    launcher = _boot(tmp_path, _recipe(), None)

    assert "documents" not in dict(launcher._processes)["worker_probe"]["config"]["observability_app"]
    assert "documents" not in launcher._orchestrator_config["observability_app"]
    assert launcher.journal_documents == {}


def test_build_does_not_touch_storages(tmp_path) -> None:
    launcher = _boot(tmp_path, _first_recipe(), _documents(tmp_path))
    main_db = tmp_path / "data" / "documents.db"
    hot_db = tmp_path / "data" / "journal_hot.db"

    # Сторож (зелёный и до 1.5c).
    assert not main_db.exists()
    assert not hot_db.exists()

    # КОНТРОЛЬ: те же пути настоящие — публикация того, что build() положил на launcher, их создаёт.
    assert _no_fallback(launcher.journal_documents) == _documents(tmp_path, audit_retention=5000)
    from Services.journal import policy

    report = policy.publish_policy(launcher.journal_documents)
    assert report["published"] == ["hot", "main"]
    assert main_db.exists()
    assert hot_db.exists()
    assert _policies(tmp_path) == _in_both(FIRST_JOURNALS)


# ---------------------------------------------------------------------------
# Фабрика launcher'а (main.py)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("splash", [False, True], ids=["no-splash", "splash"])
@pytest.mark.parametrize("shape", ["dict", "no-attribute", "not-a-dict"])
def test_factory_publishes_policy_from_launcher(tmp_path, monkeypatch, capsys, splash: bool, shape: str) -> None:
    import multiprocess_prototype.main as main_mod

    documents = _documents(tmp_path)
    launcher = SimpleNamespace()
    if shape == "dict":
        launcher.journal_documents = documents
    elif shape == "not-a-dict":
        launcher.journal_documents = object()

    published: list = []

    def fake_publish(resolved):
        published.append(resolved)
        return {
            "published": ["main"],
            "failed": {"hot_probe_store": "PermissionError"},
            "bad_routes": ["ghost_route_target"],
        }

    monkeypatch.setattr("Services.journal.policy.publish_policy", fake_publish)
    monkeypatch.setattr(
        "multiprocess_prototype.backend.config.manifest.load_manifest",
        lambda _source: SimpleNamespace(pipeline_note=None, pipeline_origin="manifest"),
    )
    monkeypatch.setattr(main_mod, "build_launcher", lambda *a, **k: launcher)
    monkeypatch.setattr(main_mod, "_build_with_splash", lambda *a, **k: launcher)

    got = main_mod._prototype_launcher_factory(SimpleNamespace(source=tmp_path / "app.yaml"), None, splash=splash)
    err = capsys.readouterr().err

    assert got is launcher  # старт идёт дальше и при отказах публикации
    if shape == "dict":
        assert published == [_documents(tmp_path)]
        assert "hot_probe_store" in err
        assert "PermissionError" in err
        assert "ghost_route_target" in err
    else:
        assert published == []


def test_factory_publishes_policy_from_launcher_real_build(tmp_path) -> None:
    """Без подмен: манифест в ``tmp_path`` -> настоящая фабрика -> политика в обоих файлах."""
    from multiprocess_prototype.main import _prototype_launcher_factory

    _sys_config(tmp_path, _documents(tmp_path))
    (tmp_path / "probe_recipe.yaml").write_text(yaml.safe_dump(_first_recipe()), encoding="utf-8")
    manifest = tmp_path / "app.yaml"
    manifest.write_text(
        "name: Probe\nsystem: system.yaml\npipeline: probe_recipe.yaml\nrecipes: recipes\n", encoding="utf-8"
    )

    _prototype_launcher_factory(SimpleNamespace(source=manifest), None, headless=True)

    assert (tmp_path / "data" / "documents.db").exists()
    assert _policies(tmp_path) == _in_both(FIRST_JOURNALS)


# ---------------------------------------------------------------------------
# Смена топологии (orchestrator_hooks.py)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("displays", [False, True], ids=["early-return-branch", "display-branch"])
def test_switch_publishes_policy_before_apply(tmp_path, _fake_display_registry, displays: bool) -> None:
    orchestrator = _hook_engine(tmp_path)
    _seed_policies(tmp_path)
    seen: list = []

    def super_apply(_blueprint):
        seen.append(_policies(tmp_path))
        return {"success": True, "rolled_back": False}

    result = _apply(orchestrator, _first_recipe(displays=displays), super_apply)

    assert result == {"success": True, "rolled_back": False}
    assert seen == [_in_both(FIRST_JOURNALS)]
    assert _policies(tmp_path) == _in_both(FIRST_JOURNALS)


@pytest.mark.parametrize(
    ("previous", "failure", "displays"),
    [
        pytest.param("boot", "success-false", False, id="boot-success-false"),
        pytest.param("boot", "raises", True, id="boot-raises"),
        pytest.param("last-success", "success-false", True, id="last-success-false"),
        pytest.param("last-success", "raises", False, id="last-raises"),
        pytest.param("none", "success-false", False, id="no-previous-nothing-to-restore"),
    ],
)
def test_switch_failure_restores_previous_policy(
    tmp_path, _fake_display_registry, previous: str, failure: str, displays: bool
) -> None:
    orchestrator = _hook_engine(tmp_path, boot_app=previous != "none")
    _seed_policies(tmp_path)
    if previous == "last-success":
        _apply(orchestrator, _first_recipe(displays=displays))
    seen: list = []

    def failing_apply(_blueprint):
        seen.append(_policies(tmp_path))
        if failure == "raises":
            raise RuntimeError("apply broke")
        return {"success": False, "rolled_back": True}

    if failure == "raises":
        with pytest.raises(RuntimeError, match="apply broke"):
            _apply(orchestrator, _second_recipe(displays=displays), failing_apply)
    else:
        result = _apply(orchestrator, _second_recipe(displays=displays), failing_apply)
        assert result == {"success": False, "rolled_back": True}

    # Поправка 80: прежней нет — переходная политика без срока и потолка, восстанавливать нечего.
    no_previous = {
        "audit": {"retention_sec": None, "cap_rows": None},
        "device_command": {"retention_sec": None, "cap_rows": None},
    }
    assert seen == [_in_both(no_previous if previous == "none" else SECOND_JOURNALS)]
    expected = {"boot": BOOT_JOURNALS, "last-success": FIRST_JOURNALS, "none": no_previous}[previous]
    assert _policies(tmp_path) == _in_both(expected)


def test_switch_failure_restores_previous_policy_second_failure_keeps_last_success(tmp_path) -> None:
    """«Прежняя» — последняя УСПЕШНАЯ: неудачная смена не становится прежней для следующей."""
    orchestrator = _hook_engine(tmp_path)
    _seed_policies(tmp_path)

    def failing_apply(_blueprint):
        return {"success": False, "rolled_back": True}

    _apply(orchestrator, _first_recipe())
    _apply(orchestrator, _second_recipe(), failing_apply)
    _apply(orchestrator, _second_recipe(), failing_apply)

    assert _policies(tmp_path) == _in_both(FIRST_JOURNALS)


def test_two_switches_do_not_accumulate_keys(tmp_path) -> None:
    orchestrator = _hook_engine(tmp_path)
    build = orchestrator._full_replace_planner._proc_dicts_fn
    journal_a = {"storage": "main", "delivery": "sync", "retention_sec": 11, "cap_rows": 1}
    journal_b = {"storage": "hot", "delivery": "queued", "retention_sec": 22, "cap_rows": 2}
    recipe_a = _recipe({"documents": _patch(extra_a=journal_a)}, name="recipe_a")
    recipe_b = _recipe({"documents": _patch(extra_b=journal_b)}, name="recipe_b")

    built_a = build(recipe_a)["worker_probe"]["config"]
    _apply(orchestrator, recipe_a)
    built_b = build(recipe_b)["worker_probe"]["config"]
    _apply(orchestrator, recipe_b)

    _assert_documents(built_b, _documents(tmp_path, extra={"extra_b": journal_b}), "switch B")
    # Результат сборки A не переписан сборкой B (на каждый вызов новый dict).
    _assert_documents(built_a, _documents(tmp_path, extra={"extra_a": journal_a}), "switch A после B")
    assert _policies(tmp_path) == _in_both(
        {
            "audit": {"retention_sec": 1000, "cap_rows": 10},
            "device_command": {"retention_sec": 2000, "cap_rows": 20},
            "extra_b": {"retention_sec": 22, "cap_rows": 2},
        }
    )

    # Рецепт без documents: от прошлых не осталось ничего.
    built_c = build(_recipe(name="recipe_c"))["worker_probe"]["config"]
    _apply(orchestrator, _recipe(name="recipe_c"))
    _assert_documents(built_c, _documents(tmp_path), "switch C")
    assert _policies(tmp_path) == _in_both(BOOT_JOURNALS)


def test_dry_run_diff_does_not_publish(tmp_path) -> None:
    orchestrator = _hook_engine(tmp_path)
    _seed_policies(tmp_path)

    report = orchestrator._topology_manager.diff(_first_recipe())

    # Пробный прогон действительно собрал proc_dicts (иначе сторож пуст).
    assert report["success"] is True
    assert report["commands_count"] > 0
    # Сторож (зелёный и до 1.5c).
    assert _policies(tmp_path) == SEEDED
    # КОНТРОЛЬ: тот же рецепт через применение политику меняет.
    _apply(orchestrator, _first_recipe())
    assert _policies(tmp_path) == _in_both(FIRST_JOURNALS)


@pytest.mark.parametrize("missing", ["blueprint", "sys-config"])
def test_dry_run_diff_does_not_publish_without_blueprint_or_sys_config(tmp_path, missing: str) -> None:
    """``blueprint is None`` и «нет ``sys_config``» — без публикации (иначе срок рецепта укоротится)."""
    working = _hook_engine(tmp_path)
    orchestrator = working if missing == "blueprint" else _Orchestrator({})
    blueprint = None if missing == "blueprint" else _first_recipe()
    _seed_policies(tmp_path)

    result = _apply(orchestrator, blueprint)

    # Сторож (зелёный и до 1.5c).
    assert result == {"success": True, "rolled_back": False}
    assert _policies(tmp_path) == SEEDED
    # КОНТРОЛЬ: с рецептом и sys_config публикация есть.
    _apply(working, _first_recipe())
    assert _policies(tmp_path) == _in_both(FIRST_JOURNALS)


def test_switch_proc_dicts_match_boot(tmp_path) -> None:
    recipe = _recipe_with_both_places()
    launcher = _boot(tmp_path, recipe, _documents(tmp_path))
    boot = {name: proc["config"] for name, proc in launcher._processes}

    # PM получает ровно то, что положил ему boot (sys_config с СЫРЫМ L1 и свой observability_app).
    pm_config = launcher._orchestrator_config
    assert pm_config["sys_config"]["observability"]["documents"] == _documents(tmp_path)
    orchestrator = _engine(dict(pm_config))
    sent = copy.deepcopy(recipe)
    switched = orchestrator._full_replace_planner._proc_dicts_fn(sent)

    assert sent == recipe  # documents вынимается из КОПИИ, рецепт вызывающего цел
    expected = _documents(tmp_path, audit_retention=5000)
    assert sorted(switched) == ["cam_probe", "worker_probe"]
    for name in ("cam_probe", "worker_probe"):
        _assert_documents(switched[name]["config"], expected, f"switch {name}")
        _assert_documents(boot[name], expected, f"boot {name}")
        assert switched[name]["config"].get("observability_override") == boot[name].get("observability_override")
