"""SystemBlueprint — SchemaBase-чертёж системы.

Всё — SchemaBase: чертёж, процесс, связи.
Сериализуемый, валидируемый, редактируемый в UI, сохраняемый как рецепт.

Использование:
    blueprint = SystemBlueprint(
        name="color_mask_demo",
        processes=[
            ProcessConfig(process_name="camera_0", plugins=[...]),
            ProcessConfig(process_name="processor_0", plugins=[...]),
        ],
        wires=[
            Wire(source="camera_0.capture.frame", target="processor_0.color_mask.frame"),
        ],
    )

    errors = blueprint.validate()      # проверка портов до запуска
    configs = blueprint.build_configs() # → list[GenericProcessConfig]
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import Field, StrictBool, StrictStr, field_validator, model_validator

from ...data_schema_module import FieldMeta, SchemaBase, register_schema
from ...logger_module import get_std_logger
from ..core.stop_budget import STOP_WAVE_KEY, STOP_WINDOW_KEY
from ...process_module.generic.collector_registry import (
    COLLECTOR_CONFIG_KEY,
    LEGACY_COLLECTOR_CONFIG_KEY,
)
from ...process_module.plugins.port import Port, are_ports_compatible, available_keys, validate_chain_detailed
from ...process_module.plugins.registry import PluginRegistry
from ...process_module.generic.generic_process_config import GenericProcessConfig, PluginConfig

# D7: разъём доступен — `get_std_logger` работает и без поднятого LoggerManager
# (ранний буфер + stdlib-фолбэк, см. std_facade.py), а `as_generic_config()` зовут
# и до подъёма ProcessManager (launch.py), и внутри его собственного процесса.
# Прежде `from loguru import logger` писал напрямую в консоль — вторым форматом
# рядом с framework sink; своего писателя у SchemaBase-модели нет и не должно
# быть, есть только общий разъём модуля.
logger = get_std_logger("blueprint")

# Структурные ключи collector: их выводит ``infer_missing_collectors`` из wires и НЕ подмешивает из
# легаси-секции ``metadata`` (единый источник для ``infer`` и проверки затенения, C-28.3).
_STRUCTURAL_COLLECTOR_KEYS = ("mode", "inputs", "primary")


def _same_config_value(a: Any, b: Any) -> bool:
    """Равенство значений конфига, где NaN равен NaN на любой глубине dict/list/tuple (C-79).

    Обычное ``!=`` считает два разных объекта NaN неравными, и ``_pick`` писал ложный WARNING
    о конфликте typed-поля и extras (после границы процессов объекты NaN в контейнерах разные).
    Первая строка ``a is b`` обязательна: она защищает от падения на одном и том же массиве
    или самоссылающемся dict внутри контейнера в обеих частях (там старое ``!=`` не падало).
    ``type(a) is type(b)`` у list/tuple: ``["a"]`` против ``("a",)`` остаётся конфликтом.
    """
    if a is b:
        return True
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
        return True
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_config_value(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and type(a) is type(b):
        return len(a) == len(b) and all(map(_same_config_value, a, b))
    return a == b


@register_schema("WireV1")
class Wire(SchemaBase):
    """Связь между портами разных процессов.

    Формат адреса: "process_name.plugin_name.port_name"
    Пример: "camera_0.capture.frame" → "processor_0.color_mask.frame"
    """

    source: Annotated[
        str,
        FieldMeta("Источник", info="process.plugin.port — выходной порт"),
    ] = ""

    target: Annotated[
        str,
        FieldMeta("Приёмник", info="process.plugin.port — входной порт"),
    ] = ""

    description: Annotated[
        str,
        FieldMeta("Описание", info="Человекочитаемое описание связи"),
    ] = ""


@register_schema("ProcessConfigV1")
class ProcessConfig(SchemaBase):
    """Конфиг одного процесса в чертеже — SchemaBase.

    Содержит упорядоченный список плагинов.
    Порядок = порядок выполнения (configure/start).
    Shutdown — в обратном порядке.
    """

    process_name: Annotated[
        str,
        FieldMeta("Имя процесса", info="Уникальное имя в системе, без точки (разделитель адреса)"),
    ] = ""

    plugins: Annotated[
        list[dict[str, Any]],
        FieldMeta("Плагины", info="Упорядоченный список (PluginConfig.model_dump())"),
    ] = []

    priority: Annotated[
        str,
        FieldMeta("Приоритет", info="normal | high | low"),
    ] = "normal"

    @field_validator("priority", mode="before")
    @classmethod
    def _priority_not_none(cls, v: Any) -> Any:
        """GUI-нормализованные рецепты пишут пустой скаляр как explicit-null (YAML `priority:`).

        priority — обязательный str с дефолтом, поэтому None/"" ломали бы валидацию при
        hot-apply (boot маскирует это base-merge'ем, hot-apply — нет). Приводим к дефолту.
        """
        return "normal" if v is None or v == "" else v

    process_class: Annotated[
        str,
        FieldMeta("Класс процесса", info="Dotted path к классу (по умолчанию GenericProcess)"),
    ] = ""

    @field_validator("process_class", mode="before")
    @classmethod
    def _process_class_not_none(cls, v: Any) -> Any:
        """Домен-entity ``Process.process_class`` — ``str | None = None`` (см. domain/entities/
        process.py); ``Process.to_dict()`` (``model_dump(mode="json")``) пишет ``None`` явно для
        процессов без явного класса. ``ProcessConfig.process_class`` — обязательный ``str`` с
        дефолтом ``""`` — без этого коэрсера ``SystemBlueprint.model_validate()`` падал бы на
        КАЖДОМ процессе без явного class (RS-5: обнаружено gate-валидацией ``check_structure()``
        на Save/load-from-file — см. ``_priority_not_none`` выше, тот же класс дефекта).
        """
        return "" if v is None else v

    protected: Annotated[
        bool,
        FieldMeta("Protected", info="always-on: replace_blueprint/hot-apply процесс не останавливает."),
    ] = False

    run_required: Annotated[
        StrictBool | None,
        FieldMeta("Run required", info="Участие в готовности и run-gate PM. Не задано — обязательный процесс."),
    ] = Field(default=None, exclude_if=lambda value: value is None)

    drain_sources: Annotated[
        list[StrictStr] | None,
        FieldMeta("Inspection sources", info="Источники обязательной покадровой инспекции перед STOP."),
    ] = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("drain_sources", mode="before")
    @classmethod
    def _drain_sources_list(cls, value: Any) -> Any:
        if not isinstance(value, list):
            raise ValueError("drain_sources must be a list of source names")
        return value

    restart_policy: Annotated[
        dict[str, Any],
        FieldMeta(
            "Restart policy",
            info="Per-process авто-рестарт: {enabled, max_retries, backoff_sec, window_sec}. "
            "Пусто → глобальная политика. Рецепт задаёт для source/hub (Ф3.8/G1).",
        ),
    ] = {}

    depends_on: Annotated[
        list[str],
        FieldMeta(
            "Depends on",
            info="Имена процессов-апстримов: на boot этот процесс стартует ТОЛЬКО после "
            "того, как все перечисленные сообщили ready (Ф5 3.9, гейт FW_DEPENDS_ON_BOOT_ORDER). "
            "Пусто → без ограничений порядка. Предусловие supervision-tree (Ф8).",
        ),
    ] = []

    supervision_group: Annotated[
        str,
        FieldMeta(
            "Supervision group",
            info="Имя группы супервизии (OTP, NEW-6b): процессы с одним именем — одна группа. "
            "Стратегия rest_for_one/one_for_all (restart_policy.strategy) каскадит рестарт "
            "по членам группы. Пусто → процесс сам по себе (one_for_one).",
        ),
    ] = ""

    stop_window_s: Annotated[
        Any,
        FieldMeta(
            "Stop window",
            info="Окно стопа процесса, с (Task 1.11). Тип Any — значение идёт сырым до реестра PM: нестрогий "
            "pydantic иначе сделал бы '8' → 8.0 и True → 1.0 до проверки. Иначе — extras.stop_window_s.",
        ),
    ] = None

    stop_wave: Annotated[
        Any,
        FieldMeta(
            "Stop wave",
            info="Волна системного стопа (Task 1.3, ADR-PMM-043): 'main' (по умолчанию) или 'last' — процесс "
            "гасится после всех. Тип Any — значение идёт сырым до реестра PM: опечатка не роняет blueprint, "
            "негодное значение — WARNING без значения и волна main. Иначе — extras.stop_wave.",
        ),
    ] = None

    # --- Data Pipeline routing (Phase 5) ---

    chain_targets: Annotated[
        list[str],
        FieldMeta("Chain targets", info="Куда отправлять результат pipeline (имена процессов)."),
    ] = []

    source_target_fps: Annotated[
        float,
        FieldMeta("Source target FPS", info="Целевой FPS для source-плагинов.", min=1.0),
    ] = 25.0

    collector: Annotated[
        dict[str, Any],
        FieldMeta(
            "Коллектор",
            info="Режим корреляции DataReceiver: {mode: fanin|join, inputs, primary, ...}. "
            "До D4 ключ назывался 'inspector' — читается как алиас (см. _accept_legacy_"
            "collector_key), пишется всегда каноничным именем. Без mode — тонкая настройка "
            "выведенного join: при < 2 join-источниках check() даёт ошибку (C-22).",
        ),
    ] = {}

    io_peek: Annotated[
        dict[str, Any],
        FieldMeta("io-debug", info="Сводка in/out плагинов в дерево: {enabled, rate_hz, head_len}"),
    ] = {}

    executors: Annotated[
        dict[str, dict[str, Any]],
        FieldMeta(
            "Executors",
            info="Именованные исполнители процесса {name: {kind, serial, max_workers, max_pending}} "
            "(ExecutorManager, Task 1.9m). Чертёж только переносит запись в GenericProcessConfig; "
            "форму проверяет ExecutorManager.load_config (ExecutorSpec, extra=forbid) в процессе. "
            "Пусто → исполнителей нет, ключа в proc_dict['config'] нет.",
        ),
    ] = {}

    telemetry: Annotated[
        dict[str, Any] | None,
        FieldMeta(
            "Telemetry override",
            info="Per-process override секции telemetry.publish (метрики/частота), сливается "
            "поверх глобального дефолта. None → нет override (ключ telemetry в proc_dict не "
            "появляется). Typed-поле (не raw-скан до model_validate) — extra=ignore иначе "
            "молча отбросил бы ключ.",
        ),
    ] = None

    # --- Domain-opaque bag (C6 рычаг 1) ---

    extras: Annotated[
        dict[str, Any],
        FieldMeta(
            "Extras",
            info="Domain-opaque мешок: pipeline-специфичные ключи (collector/chain_targets/"
            "io_peek/...), которые framework не обязан знать по имени. Зеркалит формат "
            "app.yaml/manifest 'version + extras'. Типизированные поля выше — shorthand для "
            "самых частых ключей и имеют приоритет над одноимёнными в extras.",
        ),
    ] = {}

    metadata: Annotated[
        dict[str, Any],
        FieldMeta(
            "Metadata",
            info="Domain-opaque бэг GUI-редактора (домен-entity Process не имеет типизир. "
            "полей вроде collector — при сохранении сворачивает их сюда). Раньше молча "
            "терялся (extra=ignore до model_validate, см. снятый _hoist_inspector_from_"
            "metadata); теперь обычное typed-поле — не отбрасывается. Единственный "
            "потребитель — SystemBlueprint.infer_missing_collectors() (тонкая настройка "
            "collector.timeout_sec/... из legacy metadata, Ф4.7) и SystemBlueprint.check() "
            "(C-17: metadata.<ключ>.mode=join при невыведенном join — ошибка). "
            "metadata.collector/inspector — deprecated: штатно process-level collector "
            "без mode (ADR-PMM-017 п.7).",
        ),
    ] = {}

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_collector_key(cls, data: Any) -> Any:
        """Принять рецепт, написанный до D4: ключ ``inspector`` → ``collector``.

        Алиас на входе, а не переименование: 22 записи в yaml-рецептах читаются этим
        полем, и без алиаса они перестали бы находиться **молча** — `extra=ignore`
        выбросил бы неизвестный ключ, join не активировался бы, а симптом («линия не
        сольётся») к ключу не отсылает. Тот же класс, что снятый костыль
        ``_hoist_inspector_from_metadata``.

        Пишется всегда каноничным именем: ``model_dump`` знает только ``collector``,
        поэтому пересохранение рецепта из GUI канонизирует ключ.

        Явный ``collector`` приоритетнее: если заданы оба, легаси игнорируется —
        иначе старый ключ молча перекрывал бы новый.
        """
        if isinstance(data, dict) and LEGACY_COLLECTOR_CONFIG_KEY in data:
            legacy = data.get(LEGACY_COLLECTOR_CONFIG_KEY)
            if legacy and not data.get(COLLECTOR_CONFIG_KEY):
                data = dict(data)
                data[COLLECTOR_CONFIG_KEY] = legacy
                data.pop(LEGACY_COLLECTOR_CONFIG_KEY, None)
        return data

    def as_generic_config(self) -> GenericProcessConfig:
        """Конвертировать в GenericProcessConfig для launcher."""
        # Восстановить PluginConfig-инстансы для агрегации memory
        plugin_configs = _restore_plugin_configs(self.plugins)

        # Базовые kwargs — process_class передаётся если задан
        base_kwargs: dict = dict(priority=self.priority)
        if self.process_class:
            base_kwargs["process_class"] = self.process_class
        # protected пробрасываем всегда (нужен PM для skip при replace_blueprint)
        if self.protected:
            base_kwargs["protected"] = self.protected
        if self.run_required is not None:
            base_kwargs["run_required"] = self.run_required
        # restart_policy per-process (Ф3.6): непустой → в GenericProcessConfig →
        # build() вынесет на верхний уровень proc_dict → ProcessMonitor._resolve_policy.
        if self.restart_policy:
            base_kwargs["restart_policy"] = self.restart_policy
        # depends_on (Ф5 3.9): непустой → верхний уровень proc_dict → PM boot-порядок
        # волнами по readiness апстрима. Пустой не кладём (форму proc_dict не меняем).
        if self.depends_on:
            base_kwargs["depends_on"] = list(self.depends_on)
        # supervision_group (NEW-6b): непустой → верхний уровень proc_dict → монитор
        # каскадит рестарт по членам группы (strategy). Пустой не кладём.
        if self.supervision_group:
            base_kwargs["supervision_group"] = self.supervision_group

        # Data Pipeline routing.
        # C6 рычаг 1: приоритет typed-поля, ИНАЧЕ extras[key] — 100% back-compat для старых
        # рецептов, новые доменные ключи живут в extras без правки framework-схемы.
        #
        # Fable MED-4: «задано явно» определяем через Pydantic model_fields_set, НЕ через
        # sentinel-значение. Раньше `!= 25.0` / `or []` считали явный typed=25.0 (или явный
        # пустой список) «незаданным» → extras молча побеждал явный пин рецепта. Теперь
        # рецепт, явно указавший поле, всегда имеет приоритет над одноимённым в extras.
        extras = self.extras or {}
        fields_set = self.model_fields_set

        def _pick(key: str, default):
            if key in fields_set:  # рецепт задал typed-поле явно — оно и побеждает
                # Fable LOW-5: конфликт typed≠extras при обоих заданных — предупреждаем.
                if key in extras and not _same_config_value(extras[key], getattr(self, key)):
                    logger.warning(
                        f"ProcessConfig[{self.process_name}]: typed-поле '{key}'="
                        f"{getattr(self, key)!r} перекрывает extras['{key}']={extras[key]!r} "
                        f"(typed-приоритет)."
                    )
                return getattr(self, key)
            return extras.get(key, default)

        # Task 1.11: окно стопа — typed-поле или extras, сырым (проверка — в реестре PM).
        stop_window_s = _pick(STOP_WINDOW_KEY, None)
        if stop_window_s is not None:
            base_kwargs[STOP_WINDOW_KEY] = stop_window_s
        # Task 1.3: волна стопа — typed-поле или extras, сырым (проверка — в реестре PM).
        stop_wave = _pick(STOP_WAVE_KEY, None)
        if stop_wave is not None:
            base_kwargs[STOP_WAVE_KEY] = stop_wave
        chain_targets = _pick("chain_targets", [])
        source_fps = _pick("source_target_fps", 25.0)
        # Легаси-ключ в extras: typed-поле уже канонизировано before-валидатором, но
        # extras — domain-opaque мешок, его никто не переписывает. Читаем обе формы.
        collector = _pick(COLLECTOR_CONFIG_KEY, {}) or extras.get(LEGACY_COLLECTOR_CONFIG_KEY) or {}
        io_peek = _pick("io_peek", {})
        if chain_targets:
            base_kwargs["chain_targets"] = chain_targets
        if source_fps != 25.0:
            base_kwargs["source_target_fps"] = source_fps
        if collector:
            base_kwargs[COLLECTOR_CONFIG_KEY] = collector
        if io_peek:
            base_kwargs["io_peek"] = io_peek
        # C-47 / SPI.d0: именованные исполнители процесса. Без поля ключ executors молча терялся (extra=ignore
        # у ProcessConfig его отбрасывал); пустое значение ключа в base_kwargs не даёт — proc_dict прежний.
        if self.executors:
            base_kwargs["executors"] = dict(self.executors)
        # Ф7 G.4.b/G.7 (финальное ревью фазы G): SHM-ключи процесса-владельца из рецепта.
        # Живут ТОЛЬКО в extras (typed-поля ProcessConfig не плодим — рычаг C6 №1);
        # раньше объявленные в доках ключи молча отбрасывались Pydantic'ом (extra=ignore)
        # и НЕ долетали до GenericProcess — «заявлено, но не проведено».
        frame_ring_depth = _pick("frame_ring_depth", 0)
        copy_out_targets = _pick("copy_out_targets", [])
        # Потолок отставания исполнителя (2026-08-12). Тот же путь, что у ключей выше:
        # живёт в extras, до GenericProcess доезжает только будучи названным ЗДЕСЬ.
        # Проверено отказом: положенный в `metadata` ключ не доехал вовсе — `metadata`
        # читается только ради легаси-коллектора, а _pick смотрит в extras.
        chain_max_lag_items = _pick("chain_max_lag_items", 0)
        # Task 2.2e: срок застоя входа — СЫРЫМ (разбор и WARNING — в GenericProcess; float() уронил бы сборку).
        inbox_stall_s = _pick("inbox_stall_s", None)
        # Task 4.7c: явный размер data-очереди (0 = авто из топологии, см. build_configs).
        data_queue_maxsize = _pick("data_queue_maxsize", 0)
        # Task 4.7d-1: политика переполнения latest|every. Только extras, как chain_max_lag_items.
        # Проверка явная и ДО GenericProcessConfig: ошибка pydantic-Literal имени процесса не несёт.
        overflow = _pick("overflow", "latest")
        if overflow not in ("latest", "every"):
            raise ValueError(f"process {self.process_name!r}: overflow={overflow!r} — expected 'latest' or 'every'")
        if overflow == "every":
            base_kwargs["overflow"] = overflow
        if "drain_sources" in self.metadata:
            raise ValueError(f"{self.process_name}: use drain_sources or extras.drain_sources, not metadata")
        if "drain_sources" in fields_set or "drain_sources" in extras:
            if (
                "drain_sources" in fields_set
                and "drain_sources" in extras
                and self.drain_sources != extras["drain_sources"]
            ):
                raise ValueError(f"{self.process_name}: conflicting drain_sources and extras.drain_sources")
            sources = self.drain_sources if "drain_sources" in fields_set else extras["drain_sources"]
            if (
                not isinstance(sources, list)
                or not sources
                or not all(isinstance(s, str) and s.strip() and s == s.strip() for s in sources)
                or len(set(sources)) != len(sources)
                or overflow != "every"
                or self.run_required is False
            ):
                raise ValueError(f"{self.process_name}: drain_sources requires unique sources, every and run_required")
            base_kwargs["drain_sources"] = sources
        if frame_ring_depth:
            base_kwargs["frame_ring_depth"] = int(frame_ring_depth)
        if copy_out_targets:
            base_kwargs["copy_out_targets"] = list(copy_out_targets)
        if chain_max_lag_items:
            base_kwargs["chain_max_lag_items"] = int(chain_max_lag_items)
        if inbox_stall_s is not None:
            base_kwargs["inbox_stall_s"] = inbox_stall_s
        if data_queue_maxsize:
            base_kwargs["data_queue_maxsize"] = int(data_queue_maxsize)
        # Task 4.6: число потоков OpenCV процесса. Тот же путь, что у ключей выше:
        # без имени ЗДЕСЬ extras.cv_threads молча отбрасывается. None = не задан
        # (runner применит дефолт 2).
        cv_threads = _pick("cv_threads", None)
        if cv_threads is not None:
            # Сырое значение: pydantic отвергнет 'abc' / 2.9 ошибкой с именем поля cv_threads.
            base_kwargs["cv_threads"] = cv_threads

        if plugin_configs:
            return GenericProcessConfig.from_plugins(
                process_name=self.process_name,
                plugin_configs=plugin_configs,
                **base_kwargs,
            )

        return GenericProcessConfig(
            process_name=self.process_name,
            plugins=self.plugins,
            **base_kwargs,
        )

    @classmethod
    def from_plugins(cls, process_name: str, *plugins: PluginConfig, priority: str = "normal") -> ProcessConfig:
        """Удобный конструктор: принимает PluginConfig-объекты напрямую."""
        return cls(
            process_name=process_name,
            plugins=[p.model_dump() for p in plugins],
            priority=priority,
        )


@register_schema("SystemBlueprintV1")
class SystemBlueprint(SchemaBase):
    """Чертёж всей системы — SchemaBase.

    Описывает процессы, плагины и связи между ними.
    Валидируемый, сериализуемый, редактируемый в UI.
    """

    name: Annotated[
        str,
        FieldMeta("Имя", info="Название конфигурации системы"),
    ] = "default"

    description: Annotated[
        str,
        FieldMeta("Описание", info="Что делает эта конфигурация"),
    ] = ""

    processes: Annotated[
        list[ProcessConfig],
        FieldMeta("Процессы", info="Список процессов с плагинами"),
    ] = []

    wires: Annotated[
        list[Wire],
        FieldMeta("Связи", info="Межпроцессные связи между портами"),
    ] = []

    # Task 5.12 — слой L2 «что верно для ЭТОГО конвейера».
    # Форма: {"defaults": {...}, "processes": {"<имя>": {...}}} (короткая запись без
    # defaults/processes трактуется как defaults целиком, см. resolve_recipe_section).
    #
    # Тип — СЫРОЙ dict, а не ObservabilityConfig, и это не лень: типизированная
    # модель материализует дефолты, а слой обязан уметь МОЛЧАТЬ. После
    # model_validate у рецепта появились бы все ключи схемы, «отсутствие =
    # наследование снизу» исчезло бы, и любой рецепт стал бы владеть каждым
    # ключом наблюдаемости. Валидация формы происходит ниже по потоку —
    # в expand_observability, уже над РАЗРЕШЁННОЙ секцией.
    observability: Annotated[
        dict[str, Any] | None,
        FieldMeta("Наблюдаемость рецепта", info="Слой L2: defaults + per-process переопределения"),
    ] = None

    def _joining_sources(self) -> dict[str, dict[str, set[str]]]:
        """Join-источники по процессам: ``процесс -> источник -> src-порты``.

        Считаются только провода в входы с ``Port.effective_join`` (ADR-PMM-017 п.7):
        ``join=None`` — как ``not optional``, ``join=True`` включает и необязательный вход.
        Общий для ``infer_missing_collectors`` и ``check()`` — оба считают одним способом.
        """
        # target_process -> {source_process -> {source_port_names}}, только join-входы
        # (Port.effective_join; optional без join=True в join-обязательство не входит).
        # Группировка НЕ по target_port (проверено на живом рецепте, AU-3/follow-up В1 — см. docstring
        # "Известный edge (в)"): источник, кормящий несколько РАЗНЫХ target-портов
        # ОДНОГО процесса (frame+detections одного item на 2 параметра плагина), не
        # отличим структурно от источника с genuinely двумя независимыми потоками —
        # группировка по source_process (не по source+target_port) сохраняет прежнее
        # поведение для обоих случаев.
        required_sources: dict[str, dict[str, set[str]]] = {}

        # (process_name, plugin_name) -> plugin_class — симметрия с check() (AU-4,
        # follow-up В1): там `_find_plugin_entry(plugin_name, plugin_class)` берёт
        # plugin_class ИЗ pdict, поэтому лукап плагина, находимого ТОЛЬКО по
        # class-path (нестандартное/переопределённое имя), там резолвится. Здесь
        # раньше всегда передавался "" вторым аргументом — class-path fallback
        # в `_find_plugin_entry` был мёртвым кодом для этого вызова.
        plugin_class_by_addr: dict[tuple[str, str], str] = {
            (proc.process_name, pdict.get("plugin_name", "")): pdict.get("plugin_class", "")
            for proc in self.processes
            for pdict in proc.plugins
        }

        for wire in self.wires:
            src_parts = wire.source.split(".")
            tgt_parts = wire.target.split(".")
            if len(src_parts) != 3 or len(tgt_parts) != 3:
                continue  # не "process.plugin.port" — пропускаем

            src_process, _src_plugin, src_port = src_parts
            tgt_process, tgt_plugin, tgt_port_name = tgt_parts

            tgt_plugin_class = plugin_class_by_addr.get((tgt_process, tgt_plugin), "")
            entry = _find_plugin_entry(tgt_plugin, tgt_plugin_class)
            if entry is None:
                continue
            tgt_port = next((p for p in entry.inputs if p.name == tgt_port_name), None)
            if tgt_port is None or not tgt_port.effective_join:
                continue

            by_source = required_sources.setdefault(tgt_process, {})
            by_source.setdefault(src_process, set()).add(src_port)
        return required_sources

    def infer_missing_collectors(self) -> None:
        """Вывести collector(join) из wires для процессов без явного collector (Ф4.7).

        Заменяет костыль ``_hoist_inspector_from_metadata`` (снят вместе с этим методом):
        раньше корректность join зависела от того, попал ли ключ в правильное
        место рецепта (прямой ключ vs ``metadata`` — GUI-save мог молча уронить его туда,
        где бэкенд его не видел). Теперь join — СТРУКТУРНЫЙ факт графа wires, не зависит
        от расположения поля.

        Признак join: процесс получает порт(ы) с ``Port.effective_join`` (``join``, иначе
        ``not optional``; ``join=True`` включает и необязательный вход, ADR-PMM-017 п.7) от
        ≥2 РАЗНЫХ процессов-источников. Считаем именно процессы, не wires — один источник
        может слать несколько полей одним item (тот же ``data_type``, см.
        ``PipelineExecutor``/``SourceProducer``), поэтому N wires от одного процесса — всё
        ещё ОДИН вход для join. Опциональные порты без ``join=True`` (триггеры/
        best-effort сигналы, напр. пульт) НЕ считаются: подтверждено на живых рецептах —
        ``layout``/``points`` получают ≥2 источника, но все входы кроме одного
        опциональны → остаются fanin (иначе false positive).

        Тег входа берётся из SOURCE-порта wire (не target) — это имя = ``data_type``
        конвенция продюсера (``item.setdefault("data_type", "frame")``, плагины вроде
        ``line_filter`` переопределяют на свой output-порт), а НЕ имя порта получателя
        (может отличаться — см. ``center_crop.trigger_in`` ← источник
        ``line_filter.overlay``, тег всё равно "overlay"). "frame" — приоритетный
        тег/primary, если есть среди источников; иначе первый по алфавиту.

        **Известный edge (в): источник с ДВУМЯ РАЗНЫМИ тегами → берётся ОДИН (AU-3,
        follow-up В1, ADR-PMM-017 п.6).** Если источник шлёт ≥2 РАЗНЫХ source-порта
        одному target (напр. "frame" и "detections" — двойник живого
        ``circle_detector`` → ``circle_draw.frame``/``circle_draw.detections`` в
        ``hikvision_letter_robot.yaml``), тег на этот источник берётся ОДИН
        ("frame"-приоритет, иначе первый по алфавиту среди ВСЕХ src-портов этого
        источника, вне зависимости от того, на сколько разных target-портов они
        распределены) — не задокументированный полный список. Это НЕ доработано в
        группировку "1 источник = N тегов по числу его target-портов", потому что
        структурно неотличимо от легитимного "несколько полей ОДНОГО item на разные
        параметры соседнего плагина" (тот самый ``circle_draw`` — frame+detections из
        ОДНОГО кадра, не 2 независимых потока с разным timing) — граф wires не хранит
        "это один runtime item или два". См. ``ADR-PMM-017`` п.6.

        **ИНВАРИАНТ (ADR-PMM-017, process_manager_module/DECISIONS.md):** тег = имя
        source-порта совпадает с реальным runtime ``data_type`` ТОЛЬКО по конвенции
        «имя output-порта плагина == emitted data_type» — это конвенция кодовой базы,
        НЕ проверяемый инвариант схемы. Плагин, чей output-порт назван иначе, чем
        ``data_type``, который он реально ставит в item, даст расхождение
        ``inputs`` ↔ реальная корреляция (тихая деградация в passthrough одного
        primary по таймауту, без крэша). Два источника с ОДИНАКОВЫМ тегом (напр. две
        камеры, обе с source-портом "frame") коллапсируют в join с ОДНИМ элементом
        ``inputs`` — ждёт первый прибывший item с этим тегом, а не оба источника
        (было — plain fanin). Оба случая — задокументированная граница, не баг;
        рецепт, которому нужно иное поведение, обязан объявить явный ``collector``
        (escape-hatch, включая ``{mode: fanin}``) — см. ADR-PMM-017 п.3/4.

        Тонкая настройка (``timeout_sec``/``list_merge_keys``/``inactive_sec``) не
        выводима из графа — если есть в ``metadata`` (legacy GUI-save путь),
        подмешивается поверх структурного skeleton'а; ``metadata`` больше не молча
        теряется (``extra=ignore`` раньше отбрасывал её до ``model_validate``) — стала
        обычным typed-полем.

        Явный ``collector`` (прямой typed-ключ ИЛИ ``extras``, в т.ч. легаси-имя) —
        приоритетнее и НЕ переопределяется: ручная настройка выигрывает у вывода из графа.
        Явный ``collector`` без ``mode`` — тонкая настройка: при ≥ 2 join-источниках применяется,
        при меньшем числе ``check()`` даёт ошибку (C-22).

        Мутирует ``self.processes`` IN PLACE. Вызывать ПОСЛЕ ``model_validate``
        (валидация уже сделала копию — мутация внутренней копии, не входа вызывающей
        стороны), ДО ``build_configs()``/``check()``.
        """
        required_sources = self._joining_sources()

        for proc in self.processes:
            # Deprecated (ADR-PMM-017 п.7): непустой metadata.collector/inspector читается
            # как раньше, но штатное место — process-level ``collector``. Один раз на
            # процесс за вызов; значение metadata в текст не попадает.
            if _legacy_metadata_section(proc)[1]:
                logger.warning(
                    f"Процесс '{proc.process_name}': metadata.collector/metadata.inspector устарел "
                    f"(deprecated); штатный ключ — process-level collector (тонкая настройка без mode, "
                    f"join выводится из портов, ADR-PMM-017 п.7)"
                )
            # Явная секция корреляции: typed-поле приоритетнее extras (обе формы ключа).
            extras_bag = proc.extras or {}
            _, explicit = _explicit_collector(proc)
            # Escape-hatch (вывод НЕ применяется) — только если конфиг задаёт mode.
            # Mode-less конфиг (напр. {timeout_sec: 5}) — НЕ escape-hatch, а тонкая
            # настройка: вывод mode/inputs/primary из wires всё равно срабатывает, а
            # прочие ключи подмешиваются поверх (иначе mode-less секция молча
            # отключала бы join — F2). Симметрично legacy metadata.
            if explicit.get("mode"):
                continue

            sources = required_sources.get(proc.process_name, {})
            if len(sources) < 2:
                continue  # < 2 join-источников (Port.effective_join) — join не нужен (fanin остаётся дефолтом)

            # Известный edge (в) (AU-3, follow-up В1, ADR-PMM-017 п.6, см. docstring):
            # источник с ≥2 РАЗНЫМИ src-портами даёт ОДИН тег на весь источник
            # ("frame"-приоритет, иначе первый по алфавиту) — не по числу его
            # target-портов. Задокументированная граница, не баг (см. docstring).
            tags = ["frame" if "frame" in ports else sorted(ports)[0] for _src, ports in sorted(sources.items())]
            unique_tags = sorted(set(tags), key=lambda t: (t != "frame", t))
            primary = "frame" if "frame" in unique_tags else unique_tags[0]

            derived: dict[str, Any] = {"mode": "join", "inputs": unique_tags, "primary": primary}

            # Тонкая настройка (структурные mode/inputs/primary остаются из wires):
            # mode-less явная секция (typed/extras) + legacy metadata —
            # оба подмешивают только НЕ-структурные ключи (timeout_sec/… ) поверх skeleton.
            legacy = _legacy_metadata_section(proc)[1]
            for tuning in (explicit, legacy):
                if isinstance(tuning, dict):
                    for key, value in tuning.items():
                        if key not in _STRUCTURAL_COLLECTOR_KEYS:
                            derived[key] = value

            proc.collector = derived
            # Снять mode-less shadow из extras: proc.collector теперь авторитетен (в
            # model_fields_set через validate_assignment), но mode-less ключ в extras
            # иначе провоцировал бы ложный conflict-warning в as_generic_config._pick.
            # Чистим ОБЕ формы: легаси-ключ в extras никем не канонизируется.
            shadow_keys = {
                key
                for key in (COLLECTOR_CONFIG_KEY, LEGACY_COLLECTOR_CONFIG_KEY)
                if isinstance(extras_bag.get(key), dict) and not extras_bag[key].get("mode")
            }
            if shadow_keys:
                proc.extras = {k: v for k, v in proc.extras.items() if k not in shadow_keys}

    def build_configs(self) -> list[GenericProcessConfig]:
        """Собрать список GenericProcessConfig для launcher.

        Task 4.7c: после сборки каждому процессу, получающему кадры от писателя кольца,
        проставляется бюджет «в полёте» в КАДРАХ (``chain_max_lag_items`` и ``inflight_budget``),
        выведенный из топологии; data-очередь (потолок памяти) из топологии не выводится.
        Ошибки несовместимых явных значений поднимаются здесь, при сборке.
        """
        configs = [p.as_generic_config() for p in self.processes]
        by_name = {c.process_name: c for c in configs}
        # Match the actual process-level address space, including aliases. A
        # per-frame proof may only follow a single exact process address.
        predecessors: dict[str, set[str]] = {name: set() for name in by_name}
        for config in configs:
            for target in config.chain_targets:
                head = target.split(".")[0]
                if head in predecessors:
                    predecessors[head].add(config.process_name)
        for terminal in configs:
            if not terminal.drain_sources:
                continue
            upstream = {terminal.process_name}
            stack = [terminal.process_name]
            while stack:
                unseen = predecessors[stack.pop()] - upstream
                upstream.update(unseen)
                stack.extend(unseen)
            covered = set()
            for name in terminal.drain_sources:
                origin = by_name.get(name)
                if origin is None or origin.run_required is False or origin.drain_sources:
                    raise ValueError(f"{terminal.process_name}: invalid or optional drain_sources entry {name!r}")
                covered.update(self._validate_drain_path(origin, terminal, by_name, upstream))
                origin.drain_source = True
            unexpected = upstream - covered
            if unexpected:
                raise ValueError(
                    f"{terminal.process_name}: drain_sources excludes incoming processes {sorted(unexpected)}"
                )
            for wire in self.wires:
                sender, receiver = wire.source.split(".")[0], wire.target.split(".")[0]
                sender_config = by_name.get(sender)
                if (
                    receiver in covered
                    and sender != receiver
                    and (sender_config is None or receiver not in sender_config.chain_targets)
                ):
                    raise ValueError(
                        f"{sender} → {receiver}: drain_sources wire has no corresponding chain_targets route"
                    )
        self._apply_inflight_budgets(configs)
        return configs

    @staticmethod
    def _validate_drain_path(origin, terminal, by_name, upstream: set[str]) -> set[str]:
        """Only one ordered path may deliver each origin to this terminal."""
        from ...message_module.addressing import is_broadcast

        current = origin
        seen = set()
        while True:
            if current.process_name in seen or current.protected or current.run_required is False:
                raise ValueError(
                    f"{current.process_name}: drain_sources requires a mandatory, replaceable, acyclic path"
                )
            seen.add(current.process_name)
            if current is not origin and current.overflow != "every":
                raise ValueError(f"{current.process_name}: drain_sources requires overflow=every on the entire path")
            if current is not origin and current.collector.get("mode") == "join":
                raise ValueError(f"{current.process_name}: drain_sources does not support a multi-input join")
            if any(is_broadcast(target) for target in current.chain_targets):
                raise ValueError(f"{current.process_name}: drain_sources does not support broadcast on its path")
            targets = [target for target in current.chain_targets if target.split(".")[0] in upstream]
            if current is terminal:
                if targets:
                    raise ValueError(f"{current.process_name}: drain_sources terminal routes back into its own path")
                break
            if len(targets) != 1 or targets[0] not in by_name:
                raise ValueError(f"{current.process_name}: expected one drain_sources path to {terminal.process_name}")
            # GenericProcess treats copy_out_targets (default: gui) as readers
            # that do not return SHM loans. Excluding a mandatory data edge
            # undercounts the writer's readers and permits reuse before read.
            copy_out = current.copy_out_targets or ["gui"]
            if targets[0] in copy_out:
                raise ValueError(
                    f"{current.process_name}: drain_sources mandatory destination {targets[0]!r} is in copy_out_targets"
                )
            if targets[0] not in current.drain_targets:
                current.drain_targets.append(targets[0])
            current = by_name[targets[0]]
        return seen

    def _apply_inflight_budgets(self, configs: list[GenericProcessConfig]) -> None:
        """Выставить lag и бюджет «в полёте» получателям кадров (Task 4.7c, правило «кадры в полёте <= D - 2»).

        Получатель кадров — процесс, который называют в ``chain_targets`` писателя (generic) или
        приёмник wire между РАЗНЫМИ процессами. Бюджет получателя считается только по его
        собственным писателям (минимум их колец), поэтому камеры друг на друга не влияют.
        Процесс без входа от писателя кольца не трогается (очередь 50, lag как задан).
        Писатель с ``frame_ring_depth`` 0 — кольцо ``DEFAULT_FRAME_RING_DEPTH``; wire берёт
        глубину из кольца процесса-источника (так же, как chain_targets).
        """
        from ...message_module.addressing import is_broadcast
        from ...shared_resources_module.qos import DEFAULT_FRAME_RING_DEPTH
        from .inflight import inflight_budget, ring_budget

        by_name = {cfg.process_name: cfg for cfg in configs}
        writer_depths: dict[str, list[int]] = {}
        for cfg in configs:
            depth = cfg.frame_ring_depth or DEFAULT_FRAME_RING_DEPTH
            for target in cfg.chain_targets or []:
                if not target or is_broadcast(str(target)):
                    continue
                head = str(target).split(".")[0]
                if head in by_name:
                    writer_depths.setdefault(head, []).append(depth)
        for wire in self.wires:
            src_proc = wire.source.split(".")[0]
            tgt_proc = wire.target.split(".")[0]
            if src_proc and src_proc != tgt_proc and tgt_proc in by_name:
                # Глубина — из кольца ИСТОЧНИКА провода (вердикт CTO, C-1): иначе ручка
                # frame_ring_depth писателя мертва, стоит ему добавить порт-провод.
                src_cfg = by_name.get(src_proc)
                depth = (src_cfg.frame_ring_depth if src_cfg else 0) or DEFAULT_FRAME_RING_DEPTH
                writer_depths.setdefault(tgt_proc, []).append(depth)

        for name, depths in writer_depths.items():
            cfg = by_name[name]
            # data_queue_maxsize топологией НЕ пишется (C2): это потолок памяти — явный из рецепта
            # или 0 (-> 50 при регистрации). Бюджет считает кадры: lag + измеряемый транзит.
            _, cfg.chain_max_lag_items = inflight_budget(
                depths,
                queue=cfg.data_queue_maxsize or None,
                lag=cfg.chain_max_lag_items or None,
                process=name,
            )
            cfg.inflight_budget = ring_budget(depths, process=name)

    def shm_names(self) -> list[str]:
        """Все SHM-имена из всех процессов."""
        names = []
        for cfg in self.build_configs():
            mem = cfg.memory
            if mem:
                names.extend(k for k in mem if k != "coll")
        return names

    def _duplicate_process_names(self) -> list[str]:
        """Дубли имён процессов — общая проверка для :meth:`check` и :meth:`check_structure`."""
        errors: list[str] = []
        process_names: set[str] = set()
        for proc in self.processes:
            if proc.process_name in process_names:
                errors.append(f"Дублирование имени процесса: '{proc.process_name}'")
            process_names.add(proc.process_name)
        return errors

    def _dotted_process_names(self) -> list[str]:
        """C-25: точка в ``process_name`` — ошибка (ADR-PMM-017 п.9). Одна ошибка на процесс.

        Точка разделяет уровни адреса (``процесс.воркер``, ``процесс.плагин.порт``), роутер берёт
        процессом первый сегмент (``address.py``): процесс ``draw.a`` он адресует как ``draw``.
        Не зависит от ``PluginRegistry`` — общий для :meth:`check` и :meth:`check_structure`.
        """
        from ...message_module.addressing.address import SEPARATOR

        return [
            f"Процесс '{proc.process_name}': точка в имени процесса запрещена — точка разделяет уровни "
            f"адреса (процесс.воркер, процесс.плагин.порт); роутер прочтёт адрес '{proc.process_name}' "
            f"как процесс '{proc.process_name.split(SEPARATOR)[0]}'. Переименуй процесс "
            f"(например, '{proc.process_name.replace(SEPARATOR, '_')}'), ADR-PMM-017 п.9"
            for proc in self.processes
            if _is_dotted_process(proc)
        ]

    def _unknown_observability_processes(self) -> list[str]:
        """Имя в ``observability.processes``, которого нет в рецепте (Task 5.5, шаг 10 из 5.13).

        **Почему именно здесь, а не громкой строкой при сборке.** Дилемма «чем быть
        громким, когда логгера ещё нет» снимается тем, что проверка не нуждается в
        логгере: `observability.processes` и список процессов лежат в ОДНОМ
        документе, значит несовпадение — опечатка, а не расхождение источников, и
        это ровно тот класс, для которого валидация чертежа и существует (дубли
        имён, неподключённые обязательные входы). Оба сборщика зовут ``check()`` и
        падают на его ошибках — механизм уже есть, второго не вводим.

        Отсюда же граница: секцию из ``system.yaml`` (L1) и из спутника рецепта
        здесь НЕ судим. Они авторятся отдельно от списка процессов, и там имя
        «лишнего» процесса — законное переиспользование между рецептами; для них
        путь мягкий (громкая строка + ``unknown_refs`` в ответе ``config.reload``).

        Оркестратор входит в известные имена **обязательно**: с задачи 5.13 он
        адресуем секцией наравне с детьми, но в ``self.processes`` его нет —
        забудь мы это, и собственная фича 5.13 отвергалась бы как опечатка.
        """
        from ...process_module.configs.observability_layers import ORCHESTRATOR_PROCESS_NAME
        from ...process_module.configs.observability_refs import unknown_recipe_processes

        known = {proc.process_name for proc in self.processes} | {ORCHESTRATOR_PROCESS_NAME}
        orphans = unknown_recipe_processes(self.observability, known)
        if not orphans:
            return []
        available = ", ".join(sorted(known))
        return [
            f"observability.processes: процесса '{name}' в рецепте нет — исправь имя или удали запись "
            f"(есть: {available})"
            for name in orphans
        ]

    def _unaddressable_chain_targets(self) -> list[str]:
        """``chain_targets``, ведущие в процесс, которого в топологии нет (план D8).

        **Почему это отдельная проверка, а не следствие проверки wires.** Провод
        (``wires``) судится по портам плагинов и уже отвергает неизвестный адрес;
        ``chain_targets`` — ДРУГАЯ ось (маршрут между процессами), и её не судил
        никто. Расхождение стоило шторма: ``stitcher.chain_targets: [gui]`` при
        отсутствующем процессе ``gui`` давал отказ доставки на КАЖДЫЙ кадр —
        1418 отказов за 30 с на стенде, и ни строки о причине в самой топологии.

        Адрес иерархический (``процесс[.воркер…]``) — судится первый сегмент:
        ниже процесса резолв происходит уже на приёме, и топология про него
        ничего не знает. Broadcast-адреса пропускаются: у них адресат не имя.

        Оркестратор входит в известные имена: его в ``self.processes`` нет, но
        адресовать его законно (та же оговорка, что у
        :meth:`_unknown_observability_processes`).
        """
        from ...message_module.addressing import is_broadcast
        from ...process_module.configs.observability_layers import ORCHESTRATOR_PROCESS_NAME

        known = {proc.process_name for proc in self.processes} | {ORCHESTRATOR_PROCESS_NAME}
        errors: list[str] = []
        for proc in self.processes:
            for target in proc.chain_targets or []:
                if not target or is_broadcast(str(target)):
                    continue
                head = str(target).split(".")[0]
                if head not in known:
                    errors.append(
                        f"chain_targets: процесс '{proc.process_name}' адресует '{target}', "
                        f"но процесса '{head}' в топологии нет — объяви его или убери адрес "
                        f"(есть: {', '.join(sorted(known))})"
                    )
        return errors

    def check_structure(self) -> list[str]:
        """Публичный gate структурной валидации (RS-5, C-4): дубли имён + точка в имени + циклы.

        НЕ зависит от PluginRegistry — безопасен как gate на запись рецепта
        (единый Save, load-from-file) даже в разреженном окружении (headless/
        тесты), где полный :meth:`check` (порты/auto-wiring) даёт ложные wire-
        ошибки (см. audit 2026-07-12). По той же причине детекция циклов НЕ
        встроена в :meth:`check` — вынесена сюда, чтобы не расширять контракт
        pre-launch/boot/switch-валидации (``check()`` вызывается из
        ``backend/assembly/assembler.py`` на boot/switch — межпроцессная
        обратная связь p1<->p2, легальная request/response-пара, там не
        запрещена и не должна становиться внезапно недопустимой).

        Циклы ищутся на PROCESS-level графе (ребро source_proc -> target_proc
        для каждого wire). Wire ВНУТРИ одного процесса (source_proc ==
        target_proc — явный внутрипроцессный роутинг между плагинами одного
        процесса) НЕ считается ребром графа процессов и не может создать
        ложный self-loop цикл.

        **Адресуемость входит в этот гейт с задачи 4.3 (Н-13).** Страж
        ``_unaddressable_chain_targets`` (план D8) стоял только на boot-валидации
        ``check()``, а GUI-сохранение шло через ``check_structure()`` — то есть
        рецепт с адресом в никуда записывался на диск молча, и цена приходила
        позже и в другом месте: 1418 отказов доставки за 30 с на стенде, без
        строки о причине в самой топологии. Страж, поставленный на одну из двух
        дорог, не закрывает класс — правку GUI сохраняет именно эта дорога.

        Обе добавленные проверки не зависят от ``PluginRegistry`` (сверяют имена
        процессов), поэтому гейт остаётся годным в разреженном окружении — то
        свойство, ради которого ``check_structure`` и отделён от ``check``.

        Returns:
            Список ошибок. Пустой = граф структурно корректен (без циклов/дублей,
            все адреса ведут в объявленные процессы).
        """
        errors: list[str] = list(self._duplicate_process_names())
        errors.extend(self._dotted_process_names())
        errors.extend(self._unknown_observability_processes())
        errors.extend(self._unaddressable_chain_targets())

        edges: list[tuple[str, str]] = []
        for wire in self.wires:
            src_proc = wire.source.split(".")[0]
            tgt_proc = wire.target.split(".")[0]
            if src_proc and tgt_proc and src_proc != tgt_proc:
                edges.append((src_proc, tgt_proc))

        cycle = _find_cycle(edges)
        if cycle is not None:
            errors.append(f"Граф содержит цикл: {' -> '.join(cycle)}")

        return errors

    def check(self) -> list[str]:
        """Валидация чертежа до запуска.

        Проверяет:
        1. Дублирование имён процессов
        2. Цепочки плагинов внутри каждого процесса (auto-wiring)
        3. Wire-связи между процессами (совместимость портов)
        4. Все обязательные входы подключены
        5. ``metadata.<ключ>.mode=join`` при невыведенном join — ошибка (C-17)
        6. ``collector`` без mode при невыведенном join — ошибка (C-22)
        7. Точка в ``process_name`` — ошибка (C-25, ADR-PMM-017 п.9); та же проверка в
           :meth:`check_structure`
        8. ``metadata.<ключ>`` (deprecated), которая не применится, — ошибка (C-28)

        НЕ проверяет циклы графа wires — та проверка живёт только в
        :meth:`check_structure` (RS-5 Save/load-gate); межпроцессная обратная
        связь (request/response) — легальный паттерн на boot/switch, и этот
        метод остаётся именно тем контрактом, что был до RS-5 (не расширяем
        pre-launch/boot-валидацию бесплатно вместе с gate-валидацией записи).

        Returns:
            Список ошибок. Пустой = всё ОК.
        """
        errors: list[str] = list(self._duplicate_process_names())
        errors.extend(self._dotted_process_names())
        errors.extend(self._unknown_observability_processes())
        errors.extend(self._unaddressable_chain_targets())

        # Раздельные карты входов и выходов — плагин может иметь
        # одноимённые input/output порты (e.g. "frame" → "frame")
        input_map: dict[str, Port] = {}  # address → Port
        output_map: dict[str, Port] = {}  # address → Port
        # address → (процесс, плагин, порт): точка в имени процесса запрещена (_dotted_process_names);
        # карта нужна, чтобы не разбирать адрес повторно.
        input_origin: dict[str, tuple[str, str, str]] = {}

        for proc in self.processes:
            for pdict in proc.plugins:
                plugin_name = pdict.get("plugin_name", "")
                plugin_class = pdict.get("plugin_class", "")

                # Ищем плагин в реестре для получения портов
                entry = _find_plugin_entry(plugin_name, plugin_class)
                if entry is None:
                    continue

                for port in entry.inputs:
                    addr = f"{proc.process_name}.{plugin_name}.{port.name}"
                    input_map[addr] = port
                    input_origin[addr] = (proc.process_name, plugin_name, port.name)

                for port in entry.outputs:
                    addr = f"{proc.process_name}.{plugin_name}.{port.name}"
                    output_map[addr] = port

        # Проверяем Wire-связи
        wired_inputs: set[str] = set()

        for wire in self.wires:
            if wire.source not in output_map:
                errors.append(f"Wire: источник '{wire.source}' не найден среди выходов")
                continue
            if wire.target not in input_map:
                errors.append(f"Wire: приёмник '{wire.target}' не найден среди входов")
                continue

            src_port = output_map[wire.source]
            tgt_port = input_map[wire.target]

            if not are_ports_compatible(src_port, tgt_port):
                errors.append(
                    f"Wire: {wire.source} ({src_port.dtype} {src_port.shape}) "
                    f"несовместим с {wire.target} ({tgt_port.dtype} {tgt_port.shape})"
                )
            else:
                wired_inputs.add(wire.target)

        # Ф4.3 (C-4) + 5.9a: validate_chain_detailed — детальная диагностика ВНУТРИпроцессной
        # цепочки. Модель доступности: вход узла покрыт, если ИМЯ порта есть среди имён
        # проводов процесса (wired_names) ∪ выходов узлов выше (available_keys).
        # Граница модели: плагин, возвращающий свежий dict, сбрасывает ключи; валидатор
        # этого не видит (OPEN_QUESTIONS 2026-10-03, решение CTO; ADR-PM-052).
        # Входы, покрытые явным Wire по адресу, исключаем из
        # chain_inputs: они не обязаны совпадать с выходом узла выше (fan-in).
        # Адрес процесса вставляем в текст «ключа нет» здесь: validate_chain его не знает.
        reported: set[str] = set()  # адреса, уже названные ошибкой цепочки — один вход, одна ошибка
        wired_names_by_process: dict[str, list[str]] = {}  # процесс -> имена портов, пришедшие проводом
        for target in wired_inputs:
            origin_proc, _, origin_port = input_origin[target]
            wired_names_by_process.setdefault(origin_proc, []).append(origin_port)
        for proc in self.processes:
            wired_names = wired_names_by_process.get(proc.process_name, [])
            chain: list[tuple[str, list[Port], list[Port]]] = []
            for pdict in proc.plugins:
                plugin_name = pdict.get("plugin_name", "")
                plugin_class = pdict.get("plugin_class", "")
                entry = _find_plugin_entry(plugin_name, plugin_class)
                if entry is None:
                    chain.append((plugin_name, [], []))
                    continue
                addr_prefix = f"{proc.process_name}.{plugin_name}."
                chain_inputs = [p for p in entry.inputs if (addr_prefix + p.name) not in wired_inputs]
                chain.append((plugin_name, chain_inputs, list(entry.outputs)))
            for plugin_name, port_name, text in validate_chain_detailed(chain, wired_inputs=wired_names):
                reported.add(f"{proc.process_name}.{plugin_name}.{port_name}")
                if text.startswith("Вход '"):
                    text = f"Вход '{proc.process_name}." + text[len("Вход '") :]
                errors.append(text)

        # Проверяем обязательные входы
        for addr, port in input_map.items():
            if not port.optional and addr not in wired_inputs and addr not in reported:
                # Сюда доходят только входы, которых цепочка НЕ назвала ошибкой, то есть уже
                # покрытые ею; _is_covered_by_auto_wiring вернёт False лишь при двух
                # одноимённых плагинах в процессе (index() берёт первый) — тогда ошибка нужна.
                proc_name, plugin_name, _ = input_origin[addr]
                proc_cfg = next((p for p in self.processes if p.process_name == proc_name), None)
                if proc_cfg and _is_covered_by_auto_wiring(
                    proc_cfg, plugin_name, port, wired_names_by_process.get(proc_name, [])
                ):
                    continue
                errors.append(f"Вход '{addr}' ({port.dtype}) не подключен")

        errors.extend(self._metadata_join_errors())
        errors.extend(self._modeless_collector_errors())
        errors.extend(self._unapplied_metadata_errors())
        return errors

    def _modeless_collector_errors(self) -> list[str]:
        """C-22: явный ``collector`` без ``mode`` при невыведенном join (ADR-PMM-017 п.8).

        Mode-less секция — тонкая настройка выведенного join (``timeout_sec`` и т.п.):
        ``infer_missing_collectors`` применяет её только при ≥ 2 join-источниках. При меньшем
        числе настройка молча давала бы fanin — вместо этого громкая ошибка. Результат не
        зависит от того, вызывался ли ``infer``. Одна ошибка на процесс; значения секции в
        текст не попадают (только ключи).
        """
        errors: list[str] = []
        joining = self._joining_sources()
        for proc in self.processes:
            if _is_dotted_process(proc):
                continue  # имя с точкой уже названо C-25; его провода _joining_sources не считает
            key, explicit = _explicit_collector(proc)
            if not explicit or explicit.get("mode"):
                continue
            n_sources = len(joining.get(proc.process_name, {}))
            if n_sources >= 2:
                continue
            keys = ", ".join(sorted(str(k) for k in explicit))
            errors.append(
                f"Процесс '{proc.process_name}': {key} без mode (ключи: {keys}) — тонкая настройка "
                f"выведенного join, но join не выведен (join-источников: {n_sources}, нужно ≥ 2). "
                f"Штатно: вход, участвующий в join, объявляет Port(join=True) и подключён проводом; "
                f"настройка fanin — {key}: {{mode: fanin, …}}; иначе удали {key}"
            )
        return errors

    def _metadata_join_errors(self) -> list[str]:
        """C-17: ``metadata.<ключ>.mode=join`` заявлен, а join не применён (ADR-PMM-017 п.7).

        Эффективный mode: mode явного collector (typed или ``extras``, обе формы ключа),
        если он задан; иначе ``join`` при ≥ 2 join-источниках; иначе нет. Результат не зависит
        от того, вызывался ли ``infer_missing_collectors`` (после него typed ``collector.mode``
        равен ``join`` ровно при ≥ 2 источниках). Значения ``metadata`` в текст не попадают.
        """
        errors: list[str] = []
        joining = self._joining_sources()
        for proc in self.processes:
            if _is_dotted_process(proc):
                continue  # имя с точкой уже названо C-25; его провода _joining_sources не считает
            # Обе секции проверяются независимо (приоритет collector → inspector нужен только
            # тонкой настройке): mode=join в любой из них — заявка на join. Одна ошибка на процесс.
            meta = proc.metadata if isinstance(proc.metadata, dict) else {}
            key = next(
                (
                    k
                    for k in (COLLECTOR_CONFIG_KEY, LEGACY_COLLECTOR_CONFIG_KEY)
                    if isinstance(meta.get(k), dict) and meta[k].get("mode") == "join"
                ),
                None,
            )
            if key is None:
                continue
            _, explicit = _explicit_collector(proc)
            n_sources = len(joining.get(proc.process_name, {}))
            explicit_mode = explicit.get("mode")
            effective_mode = explicit_mode or ("join" if n_sources >= 2 else None)
            if effective_mode != "join":
                errors.append(
                    f"Процесс '{proc.process_name}': metadata.{key}.mode=join, но join не применён "
                    f"(join-источников: {n_sources}, нужно ≥ 2, или явный collector задаёт иной mode). "
                    f"Штатно: удали metadata.{key}; вход, участвующий в join, объявляет Port(join=True); "
                    f"тонкая настройка — collector: {{timeout_sec: …}} без mode "
                    f"(только при ≥ 2 join-источниках, иначе C-22)"
                )
        return errors

    def _unapplied_metadata_errors(self) -> list[str]:
        """C-28: непустая ``metadata.collector``/``metadata.inspector``, которую сборка не применит (ADR-PMM-017 п.10).

        Секция применяется (``infer_missing_collectors``), только если у процесса ≥ 2 join-источников
        и явная секция не задаёт ``mode``. ``mode == "join"`` у явной секции тоже считается
        «применяется»: после ``infer`` выведенный join выглядит как явный ``mode: join``, и результат
        не должен зависеть от того, вызывался ли ``infer``. Не применяется — одна ошибка на процесс,
        кроме процесса, по которому уже есть ошибка C-17 (``_metadata_join_errors``). Значения секции
        в текст не попадают (только ключи и значение ``mode`` явного collector).

        Применённая секция одна (``collector``, затем ``inspector``): при ≥ 2 источниках непустая
        ``metadata.inspector`` рядом с применённой ``metadata.collector`` затенена — это тоже ошибка
        (C-28.2). При < 2 источниках затенение не сообщается: ошибка про ``metadata.collector``, а после
        её лечения ``inspector`` станет основной секцией и получит свою.
        """
        joining = self._joining_sources()
        c17_errors = self._metadata_join_errors()  # текст каждой начинается с «Процесс '<имя>': »
        errors: list[str] = []
        for proc in self.processes:
            if _is_dotted_process(proc):
                continue  # имя с точкой уже названо C-25; его провода _joining_sources не считает
            meta_key, section = _legacy_metadata_section(proc)
            if not section:
                continue
            if any(e.startswith(f"Процесс '{proc.process_name}': ") for e in c17_errors):
                continue
            exp_key, explicit = _explicit_collector(proc)
            mode = explicit.get("mode")
            n_sources = len(joining.get(proc.process_name, {}))
            if n_sources >= 2 and (not mode or mode == "join"):
                shadowed = proc.metadata.get(LEGACY_COLLECTOR_CONFIG_KEY)
                # Теряются только ключи, которые infer подмешал бы (не-структурные): mode/inputs/primary
                # он отбрасывает и из применённой секции, их затенение ничего не меняет.
                lost = (
                    {k: v for k, v in shadowed.items() if k not in _STRUCTURAL_COLLECTOR_KEYS}
                    if isinstance(shadowed, dict)
                    else {}
                )
                if meta_key == COLLECTOR_CONFIG_KEY and lost:
                    errors.append(
                        _unapplied_metadata_text(
                            proc.process_name,
                            LEGACY_COLLECTOR_CONFIG_KEY,
                            lost,
                            f"затенена metadata.{COLLECTOR_CONFIG_KEY} "
                            f"(сборка применяет одну секцию: collector, затем inspector)",
                        )
                    )
                continue
            reason = (
                f"join не выведен (join-источников: {n_sources}, нужно ≥ 2)"
                if n_sources < 2
                else f"явный {exp_key} задаёт mode={mode}"
            )
            errors.append(_unapplied_metadata_text(proc.process_name, meta_key, section, reason))
        return errors

    def describe(self) -> str:
        """Текстовое описание чертежа."""
        lines = [f"Blueprint: {self.name}"]
        if self.description:
            lines.append(f"  {self.description}")
        for proc in self.processes:
            plugins = [p.get("plugin_name", "?") for p in proc.plugins]
            chain = " \u2192 ".join(plugins)
            lines.append(f"  {proc.process_name}: [{chain}]")
        if self.wires:
            lines.append("  Wires:")
            for w in self.wires:
                lines.append(f"    {w.source} \u2192 {w.target}")
        return "\n".join(lines)


# --- Вспомогательные функции ---


def _restore_plugin_configs(plugins_dicts: list[dict]) -> list[PluginConfig]:
    """Восстановить PluginConfig-инстансы из dict'ов."""
    import importlib

    configs = []
    for pdict in plugins_dicts:
        plugin_class_path = pdict.get("plugin_class", "")
        plugin_name = pdict.get("plugin_name", "")

        # Short-name resolution через PluginRegistry: если plugin_class пуст
        # или короткое имя — пытаемся найти entry.class_path.
        if not plugin_class_path or "." not in plugin_class_path:
            candidate = plugin_class_path or plugin_name
            entry = PluginRegistry.get(candidate) if candidate else None
            if entry is not None:
                plugin_class_path = entry.class_path

        if not plugin_class_path:
            continue

        # Ищем config модуль рядом с plugin
        parts = plugin_class_path.rsplit(".", 2)
        if len(parts) < 3:
            continue

        config_module_path = f"{parts[0]}.config"
        try:
            config_module = importlib.import_module(config_module_path)
        except ImportError:
            continue

        for attr_name in dir(config_module):
            attr = getattr(config_module, attr_name)
            if isinstance(attr, type) and issubclass(attr, PluginConfig) and attr is not PluginConfig:
                try:
                    configs.append(attr.model_validate(pdict))
                    break
                except Exception:  # nosec B110 — best-effort: перебор PluginConfig-наследников, несовпадение схемы ожидаемо
                    pass

    return configs


