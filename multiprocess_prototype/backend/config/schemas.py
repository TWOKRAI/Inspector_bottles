"""Pydantic-схемы для system.yaml — валидация defaults."""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from multiprocess_framework.modules.data_schema_module import (
    FieldMeta,
    SchemaBase,
    deep_merge,
)
from multiprocess_framework.modules.logger_module import get_std_logger
from multiprocess_framework.modules.process_manager_module.process.run_config import RUN_CONFIG_KEYS, RunConfig
from multiprocess_framework.modules.process_module.configs import (
    ObservabilityConfig,
    TelemetryPublishConfig,
)

logger = get_std_logger(__name__)


class SystemSection(SchemaBase):
    """Глобальные системные параметры."""

    stop_timeout: Annotated[
        float,
        FieldMeta("Таймаут остановки", info="Время ожидания завершения процесса.", min=1.0, max=30.0, unit="с"),
    ] = 5.0

    shm_budget_mb: Annotated[
        int,
        FieldMeta("Бюджет SHM", info="Максимальный объём разделяемой памяти.", min=64, max=4096, unit="МБ"),
    ] = 512

    log_dir: Annotated[
        str,
        FieldMeta("Директория логов", info="Путь для записи лог-файлов. Пустая строка = по умолчанию."),
    ] = ""


class CameraDefaults(SchemaBase):
    """Defaults для capture-плагинов."""

    source_type: Annotated[
        Literal["simulator", "webcam", "hikvision", "file"],
        FieldMeta("Тип источника", info="Тип захвата видеопотока."),
    ] = "simulator"

    fps: Annotated[
        int,
        FieldMeta("Частота кадров", info="Целевой FPS захвата.", min=1, max=120, unit="fps"),
    ] = 25

    resolution_width: Annotated[
        int,
        FieldMeta("Ширина кадра", info="Горизонтальное разрешение захвата.", min=320, max=4096, unit="px"),
    ] = 640

    resolution_height: Annotated[
        int,
        FieldMeta("Высота кадра", info="Вертикальное разрешение захвата.", min=240, max=2160, unit="px"),
    ] = 480

    ring_buffer_size: Annotated[
        int,
        FieldMeta("Размер ring-буфера", info="Количество слотов в кольцевом буфере SHM.", min=2, max=10),
    ] = 3


class ProcessingDefaults(SchemaBase):
    """Defaults для processing-плагинов."""

    worker_pool_size: Annotated[
        int,
        FieldMeta("Размер пула воркеров", info="Количество потоков обработки. 0 = синхронный режим.", min=0, max=8),
    ] = 0


class DisplayDefaults(SchemaBase):
    """Defaults для дисплея."""

    enabled: Annotated[
        bool,
        FieldMeta("Включён", info="Отображать ли результат в GUI."),
    ] = True


class StorageDefaults(SchemaBase):
    """Defaults для хранения."""

    db_path: Annotated[
        str,
        FieldMeta("Путь к БД", info="Относительный путь к файлу SQLite базы данных."),
    ] = "data/inspector.db"

    batch_size: Annotated[
        int,
        FieldMeta("Размер батча", info="Количество записей в одной транзакции записи.", min=1, max=10000),
    ] = 100


class DiscoverySection(SchemaBase):
    """Настройки автообнаружения плагинов и сервисов при старте."""

    plugin_paths: Annotated[
        list[str],
        FieldMeta(
            "Директории плагинов",
            info="Директории для поиска плагинов. Относительные пути — от корня проекта.",
        ),
    ] = ["Plugins"]

    service_paths: Annotated[
        list[str],
        FieldMeta(
            "Директории сервисов", info="Директории для поиска сервисов. Задел для Phase 3, сейчас не используется."
        ),
    ] = ["Services"]

    auto_discover: Annotated[
        bool,
        FieldMeta(
            "Автообнаружение при старте",
            info="Если True — plugin_paths сканируются автоматически при старте приложения.",
        ),
    ] = True


class BackendCtlSection(SchemaBase):
    """Dev-инструмент: SocketChannel для headless-управления бэкендом (BackendDriver/MCP).

    Гейт сокета. Включённый — поднимает TCP-endpoint в ProcessManager (localhost),
    через который driver шлёт те же router-команды, что GUI. В проде держать выключенным.
    Env BACKEND_CTL=1 — независимый escape-hatch (включает без правки yaml).
    """

    enabled: Annotated[
        bool,
        FieldMeta("Backend-control сокет", info="Поднять dev-сокет управления бэкендом (BackendDriver/MCP)."),
    ] = False

    port: Annotated[
        int,
        FieldMeta("Порт сокета", info="TCP-порт backend-control endpoint (localhost).", min=1024, max=65535),
    ] = 8765

    host: Annotated[
        str,
        FieldMeta("Bind-адрес", info="Адрес привязки сокета. Только localhost для dev-безопасности."),
    ] = "127.0.0.1"


