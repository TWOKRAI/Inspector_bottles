"""orchestrator.py -- ProcessManagerProcessApp прототипа (Ф5.12).

Тонкая композиция: ``GenericProcessManagerApp`` (generic-оркестратор яруса 2,
app_module) + два прототипных **runtime-хука**. Класс лишь подключает хуки в
seam'ы generic-оркестратора; их тела (Inspector-специфика — BlueprintAssembler,
DisplayRegistry) вынесены в :mod:`multiprocess_prototype.backend.orchestrator_hooks`.

Generic-часть (StateStore из build-time хуков, observability-watcher, shutdown)
унаследована от ``GenericProcessManagerApp`` — здесь не дублируется.

Оба хука — runtime-сорта: резолвятся child-side через ``orchestrator_class_path``
(callable не пиклится через spawn).

Task 1b.1 (ADR-RCP-007): хаб хостит сервис рецептов ``recipe.*`` —
:meth:`ProcessManagerProcessApp._register_builtin_commands` дорегистрирует
обработчики ``RecipeService`` поверх встроенных команд PM.

Task 1b.5 (ADR-SVC-004): там же — хост сервисов ``service.*`` (``ServiceHost``).
"""

from __future__ import annotations

import os
from pathlib import Path

from multiprocess_framework.modules.app_module.orchestrator import GenericProcessManagerApp

from multiprocess_prototype.backend.orchestrator_hooks import (
    admit_hot_topology,
    apply_topology_with_display_reload,
    configure_topology_engine,
    recipe_topology_for_switch,
)
from multiprocess_prototype.splash.mirror import install_if_enabled as install_progress_mirror


class ProcessManagerProcessApp(GenericProcessManagerApp):
    """Прототипный оркестратор = generic + два runtime-хука.

    * ``_configure_runtime`` (seam) → :func:`configure_topology_engine`:
      движок горячей замены (FullReplacePlanner + BlueprintAssembler).
    * ``apply_topology`` (override) → :func:`apply_topology_with_display_reload`:
      reload DisplayRegistry определениями рецепта вокруг generic apply.

    StateStore (``initial_state``/``state_throttle_rules``), observability-watcher
    и shutdown — generic, унаследованы от ``GenericProcessManagerApp``.
    """

    def _configure_runtime(self) -> None:
        """Runtime-хук: сконфигурировать прототипный topology-engine (после base-init)."""
        configure_topology_engine(self)

    def _admit_hot_topology(self, recipe: dict, hub: str):
        return admit_hot_topology(self, recipe, hub)

    def _setup_state_store(self) -> None:
        """Стор базы + зеркало прогресса в заставку загрузки (Task 2.6; без порта в env — ничего)."""
        super()._setup_state_store()
        install_progress_mirror(getattr(self, "_state_store_manager", None))

    def apply_topology(self, blueprint: dict | None) -> dict:
        """Runtime-хук: reload DisplayRegistry вокруг generic apply_topology."""
        return apply_topology_with_display_reload(self, blueprint, super().apply_topology)

    def _get_protected_names(self) -> set[str]:
        """Снимок, применение и откат сохраняют владельцев резервов защищённого хаба."""
        protected = super()._get_protected_names()
        if self._replace_in_progress:
            from multiprocess_prototype.backend.assembly.planner import operation_senders

            routes = operation_senders(protected, self.live_process_config)
            protected.update(name for senders in routes.values() for name in senders)
        return protected

    def _cmd_system_run_start(self, data=None, **kwargs) -> dict:
        changes = getattr(self, "_device_changes", None)
        if changes and changes.prevents_start():
            state, _ = self._run_snapshot()
            return {
                "success": False,
                "state": state.value,
                "error": "device_change_pending",
                "message": "Смена настроек не подтверждена. Требуется сверка.",
            }
        return super()._cmd_system_run_start(data, **kwargs)

    def _register_builtin_commands(self) -> None:
        """Встроенные команды PM + хост сервисов ``service.*`` (1b.5) + сервис рецептов ``recipe.*`` (1b.1).

        Сервис нужен манифест: из него каталог рецептов (``recipes:``) и
        «последний активный» (``pipeline:``). Нет манифеста или ``recipes:`` —
        команды не регистрируются (честное «unknown command», а не сервис над
        угаданным каталогом).
        """
        super()._register_builtin_commands()
        if not self.command_manager:
            return
        from multiprocess_prototype.backend.device_change import DeviceChanges

        manifest_path = str(self.get_config("manifest_path") or "")
        device_change = self.get_config("device_change") or {}
        self._device_changes = DeviceChanges(
            self,
            manifest_path=manifest_path,
            timeout=device_change.get("timeout_s", 10.0),
            request_timeout=device_change.get("request_timeout_s", 0.6),
            resolve_topology=lambda recipe: recipe_topology_for_switch(self, recipe),
            admit_hot=self._admit_hot_topology,
        )
        processes = self.get_config("processes_config") or {}
        restored = self._device_changes.restore_hot_configuration(processes)
        if restored is not processes:
            self.update_config("processes_config", restored)
        if self._device_changes.requires_manual_start():
            # Восстановление требует отдельного START даже после следующего холодного запуска.
            self._run_event.clear()
            self._run_gate = True
            self._run_autostart = type(self._run_autostart)(False)
            self._log_warning("Восстановление смены устройств требует ручного пуска.")
        self.command_manager.register_command(
            "device_change.get",
            self._device_changes.get,
            metadata={"description": "Подтверждённое решение о смене настроек хаба"},
            tags=["system"],
        )
        self.command_manager.register_command(
            "device_change.reconcile",
            self._device_changes.reconcile,
            metadata={"description": "Сверить холодное удержание после смены устройств"},
            tags=["system"],
            executor="pm-lifecycle-submit",
            targets="all",
        )
        self._register_service_commands()
        if not manifest_path:
            self._log_warning("[recipe] manifest_path не задан — recipe.* не зарегистрированы")
            return
        try:
            service = build_recipe_service(self, Path(manifest_path))
        except Exception as exc:  # noqa: BLE001 — сервис не должен ронять хаб
            self._log_error(f"[recipe] сервис рецептов не поднят ({manifest_path}): {exc}")
            return
        if service is None:
            self._log_warning(f"[recipe] в манифесте нет recipes: ({manifest_path}) — recipe.* не зарегистрированы")
            return
        for cmd_name, handler in service.handlers().items():
            # Task 1.9b (D2): recipe.activate — класс L (зовёт topology.apply, ждёт смерти детей): строкой
            # на адаптер PM, чтобы relay во время активации видел переход. Остальные recipe.* — как были.
            routing = {"executor": "pm-lifecycle-submit", "targets": "all"} if cmd_name == "recipe.activate" else {}
            self.command_manager.register_command(
                cmd_name,
                handler,
                metadata={"description": f"Сервис рецептов (ADR-RCP-007): {cmd_name}"},
                tags=["system"],
                **routing,
            )

    def _register_service_commands(self) -> None:
        """Хост сервисов ``service.*`` (Task 1b.5, ADR-SVC-004) — рядом с ``recipe.*``.

        Discovery ленивая (первый ``service.*``-вызов), пути — ``discovery.service_paths``
        system-конфига, резолв как в ``frontend/app.py`` (относительные — от корня проекта).
        """
        from multiprocess_framework.modules.service_module import ServiceHost

        config_error = None
        try:
            paths = resolve_service_paths(str(self.get_config("manifest_path") or ""))
        except Exception as exc:  # noqa: BLE001 — сервисы не должны ронять хаб
            config_error = f"{type(exc).__name__}: {exc}"
            self._log_error(f"[service] пути сервисов не прочитаны: {exc} — service.* с пустым каталогом")
            paths = []
        host = ServiceHost(service_paths=paths, config_error=config_error)
        for cmd_name, handler in host.handlers().items():
            self.command_manager.register_command(
                cmd_name,
                handler,
                metadata={"description": f"Хост сервисов (ADR-SVC-004): {cmd_name}"},
                tags=["system"],
            )