def _find_cycle(edges: list[tuple[str, str]]) -> list[str] | None:
    """DFS-поиск цикла в ориентированном графе process-level рёбер wires (RS-5, C-4).

    Args:
        edges: список рёбер (source_process, target_process).

    Returns:
        Список имён процессов вдоль найденного цикла (первый узел повторяется
        последним, чтобы явно показать замыкание), либо None если циклов нет.
    """
    graph: dict[str, list[str]] = {}
    for src, tgt in edges:
        graph.setdefault(src, []).append(tgt)
        graph.setdefault(tgt, [])

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = dict.fromkeys(graph, WHITE)
    path: list[str] = []

    def _visit(node: str) -> list[str] | None:
        color[node] = GRAY
        path.append(node)
        for neighbor in graph.get(node, []):
            neighbor_color = color.get(neighbor, WHITE)
            if neighbor_color == GRAY:
                cycle_start = path.index(neighbor)
                return [*path[cycle_start:], neighbor]
            if neighbor_color == WHITE:
                found = _visit(neighbor)
                if found is not None:
                    return found
        path.pop()
        color[node] = BLACK
        return None

    for start_node in list(graph):
        if color[start_node] == WHITE:
            found = _visit(start_node)
            if found is not None:
                return found
    return None


def _explicit_collector(proc: ProcessConfig) -> tuple[str, dict]:
    """(ключ, секция) явного collector процесса; нет секции или она не dict — ``("", {})``.

    Приоритет: typed ``proc.collector`` и ``extras.collector`` (ключ ``collector``), затем
    легаси ``extras.inspector`` (ключ ``inspector``). Берётся первая непустая; не-dict → пусто.
    """
    if proc.collector:
        explicit, key = proc.collector, COLLECTOR_CONFIG_KEY
    else:
        extras_bag = proc.extras or {}
        explicit, key = extras_bag.get(COLLECTOR_CONFIG_KEY), COLLECTOR_CONFIG_KEY
        if not explicit:
            explicit, key = extras_bag.get(LEGACY_COLLECTOR_CONFIG_KEY), LEGACY_COLLECTOR_CONFIG_KEY
    if isinstance(explicit, dict) and explicit:
        return key, explicit
    return "", {}