class TelemetrySection(SchemaBase):
    """Глобальные дефолты публикации телеметрии (PC 1.3, Фаза 1 плана telemetry-publish-control).

    ``publish`` — framework-контракт ``TelemetryPublishConfig`` (per-метрика вкл/выкл +
    частота, publisher-gate в heartbeat, PC 1.1/1.2). Дефолт — **None** («секция
    отсутствует»): ``BlueprintAssembler`` кладёт ключ ``telemetry`` в ``proc_dict['config']``
    ТОЛЬКО когда секция реально задана (здесь глобально ИЛИ per-process в
    ``blueprint.processes[].telemetry``). Если задать ``publish`` явно (даже пустым
    ``{}``) — секция считается заданной, и heartbeat строит ``TelemetryGate`` для всех
    процессов (backward-compat завязан именно на отсутствие/присутствие, см. PC 1.2
    ``_build_telemetry_gate``).

    ``throttle`` — центральный store-троттл (Фаза 2 плана, PC 2.1). Читается
    ``build_throttle_rules(sys_config)`` (``backend/state/manager_setup.py``):
    непустой ``throttle`` ПОЛНОСТЬЮ заменяет хардкод-дефолты троттла; пустой
    dict (дефолт) — прежние хардкод-дефолты (обратная совместимость).
    """

    publish: Annotated[
        TelemetryPublishConfig | None,
        FieldMeta(
            "Публикация телеметрии",
            info="Глобальный дефолт per-метрика вкл/выкл + частота (per-process в "
            "рецепте переопределяет). None = секция отсутствует — публикация без "
            "гейта, как до PC 1.x.",
        ),
    ] = None

    throttle: Annotated[
        dict[str, float],
        FieldMeta(
            "Центральный троттл",
            info="Правила {glob_pattern: min_interval_sec} для ThrottleMiddleware "
            "StateStoreManager. Пусто (дефолт) — хардкод-дефолты build_throttle_rules; "
            "заданный набор ПОЛНОСТЬЮ заменяет их (PC 2.1).",
        ),
    ] = {}


class ShutdownSection(SchemaBase):
    """Сценарии закрытия системы (Task 1.4m, ADR-PMM-044).

    ``pre_stop`` — манифест шагов, которые ProcessManager выполняет ПЕРЕД событиями
    стопа (graceful; ``force`` шаги пропускает). Схему шага (``process``/``command``/
    ``args``/``timeout_s``) секция НЕ дублирует: её проверяет ``parse_pre_stop`` в PM,
    негодная запись там — ERROR и пропуск шага, а не отказ загрузки конфига. Поэтому
    тип элемента — ``Any``. ``None`` (строка ``pre_stop:`` без значения) считается
    пустым списком. ``user_overrides.yaml`` заменяет список целиком.
    """

    pre_stop: Annotated[
        list[Any],
        FieldMeta(
            "Шаги перед остановкой",
            info="Команды, которые PM шлёт процессам перед событиями стопа "
            "(например «домой» робота). Пусто — стоп без шагов. Негодную запись "
            "проверяет и логирует PM.",
        ),
    ] = Field(default_factory=list)

    @field_validator("pre_stop", mode="before")
    @classmethod
    def _none_is_empty(cls, value: Any) -> Any:
        """``pre_stop:`` без значения в yaml не должен ронять загрузку."""
        return [] if value is None else value


class DeviceChangeSection(SchemaBase):
    """Сроки координации смены устройств в PM."""

    timeout_s: float = Field(default=10.0, gt=0, strict=True, allow_inf_nan=False)
    request_timeout_s: float = Field(default=0.6, gt=0, strict=True, allow_inf_nan=False)


class SystemConfig(RunConfig):
    """Корневая схема system.yaml; плоские ключи работы PM (``run_*``) наследует от ``RunConfig``."""

    system: SystemSection = SystemSection()
    camera: CameraDefaults = CameraDefaults()
    processing: ProcessingDefaults = ProcessingDefaults()
    display: DisplayDefaults = DisplayDefaults()
    storage: StorageDefaults = StorageDefaults()
    discovery: DiscoverySection = DiscoverySection()
    device_change: DeviceChangeSection = DeviceChangeSection()
    backend_ctl: BackendCtlSection = BackendCtlSection()
    observability: ObservabilityConfig = ObservabilityConfig()
    telemetry: TelemetrySection = TelemetrySection()
    shutdown: ShutdownSection = ShutdownSection()

    @model_validator(mode="before")
    @classmethod
    def _drop_unknown_run_keys(cls, data: Any) -> Any:
        """Опечатка в плоском ключе работы (``run_autostrat``) не молчит (M2 сквозного обзора 2.7).

        Неизвестный ключ с префиксом ``run_`` — одна WARNING на ключ при каждой валидации с подсказкой ближайшего
        из ``RUN_CONFIG_KEYS`` (difflib, порог 0.5; ниже порога — без подсказки) и в конфиг не попадает; отказа нет.
        Имя ключа в тексте обрезано до 40 знаков, значение в текст не попадает. Ключи без префикса ``run_`` — как
        раньше (лишний ключ схема отбрасывает молча). Одно место для всех путей загрузки: ``load_system_config``
        (system.yaml + user_overrides.yaml), Save вкладки «Система», хуки оркестратора.
        """
        if not isinstance(data, dict):
            return data
        unknown = [k for k in data if isinstance(k, str) and k.startswith("run_") and k not in cls.model_fields]
        if not unknown:
            return data
        for key in unknown:
            shown = key[:40]
            near = difflib.get_close_matches(key, RUN_CONFIG_KEYS, n=1, cutoff=0.5)
            hint = f" (возможно {near[0]})" if near else ""
            logger.warning(f"неизвестный ключ {shown}{hint}")
        return {k: v for k, v in data.items() if k not in unknown}

    def defaults_for_category(self, category: str) -> dict[str, Any]:
        """Получить defaults dict для категории плагина.

        Mapping: source → camera, processing → processing, output → display.
        """
        mapping = {
            "source": "camera",
            "processing": "processing",
            "output": "display",
            "storage": "storage",
        }
        section_name = mapping.get(category, category)
        section = getattr(self, section_name, None)
        if section is None:
            return {}
        return section.model_dump()


