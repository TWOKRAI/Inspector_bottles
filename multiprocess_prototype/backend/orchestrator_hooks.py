"""Runtime-хуки прототипного оркестратора (Ф5.12).

``ProcessManagerProcessApp`` = ``GenericProcessManagerApp`` + два runtime-хука.
Тела хуков вынесены сюда свободными функциями, чтобы сам класс-оркестратор
оставался тонкой композицией (≤ ~30 LOC): класс лишь ПОДКЛЮЧАЕТ хуки в seam'ы
generic-оркестратора, а Inspector-специфика (BlueprintAssembler, DisplayRegistry)
живёт здесь, за швом.

Оба хука — «runtime»-сорта (после spawn): они резолвятся child-side через
``orchestrator_class_path`` вместе с классом-оркестратором.

* :func:`configure_topology_engine` — seam ``_configure_runtime``: собирает
  прототипный движок горячей замены (unwrap → normalize → assemble + планировщик).
* :func:`apply_topology_with_display_reload` — override ``apply_topology``:
  переналивает DisplayRegistry вокруг generic apply и публикует политику срока
  журнала нового рецепта до него (задача 1.5c).
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from multiprocess_framework.modules.app_module.orchestrator import GenericProcessManagerApp
    from multiprocess_prototype.backend.device_change_evidence import HotTopology

#: Ключ секции журнала в ``observability`` (L1 ``system.yaml`` и рецепт).
DOCUMENTS_KEY = "documents"


def resolve_recipe_journal(app_documents: object, recipe_section: object) -> tuple[dict, object, list[str]]:
    """Одно разрешение секции журнала на систему: L1 ⊕ рецепт (задача 1.5c, design.md Д7).

    Правило одно на старт (``launch.SystemBuilder.build``) и смену топологии (``_build_proc_dicts``),
    поэтому живёт здесь одной функцией: две копии разошлись бы, и пересобранный процесс получил бы
    не тот срок, что при старте.

    Pre: ``app_documents`` — ``observability.documents`` слоя L1 (``None`` — секции нет);
        ``recipe_section`` — сырая ``observability`` рецепта (``None`` — секции нет). Входы не меняются.
    Post: ``(resolved, stripped, dropped)``:
        - ``resolved = resolve_journal_config(app_documents, <documents рецепта>)``; documents рецепта —
          короткая форма и ``defaults.documents``, вместе — ``defaults`` сильнее (contract-v1
          «Дополнения поправки 65»).
        - ``stripped`` — КОПИЯ ``recipe_section`` без ``documents`` в короткой форме, в ``defaults`` и в
          каждом ``processes[*]``: слой процесса не перекрывает ``resolved`` (L2 побеждал бы L1).
          Не ``dict`` — возвращается как есть.
        - ``dropped`` — имена процессов, у которых ``processes[x].documents`` отброшен, по алфавиту.
    """
    from Services.journal import policy

    if not isinstance(recipe_section, dict):
        return policy.resolve_journal_config(app_documents, None), recipe_section, []
    stripped = copy.deepcopy(recipe_section)
    short = stripped.pop(DOCUMENTS_KEY, None)
    defaults = stripped.get("defaults")
    from_defaults = defaults.pop(DOCUMENTS_KEY, None) if isinstance(defaults, dict) else None
    dropped: list[str] = []
    processes = stripped.get("processes")
    if isinstance(processes, dict):
        for name, per_process in processes.items():
            if isinstance(per_process, dict) and DOCUMENTS_KEY in per_process:
                per_process.pop(DOCUMENTS_KEY)
                dropped.append(str(name))
    if isinstance(short, dict) and isinstance(from_defaults, dict):
        from multiprocess_framework.modules.data_schema_module import deep_merge

        recipe_documents = deep_merge(short, from_defaults)
    else:
        recipe_documents = from_defaults if from_defaults is not None else short
    return policy.resolve_journal_config(app_documents, recipe_documents), stripped, sorted(dropped)


def observability_with_journal(obs_section: dict, resolved: dict) -> dict:
    """НОВЫЙ dict слоя L1 с разрешённой секцией журнала; ``obs_section`` не меняется.

    ``resolved == {}`` → ключа ``documents`` нет (слой обязан уметь молчать).
    """
    out = {key: value for key, value in obs_section.items() if key != DOCUMENTS_KEY}
    if resolved:
        out[DOCUMENTS_KEY] = resolved
    return out


def recipe_topology_for_switch(orchestrator: "GenericProcessManagerApp", recipe: dict) -> dict:
    from multiprocess_prototype.backend.launch import compose_recipe_topology

    base = orchestrator.get_config("base_topologies") if "devices" in recipe else None
    return compose_recipe_topology(recipe, base or (), orchestrator.get_config("presentation_overlay"))


def _applied_structure(orchestrator: "GenericProcessManagerApp") -> dict | None:
    return getattr(orchestrator, "_applied_topology_structure", orchestrator.get_config("applied_topology_structure"))


def admit_hot_topology(orchestrator: "GenericProcessManagerApp", recipe: dict, hub: str) -> HotTopology:
    """Сверить собранный рецепт с запущенными процессами и применёнными связями."""
    from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
    from multiprocess_framework.modules.recipe import recipe_values_equal
    from multiprocess_prototype.backend.assembly.assembler import topology_structure
    from multiprocess_prototype.backend.device_change_evidence import HotTopology, hub_plugin_entry

    planner = getattr(orchestrator, "_full_replace_planner", None)
    if planner is None or orchestrator._replace_in_progress:
        raise RuntimeError("Нет подтверждённой сборки для горячей смены")
    if orchestrator._active_wires:
        raise RuntimeError("Для горячей смены требуется подтверждение связей, созданных во время работы")

    names = tuple(sorted(set(orchestrator.shared_resources.get_process_names()) - {orchestrator.name}))
    deployed = {name: orchestrator.live_process_config(name) for name in names}
    if set(deployed) != set(orchestrator._process_configs) or any(cfg is None for cfg in deployed.values()):
        raise RuntimeError("Нет подтверждённой конфигурации всех процессов")
    config = planner.check_device_change(recipe, deployed, hub)
    structure = _applied_structure(orchestrator)
    if structure is None:
        raise RuntimeError("Нет подтверждения применённых связей графа")
    if not recipe_values_equal(topology_structure(recipe_topology_for_switch(orchestrator, recipe)), structure):
        raise RuntimeError("Изменение связей или настроек графа требует остановки")

    desired = PluginOrchestrator._extract_plugin_config(hub_plugin_entry(config))
    previous = PluginOrchestrator._extract_plugin_config(hub_plugin_entry(deployed[hub]))
    origin = desired.get("recipe_origin")
    if "recipe_revision" in desired or not isinstance(origin, str) or not origin.startswith("recipe:"):
        raise RuntimeError("Собранный рецепт не подтверждает происхождение настроек хаба")
    return HotTopology(
        processes=names,
        devices=desired["recipe_devices"],
        origin=origin,
        routes={route["subject"]: route["sender"] for route in desired.get("operation_routes", ())},
        previous_revision=previous.get("recipe_revision"),
    )


def configure_topology_engine(orchestrator: "GenericProcessManagerApp") -> None:
    """Сконфигурировать TopologyManager: планировщик + сборка proc_dicts (runtime-хук).

    Цепочка: unwrap_recipe → normalize_blueprint → BlueprintAssembler.assemble
    — та же сборка, что boot (Phase 1). Prototype-специфика (unwrap рецепта v3,
    SystemConfig-defaults) инъецируется через замыкание ``_build_proc_dicts``;
    framework-менеджер TopologyManager про неё не знает.

    Если ``sys_config`` отсутствует в orchestrator_config (тесты, legacy) —
    логирует и выходит без конфигурации (менеджер остаётся «спящим»:
    diff_fn/commands_fn = None → apply вернёт ``not configured``).
    """
    sys_config_dict = orchestrator.get_config("sys_config")
    if not sys_config_dict:
        orchestrator._log_info(
            "[topology-engine] sys_config отсутствует в orchestrator_config — "
            "планировщик не сконфигурирован (тесты/legacy)"
        )
        return

    # Lazy-импорты: prototype-символы, не нужные framework
    from pathlib import Path

    from multiprocess_prototype.backend.assembly import BlueprintAssembler, FullReplacePlanner
    from multiprocess_prototype.backend.assembly.normalize import normalize_blueprint
    from multiprocess_prototype.backend.config.schemas import SystemConfig
    from multiprocess_prototype.backend.launch import PROJECT_ROOT, resolve_log_dir_root
    from multiprocess_prototype.recipes.devices_sync import (
        extract_recipe_devices,
        validate_operation_routes,
        inject_recipe_devices,
    )

    sys_config = SystemConfig.model_validate(sys_config_dict)

    # КРИТИЧНО: наполнить PluginRegistry в ЭТОМ процессе (PM/orchestrator).
    # BlueprintAssembler.assemble зовёт SystemBlueprint.check(), а тот резолвит
    # порты плагинов ТОЛЬКО через PluginRegistry (_find_plugin_entry). На boot
    # discover выполняется в launcher-процессе, но PM спавнится отдельно и реестр
    # НЕ наследует — без discover здесь check() считал бы ВСЕ wire невалидными
    # («источник не найден среди выходов») → BlueprintInvalid → switch рецепта
    # падал бы, не остановив старые процессы. Та же логика, что launch.py boot.
    if sys_config.discovery.auto_discover:
        plugin_paths = [
            str(PROJECT_ROOT / p) if not Path(p).is_absolute() else p for p in sys_config.discovery.plugin_paths
        ]
        # A6 (Ф5.11): тот же единый helper, что на boot (launch.py) — одна копия.
        from multiprocess_framework.modules.app_module import discover as app_discover

        discovered = app_discover(plugin_paths=plugin_paths, service_paths=[]).plugins_discovered
        orchestrator._log_info(f"[topology-engine] discover: {discovered} плагинов в PM-процессе")

    # Слой L1 — сырая секция system.yaml (exclude_unset: слой обязан уметь
    # молчать, иначе рецепт нечем переопределять — см. launch.py, Task 5.12).
    obs_section = sys_config.observability.model_dump(exclude_unset=True)
    log_dir = resolve_log_dir_root(sys_config.system.log_dir)

    # PC 3.1 (hot-swap gap fix): прокинуть глобальный telemetry.publish в assembler —
    # тем же способом, что boot (launch.py PC 1.3). Без этого процессы, ПЕРЕСОБРАННЫЕ
    # при hot-swap рецепта (switch), не получали бы глобальный дефолт telemetry.publish
    # из system.yaml → publisher-gate у них не строился бы (TelemetryGate активен только
    # если секция доехала до proc_dict). per-process override живёт в самом blueprint —
    # assembler читает его независимо; здесь закрываем именно ГЛОБАЛЬНЫЙ дефолт.
    telemetry_publish = sys_config.telemetry.publish
    telemetry_dict = telemetry_publish.model_dump() if telemetry_publish is not None else None
    app_config_path = str(orchestrator.get_config("observability_config_path") or "")

    def _active_recipe_path() -> str:
        """Адрес слоя L2 НА МОМЕНТ ЭТОЙ сборки (Task 5.12, блокер ревью 2).

        Резолвится ПОКАЖДЫЙ вызов, а не один раз в конструкторе ассемблера:
        ассемблер живёт всё время работы PM, а рецепт меняется каждым switch.
        Зашитый в конструктор путь означал бы, что пересозданные процессы
        получают адрес ПЕРВОГО рецепта — и сохранённый спутник нового молча
        не применяется (та же живая находка «сохранить не сохраняет», только
        воскрешённая для switch).

        Свежее всего — активный pipeline манифеста (``<stem>.state.yaml``, иначе
        умолчание ``app.yaml: pipeline``): состояние пишет GUI при активации рецепта.
        Фолбэк — boot-значение из orchestrator_config.
        """
        from_manifest = getattr(orchestrator, "_active_recipe_from_manifest", None)
        if callable(from_manifest):
            resolved = from_manifest()
            if resolved:
                return str(resolved)
        return str(orchestrator.get_config("observability_recipe_path") or "")

    def _build_proc_dicts(bp: dict) -> dict[str, dict]:
        """Сборка копии рецепта с конфигурацией действующего запуска."""
        recipe_path = _active_recipe_path()
        unwrapped = recipe_topology_for_switch(orchestrator, bp)
        # Устройства рецепта (S-25). Секция `devices:` — top-level, сосед
        # `blueprint:`, и `unwrap_recipe` её выбрасывает — поэтому извлечение
        # идёт от СЫРОГО `bp`, а не от `unwrapped`. Без этого шага пересобранный
        # `devices` поднимался бы с пустым хабом: живьём это не жгло только
        # потому, что `devices` во всех рецептах `protected` и не рестартится,
        # — то есть дефект ждал первого снятия флага. Побочно он же был вечным
        # шумом в сигнале расхождения protected: живой конфиг нёс
        # `recipe_devices`, свежая сборка — нет, и `devices` числился
        # разошедшимся при ЛЮБОМ switch, даже на тот же самый рецепт.
        #
        # Место — после патча презентации, до normalize: паритет с boot
        # (`launch.from_manifest`), и только паритет. Никакой проверенной
        # зависимости от порядка тут нет, поэтому и не защищаем её тестом.
        validate_operation_routes(bp, unwrapped)
        recipe_devices = extract_recipe_devices(bp)
        if recipe_devices:
            recipe_name = str(bp.get("name") or (Path(recipe_path).stem if recipe_path else ""))
            unwrapped = inject_recipe_devices(unwrapped, recipe_devices, recipe_name)
        topology = normalize_blueprint(unwrapped, sys_config)
        # Задача 1.5c: то же разрешение секции журнала, что при старте (`launch.SystemBuilder.build`).
        # НОВЫЙ dict слоя L1 на каждый вызов: `obs_section` один на жизнь PM, и запись в него копила
        # бы ключи прошлых рецептов. Публикации отсюда нет — сборку зовёт и пробный прогон
        # (`TopologyManager.diff`); публикует `apply_topology_with_display_reload`.
        resolved, recipe_observability, dropped = resolve_recipe_journal(
            obs_section.get(DOCUMENTS_KEY), topology.get("observability")
        )
        # Поправка 80, п. 5: вход без раздела рецепта («Перезапустить» редактора, старая форма v2)
        # журнал не меняет — пересобранный процесс получает последний применённый `resolved`.
        applied = _journal_documents(orchestrator, _APPLIED_ATTR)
        if applied is not None and not _has_recipe_section(bp):
            resolved = copy.deepcopy(applied)
        for name in dropped:
            orchestrator._log_warning(
                f"[topology-engine] журнал: observability.processes.{name}.documents рецепта отброшен — "
                "секция журнала одна на систему"
            )
        if "observability" in topology:
            topology["observability"] = recipe_observability
        # Task 5.13, шаг 7 — что эта пересборка делает с долькой ОРКЕСТРАТОРА:
        # ничего, и это решение, а не пропуск. Она возвращает proc_dict'ы ДЕТЕЙ,
        # а свой слой оркестратор берёт из конверта switch'а
        # (`_recipe_layer_payload` → `_reset_observability_sessions`). Выдай она
        # дольку ещё и здесь — слой ставился бы дважды, из двух источников,
        # и на первом же расхождении победил бы тот, кто пришёл последним.
        # Согласованность держится тем, что спутник у обоих путей кладётся
        # ПОСЛЕДНИМ и одним кодом (`compose_over_base`), из одного файла.
        #
        # ФР-3: спутник в `topology["observability"]` не домерживается — как и на
        # boot (`launch.py`). Эта секция становится БАЗОЙ слоя в конфиге каждого
        # пересобранного процесса, а базу процесс переживает; спутник же обязан
        # оставаться снимаемым — иначе снятый из него ключ воскресал бы вечно.
        # Пересозданный процесс читает спутник сам, на старте
        # (`ProcessModule._apply_boot_observability_layers`), переживший —
        # в ветке switch'а `config.reload`.
        assembler = BlueprintAssembler(
            observability_section=observability_with_journal(obs_section, resolved),
            log_dir=log_dir,
            telemetry_dict=telemetry_dict,
            recipe_path=recipe_path,
            app_config_path=app_config_path,
        )
        return assembler.assemble(topology)

    # Планировщик (BaseManager + ObservableMixin)
    planner = FullReplacePlanner(
        proc_dicts_fn=_build_proc_dicts,
        protected_provider=orchestrator._get_protected_names,
        current_provider=orchestrator._topology_current_names,
        # B-2 (RS-3): живой конфиг protected-процесса для детекции расхождения
        # с новым рецептом (protected не рестартится — расхождение = не тихий успех).
        protected_config_provider=orchestrator.live_process_config,
        logger=orchestrator.logger_manager,
        error=orchestrator.error_manager,
        stats=orchestrator.stats_manager,
    )
    planner.initialize()
    orchestrator._full_replace_planner = planner

    # Сконфигурировать менеджер: diff + commands из планировщика
    orchestrator._topology_manager.configure(
        diff_fn=planner.diff,
        commands_fn=planner.commands,
    )

    orchestrator._log_info(
        f"[topology-engine] сконфигурирован: FullReplacePlanner + BlueprintAssembler (log_dir={log_dir!r})"
    )


def apply_topology_with_display_reload(
    orchestrator: "GenericProcessManagerApp",
    blueprint: dict | None,
    super_apply: Callable[[dict | None], dict],
) -> dict:
    """Применить топологию + переналить DisplayRegistry определениями рецепта (runtime-хук).

    Prototype-override generic ``apply_topology``: извлекает ``display_definitions``
    из входного dict (сырой рецепт или unwrapped topology), reload'ит DisplayRegistry
    ПЕРЕД вызовом generic apply (``super_apply``), откатывает метаданные при rollback.

    SHM НЕ трогает (Решение №1, ADR-DM-003): аллокация кадров продюсеров —
    штатная фаза ``process.provision`` внутри TopologyManager.

    Generic-оркестратор (framework) НЕ знает про display_definitions — это Wire
    prototype-слоя (ADR-130 / Plan displays-in-recipe Task 2.2).

    Задача 1.5c, порядок — поправка 80 (удаление необратимо, откат возвращает только настройку):
    до ``super_apply`` публикуется переходная политика ``widen_policy(прежняя, новая)`` — процесс новой
    топологии, убирающий внутри смены, не удалит ничего, что хранит хоть одна из двух. ``success``
    истинен → точная новая; не истинен или ``super_apply`` бросил → точная прежняя (последняя
    успешно применённая; до первой смены — ``observability_app.documents`` PM; нет её — восстановления
    нет), исключение идёт дальше. «Прежняя» обновляется только после успеха с непустым ``published``,
    «применённый» ``resolved`` (вход без раздела рецепта) — после каждого успеха.
    ``blueprint is None`` или нет ``sys_config`` → без публикации.
    """

    def apply_with_policy(bp):
        result = _apply_with_policy(orchestrator, bp, super_apply)
        if getattr(orchestrator, "_full_replace_planner", None) is not None:
            _remember_applied_structure(orchestrator, bp or {}, result)
        return result

    changes = getattr(orchestrator, "_device_changes", None)
    if changes is not None:
        return changes.apply(blueprint, apply_with_policy)
    return apply_with_policy(blueprint)


def _remember_applied_structure(orchestrator, blueprint: dict, result: dict) -> None:
    from multiprocess_prototype.backend.assembly.assembler import topology_structure
    from multiprocess_prototype.backend.launch import unwrap_recipe

    definitions = unwrap_recipe(blueprint).get("display_definitions")
    if not result.get("success") or result.get("debounced"):
        if definitions is not None and not result.get("rolled_back"):
            orchestrator._applied_topology_structure = None
        return
    topology = recipe_topology_for_switch(orchestrator, blueprint)
    if definitions is None:
        # DisplayRegistry.reload пропускается без поля. Сохранить последний применённый набор.
        definitions = (_applied_structure(orchestrator) or {}).get("display_definitions")
    topology["display_definitions"] = definitions
    confirmed = (
        definitions is not None and not result.get("cleanup_failures") and all((result.get("ready") or {}).values())
    )
    orchestrator._applied_topology_structure = topology_structure(topology) if confirmed else None


def _apply_with_policy(orchestrator, blueprint, super_apply):
    resolved = _switch_journal_documents(orchestrator, blueprint)
    if resolved is None:
        return _apply_with_display_reload(orchestrator, blueprint, super_apply)
    from Services.journal import policy

    previous = _journal_documents(orchestrator, _PREVIOUS_ATTR)
    _publish_journal_policy(orchestrator, policy.widen_policy(previous, resolved), "переходная")
    try:
        result = _apply_with_display_reload(orchestrator, blueprint, super_apply)
    except BaseException:
        if previous is not None:
            _publish_journal_policy(orchestrator, previous, "откат после исключения")
        raise
    if result.get("success"):
        setattr(orchestrator, _APPLIED_ATTR, resolved)
        report = _publish_journal_policy(orchestrator, resolved, "смена топологии")
        if report.get("published"):
            setattr(orchestrator, _PREVIOUS_ATTR, resolved)
    elif previous is not None:
        _publish_journal_policy(orchestrator, previous, "откат")
    return result


#: Атрибуты оркестратора — два значения, не одно (поправка 80, п. 4 и п. 5; ревью круга 2):
#: «применённый» ``resolved`` — после КАЖДОЙ успешной смены: его получают процессы, пересобранные по входу
#: без раздела рецепта; «прежняя» политика — только после успеха с непустым ``published``: от неё считается
#: переходная и к ней откатывается отвергнутая смена. Смена на секцию без журнала (``factory: ""``)
#: меняет первое и не трогает второе.
_APPLIED_ATTR = "_journal_documents_applied"
_PREVIOUS_ATTR = "_journal_documents_previous"


def _journal_documents(orchestrator: "GenericProcessManagerApp", attr: str) -> dict | None:
    """Значение атрибута ``attr``; до первой смены — ``observability_app.documents`` PM (секция старта)."""
    value = getattr(orchestrator, attr, None)
    if value is None:
        value = (orchestrator.get_config("observability_app") or {}).get(DOCUMENTS_KEY)
    return value if isinstance(value, dict) else None


def _has_recipe_section(blueprint: object) -> bool:
    """Есть ли у входа раздел рецепта: рецепт v3 (``blueprint`` сверху) или своя ``observability``.

    Нет — у плоской топологии без ``observability`` («Перезапустить» редактора шлёт
    ``graph_to_blueprint``) и у старой формы v2 (``data.blueprint``): такой вход журнал не меняет.
    """
    from multiprocess_framework.modules.recipe.detect import has_top_level_blueprint

    if not isinstance(blueprint, dict):
        return False
    return "observability" in blueprint or (has_top_level_blueprint(blueprint) and "processes" not in blueprint)


def _switch_journal_documents(orchestrator: "GenericProcessManagerApp", blueprint: dict | None) -> dict | None:
    """``resolved`` рецепта смены тем же правилом, что при старте; ``None`` — не публиковать.

    L1 — ``sys_config.observability.documents`` PM, рецепт — ``unwrap_recipe(blueprint)["observability"]``.
    """
    if blueprint is None:
        return None
    sys_config = orchestrator.get_config("sys_config")
    if not isinstance(sys_config, dict) or not sys_config:
        return None
    from multiprocess_prototype.backend.launch import unwrap_recipe

    observability = sys_config.get("observability")
    app_documents = observability.get(DOCUMENTS_KEY) if isinstance(observability, dict) else None
    applied = _journal_documents(orchestrator, _APPLIED_ATTR)
    if applied is not None and not _has_recipe_section(blueprint):
        return copy.deepcopy(applied)  # поправка 80, п. 5: вход без раздела рецепта журнал не меняет
    unwrapped = unwrap_recipe(blueprint) if isinstance(blueprint, dict) else {}
    resolved, _stripped, _dropped = resolve_recipe_journal(app_documents, unwrapped.get("observability"))
    return resolved


def _publish_journal_policy(orchestrator: "GenericProcessManagerApp", documents: dict, why: str) -> dict:
    """``policy.publish_policy`` (не бросает) и строка лога на каждый отказ: имя и класс, без значений."""
    from Services.journal import policy

    report = policy.publish_policy(documents)
    for name, cls in sorted((report.get("failed") or {}).items()):
        orchestrator._log_warning(f"[apply_topology] журнал ({why}): хранилище {name!r} не получило политику ({cls})")
    for target in report.get("bad_routes") or []:
        orchestrator._log_warning(
            f"[apply_topology] журнал ({why}): цель отказов {target!r} не объявлена или не queued"
        )
    return report


def _apply_with_display_reload(
    orchestrator: "GenericProcessManagerApp",
    blueprint: dict | None,
    super_apply: Callable[[dict | None], dict],
) -> dict:
    """Тело прежнего хука: reload DisplayRegistry вокруг ``super_apply`` и откат метаданных."""
    from dataclasses import asdict

    from multiprocess_framework.modules.display_module import DisplayRegistry

    from multiprocess_prototype.backend.launch import unwrap_recipe

    # --- Извлечь display_definitions из входного blueprint ---
    # Если прилетает сырой рецепт (top-level blueprint + displays) —
    # unwrap_recipe поднимет displays → display_definitions.
    # Если plain topology (уже содержит processes) — вернёт as-is.
    bp = blueprint or {}
    unwrapped = unwrap_recipe(bp) if isinstance(bp, dict) else {}
    defs = unwrapped.get("display_definitions")

    # Edge case плана: display_definitions ОТСУТСТВУЕТ вовсе → no-op для реестра
    # (не чистить зря). reload([]) только когда явно пустой список.
    if defs is None:
        # Ключ отсутствует — не трогаем реестр, вызываем generic apply
        return super_apply(blueprint)

    # --- Снять old_defs ДО reload (Решение №2: rollback) ---
    registry = DisplayRegistry()
    old_defs = [asdict(e) for e in registry.list()]

    # --- reload метаданных (только SHM-поля, без on_orphan — Task 2.3) ---
    registry.reload(defs)

    # --- Вызвать generic apply_topology (snapshot/pause/apply/rollback) ---
    result = super_apply(blueprint)

    # --- Rollback метаданных при неуспехе ---
    if not result.get("success") and result.get("rolled_back"):
        registry.reload(old_defs)
        orchestrator._log_info(
            f"[apply_topology] display_definitions откачены (rolled_back): восстановлено {len(old_defs)} определений"
        )

    return result