def _legacy_metadata_section(proc: ProcessConfig) -> tuple[str, dict]:
    """(ключ, секция) непустого ``metadata.collector``/``metadata.inspector`` процесса; иначе ``("", {})``.

    Приоритет как в ``infer_missing_collectors``: ``collector``, затем легаси ``inspector``.
    """
    meta = proc.metadata if isinstance(proc.metadata, dict) else {}
    for key in (COLLECTOR_CONFIG_KEY, LEGACY_COLLECTOR_CONFIG_KEY):
        section = meta.get(key)
        if isinstance(section, dict) and section:
            return key, section
    return "", {}


def _is_dotted_process(proc: ProcessConfig) -> bool:
    """Точка в ``process_name`` (ADR-PMM-017 п.9): такой процесс судит только C-25."""
    from ...message_module.addressing.address import SEPARATOR

    return SEPARATOR in proc.process_name


def _unapplied_metadata_text(process_name: str, meta_key: str, section: dict, reason: str) -> str:
    """Текст ошибки C-28: процесс, ключ ``metadata``, ключи секции (без значений), причина и лечение."""
    keys = sorted(str(k) for k in section)
    keys_text = ", ".join(keys)
    placeholder = ", ".join(f"{k}: …" for k in keys)
    return (
        f"Процесс '{process_name}': metadata.{meta_key} (deprecated, ключи: {keys_text}) "
        f"не применяется — {reason}. Штатно: перенеси в process-level collector: "
        f"{{{placeholder}}} (те же ключи; без mode — тонкая настройка выведенного join, "
        f"только при ≥ 2 join-источниках; mode: fanin — настройка fanin) и удали metadata.{meta_key}"
    )