def _deep_merge(base: dict, override: dict) -> dict:
    """Рекурсивно слить override поверх base.

    Тонкий делегат канонического ``deep_merge`` (дубль D3 / задача C5).
    Правила сохранены: dict+dict мержатся рекурсивно, иначе override заменяет
    base; аргументы не мутируются. Имя оставлено для обратной совместимости.

    Args:
        base:     Базовый словарь (нижний приоритет).
        override: Словарь переопределений (верхний приоритет).

    Returns:
        Новый dict — результат глубокого слияния.
    """
    return deep_merge(base, override)


def load_system_config(path: Path | str | None = None) -> SystemConfig:
    """Загрузить и валидировать system.yaml, автоматически подхватывая user_overrides.yaml.

    Если рядом с system.yaml существует user_overrides.yaml — его содержимое
    deep-merge'ится поверх базового конфига (override имеет приоритет).
    Пустой или невалидный user_overrides.yaml игнорируется с предупреждением.

    Args:
        path: путь к system.yaml (None = config/system.yaml рядом с этим файлом)

    Returns:
        Валидированный SystemConfig
    """
    if path is None:
        path = Path(__file__).parent / "system.yaml"
    else:
        path = Path(path)

    if not path.exists():
        # Нет файла — используем defaults
        return SystemConfig()

    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    # Автоматически подхватить user_overrides.yaml рядом с system.yaml
    override_path = path.parent / "user_overrides.yaml"
    if override_path.exists():
        try:
            with open(override_path, encoding="utf-8") as f:
                override_raw = yaml.safe_load(f) or {}
            raw = _deep_merge(raw, override_raw)
        except yaml.YAMLError as e:
            # Ф6.х.7а: раньше print в stdout — мимо всей наблюдаемости, следа в
            # logs/ не оставалось. Чтение конфига идёт ДО подъёма LoggerManager,
            # поэтому запись ляжет в ранний буфер (6.4а) и доедет при связывании.
            logger.warning("user_overrides.yaml: ошибка разбора: %s — оверрайды пропущены", e)

    return SystemConfig.model_validate(raw)


# ---------------------------------------------------------------------------
# Схемы для displays.yaml (Task 4.4)
# ---------------------------------------------------------------------------


class DisplayEntrySchema(BaseModel):
    """Pydantic-схема одной записи дисплея — валидирует displays.yaml.

    Соответствует полям ``DisplayEntry`` из display_module.
    Намеренно НЕ импортирует ``DisplayEntry`` — схема работает на dict-уровне
    (Dict at Boundary). Конвертация в ``DisplayEntry`` — в ``displays_loader.py``.

    Attributes:
        id:                 Уникальный идентификатор дисплея (ключ в реестре).
        name:               Человекочитаемое имя дисплея.
        width:              Ширина кадра в пикселях (1..7680).
        height:             Высота кадра в пикселях (1..7680).
        format:             Формат пикселей кадра.
        fps_limit:          Ограничение частоты кадров (0..240).
        ring_buffer_blocks: Количество SHM-блоков в ring-buffer (1..32).
    """

    id: str
    name: str
    width: Annotated[int, Field(gt=0, le=7680)]
    height: Annotated[int, Field(gt=0, le=7680)]
    format: Literal["BGR", "RGB", "GRAY", "RGBA"]
    fps_limit: Annotated[float, Field(ge=0.0, le=240.0)]
    ring_buffer_blocks: Annotated[int, Field(ge=1, le=32)]


class DisplaysConfig(BaseModel):
    """Pydantic-схема файла displays.yaml — список записей дисплеев.

    Корневой объект при валидации через ``model_validate(raw_dict)``.
    Пустой список ``displays`` — допустимое состояние (нет зарегистрированных дисплеев).

    Attributes:
        displays: Список записей дисплеев.
    """

    displays: list[DisplayEntrySchema] = []
