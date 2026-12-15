"""BlueprintAssembler — stateless сборщик proc_dict из blueprint-топологии.

Трансформирует нормализованный blueprint dict в словарь ``{name: proc_dict}``,
готовый для ``SystemLauncher.add_process``.  Внутри — ТОЛЬКО framework-символы;
app-специфика (per-category defaults из ``SystemConfig``) применяется СНАРУЖИ
через ``normalize_blueprint`` (carve-out-ready).

**Контракт:**
- Чистая функция: без I/O, без мутации входного dict, детерминирована.
- ``assemble`` НЕ импортирует ``SystemConfig`` / ``multiprocess_prototype.*``.
- Невалидный blueprint → ``BlueprintInvalid`` (не ``sys.exit``).

Эталон поведения — дорога A (boot через ``SystemBuilder.build``), ВКЛЮЧАЯ
``merge_with_defaults(proc_dict, DEFAULT_PROCESS_SCHEMA)``.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from multiprocess_framework.modules.data_schema_module import deep_merge, process
from multiprocess_framework.modules.data_schema_module.core.helpers import (
    merge_with_defaults,
)
from multiprocess_framework.modules.process_manager_module.launcher.schema import (
    DEFAULT_PROCESS_SCHEMA,
)
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    APP_CONFIG_KEY,
    ORCHESTRATOR_PROCESS_NAME,
    OVERRIDE_CONFIG_KEY,
    RECIPE_PATH_CONFIG_KEY,
    ObservabilityLayers,
    apply_layers_to_proc_dict,
    resolve_recipe_section,
)
from multiprocess_framework.modules.process_manager_module.topology.blueprint import (
    SystemBlueprint,
    Wire,
)


def topology_structure(blueprint: dict[str, Any]) -> dict[str, Any]:
    """Часть топологии, которую нельзя восстановить из конфигов детей."""
    wires = [Wire.model_validate(wire) for wire in blueprint.get("wires") or ()]
    return deepcopy(
        {
            "wires": sorted([wire.source, wire.target] for wire in wires),
            "displays": blueprint.get("displays") or [],
            "display_definitions": blueprint.get("display_definitions") or [],
            "observability": resolve_recipe_section(blueprint.get("observability"), ORCHESTRATOR_PROCESS_NAME),
        }
    )


class BlueprintInvalid(Exception):
    """Ошибка валидации blueprint-топологии.

    Атрибут ``errors`` содержит список строк — описаний конкретных ошибок.
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__(f"Blueprint validation failed: {errors}")