def _find_plugin_entry(plugin_name: str, plugin_class: str):
    """Найти плагин в реестре по имени или class path."""
    # Child boot resolves a short class name before falling back to the
    # instance name. An instance may have a different name from its class.
    if plugin_class and "." not in plugin_class:
        return PluginRegistry.get(plugin_class)

    for e in PluginRegistry.list():
        if e.class_path == plugin_class:
            return e

    # Custom subclasses can reuse the registered base plugin's port metadata.
    entry = PluginRegistry.get(plugin_name)
    return entry


def _is_covered_by_auto_wiring(
    proc: ProcessConfig,
    plugin_name: str,
    input_port: Port,
    wired_names: Iterable[str] = (),
) -> bool:
    """Проверить покрыт ли вход auto-wiring внутри процесса.

    Покрыт, если ключ с именем порта несёт провод процесса (``wired_names``) или узел
    выше по цепочке (тот же :func:`available_keys`, что у ``validate_chain``), и порт
    совместим с последним производителем ключа.
    """
    plugin_names = [p.get("plugin_name", "") for p in proc.plugins]

    try:
        idx = plugin_names.index(plugin_name)
    except ValueError:
        return False

    upstream: list[tuple[str, list[Port], list[Port]]] = []
    for pdict in proc.plugins[:idx]:
        name = pdict.get("plugin_name", "")
        entry = _find_plugin_entry(name, pdict.get("plugin_class", ""))
        upstream.append((name, [], list(entry.outputs) if entry is not None else []))

    producer = available_keys(upstream, wired_inputs=wired_names).get(input_port.name)
    return producer is not None and are_ports_compatible(producer, input_port)
