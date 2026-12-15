"""app.py — запуск Qt event loop для GuiProcess."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from multiprocess_framework.modules.frontend_module.bridge.frame_pump import FramePump
from multiprocess_framework.modules.frontend_module.core.app_identity import (
    AppIdentity,
    set_app_identity,
)
from multiprocess_framework.modules.process_module.generic import frame_trace
from multiprocess_framework.modules.logger_module import get_std_logger
from . import unattended
from .auth_context import AuthContext
from .bridge.command_sender import CommandSender
from .frame_intake import latency_sample
from .startup_progress import GuiStartupProgress
from .windows.main_window import MainWindow
from .widgets.image_panel import ImagePanelWidget
from .tab_factory import TabFactory
from .styles.theme_loader import apply_default_theme

_log = get_std_logger(__name__)

#: Шаг сообщения насоса о тишине ключа (с). Порог плашки у каждого экрана свой: plate_after_s рецепта.
_PUMP_SILENCE_S = 1.0

if TYPE_CHECKING:
    from collections.abc import Callable

    from multiprocess_prototype.domain import TopologySession

    from .process import GuiProcess


def _read_boot_recipe(path: Path) -> tuple[dict[str, Any], str]:
    """Прочитать рецепт старта ОДИН раз: (topology-dict после unwrap_recipe, rev этих байтов).

    Байты читаются один раз, чтобы ``rev`` базы редактора (C-30, Task 1.8) относился ровно к тому
    содержимому, из которого построена стартовая топология (нет окна между чтением и ``rev``).
    ``decode`` + ``yaml.safe_load`` понимают и CRLF.
    """
    import yaml

    from multiprocess_framework.modules.recipe.format import compute_rev
    from multiprocess_prototype.backend.launch import unwrap_recipe

    raw = path.read_bytes()
    return unwrap_recipe(yaml.safe_load(raw.decode("utf-8")) or {}), compute_rev(raw)


def _load_boot_topology(manifest: Any, warn: "Callable[[str], None]") -> tuple[dict[str, Any], str | None]:
    """Стартовая топология GUI и базовый rev редактора: (topology-dict, rev | None).

    Та же сборка, что грузит backend (фундамент ⊕ pipeline из общего манифеста) — GUI-редактор
    показывает то же, что реально бежит. ``unwrap_recipe`` обязателен: ``manifest.pipeline`` указывает на
    РЕЦЕПТ (вложенный ``blueprint:``), без разворачивания GUI видел бы только base (Этап 1 pipeline-live-control).
    Фундамент — СПИСОК фрагментов, склеиваемых по порядку (тот же цикл, что в ``backend/launch.py::from_manifest``).

    C-30 (Task 1.8): байты рецепта читаются один раз — из них и топология, и ``rev``. Сбой чтения/сборки
    (в т.ч. битый фрагмент фундамента) -> ``({}, None)``: редактор пуст, базы для рецепта нет (иначе Save
    сверялся бы с ревизией рецепта, которого редактор не держит).
    """
    try:
        from multiprocess_prototype.backend.launch import compose_recipe_topology

        topology, rev = _read_boot_recipe(manifest.pipeline)
        bases = tuple(_read_boot_recipe(fragment)[0] for fragment in manifest.base)
        topology = compose_recipe_topology(topology, bases)
    except Exception as e:
        warn(f"Не удалось загрузить topology: {e}")
        return {}, None
    return topology, rev


def _foundation_names(manifest: Any, warn: "Callable[[str], None] | None" = None) -> frozenset[str]:
    """Имена процессов фундамента (фрагменты ``manifest.base``): Save их в рецепт не пишет (C-30, Task 1.14b).

    Читает те же фрагменты тем же способом, что слияние в :func:`_load_boot_topology` (``unwrap_recipe``);
    берутся только строковые ``process_name``. Сбой чтения фрагмента -> ``frozenset()`` и предупреждение
    (``warn``; по умолчанию — лог модуля), как у слияния: без имён правило Save ничего не делает.
    """
    import yaml

    names: set[str] = set()
    try:
        from multiprocess_prototype.backend.launch import unwrap_recipe

        for fragment in manifest.base:
            base_dict = unwrap_recipe(yaml.safe_load(fragment.read_text(encoding="utf-8")) or {})
            for proc in base_dict.get("processes") or []:
                name = proc.get("process_name") if isinstance(proc, dict) else None
                if isinstance(name, str):
                    names.add(name)
    except Exception as e:
        (warn or _log.warning)(f"Не удалось прочитать имена фундамента: {e}")
        return frozenset()
    return frozenset(names)


def _make_recipe_activated_handler(session: "TopologySession", recipes: Any) -> "Callable[[Any], None]":
    """Обработчик ``RecipeActivated``: новый baseline сессии + база правок = rev файла активированного рецепта.

    При подтверждении PM редактор получает ревизию проверенного снимка. Для активации без ревизии
    остаётся второе чтение. Сбой чтения или ``rev is None`` -> база сбрасывается в ``(slug, None)``
    (Save возьмёт rev своего чтения — как без базы) и пишется предупреждение; прежняя база от ДРУГОГО
    рецепта не остаётся.
    """

    def handler(event: Any) -> None:
        session.mark_activated()
        slug = event.slug
        if getattr(event, "recipe_rev", None) is not None:
            session.capture_base(slug, event.recipe_rev)
            return
        try:
            rev = recipes.read_raw_with_rev(slug)[1]
            reason = "rev не получен (рецепт не читается)" if rev is None else None
        except Exception as exc:  # noqa: BLE001 — обработчик события не должен ронять публикацию
            rev, reason = None, f"чтение не удалось: {exc}"
        if reason is not None:
            _log.warning("База правок рецепта '%s' не захвачена: %s", slug, reason)
        session.capture_base(slug, rev)

    return handler


def _save_active_topology(session: "TopologySession", recipes: Any, topology_repo: Any) -> bool:
    """Сохранить граф редактора в активный рецепт (closeEvent / перезапуск UI): True — записан.

    Тонкая обёртка над общим Save-helper (тот же путь, что Recipes-Save и Pipeline-Save, RS-4 #5, класс A-3).
    Raises: любое исключение helper'а — его показывает MainWindow («Не удалось сохранить: <текст>»);
    ``RecipeConflict`` (файл изменён снаружи, запись не выполнена) -> ``RuntimeError`` с понятным текстом.
    """
    from multiprocess_framework.modules.recipe import RecipeConflict
    from multiprocess_prototype.recipes.save import save_editor_topology_to_recipe

    slug = recipes.get_active()
    if slug is None:
        return False
    topo = topology_repo.load().to_dict()
    try:
        new_rev = save_editor_topology_to_recipe(
            recipes,
            slug,
            topo,
            expected_rev=session.base_rev_for(slug),
            foundation=session.foundation_names,
            resolve_topology=session.resolve_recipe_topology,
        )
    except RecipeConflict:
        raise RuntimeError("Рецепт изменён снаружи — перезагрузите его") from None
    session.rebase(slug, new_rev)
    session.mark_saved()
    return True


def _capture_boot_base(session: "TopologySession", pipeline: Path, recipes_dir: Path, boot_rev: str | None) -> None:
    """Базовый rev редактора со старта: slug = имя файла рецепта, если он лежит в каталоге рецептов.

    Рецепт вне каталога рецептов (или не прочитанный) базы не получает: Save его не защищён,
    стор возьмёт rev своего чтения.
    """
    if boot_rev is None:
        return
    if pipeline.parent.resolve() != recipes_dir.resolve():
        return
    session.capture_base(pipeline.stem, boot_rev)


def _resolve_dev_login_settings() -> tuple[bool, str, str]:
    """Получить (auto_login_enabled, username, password) из env и dev_settings.py.

    Приоритет: env-переменные → multiprocess_prototype/dev_settings.py → дефолты.

    Returns:
        (auto_login_enabled, username, password)
    """
    import os

    enabled_env = os.environ.get("INSPECTOR_AUTH_DEV_AUTO_LOGIN", "").strip().lower()
    password_env = os.environ.get("INSPECTOR_DEV_PASSWORD", "").strip()
    username_env = os.environ.get("INSPECTOR_DEV_USERNAME", "").strip()

    # dev_settings.py — опциональный локальный конфиг (в .gitignore)
    try:
        from multiprocess_prototype import dev_settings  # type: ignore[import-not-found]

        ds_enabled = bool(getattr(dev_settings, "DEV_AUTO_LOGIN", False))
        ds_username = str(getattr(dev_settings, "DEV_USERNAME", "dev"))
        ds_password = str(getattr(dev_settings, "DEV_PASSWORD", ""))
    except ImportError:
        ds_enabled, ds_username, ds_password = False, "dev", ""

    enabled = enabled_env in ("1", "true", "yes") if enabled_env else ds_enabled
    username = username_env or ds_username or "dev"
    password = password_env or ds_password
    return enabled, username, password


def run_gui(process: "GuiProcess") -> None:
    """Создать QApplication и запустить Qt event loop."""
    app = QApplication.instance() or QApplication(sys.argv)

    # Шкала загрузки (system.progress.gui, Task 2.6): по ней уходит заставка. Новый run_gui — новая шкала.
    startup = GuiStartupProgress.for_process(process)
    startup.step("qt")

    # Политика памяти GUI (T1): сборкой gc владеет главный поток — автосборка выключена,
    # сборка по тику QTimer. Сразу после QApplication: финализаторы Qt-обёрток не должны
    # исполняться на рабочих потоках. INSPECTOR_GUI_GC_POLICY=0 — выключить (A/B на стенде).
    if os.environ.get("INSPECTOR_GUI_GC_POLICY") != "0":
        from multiprocess_framework.modules.frontend_module.core.qt_gc_policy import install_gui_memory_policy

        install_gui_memory_policy(app, observe=os.environ.get("INSPECTOR_GC_OBSERVE") == "1", log=process._log_info)

    # Режим без присмотра (env INSPECTOR_GUI_UNATTENDED=1): живой стенд с настоящими
    # окнами, где кликать некому. Ставится ПЕРВЫМ делом и до всех стартовых диалогов —
    # StartupBlockingDialog при отсутствии хранилища пользователей и LoginDialog при
    # неудавшемся автологине висят ниже по этой же функции, и сторож, поставленный
    # после них, опоздал бы ровно на тот случай, ради которого он есть. Off по умолчанию.
    unattended.set_logger(process._log_warning)
    unattended.install_modal_watchdog(app)

    # Диагностика зависаний GUI (env INSPECTOR_STALL_DUMP=1): faulthandler в отдельном
    # C-потоке пишет стеки ВСЕХ потоков каждые 5 сек — ловит место фриза даже когда
    # main thread заблокирован намертво (штатный логгер тогда молчит). Off по умолчанию.
    if os.environ.get("INSPECTOR_STALL_DUMP") == "1":
        import faulthandler

        _dump_dir = Path(os.environ.get("INSPECTOR_LOG_DIR") or os.environ.get("MULTIPROCESS_LOG_DIR") or "logs")
        _dump_dir.mkdir(parents=True, exist_ok=True)
        _stall_fp = open(_dump_dir / "gui_stall_dump.log", "a", buffering=1)  # noqa: SIM115
        faulthandler.enable(_stall_fp)
        faulthandler.dump_traceback_later(5, repeat=True, file=_stall_fp)
        process._stall_dump_fp = _stall_fp  # держим ссылку от GC

    # AppIdentity (Task NEW-2, de-brand frontend_module): composition root приложения
    # инжектирует org/app_name ДО создания любых виджетов, читающих идентичность
    # (AppHeaderWidget → prefs_store.QSettings, LoadingWindow). org="Inspector" сохранён
    # 1-в-1 с прежним хардкодом фреймворка — смена namespace потеряла бы сохранённые
    # пользовательские preferences (QSettings ключуется по org+app).
    set_app_identity(AppIdentity(org="Inspector", app_name="Inspector Bottles"))

    # Глобальный wheel-guard: колесо мыши не меняет значения полей ввода
    # (spin/combo/slider) — частая причина случайных правок. Прокрутка страниц
    # сохраняется (событие пробрасывается scroll-области). Parent=app → не уберёт GC.
    from .wheel_guard import WheelGuard

    app.installEventFilter(WheelGuard(app))

    # Проба qt-mcp (разработка/сим-стенд): ВЫКЛЮЧЕНА, пока не задан QT_MCP_PROBE=1 (порт — QT_MCP_PORT).
    # Единственный путь: флаг, порт, отказы и лог — в qt_mcp_probe.py; отказ не валит окно.
    from .qt_mcp_probe import install_if_enabled as _install_qt_mcp_probe

    _install_qt_mcp_probe(warn=lambda msg: process._log_warning(msg, module="startup"))

    # UI-tap для агентов (backend_ctl): фильтр событий кнопок/табов, ВЫКЛЮЧЕН до
    # команды ui.tap.subscribe. Живёт рядом с WheelGuard (parent=app → не уберёт GC);
    # при рестарте UI (новый app) ставится заново, команды регистрируются один раз.
    from multiprocess_framework.modules.frontend_module.debug import (
        UiEventTap,
        register_ui_tap_commands,
    )

    _ui_tap = UiEventTap(app)
    app.installEventFilter(_ui_tap)
    process._ui_event_tap = _ui_tap
    if not getattr(process, "_ui_tap_commands_registered", False):
        process._ui_tap_commands_registered = register_ui_tap_commands(
            process,
            lambda: getattr(process, "_ui_event_tap", None),
            # Дверь GUI→бэкенд для уровня «намерение» (debug-plane v1);
            # command_sender создаётся ниже и вешается на process.
            lambda: getattr(process, "_ui_command_sender", None),
        )

    # 1. Загрузить главный конфиг (манифест) и применить тему из него
    from multiprocess_prototype.backend.config.manifest import load_manifest
    from multiprocess_prototype.main import PROJECT_ROOT, resolve_manifest_path

    _manifest = load_manifest(resolve_manifest_path())
    from multiprocess_prototype.backend.launch import compose_recipe_topology

    def resolve_recipe_topology(recipe: dict) -> dict:
        base = tuple(_read_boot_recipe(fragment)[0] for fragment in _manifest.base)
        presentation = _read_boot_recipe(_manifest.presentation)[0] if _manifest.presentation else None
        return compose_recipe_topology(recipe, base, presentation)

    if _manifest.styles is None:
        # Ф2 T2.3: styles — опциональный презентационный концерн (headless-бэкенд его
        # не читает и не дефолтит на frontend/styles/...). GUI без стилей — не тихий
        # дефолт, а явная ошибка конфигурации манифеста.
        raise RuntimeError(
            f"GUI запущен, но манифест {_manifest.source} не задаёт styles — "
            "добавь styles.dir/active (каталог тем) в манифест перед запуском презентации."
        )
    apply_default_theme(app, _manifest.styles.active)

    # 2. Сканировать плагины и построить RegistersManager
    from multiprocess_framework.modules.process_module.plugins.registry import PluginRegistry
    from multiprocess_framework.modules.registers_module import RegistersManager
    from multiprocess_prototype.backend.config.schemas import load_system_config

    _app_sys_config = load_system_config(_manifest.system)
    _app_plugin_paths = [
        str(PROJECT_ROOT / p) if not Path(p).is_absolute() else p
        for p in (_app_sys_config.discovery.plugin_paths if _app_sys_config.discovery.auto_discover else [])
    ]

    try:
        PluginRegistry.discover(*_app_plugin_paths)
    except Exception as e:
        process._log_warning(f"Не удалось обнаружить плагины: {e}", module="startup")
    startup.step("plugins")

    # 2a. Создать PluginManager singleton (Phase 2.4)
    from multiprocess_framework.modules.process_module.plugins.manager import PluginManager

    _plugin_manager = PluginManager(
        registry=PluginRegistry,
        paths=_app_plugin_paths,
    )
    _plugin_manager.initialize()

    registers_manager = RegistersManager.from_registry(PluginRegistry)

    # 3. CommandSender для IPC. G.5.3: AppContext-контейнер удалён — зависимости
    # живут локальными переменными run_gui() (живы весь lifetime: app.exec() блокирует),
    # AppServices собирается из них через AppServicesDeps, runtime — через RuntimeDeps.
    command_sender = CommandSender(process)
    # Ссылка для debug-plane (перехват двери GUI→бэкенд по ui.tap.subscribe).
    process._ui_command_sender = command_sender

    # 3-bis. ProcessManagerProxy — IPC-фасад управления живым ProcessManagerProcess
    # (Task 4.1 recipe-orchestrator-unify). Тонкая обёртка над command_sender: шлёт
    # topology.apply / process.start|stop|restart через RouterManager в backend.
    # Прокидывается в табы Pipeline/Recipes через RuntimeDeps (runtime-layer, не
    # AppServices). Закрывает корневой блокер «proxy=None» (launch_active_recipe).
    from .bridge.process_manager_proxy import ProcessManagerProxy

    process_manager_proxy = ProcessManagerProxy(command_sender)

    # 3b-pre. Bootstrap ServiceRegistry + ServiceStateAdapter (Task 3.6 / Phase 3)
    #
    # Порядок критичен (Reviewer zone of concern):
    #   ServiceRegistry + discover() → AppServicesDeps.service_registry
    #   → ServiceStateAdapter.bind(state_proxy) → connect() → sync_domain_to_state()
    #
    # state_proxy создаётся позже (GuiStateBindings в шаге 3b), поэтому
    # здесь только registry + discover; adapter подключается после bindings.
    from multiprocess_framework.modules.service_module import ServiceRegistry, discover

    _service_registry = ServiceRegistry()
    _app_service_paths = [
        str(PROJECT_ROOT / p) if not Path(p).is_absolute() else p
        for p in (_app_sys_config.discovery.service_paths if _app_sys_config.discovery.auto_discover else [])
    ]

    try:
        _discovery_result = discover(*[Path(p) for p in _app_service_paths])
        process._log_info(
            f"service discovery: loaded={_discovery_result.loaded}, failed={_discovery_result.failed}",
            module="startup",
        )
    except Exception as e:
        process._log_warning(f"Не удалось выполнить service discovery: {e}", module="startup")

    # 3b-pre2. DisplayRegistry singleton — создаётся пустым; наполняется ниже
    # (после загрузки topology, шаг 3a) из display_definitions активного рецепта.
    # Task 2.2 displays-in-recipe: displays.yaml больше не читается при boot.
    from multiprocess_framework.modules.display_module import DisplayRegistry as _DisplayRegistry

    _display_registry = _DisplayRegistry()

    # 3a. Загрузить topology для GUI + создать EventBus и TopologyRepositoryStore (G.3).
    # Store владеет topology dict и публикует TopologyReplaced на каждую мутацию.
    # EventBus создаётся рано (QApplication уже есть, app.py:54) — на него подписываются
    # PipelinePresenter (scene reload) и TopologyBridge (cache). build_app_services получает
    # event_bus + topology_store через AppServicesDeps.
    from multiprocess_prototype.adapters import TopologyRepositoryStore
    from .qt_event_bus import QtEventBus

    # C-30 (Task 1.8): рецепт читается один раз — из него и топология, и базовый rev редактора.
    _topology_dict, _boot_rev = _load_boot_topology(_manifest, lambda msg: process._log_warning(msg, module="startup"))

    # 3a.0. Наполнить DisplayRegistry из display_definitions активного рецепта
    # (Task 2.2 displays-in-recipe). Topology уже содержит display_definitions
    # после unwrap_recipe + merge_topologies (Task 1.1). Если рецепт не имеет
    # определений дисплеев — реестр остаётся пустым (корректно).
    _boot_display_defs = _topology_dict.get("display_definitions") or []
    if _boot_display_defs:
        _display_registry.reload(_boot_display_defs)
        process._log_info(
            f"display_registry: recipe-driven boot — {len(_boot_display_defs)} определений из активного рецепта",
            module="startup",
        )
    else:
        process._log_info(
            "display_registry: активный рецепт не содержит display_definitions — реестр пуст",
            module="startup",
        )

    event_bus = QtEventBus()
    topology_store = TopologyRepositoryStore(_topology_dict, events=event_bus)

    # 3a.1. Startup validation
    from .startup_checks import StartupChecker

    _checker = StartupChecker()
    _report = _checker.check_all(_topology_dict, registry=PluginRegistry)

    if _report.warnings:
        for w in _report.warnings:
            process._log_warning(w, module="startup")
    if _report.errors:
        # Task 1.3b: было N раздельных _log_error (по одному на ошибку) плюс
        # один агрегатный _track_error — тот же инцидент (провал startup-валидации)
        # двумя коннекторами вперемешку с текстом-в-лог. Один report_error:
        # список ошибок едет структурным полем.
        #
        # ПРИЧИНЫ ОСТАЮТСЯ В ТЕКСТЕ, и это правка по находке ревью Task 1.3b.
        # Первая редакция несла только ЧИСЛО («Startup: 3 ошибок валидации»), и
        # тот, кто читал причины провала старта из errors.log, больше не нашёл
        # бы их нигде: они жили только структурным полем записи стора. Поле —
        # для фильтра, текст — для человека, который смотрит журнал упавшего
        # старта; терять второе ради первого задача не просила.
        _reasons = "; ".join(str(e) for e in _report.errors[:5])
        if len(_report.errors) > 5:
            _reasons += f"; … ещё {len(_report.errors) - 5}"
        process.report_error(
            RuntimeError(f"Startup: {len(_report.errors)} ошибок валидации: {_reasons}"),
            context="app.startup_checks",
            module="startup",
            errors=_report.errors,
        )
        process._record_metric("startup.errors", len(_report.errors))

    # 3b. Локальный read-model телеметрии + GuiStateBindings.
    #     read-model (TelemetryViewModel) — ЕДИНЫЙ источник late-binding-снимка:
    #     наполняется тем же wildcard-потоком дельт (второй потребитель,
    #     multi-subscriber §11.15) и первично — из кэша gui-proxy. bindings
    #     replay'ит из него (вместо отдельного снимка над proxy.cache), чтобы
    #     запись и late-binding-чтение мирились одним read-model.
    from multiprocess_framework.modules.frontend_module.state import TelemetryViewModel

    from .state.bindings import GuiStateBindings

    _gui_proxy = getattr(process, "_gui_state_proxy", None)

    # VM строится ПЕРВЫМ — чтобы bindings мог replay'ить из его снимка. НЕ создаёт
    # серверных подписок: питается стартовыми wildcard'ами (processes.**/...).
    telemetry_view_model = TelemetryViewModel(
        initial_cache=(_gui_proxy.cache if _gui_proxy is not None else None),
    )

    # bindings занимает слот bridge.set_state_callback (Phase 10B: табы получают
    # bindings через RuntimeDeps.bindings). read_model → replay ленивым вкладкам
    # последнего статуса/метрик (разовые status-дельты проходят до создания вкладки).
    bindings = GuiStateBindings(
        process._bridge,
        read_model=telemetry_view_model,
        # Авто-подписка (5.9): bind() на pattern гарантирует серверную подписку,
        # даже если он не покрыт стартовыми wildcard'ами (processes.**/system.**/
        # devices.**/calibration.**). refcount в proxy схлопывает дубли.
        ensure_subscription=(_gui_proxy.ensure_subscription if _gui_proxy is not None else None),
        release_subscription=(_gui_proxy.release_subscription if _gui_proxy is not None else None),
    )
    startup.step("state")

    # VM регистрируется вторым потребителем ПОСЛЕ bindings (порядок §11.15:
    # сначала bindings _state_cb, затем listener).
    process._bridge.add_state_listener(telemetry_view_model.on_state_delta)

    # 3b.1 Task 3.3: опрос уровней по видимости — ВТОРАЯ дорога в тот же read-model.
    #     Push остаётся дефолтом и здесь не трогается: publisher-gate живёт своей
    #     жизнью, GUI им не управляет (отклонённая альтернатива — см. ADR-FE-004).
    #     Владелец — runtime-слой рядом с VM (ADR-136: один владелец «снимок→виджет»);
    #     вкладка только двигает set_active/set_targets по видимости.
    #
    #     Частота названа: 1 опрос/с. Уровни собираются в момент ответа (снимок
    #     `get_all_workers_status()`, не последний опубликованный тик) и меняются с
    #     частотой цикла воркера — живьём 21.2 Гц (ADR-PM-035), так что 1 Гц опроса
    #     заметно ниже частоты изменений. Таймаут запроса — 3с: короче дефолтных 30с,
    #     чтобы зависший процесс не держал слот опроса полминуты.
    from PySide6.QtCore import QThreadPool

    from multiprocess_framework.modules.frontend_module.state import TelemetryPoller

    from .bridge.request_runner import RequestRunner

    # СВОЙ пул, а не QThreadPool.globalInstance(): опрос ходит к N процессам с
    # таймаутом 3с, и на общем пуле (maxThreadCount = число ядер) неотвечающие
    # цели занимали бы слоты, через которые идут ОБЫЧНЫЕ действия GUI — кнопка
    # ждала бы таймаут опроса. Измерено ревью: 2 зависшие цели на общем пуле из
    # 2 потоков → обычный запрос обслужен за 3.02 с. Два потока: опрос
    # пакетный (один запрос на процесс), больше параллелизма ему не нужно.
    _telemetry_pool = QThreadPool()
    _telemetry_pool.setMaxThreadCount(2)
    # Создаётся в GUI main thread → _delivered (AutoConnection) доставит результат
    # обратно сюда же. Живёт по ссылке из bound-метода submit, который держит поллер.
    _telemetry_request_runner = RequestRunner(pool=_telemetry_pool)
    telemetry_poller = TelemetryPoller(
        poll_fn=lambda name: command_sender.request_command(name, "introspect.telemetry", timeout=3.0),
        submit=_telemetry_request_runner.submit,
        view_model=telemetry_view_model,
        interval_sec=1.0,
        targets=(),  # состав целей задаёт видимая вкладка (set_targets)
        # Себя не опрашиваем: круг gui → PM → gui по IPC ради чисел, которые
        # процесс знает локально.
        exclude=(process.name,),
        # Потолок ниже числа процессов топологии: цели обходятся по кругу, так
        # что хвост списка не голодает, а пул из двух потоков не забивается.
        max_in_flight=2,
        # Держать СТРОГО больше таймаута запроса выше (3.0 с) — оба числа
        # стоят рядом намеренно. Выселение освобождает слот поллера, но не
        # снимает задачу с пула: TTL ниже таймаута заставил бы поллер слать
        # второй запрос поверх ещё живого первого, пробивая max_in_flight.
        flight_ttl_sec=4.0,
    )

    # 3c. Phase 12: CommandCatalog + CommandValidator + TopologyBridge
    from .bridge.command_catalog import CommandCatalog
    from .bridge.command_validator import CommandValidator
    from .bridge.topology_bridge import TopologyBridge
    from multiprocess_prototype.registers.connection_map import ConnectionMap

    connection_map = ConnectionMap.from_topology(_topology_dict)
    command_catalog = CommandCatalog.from_registry_and_map(PluginRegistry, connection_map)
    command_validator = CommandValidator(command_catalog, registers_manager)
    topology_bridge = TopologyBridge(
        command_sender=command_sender,
        command_catalog=command_catalog,
        command_validator=command_validator,
        registers_manager=registers_manager,
        topology_holder=topology_store,
    )

    # IPC cache-invalidation bridge подписывается на typed EventBus в блоке 3h.1
    # (ниже, после сборки app_services). Legacy holder.on_changed убран в G.1.2.

    # §11.15: topology_bridge подписывается на state ОТДЕЛЬНЫМ слушателем,
    # а не обёрткой-closure поверх set_state_callback. GuiStateBindings
    # держит первичный set_state_callback (занял его в 3b); здесь добавляем
    # второго подписчика через add_state_listener (multi-subscriber). Порядок
    # сохранён: сначала bindings (_state_cb), затем этот listener.
    def _forward_state_delta_to_topology(msg_dict: dict) -> None:
        if msg_dict.get("data_type") == "state_delta":
            # Удаление узла (deleted=True) в RegistersManager не форвардим:
            # value — None-заглушка envelope, запись None затёрла бы конфиг.
            if msg_dict.get("deleted"):
                return
            path = msg_dict.get("path", "")
            value = msg_dict.get("value")
            if path:
                topology_bridge.on_state_delta(path, value)

    process._bridge.add_state_listener(_forward_state_delta_to_topology)

    # Ф5.20b + Task 5.11: включить live-хвост наблюдаемости ОДНИМ вызовом. GUI
    # объявляет брокеру на оркестраторе намерение «хочу хвост всех», а PM
    # разворачивает его на живые процессы и сам доигрывает каждой свежей
    # инкарнации (boot, ручной рестарт, авто-рестарт, switch рецепта). Записи
    # идут напрямую сюда (command=observability.record) — PM не транзит.
    # Прежний цикл по processes.*-дельтам с триггером supervisor.event="recovered"
    # снят вместе со своим резидуалом F4: ручной рестарт `recovered` не публикует,
    # и новая инкарнация молча оставалась без хвоста.
    from .widgets.tabs.observability import ObservabilityTailActivator

    class _ActivatorLog:
        """Отказ активации — в журнал ПРОЦЕССА, а не в голый logging (тот пуст)."""

        def warning(self, message: str) -> None:
            process._log_warning(message, module="observability")

        def error(self, message: str) -> None:
            process._log_error(message, module="observability")

    _obs_tail_activator = ObservabilityTailActivator(command_sender.send_command, process.name, log=_ActivatorLog())
    process._bridge.add_state_listener(_obs_tail_activator.on_state_delta)

    # 3f. ServiceStateAdapter — подключить ПОСЛЕ bindings (proxy-aware step)
    # В GUI-процессе нет StateProxy (он живёт только в ProcessModule-процессах),
    # поэтому adapter создаётся с state_proxy=None → sync_domain_to_state() — no-op.
    # Это штатное поведение: ServiceStateAdapter.bind() будет вызван из
    # ProcessManagerProcess когда/если GUI получит proxy-доступ (Phase 6+).
    try:
        from multiprocess_prototype.backend.state.adapters.service_state_adapter import (
            ServiceStateAdapter,
        )

        _service_adapter = ServiceStateAdapter(
            registry=_service_registry,
            state_proxy=None,  # GUI-процесс не имеет StateProxy
        )
        # Попытка sync: не-op если proxy=None (adapter логирует warning)
        _service_adapter.sync_domain_to_state()
        process._log_info(
            "service_state_adapter: создан (proxy=None, sync no-op в GUI-процессе)",
            module="startup",
        )
    except Exception as e:
        process._log_warning(f"ServiceStateAdapter: не удалось создать: {e}", module="startup")

    # 3g. RecipeManager + RecipeStateAdapter (Task 5.8 wire-up)
    #
    # Порядок: RecipeEngine (framework) → RecipeManager (prototype) →
    #          RecipeStateAdapter → AppServicesDeps.recipe_manager.
    #
    # state_proxy = None в GUI-процессе (аналогично ServiceStateAdapter выше).
    # RecipeStateAdapter.connect() не вызывается без proxy — graceful degradation.
    #
    # RecipeEngine читает/пишет recipes_dir и вызывает migration_fn при load()
    # legacy-файлов (is_v1_recipe → True).
    _recipes_dir = PROJECT_ROOT / "multiprocess_prototype" / "recipes"
    _recipe_manager = None  # G.5.1: инициализируем до try — build_app_services fail-loud при None
    try:
        from multiprocess_framework.modules.state_store_module.core.tree_store import TreeStore

        # fix recipe-v3-engine-decouple: prototype-wrapper (НЕ generic framework-движок).
        # Wrapper короткозамыкает load() для v3-рецептов (top-level blueprint) — без
        # migrate/replay/перезаписи. Generic-движок считал v3 legacy (нет meta.version)
        # и портил файл миграцией пустого data при каждом set_active (старт/«Загрузить»).
        from multiprocess_prototype.backend.recipe_format_hook import InspectorRecipeFormatHook
        from multiprocess_prototype.backend.state.recipes import RecipeEngine
        from multiprocess_prototype.recipes.manager import RecipeManager
        from multiprocess_prototype.recipes.migrations.format_v1_to_v2 import (
            migrate_v1_to_v2,
            is_v1_recipe,
        )
        from multiprocess_prototype.backend.state.adapters.recipe_adapter import RecipeStateAdapter

        # Отдельный TreeStore для RecipeEngine в GUI-процессе.
        # GUI-процесс не имеет общего StateStoreManager, поэтому создаём
        # изолированный store — используется только для внутреннего snapshot/restore.
        _recipe_store = TreeStore()
        _recipe_engine = RecipeEngine(
            store=_recipe_store,
            recipes_dir=_recipes_dir,
            migration_fn=migrate_v1_to_v2,
            migration_check_fn=is_v1_recipe,
        )
        _recipe_manager = RecipeManager(
            engine=_recipe_engine,
            state_proxy=None,  # GUI-процесс не имеет StateProxy
            logger=None,
            # Тот же класс хука, что у хаба (orchestrator.py): одна каноническая форма рецепта (design.md §10 п. 1).
            format_hook=InspectorRecipeFormatHook(resolve_recipe_topology),
        )
        _recipe_adapter = RecipeStateAdapter(
            recipe_manager=_recipe_manager,
            state_proxy=None,  # no-op без proxy
        )
        # sync_domain_to_state — no-op если proxy=None (adapter логирует warning)
        _recipe_adapter.sync_domain_to_state()

        # Restore активного рецепта: манифест указывает на бутовый рецепт — он же
        # «последний активный». _manifest.pipeline берётся из <stem>.state.yaml
        # (persist пишет его при активации), а если состояния нет или оно битое —
        # из умолчания app.yaml. set_active помечает его в движке, чтобы GUI
        # (Pipeline/Recipes) знал текущий рецепт сразу после старта, без ручной активации. Зовём
        # менеджер напрямую (не через presenter) — не зависит от UI-пути активации.
        try:
            if _manifest.pipeline_note:
                # Состояние (<stem>.state.yaml) было проигнорировано — виден в логе GUI.
                process._log_warning(f"recipe_manager: {_manifest.pipeline_note}", module="startup")
            _boot_slug = _manifest.pipeline.stem
            if _recipe_manager.set_active(_boot_slug):
                process._log_info(
                    f"recipe_manager: активный рецепт восстановлен ({_manifest.pipeline_origin}): '{_boot_slug}'",
                    module="startup",
                )
            else:
                process._log_warning(
                    f"recipe_manager: рецепт ({_manifest.pipeline_origin}) не найден: '{_boot_slug}'",
                    module="startup",
                )
        except Exception as e:
            process._log_warning(f"recipe_manager: restore активного рецепта не удался: {e}", module="startup")

        process._log_info(
            f"recipe_manager: создан, recipes_dir={_recipes_dir}, доступно рецептов={len(_recipe_manager.list())}",
            module="startup",
        )
    except Exception as e:
        process._log_warning(f"RecipeManager: не удалось создать: {e}", module="startup")

    # 3e. Auth: инициализация AuthManager + AuthState (PR2 auth-rbac)
    from Services.auth import AuthManager, AuthConfig, YamlUserStorage
    from multiprocess_prototype.frontend.state.auth_state import AuthState

    _users_path = os.environ.get(
        "INSPECTOR_AUTH_USERS_PATH",
        str(Path.home() / ".inspector_bottles" / "auth" / "users.yaml"),
    )
    _auth_config = AuthConfig(users_path=_users_path)
    _storage = YamlUserStorage(_users_path)

    if not _storage.exists():
        # Bootstrap не запускался — показать блокирующий диалог и выйти
        from multiprocess_prototype.frontend.widgets.dialogs import StartupBlockingDialog

        _dlg = StartupBlockingDialog(
            "Хранилище пользователей не найдено.\n\n"
            "Запустите перед запуском приложения:\n"
            "    python -m Services.auth.bootstrap"
        )
        startup.done("ожидание пользователя")  # первое окно GUI: заставка уходит
        _dlg.exec()
        sys.exit(1)

    _auth_manager = AuthManager(_auth_config)
    try:
        _auth_manager.initialize()
    except Exception as exc:  # включая StorageCorrupted
        process.report_error(exc, context="app.auth_init", module="startup")
        from multiprocess_prototype.frontend.widgets.dialogs import StartupBlockingDialog

        _dlg = StartupBlockingDialog(f"Ошибка инициализации Auth:\n\n{exc}")
        startup.done("ожидание пользователя")
        _dlg.exec()
        sys.exit(1)

    # Заполняем декларативный каталог permissions (tabs.*, users.*, roles.*).
    # Используется админ-панелью «Роли» и audit-трейлом (PR4).
    from .permissions import register_all_permissions

    register_all_permissions(_auth_manager.permissions)

    _auth_state = AuthState()

    # G.5.3: auth_ctx собирается напрямую из локалов (раньше — ctx.auth property).
    # audit_storage в GUI не инициализируется → audit=None (как было в ctx.auth).
    auth_ctx = AuthContext(manager=_auth_manager, state=_auth_state, audit=None)

    # 3c-bis. Dev-mode автологин.
    # Источники (по приоритету): env-переменные → multiprocess_prototype/dev_settings.py → дефолты.
    # Env используется в prod / CI; dev_settings.py — для локальной разработки
    # (файл в .gitignore, не попадает в репо). См. dev_settings.example.py.
    from multiprocess_framework.modules.frontend_module.managers.access_context import (
        AccessContext,
    )

    _dev_auto_login_enabled, _dev_username, _dev_password = _resolve_dev_login_settings()
    if _dev_auto_login_enabled and _dev_password:
        try:
            _result = _auth_manager.login(_dev_username, _dev_password)
            _auth_state.set_user(_result, AccessContext.from_dict(_result))
            process._log_info(f"auth.auto_login: {_dev_username}", module="startup")
        except Exception as exc:
            process.report_error(exc, context="app.auth_auto_login", module="startup", username=_dev_username)
    elif _dev_password and not _dev_auto_login_enabled:
        process._log_info(
            "auth.auto_login.disabled: DEV_PASSWORD set, DEV_AUTO_LOGIN=False",
            module="startup",
        )
    elif _dev_auto_login_enabled and not _dev_password:
        process._log_warning(
            "auth.auto_login.no_password: DEV_AUTO_LOGIN=True, но DEV_PASSWORD пустой. "
            "Впиши пароль в multiprocess_prototype/dev_settings.py",
            module="startup",
        )

    # 3c-ter. Fallback: если автологин не дал access_context — показать
    # модальный LoginDialog при старте. Иначе TabFactory скроет все табы
    # (нет permissions) и UI будет пустым, что путает пользователя.
    if not _auth_state.is_authenticated:
        from .widgets.dialogs.login_dialog import LoginDialog

        _login_dlg = LoginDialog(_auth_manager, _auth_state)
        startup.done("ожидание пользователя")
        if _login_dlg.exec() != LoginDialog.DialogCode.Accepted:
            process._log_warning(
                "auth.startup_login.cancelled: пользователь закрыл LoginDialog без входа — все табы будут скрыты",
                module="startup",
            )

    # 3h. Phase D (Task D.1): AppServices factory — собирает 10 adapter'ов
    # в типизированный DI-контейнер. G.5.1: фабрика принимает explicit
    # AppServicesDeps из локалов run_gui() (не ctx.extras) — coupling factory→AppContext снят.
    # Failure = sys.exit(1) с понятным логом (аналог startup-checks).
    from .app_services_factory import build_app_services, AppServicesDeps
    from multiprocess_prototype.domain import TopologySession

    # C-30 (Task 1.11): сессия создаётся ДО deps — один объект идёт и в AppServices
    # (Дисплеи пишут рецепт с её базой), и во вкладки (RuntimeDeps ниже).
    topology_session = TopologySession(resolve_recipe_topology)

    _services_deps = AppServicesDeps(
        event_bus=event_bus,
        topology_store=topology_store,
        plugin_registry=PluginRegistry,
        display_registry=_display_registry,
        service_registry=_service_registry,
        registers_manager=registers_manager,
        config={},
        recipe_manager=_recipe_manager,
        auth_state=_auth_state,
        topology_session=topology_session,
    )

    try:
        app_services = build_app_services(_services_deps)
    except Exception as exc:
        process.report_error(exc, context="app.build_app_services", module="startup")
        import traceback

        traceback.print_exc()
        sys.exit(1)

    # 3h.1. G.3: TopologyRepositoryStore сам публикует TopologyReplaced на каждую
    # мутацию (set_topology/save) — отдельный publisher-мост (G.1) больше не нужен.
    # PipelinePresenter подписывается на TopologyReplaced в своём __init__ (scene reload).
    # Здесь — единственная оставшаяся обвязка: TopologyBridge инвалидирует IPC-кэш.
    from multiprocess_prototype.domain.events import TopologyReplaced

    event_bus.subscribe(TopologyReplaced, lambda _e: topology_bridge.on_topology_changed())

    # 3h.1a. RS-4 dirty-контур редактора топологии. Сессия — единый источник знания
    # «есть несохранённые правки графа» (dirty) и «граф ≠ живая система» (diverged).
    # Проводка edit-детекции здесь (composition root): ЛЮБАЯ мутация графа идёт через
    # dispatch → topology_repo.save → store публикует TopologyReplaced (структурные
    # правки, конфиг ноды, undo/redo) → mark_edited (dirty+diverged). Активация рецепта
    # эмитит RecipeActivated ПОСЛЕ своих TopologyReplaced (project.py _apply_activate_recipe)
    # → mark_activated снимает оба (новый baseline). Порядок публикации доменных событий
    # фиксирован — RecipeActivated всегда последний, поэтому активация оставляет сессию
    # чистой. Save/Apply/Load помечают презентеры (mark_saved/applied/loaded). Загрузка
    # из файла и стартовая load_topology_from_config идут МИМО store (не публикуют
    # TopologyReplaced) — поэтому старт остаётся чистым, а load-from-file презентер
    # помечает сам. ADR-PMM-014 (fencing-token топологии) сюда не относится (это редактор, не IPC).
    from multiprocess_prototype.domain.events import RecipeActivated as _RecipeActivated

    # C-30 (Task 1.8): база правок редактора. Со старта — rev единственного чтения рецепта (выше);
    # на активации — rev файла активированного рецепта (второе чтение после Project._apply_activate_recipe:
    # окно между записью проекта и этим чтением остаётся, design.md §7, Р6).
    _capture_boot_base(topology_session, _manifest.pipeline, _recipes_dir, _boot_rev)
    # C-30 (Task 1.14b): имена фундамента (manifest.base) — Save их в рецепт не пишет.
    topology_session.capture_foundation(
        _foundation_names(_manifest, lambda msg: process._log_warning(msg, module="startup"))
    )

    event_bus.subscribe(TopologyReplaced, lambda _e: topology_session.mark_edited())
    event_bus.subscribe(_RecipeActivated, _make_recipe_activated_handler(topology_session, app_services.recipes))

    # 3h.2. G.4.3 (Y1) + Этап 2 pipeline-live-control: live field-write listener.
    # При dispatch(SetPluginConfig) или undo/redo field-config orchestrator публикует
    # PluginConfigChanged → listener (а) синхронизирует GUI-side RegistersManager
    # (виджеты) и (б) шлёт register_update IPC в живой процесс-владелец через
    # CommandSender → RouterManager → PluginOrchestrator._on_register_update.
    #
    # Этап 2: адрес плагина = имя регистра (= plugin_name), резолвится из editor-
    # топологии по (process_name, plugin_index). Раньше listener звал только
    # set_value(process_name, ...) — IPC НЕ уходил (единственный sender,
    # FrontendRegistersBridge, в v3 не инстанцируется; send_callback=None). Теперь
    # IPC идёт штатным RouterManager-путём (курс «всё через RouterManager»), а
    # register-адрес плагин-гранулярен (multi-plugin процессы бьют в нужный регистр).
    #
    # ПОРЯДОК ПОДПИСЧИКОВ (reviewer iter1 #3): EventBus вызывает handler'ы в порядке
    # регистрации. TopologyReplaced (save, шаг 4) приходит ПЕРЕД PluginConfigChanged
    # (шаг 6 dispatch / шаг _emit_config_diff undo). Порядок: presenter reload
    # (suppressed при field-edit) + bridge cache reset → затем этот listener. Не
    # переставлять без анализа.
    from multiprocess_prototype.domain.events import PluginConfigChanged
    from .bridge.plugin_register_resolver import resolve_plugin_register

    def _on_plugin_config_changed(event: PluginConfigChanged) -> None:
        """Live field-write: domain → GUI RegistersManager + register_update IPC."""
        from multiprocess_framework.modules.logger_module import get_std_logger

        _log = get_std_logger(__name__)

        # Адрес плагина: register_name = plugin_name по (process, plugin_index).
        # Fallback на process_name — legacy 1:1 (process == plugin == register).
        register = (
            resolve_plugin_register(topology_store.topology, event.process_name, event.plugin_index)
            or event.process_name
        )

        # (а) GUI-side: обновить регистр inspector-виджетов (тот же ключ plugin_name).
        if registers_manager is not None:
            ok = registers_manager.set_value(register, event.field, event.value)
            if not ok:
                _log.warning(
                    "live field-write: GUI rm.set_value не прошёл %s.%s = %s",
                    register,
                    event.field,
                    event.value,
                )

        # (б) IPC в живой процесс через RouterManager (command="register_update").
        # Контракт payload приёмника (_on_register_update): {register, field, value}.
        # Дисптач по key_field="command" (router_manager.receive) → handler жив.
        # Fire-and-forget: процесс может быть не запущен — graceful, лог на DEBUG.
        try:
            command_sender.send_command(
                event.process_name,
                "register_update",
                {"register": register, "field": event.field, "value": event.value},
            )
            process._log_debug(
                f"live field-write IPC → {event.process_name}: {register}.{event.field}={event.value!r}",
                module="live",
            )
        except Exception as exc:  # noqa: BLE001 — IPC fire-and-forget, не валим GUI
            _log.warning(
                "live field-write: IPC register_update в '%s' не отправлен: %s",
                event.process_name,
                exc,
            )

    event_bus.subscribe(PluginConfigChanged, _on_plugin_config_changed)

    # 4. Создать MainWindow
    window = MainWindow()

    # 4-bis. Task 1.1: крестик ждёт остановки системы (CloseCoordinator). Крестик →
    # вопрос о правках → system.shutdown → «Остановка системы… k из N» → окно закрывается
    # после выхода всех детей, кроме gui и самого PM (PM отдаёт о себе alive: True).
    close_coordinator = _build_close_coordinator(app, process, window, command_sender, process_manager_proxy)
    window.set_close_coordinator(close_coordinator)
    window.set_run_commands(process_manager_proxy)

    # Показать startup ошибки в StatusBar
    if not _report.ok:
        window.statusBar().showMessage(_report.summary(), 10000)

    # 4a. Привязать глобальные undo/redo shortcuts (Ctrl+Z / Ctrl+Y) к domain
    # CommandDispatcher — единая шина undo (G.4.4). app_services.commands
    # удовлетворяет UndoRedoController (undo/redo/can_undo/can_redo/add_change_callback).
    window.set_undo_controller(app_services.commands)

    # 4a0. RS-4: подключить dirty-контур к MainWindow. Индикаторы («несохранённые
    # правки графа» / «граф ≠ живая система») обновляются по change-callback сессии.
    # save_fn закрывает вариант «Сохранить» в диалоге закрытия окна: пишет текущий
    # граф (services.topology) в активный рецепт через тот же сборщик, что и Recipes-
    # Save (RS-1), с домен-валидацией (RS-5). Провал → False → окно не закрывается.
    def _save_active_topology_cb() -> bool:
        return _save_active_topology(topology_session, app_services.recipes, app_services.topology)

    window.set_topology_session(topology_session, _save_active_topology_cb)
    topology_session.add_change_callback(
        lambda: window.set_topology_indicators(topology_session.dirty, topology_session.diverged)
    )

    # 4a1. Кнопка входа в header (зависит от auth_state и auth_manager)
    from .widgets.chrome.login_button import LoginButton

    _login_btn = LoginButton(auth_ctx.state, auth_ctx.manager)
    window.header.set_login_button(_login_btn)

    # 4a2. Phase 12: StatusBar live bindings
    window.connect_bindings(bindings)

    # 4b. Создать и установить ImagePanel
    image_panel = ImagePanelWidget()
    window.set_image_panel(image_panel)

    # 5. Создать TabFactory и заполнить табы (Phase 10: все 7 табов)
    # G.5.2: RuntimeDeps + auth_ctx собираются здесь (composition root) и
    # передаются TabFactory явно — фабрика больше не зависит от AppContext.
    from .widgets.tabs import register_all_tabs
    from .runtime_deps import RuntimeDeps

    def _request_ui_restart() -> None:
        """Узкий callback для InterfaceSection — перезапуск UI без перезапуска процесса.

        RS-4 (Fable #2): рестарт при dirty-редакторе МОЛЧА терял правки — вопрос обязателен.
        Task 1.1: вопрос задаёт координатор (один за закрытие); «Отмена» → рестарт НЕ
        выполняется. Подтверждено → ``_restart_ui`` ставит ``quit_app`` координатора,
        ``system.shutdown`` НЕ отправляется (бэкенд остаётся). Не в RUNNING — ничего.
        """
        close_coordinator.request_restart()

    def _persist_active_recipe(slug: str) -> None:
        """persist #1: записать активный рецепт в файл состояния ``<stem>.state.yaml``.

        Закрывает loop: активация в GUI → состояние обновлено → следующий старт
        восстанавливает рецепт (restore выше читает _manifest.pipeline.stem). Запись
        через ManifestStore (NEW-1, Ф5.11) — единственная сериализованная точка
        записи манифеста: тот же store использует backend ``persist_pipeline_choice``,
        поэтому одновременная запись GUI и backend не теряет обновление (гонка закрыта).
        ``app.yaml`` не меняется — там остаётся умолчание (ADR-APP-008), tracked-файл
        от выбора рецепта не грязнится.
        """
        from multiprocess_framework.modules.app_module import ManifestStore

        ManifestStore(resolve_manifest_path()).set_pipeline(f"recipes/{slug}.yaml")

    _runtime = RuntimeDeps(
        command_sender=command_sender,
        topology_bridge=topology_bridge,
        bindings=bindings,
        plugin_manager=_plugin_manager,
        registers_manager=registers_manager,
        auth_ctx=auth_ctx,
        process_manager_proxy=process_manager_proxy,
        request_ui_restart=_request_ui_restart,
        persist_active_recipe=_persist_active_recipe,
        image_panel=image_panel,
        data_bridge=process._bridge,
        topology_session=topology_session,  # RS-4: dirty-контур редактора топологии
        telemetry=telemetry_view_model,  # Ф1: локальный read-model телеметрии
        telemetry_poller=telemetry_poller,  # Task 3.3: опрос уровней по видимости вкладки
        save_active_topology=_save_active_topology_cb,  # Task 1.10: Camera Save через общий Save
    )

    tab_factory = TabFactory(
        app_services,
        auth_ctx=auth_ctx,
        runtime=_runtime,
        custom_factories=register_all_tabs(),
    )
    tab_factory.create_tabs(window.tab_widget)

    # 5a. Подключить dirty-индикатор Settings → StatusBar
    from .widgets.tabs.settings.tab import SettingsTab

    for i in range(window.tab_widget.count()):
        w = window.tab_widget.widget(i)
        if isinstance(w, SettingsTab):
            w.dirty_changed.connect(window.set_dirty_indicator)
            break

    # 5b. PR3: подключить tree-propagator AccessContext — любой виджет
    # с `_trait`/`_apply_access`/`presenter.set_access_context` под
    # MainWindow автоматически реагирует на login/logout/смену роли.
    from .widgets.access import propagate_access_context_to_tree

    propagate_access_context_to_tree(window, auth_ctx.state)

    # 6. Подключить bridge callbacks (+ мульти-дисплей: слоты и маршрутизация
    #    кадров по sender строятся из активного рецепта; пересборка на RecipeActivated)
    _setup_bridge_callbacks(
        process,
        image_panel,
        window,
        recipe_manager=_recipe_manager,
        event_bus=event_bus,
        bindings=bindings,
    )

    # 7. Запустить таймеры (fps, safety)
    _setup_timers(app, process, window, telemetry_poller, close_coordinator)

    # 8. Сохранить ссылку на окно в process
    process._window = window

    # RS-4: гарантировать чистый baseline dirty-контура после инициализации табов.
    # Стартовая загрузка топологии в редактор идёт мимо store (не публикует
    # TopologyReplaced), но reset() снимает случайный dirty, если какой-то подписчик
    # его выставил при сборке, и синхронизирует индикаторы (оба скрыты на старте).
    topology_session.reset()

    startup.step("window")
    window.show()
    startup.done()  # пустой вызов, если шкалу уже закрыл стартовый диалог
    app.exec()


def _attach_pump_metrics(process: "GuiProcess") -> None:
    """Привязать счётчики насоса к ``FrameIntake`` (shown, max_frame_age_ms, pump_busy_share).

    ``reset_window=True`` обязателен: ``FrameIntake.get_cycle_metrics`` сливает окно насоса
    ``window_max_age_ms`` в своё скользящее окно (5 с) при каждом чтении и сбрасывает окно насоса;
    без сброса ``max_frame_age_ms`` стал бы накопленным максимумом. Читателей несколько
    (heartbeat, ``get_status``, опрос состояния), чтение идемпотентно по пику: скользящее окно
    держит ``FrameIntake``. Зовётся из ``_setup_bridge_callbacks`` сразу после создания насоса.
    """
    process._frame_intake.attach_pump_stats(lambda: process._frame_pump.stats(reset_window=True))


def _setup_bridge_callbacks(
    process: "GuiProcess",
    image_panel: ImagePanelWidget,
    window: MainWindow,
    *,
    recipe_manager: object | None = None,
    event_bus: object | None = None,
    bindings: object | None = None,
) -> None:
    """Подключить bridge signals к виджетам.

    Мульти-дисплей (ветка feat/dataset-circle-capture):
      - слоты главной панели строятся из секции ``displays`` активного рецепта
        (enabled-фильтр + сортировка по position.x внутри set_displays);
      - входящие кадры маршрутизируются по ``sender`` (имя процесса) в нужный
        слот через карту привязок ``blueprint.displays`` (node_id->display_id);
      - на ``RecipeActivated`` слоты и карта пересобираются.

    Бэк-совместимость: рецепт без секции displays / без привязок → один слот
    "main" и все кадры в него (текущее поведение).

    Экран с ``run_view: running`` (решение владельца 2026-11-26): по листьям ``system.run.*`` из
    ``bindings`` вне ``running`` вместо кадра плашка, в ``running`` кадр, снятый до входа в
    ``running``, не показывается. ``bindings is None`` — этого правила нет.
    """
    from .state.bindings import DELETED, read_leaf
    from .widgets.image_panel.recipe_displays import (
        DEFAULT_FPS_LIMIT,
        PLATE_WAIT,
        build_frame_routing,
        build_panel_displays,
        build_plate_sources,
        plate_status,
        plate_text,
        resolve_display_id,
        run_plate_text,
    )

    # Карта маршрутизации process_name -> display_id (мутабельна: обновляется
    # из замыкания при пересборке на RecipeActivated).
    _routing: dict[str, str] = {}
    # Первичный слот для подсчёта FPS: один кадровый проход pipeline может прийти
    # в GUI несколькими дисплеями (main + mask) — считать FPS по ВСЕМ = N-кратный
    # дубль. Считаем только кадры первичного дисплея → «за один проход» (список и
    # порядок дисплеев — см. _rebuild_displays). Мутабельный контейнер для замыкания.
    _primary_slot: list[str] = ["main"]
    # Плашка тишины: отправители, дошедшие до sink (в том числе найденные сканом, без привязки);
    # возраст тишины молчащих отправителей; поля плашки и названия дисплеев из рецепта.
    _seen: set[str] = set()
    _silent_age: dict[str, float] = {}
    _plate_sources: dict[str, dict] = {}
    _display_titles: dict[str, str] = {}
    # Правило run_view: последние листья system.run (mark — time.time() входа в running; лист since
    # не берём), экраны с показанным после входа кадром и экраны, на которых стоит плашка правила.
    _run: dict[str, Any] = {"state": None, "run_gate": None, "mark": 0.0}
    _fresh: dict[str, float] = {}
    _run_plate: set[str] = set()

    def _run_view_of(display_id: str) -> str:
        return _plate_sources.get(display_id, {}).get("run_view", "always")

    def _apply_run_view() -> None:
        """Поставить или снять плашки правила run_view; чужие плашки (тишины) не трогаются."""
        if bindings is None:
            return
        for slot_id in image_panel.slot_ids:
            title = _display_titles.get(slot_id, slot_id)
            run_view = _run_view_of(slot_id)
            text = run_plate_text(_run["state"], _run["run_gate"], run_view, title)
            waiting = _run["state"] == "running" and _run["run_gate"] is not False and run_view == "running"
            if text is None and waiting and slot_id not in _fresh:
                text = PLATE_WAIT.format(title=title)
            if text is not None:
                image_panel.show_no_signal(slot_id, text)
                _run_plate.add(slot_id)
            elif slot_id in _run_plate:
                image_panel.show_no_signal(slot_id, None)
                _run_plate.discard(slot_id)

    def _on_run_leaf(path: str, value: Any) -> None:
        """Лист ``system.run.state`` / ``system.run.run_gate``; прочие листья узла не интересны."""
        name = {"system.run.state": "state", "system.run.run_gate": "run_gate"}.get(path)
        if name is None:
            return
        if value is DELETED:
            value = None
        if _run[name] == value:
            return
        _run[name] = value
        if name == "state" and value == "running":
            _run["mark"] = time.time()
            _fresh.clear()
        _apply_run_view()

    def _run_view_drops(key: str, item: dict) -> bool:
        """Кадр ключа не показывается: экран вне running, кадр прошёл приостановленный плагин
        (``data.paused_by``, ADR-PM-066) либо снят до входа в running."""
        if bindings is None:
            return False
        run_view = _run_view_of(_display_of(key))
        if run_plate_text(_run["state"], _run["run_gate"], run_view, "") is not None:
            return True
        if run_view != "running" or _run["run_gate"] is False:
            return False
        data = item.get("data")
        paused_by = data.get("paused_by") if isinstance(data, dict) else None
        if isinstance(paused_by, str) and paused_by:
            return True
        # Метки нет, а кадр старше входа в running — обработанный кадр прошлого прогона.
        capture_ts = data.get("capture_ts") if isinstance(data, dict) else None
        if isinstance(capture_ts, bool) or not isinstance(capture_ts, (int, float)):
            return False
        return capture_ts < _run["mark"]

    def _read_active_recipe() -> dict | None:
        """Прочитать raw-dict активного рецепта (None если недоступен)."""
        if recipe_manager is None:
            return None
        try:
            get_active = getattr(recipe_manager, "get_active", None)
            read_recipe = getattr(recipe_manager, "read_recipe", None)
            if get_active is None or read_recipe is None:
                return None
            slug = get_active()
            if not slug:
                return None
            return read_recipe(slug)
        except Exception as exc:  # noqa: BLE001 — конфиг-чтение не должно валить GUI
            process._log_warning(f"мульти-дисплей: чтение рецепта не удалось: {exc}", module="gui")
            return None

    # Насос кадров: ящик «последний на ключ» (bridge.frame_mailbox, его наполняет
    # dispatch из worker thread) -> таймер на sender с периодом из fps_limit слота ->
    # _show_taken -> _on_frame_received. Создаётся в Qt-потоке ДО первого _rebuild_displays: тот
    # зовёт process._frame_pump.set_keys(...). sink — замыкание: _on_frame_received (зовётся из
    # _show_taken) определён ниже и разрешается в момент вызова, а не при создании насоса.
    def _show_taken(key: str, item: dict) -> bool:
        """Кадр, вынутый насосом: копия ссылок SHM (Qt-поток, один раз) и показ.

        ``False`` — кадр не показан (ссылка перезаписана/порвана, нет восстановителя или в сообщении
        нет кадра): слот держит прежний, следующий тик берёт новое из ящика (счёт ссылок —
        ``bridge.restore_dropped``), а насос продолжает отсчитывать тишину ключа.
        """
        _seen.add(key)
        if _run_view_drops(key, item):
            return False
        restored = process._bridge.restore_for_show(item)
        if restored is None:
            return False
        return _on_frame_received(restored)

    def _display_of(sender: str) -> str:
        return resolve_display_id({"sender": sender}, _routing, default="main")

    def _senders_of(display_id: str) -> set[str]:
        """Отправители дисплея: по привязкам рецепта и уже присылавшие кадры."""
        bound = {s for s, d in _routing.items() if d == display_id}
        return bound | {s for s in _seen if _display_of(s) == display_id}

    def _on_silence(key: str, age_s: float | None) -> None:
        """Тишина ключа насоса: плашка только на экране ``silence``, когда ВСЕ его отправители молчат ``after_s``.

        Экран без записи в рецепте (запасной ``main``) — ``hold``: на нём остаётся последний кадр.
        """
        display_id = _display_of(key)
        if age_s is None:
            _silent_age.pop(key, None)
            if display_id not in _run_plate:
                image_panel.show_no_signal(display_id, None)
            return
        _silent_age[key] = age_s
        if display_id in _run_plate:  # плашка правила run_view важнее плашки тишины
            return
        source = _plate_sources.get(display_id, {})
        if source.get("mode", "hold") != "silence":  # trigger до W2-c3 ведёт себя как hold
            return
        senders = _senders_of(display_id) | {key}
        if not all(s in _silent_age for s in senders):
            return
        youngest = min(_silent_age[s] for s in senders)
        if youngest < source["after_s"]:
            return
        fields = {
            "title": _display_titles.get(display_id, display_id),
            **{name: source.get(name) for name in ("number", "address", "serial", "process")},
        }
        # Насос вызывает нас между пачками дельт. Читаем текущие листья из общей
        # модели, без нового кэша, второго подписчика и обращения к камере.
        process_name, _, plugin_name = source["source"].partition(".")
        link_state = lost_for_s = None
        if process_name and plugin_name and "." not in plugin_name:
            path = f"processes.{process_name}.state.plugins.{plugin_name}.link"
            link_state = read_leaf(bindings, f"{path}.state")
            lost_for_s = read_leaf(bindings, f"{path}.lost_for_s")
        status = plate_status(link_state, youngest, lost_for_s=lost_for_s)
        image_panel.show_no_signal(display_id, plate_text(source.get("template") or "", fields) + "\n" + status)

    process._frame_pump = FramePump(
        mailbox=process._bridge.frame_mailbox,
        sink=lambda key, item: _show_taken(key, item),
        on_silence=_on_silence,
        silence_s=_PUMP_SILENCE_S,
    )
    # Оба пути закрытия (перезапуск UI и выход) идут через app.quit() -> aboutToQuit;
    # новый проход GuiProcess.run создаёт новый насос, старый к тому времени остановлен.
    QApplication.instance().aboutToQuit.connect(process._frame_pump.stop)
    # Метрики насоса (shown, max_frame_age_ms, pump_busy_share) читает FrameIntake: привязка здесь,
    # рядом с созданием насоса, чтобы её нельзя было забыть при правке run_gui.
    _attach_pump_metrics(process)
    # Показано кадров по слотам (накопительно): считает _on_frame_received в момент показа,
    # строку FPS из него собирает _update_fps (дельта за тик).
    process._shown_by_slot = {}

    def _rebuild_displays() -> None:
        """Пересобрать слоты панели, карту маршрутизации и ключи насоса из активного рецепта."""
        recipe = _read_active_recipe()
        displays = build_panel_displays(recipe)
        _routing.clear()
        _routing.update(build_frame_routing(recipe))
        _plate_sources.clear()
        _plate_sources.update(build_plate_sources(recipe))
        _display_titles.clear()
        _display_titles.update({d["id"]: d["label"] for d in displays})
        # Первичный слот = первый включённый дисплей в порядке панели (сортировка по
        # position.x, как в ImagePanelWidget.set_displays). По нему считаем FPS — один
        # раз на проход, без дубля при нескольких дисплеях.
        _enabled = [d for d in displays if d.get("id") and d.get("enabled", True)]
        _enabled.sort(key=lambda d: (int(d.get("x", 0)), int(d.get("y", 0))))
        _primary_slot[0] = _enabled[0]["id"] if _enabled else "main"
        # Счётчики показа слотов, которых нет в новом наборе дисплеев, убираем: иначе строка FPS
        # перечисляла бы ушедшие слоты с нулём. Без дисплеев кадры идут в слот "main".
        live_slots = {d["id"] for d in _enabled} or {"main"}
        for gone in [slot for slot in process._shown_by_slot if slot not in live_slots]:
            del process._shown_by_slot[gone]
        try:
            image_panel.set_displays(displays)
        except Exception as exc:  # noqa: BLE001 — UI-перестройка не должна валить GUI
            process._log_warning(f"мульти-дисплей: set_displays не удалось: {exc}", module="gui")
        # Ключ насоса = sender (так кладёт dispatch), период = fps_limit дисплея, на который
        # sender маршрутизируется. Только включённые дисплеи из displays: sender без дисплея
        # в наборе (нет секции displays, нет привязки, дисплей выключен) насос находит сам —
        # скан на 30 Гц с задержкой до 100 мс на первый кадр (см. FRAME_DELIVERY.md).
        fps_by_display = {d["id"]: d["fps_limit"] for d in displays if d.get("id") and d.get("enabled", True)}
        pump_keys = {sender: fps_by_display[disp] for sender, disp in _routing.items() if disp in fps_by_display}
        # Отправители без привязки, уже присылавшие кадры: set_keys снял бы ключ, найденный сканом,
        # а молчащему отправителю скан его не вернёт — и плашки у дисплея не будет.
        for sender in _seen - pump_keys.keys():
            display_id = _display_of(sender)
            if display_id in fps_by_display:
                pump_keys[sender] = fps_by_display[display_id]
            elif not fps_by_display:  # дисплеев в рецепте нет: панель на запасном "main"
                pump_keys[sender] = DEFAULT_FPS_LIMIT
        try:
            process._frame_pump.set_keys(pump_keys)
        except Exception as exc:  # noqa: BLE001 — настройка насоса не должна валить GUI
            process._log_warning(f"мульти-дисплей: set_keys насоса не удалось: {exc}", module="gui")
        # Плашки снимаются все: при снятии ключа насос колбэк не зовёт, а названия и привязки могли
        # смениться. Оставшиеся молчащие ключи вернут плашку на следующей целой секунде тишины.
        for sender in [s for s in _silent_age if s not in pump_keys]:
            del _silent_age[sender]
        for slot_id in image_panel.slot_ids:
            image_panel.show_no_signal(slot_id, None)
        _apply_run_view()
        process._log_info(
            f"мульти-дисплей: слотов={len(displays) or 1}, routing={_routing}",
            module="gui",
        )

    # Первичная сборка слотов под активный рецепт (до прихода кадров).
    _rebuild_displays()
    # Подписка после первой сборки: replay из read-model сразу ставит плашки на готовые слоты.
    if bindings is not None:
        bindings.bind_fanout("system.run.*", _on_run_leaf, owner=image_panel)

    # Пересборка при смене рецепта (RecipeActivated) и при правке дисплеев во
    # вкладке Displays (DisplaysChanged — toggle enabled / create / delete).
    if event_bus is not None:
        try:
            from multiprocess_prototype.domain.events import DisplaysChanged, RecipeActivated

            subscribe = getattr(event_bus, "subscribe", None)
            if subscribe is not None:
                subscribe(RecipeActivated, lambda _e: _rebuild_displays())
                subscribe(DisplaysChanged, lambda _e: _rebuild_displays())
        except Exception as exc:  # noqa: BLE001
            process._log_warning(f"мульти-дисплей: подписка на события дисплеев не удалась: {exc}", module="gui")

    _frame_trace_cnt = 0

    def _on_frame_received(msg_dict: dict) -> bool:
        nonlocal _frame_trace_cnt
        _frame_trace_cnt += 1

        frame = msg_dict.get("frame")

        if frame is not None:
            # Маршрутизация по sender → слот дисплея (fallback "main").
            slot_id = resolve_display_id(msg_dict, _routing, default="main")
            image_panel.display_frame(slot_id, frame)
            _fresh[slot_id] = time.time()
            _run_plate.discard(slot_id)
            process._shown_by_slot[slot_id] = process._shown_by_slot.get(slot_id, 0) + 1
            # FPS/latency считаем ТОЛЬКО по первичному слоту: иначе несколько
            # дисплеев одного прохода (main + mask) дают N-кратный дубль FPS.
            is_primary = slot_id == _primary_slot[0]
            if is_primary:
                window.increment_frame_count()
            # Сквозная задержка: source штампует data.capture_ts = time.time() при
            # захвате; здесь, на выходе всей цепочки, считаем now - capture_ts.
            # time.time() (wall) — кросс-процессно сравнимо на одной машине.
            # Кадр с replay: true показывается, но сэмпла задержки не даёт (latency_sample -> None).
            data = msg_dict.get("data")
            sample = latency_sample(msg_dict, time.time())
            if is_primary and sample is not None:
                window.record_chain_latency(sample)

            # frame-trace: финальный transport-спан (painter→gui) + дамп полного
            # таймлайна каждый 30-й кадр (под флагом INSPECTOR_FRAME_TRACE).
            if frame_trace.enabled() and isinstance(data, dict):
                frame_trace.record_transport(data, "gui")
                # Накопить пер-сегментные времена → таблица «участок · мс»
                # («Все процессы»). Публикуется усреднённо раз в секунду.
                window.record_trace_spans(data.get("trace"))
                # Сводка ветвей fan-in (нелинейный пайплайн): храним последний
                # снимок trace_branches — публикуется раз в секунду.
                window.record_trace_branches(data.get("trace_branches"))
                if _frame_trace_cnt % 30 == 1:
                    process._log_info(f"[FRAME-TRACE] {data.get('trace')}", module="gui")

        # Отвергнутый presenter-ом кадр ("Ошибка кадра") — тоже True: плашка не закрывает ошибку.
        return frame is not None

    # Внимание: dispatch этот колбэк больше не вызывает (кадры идут через frame_mailbox ->
    # FramePump -> _on_frame_received); строка оставлена как контракт моста (FREEZE).
    process._bridge.set_frame_callback(_on_frame_received)
    # State callback занят GuiStateBindings (создан в run_gui, Phase 10A)


def _unwrap_status_reply(reply: Any) -> Any:
    """Развернуть конверт ответа ``supervision.status`` ровно на один уровень.

    ``CommandSender.request_system_command`` отдаёт конверт как есть:
    ``{"success": True, "result": {"epoch": …, "processes": {…}, "success": True}, "type": "response", …}``.
    Координатор читает ``success``/``processes`` на верхнем уровне, поэтому:
    внешний ``success is not True`` (таймаут, ошибка доставки) — ответ как есть (не ответ);
    ``result`` — dict с ключом ``processes`` — вернуть ``result`` (решает ЕГО ``success``);
    иначе — как есть.
    """
    if not isinstance(reply, dict) or reply.get("success") is not True:
        return reply
    inner = reply.get("result")
    if isinstance(inner, dict) and "processes" in inner:
        return inner
    return reply


def _build_close_coordinator(
    app: QApplication,
    process: "GuiProcess",
    window: MainWindow,
    command_sender: Any,
    process_manager_proxy: Any,
) -> Any:
    """Task 1.1: собрать CloseCoordinator из настоящих эффектов (composition root).

    Эффекты: вопрос о правках — окно; ``system.shutdown`` — ProcessManagerProxy; опрос —
    ``supervision.status`` с таймаутом 1 с (вызывается на потоке пула); принудительная
    остановка — общий ``system_stop_event``; ``quit_app`` — закрыть окно (``closeEvent`` в
    ``CLOSING`` сохраняет геометрию) и выйти из Qt-цикла.
    """
    from multiprocess_framework.modules.process_module.configs.observability_layers import (
        ORCHESTRATOR_PROCESS_NAME,
    )

    from .shutdown import CloseCoordinator
    from .shutdown.close_coordinator import ask_force_stop_dialog

    def _poll_status(timeout: float) -> dict:
        reply = command_sender.request_system_command({"cmd": "supervision.status"}, timeout=timeout)
        return _unwrap_status_reply(reply)

    def _force_stop() -> None:
        ev = process._get_system_stop_event()
        if ev is None:
            process._log_warning(
                "закрытие: принудительная остановка — общий system_stop_event недоступен, "
                "остаётся отправленный system.shutdown",
                module="gui",
            )
            return
        ev.set()
        process._log_warning("закрытие: принудительная остановка — взведён общий system_stop_event", module="gui")

    def _on_shutdown_sent() -> None:
        process.shutdown_sent = True

    def _quit_app() -> None:
        if coordinator.restart_requested:
            process._restart_ui = True  # до app.quit(): aboutToQuit читает флаг
        window.close()
        app.quit()

    coordinator = CloseCoordinator(
        window,
        confirm_discard=lambda: window.confirm_discard_topology_changes(reason="Сохранить их перед выходом?"),
        send_shutdown=process_manager_proxy.shutdown_system,
        poll_status=_poll_status,
        # PM отдаёт в supervision.status запись о себе (alive: True) — его не ждём, как и себя.
        ignore_names=frozenset({process.name, ORCHESTRATOR_PROCESS_NAME}),
        ask_force_stop=lambda on_answer: ask_force_stop_dialog(window, on_answer),
        force_stop=_force_stop,
        quit_app=_quit_app,
        on_shutdown_sent=_on_shutdown_sent,
        unattended=unattended.is_unattended(),
    )
    return coordinator


def _setup_timers(
    app: QApplication,
    process: "GuiProcess",
    window: MainWindow,
    telemetry_poller: Any,
    close_coordinator: Any,
) -> None:
    """FPS таймер + safety таймер (+ терминальная остановка опроса телеметрии).

    ``telemetry_poller`` — параметр ОБЯЗАТЕЛЬНЫЙ намеренно, без дефолта ``None``.
    Ревью №2: с дефолтом потеря аргумента при рефакторинге не дала бы ни ошибки,
    ни строки в логе — просто опрос перестал бы останавливаться при выходе, а
    проявилось бы это далёким `RuntimeError: Signal source has been deleted`.
    Теперь потеря аргумента — немедленный `TypeError` в composition root.
    Тестом это не покрыто (нужен старт приложения) — страховкой служит сигнатура.
    """
    # FPS таймер: раз в секунду
    fps_timer = QTimer()
    fps_timer.setInterval(1000)

    # Состояние дельт за тик: показано по слотам и вытеснено (накопительные счётчики -> «/с»).
    prev_shown: dict[str, int] = {}
    # База вытеснения - текущее накопительное значение ящика: ящик живёт между перезапусками UI
    # (новый проход run_gui создаёт новое замыкание), без этого первый тик показал бы всё
    # накопленное за прошлые проходы как «вытеснено за секунду».
    prev_superseded = [process._bridge.frame_mailbox.stats()["superseded"]]

    def _update_fps() -> None:
        count = window.reset_frame_count()
        # «Показано» по слотам - дельта по КЛЮЧУ, не разность сумм. Отрицательная дельта = слот
        # был снят и заведён заново (счётчик начат с нуля): его вклад - текущее значение, а не
        # отрицательное число (10 -> заново 2 даёт 2, а не -8). Ограничение: слот пересоздан и за
        # один тик показал не меньше прежнего (n >= prev) - дельта недосчитывает (n - prev вместо n);
        # счётчики слота не несут признака пересоздания.
        shown_now = dict(process._shown_by_slot)
        per_slot = {
            slot: float(n - prev_shown.get(slot, 0) if n >= prev_shown.get(slot, 0) else n)
            for slot, n in shown_now.items()
        }
        prev_shown.clear()
        prev_shown.update(shown_now)
        superseded_now = process._bridge.frame_mailbox.stats()["superseded"]
        superseded_per_s = float(max(0, superseded_now - prev_superseded[0]))
        prev_superseded[0] = superseded_now
        # reset_chain_latency() сбрасывает окно - зовём РОВНО один раз; значение идёт в обе
        # надписи и в system.chain_latency_ms. None = замера нет (надпись «—»).
        latency = window.reset_chain_latency()
        window.update_status(
            fps=float(count),
            latency_ms=latency,
            shown=sum(per_slot.values()),
            superseded=superseded_per_s,
            per_slot=per_slot,
        )
        # Сквозной FPS цепочки → health-панель «Все процессы». count = кадров/с,
        # дошедших до дисплея через ВСЕ процессы (выходная пропускная способность
        # пайплайна). Ф5.19: это GUI-ЛОКАЛЬНАЯ метрика (измеряет фронтенд), а НЕ
        # IPC state-дельта — маршрут data_type="gui_local_metric": те же path-
        # биндинги панели «Все процессы», но в топологию/стор/observability-активатор
        # не течёт (раньше маскировалось под фейковый state_delta). Через дерево
        # нельзя — GUI не получает свои дельты (exclude_self).
        try:
            process._bridge.dispatch(
                {"data_type": "gui_local_metric", "path": "system.chain_fps", "value": float(count)}
            )
            # Сквозная задержка цепочки (среднее за секунду, мс): capture→display.
            if latency is not None:
                process._bridge.dispatch(
                    {"data_type": "gui_local_metric", "path": "system.chain_latency_ms", "value": latency}
                )
            # Пер-сегментная разбивка кадра (среднее за секунду) → таблица в
            # «Все процессы». Не пусто только при INSPECTOR_FRAME_TRACE=1.
            segments = window.reset_trace_segments()
            if segments is not None:
                process._bridge.dispatch(
                    {"data_type": "gui_local_metric", "path": "system.trace_segments", "value": segments}
                )
            # Сводка ветвей fan-in (последний снимок за период) → блок ветвей в
            # «Все процессы». Не пусто только при INSPECTOR_FRAME_TRACE=1 +
            # нелинейный пайплайн (stitcher кладёт trace_branches).
            branches = window.reset_trace_branches()
            if branches is not None:
                process._bridge.dispatch(
                    {"data_type": "gui_local_metric", "path": "system.trace_branches", "value": branches}
                )
        except Exception:  # noqa: BLE001 — телеметрия не критична
            pass

    fps_timer.timeout.connect(_update_fps)
    fps_timer.start()

    # Safety таймер: проверяем флаг остановки
    safety_timer = QTimer()
    safety_timer.setInterval(1000)

    def _check_stop() -> None:
        # Task 1.1: решение принимает координатор, app.quit() отсюда напрямую не зовём.
        # should_stop при RUNNING/CONFIRMING — backend-driven teardown: commit_close сразу,
        # БЕЗ dirty-подтверждения (RS-4, Fable #2: модальный диалог заблокировал бы цикл во
        # время каскадного teardown). В STOPPING тик ожидание детей не прерывает: молчание
        # PM ловит сторож тишины координатора.
        close_coordinator.on_safety_tick(process.should_stop())

    safety_timer.timeout.connect(_check_stop)
    safety_timer.start()

    # При выходе из Qt — сигнализируем процессу (кроме перезапуска UI)
    app.aboutToQuit.connect(
        lambda: setattr(process, "_stop_requested", True) if not getattr(process, "_restart_ui", False) else None
    )

    # Опрос телеметрии гасим терминально: иначе взведённый таймер успевает
    # отправить ещё один запрос в пул, пока Qt разрушает объекты, и доставка
    # результата приходит в уже разрушенный источник сигнала (`RuntimeError:
    # Signal source has been deleted`). Здесь stop() уместен и безопасен — в
    # отличие от вкладки, приложение больше не откроется.
    if telemetry_poller is not None:
        app.aboutToQuit.connect(telemetry_poller.stop)

    # Сохранить ссылки на таймеры чтобы GC не убил их
    window._fps_timer = fps_timer
    window._safety_timer = safety_timer