def resolve_service_paths(manifest_path: str) -> list[Path]:
    """``discovery.service_paths`` system-конфига манифеста; ``[]`` при ``auto_discover: false``."""
    from multiprocess_framework.modules.app_module import ManifestStore

    from multiprocess_prototype.backend.config.schemas import load_system_config
    from multiprocess_prototype.main import PROJECT_ROOT

    system = ManifestStore(manifest_path).load().system if manifest_path else None
    discovery = load_system_config(system).discovery
    if not discovery.auto_discover:
        return []
    return [Path(p) if Path(p).is_absolute() else PROJECT_ROOT / p for p in discovery.service_paths]


def build_recipe_service(pm, manifest_path: Path):
    """Собрать ``RecipeService`` хаба над манифестом; ``None`` — в манифесте нет ``recipes:``.

    * ``apply_topology`` — собственная команда PM ``_cmd_topology_apply``
      (debounce, ретаргет L2, откат — не обходятся);
    * ``persist_active`` — ``ManifestStore.set_pipeline`` значением относительно
      каталога манифеста (``recipes/<slug>.yaml`` — как ``persist_pipeline_choice``);
      пишет в ``<stem>.state.yaml``, ``app.yaml`` (умолчание) не меняется;
    * ``read_active`` — stem активного pipeline (состояние, иначе умолчание ``app.yaml``),
      если он лежит в каталоге рецептов.
    """
    from multiprocess_framework.modules.app_module import ManifestStore
    from multiprocess_framework.modules.recipe.service import RecipeService

    from multiprocess_prototype.backend.recipe_format_hook import InspectorRecipeFormatHook

    store = ManifestStore(manifest_path)
    recipes_dir = store.load().recipes
    if recipes_dir is None:
        return None
    recipes_dir = Path(recipes_dir).resolve()
    manifest_dir = manifest_path.resolve().parent

    def persist_active(path: Path) -> object:
        return store.set_pipeline(Path(os.path.relpath(Path(path).resolve(), manifest_dir)).as_posix())

    def read_active() -> str | None:
        pipeline = Path(store.load().pipeline).resolve()
        if pipeline.suffix == ".yaml" and pipeline.parent == recipes_dir:
            return pipeline.stem
        return None

    return RecipeService(
        recipes_dir=recipes_dir,
        hook=InspectorRecipeFormatHook(lambda recipe: recipe_topology_for_switch(pm, recipe)),
        apply_topology=pm._cmd_topology_apply,
        persist_active=persist_active,
        read_active=read_active,
    )