class BlueprintAssembler:
    """Stateless сборщик: нормализованный blueprint dict → {name: proc_dict}.

    Параметры конструктора — контекст boot-сборки, которые нельзя вычислить
    из самого blueprint:

    - ``observability_section`` — СЫРАЯ секция ``observability`` из ``system.yaml``
      (слой L1). Раскладка (``expand_observability``) делается ЗДЕСЬ и per-process,
      поверх слоя L2 рецепта (``blueprint.observability``, Task 5.12). Сырой она
      приходит намеренно: разложить L1 снаружи значило бы материализовать его
      дефолты и лишить рецепт возможности их переопределить — слой, который
      нельзя перебить, не слой.
    - ``log_dir`` — каталог логов, выставляется на ``cfg.log_dir`` если тот пуст
      (паритет с launch.py п.5: log_dir выставляется МЕЖДУ build_configs и process).
    - ``telemetry_dict`` (PC 1.3) — глобальный дефолт секции ``telemetry.publish``
      (``TelemetryPublishConfig``-форма: ``default_interval_sec`` + ``metrics``) ИЛИ
      ``None``, если глобально не задан. **В отличие от** ``observability_section`` —
      НЕ инжектится безусловно: ``proc_dict["config"]["telemetry"]`` появляется
      ТОЛЬКО когда телеметрия реально задана (этот параметр ИЛИ per-process
      ``blueprint.processes[].telemetry``). Нет ни того, ни другого → ключ
      ``telemetry`` в proc_dict отсутствует вовсе — обратная совместимость с PC 1.2
      (``TelemetryGate`` строится только если секция присутствует).
    """

    def __init__(
        self,
        observability_section: dict[str, Any],
        log_dir: str = "logs",
        telemetry_dict: dict[str, Any] | None = None,
        recipe_path: str = "",
        app_config_path: str = "",
    ) -> None:
        self._observability_section = observability_section or {}
        self._recipe_path = recipe_path
        self._app_config_path = app_config_path
        self._log_dir = log_dir
        self._telemetry_dict = telemetry_dict

    def assemble(self, blueprint_dict: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Собрать proc_dict для каждого процесса из blueprint-топологии.

        Цепочка (паритет с дорогой A boot):
        1. ``SystemBlueprint.model_validate(blueprint_dict)`` — копирует, не мутирует вход.
        2. ``topology.infer_missing_collectors()`` — join/collector из wires (Ф4.7):
           процессам без явного ``inspector`` структурно выводится ``{mode: join, ...}``
           по графу связей, ДО ``check()``/``build_configs()``.
        3. ``topology.check()`` → при ошибках ``raise BlueprintInvalid``.
        4. ``topology.build_configs()`` → список ``GenericProcessConfig``.
        5. Для каждого cfg: если ``cfg.log_dir`` пуст → ``cfg.log_dir = self._log_dir``.
        6. ``name, proc_dict = process(cfg)`` — framework-конвертер.
        7. ``apply_layers_to_proc_dict(proc_dict, L1 → L2)`` (Task 5.12; общий шов с
           generic-дорогой после ревью 5.13 — молчащие слои секцию не создают) +
           сырая L2-дельта в ``config['observability_override']``.
        8. PC 1.3: ``proc_dict["config"]["telemetry"]`` — ТОЛЬКО если задано (глобально
           через ``telemetry_dict`` конструктора ИЛИ per-process
           ``blueprint.processes[].telemetry``), см. ``_resolve_telemetry``.
        9. ``merge_with_defaults(proc_dict, DEFAULT_PROCESS_SCHEMA)`` — нормализация
           (те же дефолты, что ``SystemLauncher.add_process``; идемпотентно).

        Args:
            blueprint_dict: Нормализованный blueprint dict (per-category defaults
                уже применены снаружи через ``normalize_blueprint``).

        Returns:
            ``{process_name: normalized_proc_dict}`` — готов к ``add_process``.

        Raises:
            BlueprintInvalid: если ``topology.check()`` вернул ошибки.
        """
        # model_validate создаёт КОПИЮ — входной dict не мутируется.
        topology = SystemBlueprint.model_validate(blueprint_dict)

        # Task 3.1: per-process telemetry override — из ТИПИЗИРОВАННОГО поля
        # ProcessConfig.telemetry (после валидации), а не raw-скан до model_validate.
        # None → нет override (процесс в мапе отсутствует); {} → override задан пустым.
        per_process_telemetry = {
            proc.process_name: proc.telemetry for proc in topology.processes if proc.telemetry is not None
        }

        # Ф4.7: join/inspector из wires — структурный вывод ДО check()/build_configs()
        # (снимает костыль _hoist_inspector_from_metadata; см. infer_missing_collectors).
        topology.infer_missing_collectors()

        errors = topology.check()
        if errors:
            raise BlueprintInvalid(errors)

        configs = topology.build_configs()

        # Паритет п.5 дороги A: log_dir выставляется на GenericProcessConfig
        # (наследник ProcessLaunchConfig) МЕЖДУ build_configs и process(cfg).
        for cfg in configs:
            if not cfg.log_dir:
                cfg.log_dir = self._log_dir

        # Task 5.12: слой L2 — сырая секция рецепта.
        #
        # Прежняя редакция этого комментария утверждала «None ≠ {}, различие
        # сохраняем — на нём держится provenance». Проверено при ревью 5.13:
        # НЕ держится. Оба потребителя секции неразличимы на этой паре —
        # `resolve_recipe_section(None, ...) == resolve_recipe_section({}, ...) == {}`,
        # и `orchestrator_observability_config` в обоих случаях не кладёт дольку.
        # Источник слоя берётся из `observability_recipe_path`, а не из того,
        # пуста секция или отсутствует. Эквивалентность закреплена тестом
        # `test_absent_and_empty_recipe_section_are_equivalent`, иначе она молча
        # разойдётся и комментарий станет верным задним числом.
        recipe_observability = topology.observability

        result: dict[str, dict[str, Any]] = {}
        for cfg in configs:
            name, proc_dict = process(cfg)
            # Раскладка per-process: L1 (system.yaml) → L2 (рецепт: defaults +
            # processes[name]). L0 подставит expand_observability валидацией.
            obs_override = resolve_recipe_section(recipe_observability, name)
            layers = ObservabilityLayers(app=self._observability_section, recipe=obs_override)
            # Раскладка «слои → менеджеры» общая с generic-дорогой (ревью 5.13).
            # Прежде здесь накладывалось БЕЗУСЛОВНО: у процесса с молчащими слоями
            # появлялась секция из голых дефолтов L0. Расхождение было латентным —
            # в прототипе system.yaml всегда несёт секцию observability.
            apply_layers_to_proc_dict(proc_dict, layers)
            # Сырая L2-дельта хранится ОТДЕЛЬНО (точный аналог telemetry_override):
            # файловый фолбэк `config.reload` читает system.yaml и знает только L1 —
            # без сохранённой дельты он пересобрал бы конфиг БЕЗ рецепта, и boot
            # разошёлся бы с reload. Ключ появляется только у процессов с дельтой.
            if obs_override:
                proc_dict["config"][OVERRIDE_CONFIG_KEY] = obs_override
            # Сырой L1 едет тем же способом и по той же причине: без него процесс
            # не отличит «ключ из system.yaml» от «дефолт фреймворка», и ответ
            # introspect.observability на «почему у меня INFO» стал бы выдумкой.
            if self._observability_section:
                proc_dict["config"][APP_CONFIG_KEY] = dict(self._observability_section)
            # Адрес слоя L2: без него `observability.persist` в дочернем процессе
            # не знает, куда сохранять, и «сохранить» превратилось бы в отказ.
            if self._recipe_path:
                proc_dict["config"][RECIPE_PATH_CONFIG_KEY] = self._recipe_path
            # Файл слоя L1 — чтобы provenance называл КОНКРЕТНЫЙ system.yaml, а не
            # абстрактное «app» (живой прогон: у детей источник был пуст).
            if self._app_config_path:
                proc_dict["config"]["observability_config_path"] = self._app_config_path
            override = per_process_telemetry.get(name)
            telemetry_section = self._resolve_telemetry(override)
            if telemetry_section is not None:
                proc_dict["config"]["telemetry"] = telemetry_section
            # Task 2.2 (находка C): сохранить СЫРУЮ per-process дельту рецепта (publish-уровень)
            # отдельно от уже слитой секции telemetry. config.reload из файла несёт только
            # GLOBAL publish; boot мержил global+override — reload обязан тоже. Ключ появляется
            # ТОЛЬКО у процессов с override (иначе boot ≡ reload без него и так совпадают).
            if override is not None:
                proc_dict["config"]["telemetry_override"] = override
            proc_dict = merge_with_defaults(proc_dict, DEFAULT_PROCESS_SCHEMA)
            result[name] = proc_dict

        return result

    def _resolve_telemetry(self, override: dict[str, Any] | None) -> dict[str, Any] | None:
        """Слить глобальный default (конструктор) с per-process override → секция ``telemetry``.

        Возвращает ``None``, если ТЕЛЕМЕТРИЯ НЕ задана нигде (ни глобально, ни у
        этого процесса) — тогда вызывающий код НЕ кладёт ключ ``telemetry`` в
        ``proc_dict["config"]`` вовсе (обратная совместимость с PC 1.2: нет секции →
        ``TelemetryGate`` не строится, публикация как раньше).

        Merge-семантика (глубокий merge, per-process побеждает): ``metrics.<name>``
        per-process перекрывает одноимённую global-запись (остальные global-метрики
        сохраняются); ``default_interval_sec`` per-process перекрывает global целиком.
        """
        # Различаем «ключ telemetry отсутствует» (override is None — процесса нет в
        # мапе _extract_per_process_telemetry) и «ключ задан явно, но пуст» (override
        # == {}). Пустой dict — намеренное «включить секцию с дефолтами» (симметрично
        # задокументированной семантике TelemetrySection.publish: {} на глобальном
        # уровне); `not override` схлопнул бы его в «не задано» — молча не то.
        if self._telemetry_dict is None and override is None:
            return None
        merged_publish = deep_merge(self._telemetry_dict or {}, override or {})
        return {"publish": merged_publish}
