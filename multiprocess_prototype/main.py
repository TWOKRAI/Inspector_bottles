"""multiprocess_prototype — точка входа приложения.

Запуск управляется главным конфигом (манифестом) ``app.yaml``::

    main() → load_manifest(app.yaml) → SystemBuilder.from_manifest(app).build() → run()

Вся сборка системы (фундамент ⊕ pipeline → SystemLauncher) живёт в
``backend/launch.py::SystemBuilder``. Здесь — только точка входа и тонкие
back-compat обёртки (``bootstrap``, публичные пути), которые импортируются снаружи
(``frontend/app.py``, презентеры, тесты, README фреймворка).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from multiprocess_framework.modules.process_manager_module.launcher.system_launcher import (
        SystemLauncher,
    )

    from multiprocess_prototype.backend.config.manifest import AppManifest

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent

# Корень проекта в sys.path для импортов фреймворка и prototype
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

CONFIG_PATH = HERE / "backend" / "config" / "system.yaml"
DEFAULT_MANIFEST = HERE / "app.yaml"
# Дефолтный pipeline для legacy bootstrap() и тестов — РЕЦЕПТ (load_topology_dict
# разворачивает blueprint:). Основной выбор — через app.yaml.
DEFAULT_BLUEPRINT = HERE / "recipes" / "region_pipeline.yaml"


def resolve_manifest_path() -> Path:
    """Путь к главному конфигу: env ``INSPECTOR_MANIFEST`` > ``app.yaml`` рядом с модулем.

    Общий источник для backend (``main``) и GUI-процесса (``app.py``), чтобы
    оба читали один и тот же манифест.
    """
    return Path(os.environ.get("INSPECTOR_MANIFEST") or DEFAULT_MANIFEST)


#: Headless-флаг основного входа (Ф2 T2.2): ``INSPECTOR_HEADLESS=1``/``true``/``yes``
#: ИЛИ CLI ``--headless`` (см. ``__main__`` ниже, ``run.py``). Перебивает presentation,
#: даже если тот задан в манифесте/env-overlay (``INSPECTOR_PRESENTATION``, см.
#: ``frontend/run.py``) — симметрично: фронт-энтри ВКЛЮЧАЕТ presentation, headless-флаг
#: его ВЫКЛЮЧАЕТ, и побеждает headless.
HEADLESS_ENV = "INSPECTOR_HEADLESS"
_HEADLESS_TRUE_VALUES = {"1", "true", "yes"}


def _is_headless(explicit: bool | None) -> bool:
    """Единственный резолвер headless: явный флаг (CLI/API) > env ``INSPECTOR_HEADLESS``.

    ``explicit=None`` — флаг не передан явно вызывающей стороной → смотрим env.
    """
    if explicit is not None:
        return explicit
    return os.environ.get(HEADLESS_ENV, "").strip().lower() in _HEADLESS_TRUE_VALUES


def build_launcher(
    app: "AppManifest",
    pipeline_override: str | None = None,
    *,
    include_presentation: bool = True,
    run_autostart: bool | None = None,
) -> "SystemLauncher":
    """Собрать систему из главного конфига (манифеста). Тонкая обёртка над SystemBuilder.

    ``run_autostart`` (Task 2.7 S3c′): ``None`` — как в system.yaml; ``True``/``False`` — перебивает его.
    """
    from multiprocess_prototype.backend.launch import SystemBuilder

    return SystemBuilder.from_manifest(
        app, pipeline_override, include_presentation=include_presentation, run_autostart=run_autostart
    ).build()


def bootstrap(topology_path: Path | str | None = None, *, run_gate: bool | None = False) -> "SystemLauncher":
    """LEGACY: собрать систему из явного пути топологии + ``CONFIG_PATH``.

    Живые вызывающие: пробы ``backend_ctl/probes`` и ``tools/otel_stand``; тесты и README фреймворка.
    Новый код — ``build_launcher``.

    ``run_gate`` (Task 2.1, коммит B): по умолчанию ``False`` — гейт запуска выключен независимо от
    ``system.yaml``, как у ``BackendHarness``: вызывающие (пробы, ``tools/otel_stand``) не шлют
    ``system.run.start`` и после ``run_gate: true`` в yaml остались бы в ``ready`` без кадров.
    ``None`` — как в ``system.yaml``; ``True`` — включить гейт.
    """
    from multiprocess_prototype.backend.launch import SystemBuilder

    bp_path = Path(topology_path) if topology_path else DEFAULT_BLUEPRINT
    return SystemBuilder.from_topology_path(CONFIG_PATH, bp_path, run_gate=run_gate).build()


def _build_with_splash(app: "AppManifest", pipeline_override: str | None, *, headless: bool, autostart: bool | None):
    """Сборка с заставкой загрузки (Task 2.6): та же дорога ``SystemBuilder``, плюс этапы ``launch``.

    Заставка стартует после того, как известно, будет ли окно (``presentation_window_expected``); порт
    заставки попадает в env здесь же, до ``launcher.run()``, чтобы его унаследовали PM и GUI.
    """
    from multiprocess_framework.modules.process_module.progress import ProgressTracker

    from multiprocess_prototype.backend.launch import APP_NAME, SystemBuilder
    from multiprocess_prototype.splash.launcher import start_splash

    builder = SystemBuilder.from_manifest(
        app, pipeline_override, include_presentation=not headless, run_autostart=autostart
    )
    link = start_splash(builder.presentation_window_expected, environ=os.environ, title=APP_NAME)
    if link is None:
        return builder.build()
    tracker = ProgressTracker([("recipe", 50), ("built", 50)])
    link.report(tracker.advance("recipe"))
    launcher = builder.build()
    link.report(tracker.finish())
    link.publish_port(os.environ)
    return launcher


def _prototype_launcher_factory(
    manifest,
    pipeline_override: str | None,
    *,
    headless: bool = False,
    autostart: bool | None = None,
    splash: bool = False,
):
    """``launcher_factory`` для ``app_module.run_app`` (factory-шов Ф5.11).

    Вход прототипа выражен через ``run_app`` (generic-контур: env-алиасы
    ``MULTIPROCESS_*``, единая загрузка манифеста через ``ManifestStore``), а
    сложившийся ``SystemBuilder.build()`` остаётся источником истины сборки —
    характеризационный снапшот 5.1 не трогаем, back-compat полный. Прототипный
    манифест (со стилями/темой) грузится по ``manifest.source``.

    ``headless`` (Ф2 T2.2) — привязывается ``main()`` через ``functools.partial`` ДО
    того, как ``run_app``/``AppSpec`` вызовет фабрику своим фиксированным контрактом
    ``factory(manifest, pipeline_override)`` (framework, не расширяем). Дефолт
    ``False`` сохраняет back-compat для прямых вызовов (тесты вызывают фабрику без
    partial — presentation включена, как было до Ф2).

    ``splash`` (Task 2.6) — ``main()`` ставит ``True`` только при запуске не headless и не выключенной
    заставке; ``False`` — сборка через ``build_launcher``, без единого следа заставки.
    """
    from multiprocess_prototype.backend.config.manifest import load_manifest

    from multiprocess_framework.modules.app_module import state_path_for

    app = load_manifest(manifest.source)
    # Видимость выбора: битое состояние молча подменило бы рецепт умолчанием, валидное —
    # рецептом из состояния; в обоих случаях оператору нужна строка в stderr.
    if app.pipeline_note:
        print(f"[run] {app.pipeline_note}", file=sys.stderr)
    if app.pipeline_origin == "state":
        print(
            f"[run] pipeline: {app.pipeline} (источник: состояние {state_path_for(manifest.source)})",
            file=sys.stderr,
        )
    if splash:
        launcher = _build_with_splash(app, pipeline_override, headless=headless, autostart=autostart)
    else:
        launcher = build_launcher(app, pipeline_override, include_presentation=not headless, run_autostart=autostart)
    _publish_journal_policy(launcher)
    return launcher


def _publish_journal_policy(launcher) -> None:
    """Опубликовать политику срока журнала до старта процессов (задача 1.5c, design.md Д7).

    ``build()`` кладёт разрешённую секцию ``documents`` на launcher (``journal_documents``) и файлов
    не трогает; публикует её только эта фабрика — один раз на запуск, до ``launcher.run()``.
    Не ``dict`` (тесты подменяют ``build()`` своим объектом) — публикации нет. Отказ хранилища и
    плохая цель маршрута отказов — по строке в stderr; старт идёт дальше.

    ``from Services.journal import policy`` внутри функции и вызов ``policy.publish_policy`` —
    точка подмены для тестов (contract-v1 «Дополнения поправки 65»).
    """
    documents = getattr(launcher, "journal_documents", None)
    if not isinstance(documents, dict):
        return
    from Services.journal import policy

    report = policy.publish_policy(documents)
    for name, cls in sorted((report.get("failed") or {}).items()):
        print(f"[run] журнал: хранилище {name!r} не получило политику срока ({cls})", file=sys.stderr)
    for target in report.get("bad_routes") or []:
        print(f"[run] журнал: цель отказов команд {target!r} не объявлена или не queued", file=sys.stderr)


def main(pipeline_override: str | None = None, *, headless: bool | None = None, autostart: bool | None = None) -> int:
    """Запуск приложения через ``app_module.run_app`` (Ф5.11).

    CLI-аргумент (`run.py <recipe>`) трактуется как «сделать этот рецепт
    активным»: он пишется в файл состояния ``<stem>.state.yaml`` рядом с манифестом
    (``app.state.yaml``, вне git) через ``ManifestStore`` (NEW-1 — единая
    сериализованная точка, гонка backend↔GUI закрыта) ДО сборки; ``app.yaml`` хранит
    только умолчание и не меняется (ADR-APP-008). Тогда и бэкенд, и дочерний
    GUI-процесс читают ОДИН активный рецепт. При ошибке записи — graceful fallback
    (override только в бэкенд).

    ``headless`` (Ф2 T2.2) — явный backend-only режим (см. ``_is_headless``): ``None``
    смотрит env ``INSPECTOR_HEADLESS``; явный ``True``/``False`` (CLI ``--headless``,
    см. ``__main__``) приоритетен. Перебивает presentation, даже если тот задан.

    ``autostart`` (Task 2.7 S3c′, ADR-PMM-050) — CLI ``run.py --autostart``: ``True`` кладёт ``run_autostart: true``
    в конфиг PM (автостарт один раз за boot, действует только при ``run_gate: true``); ``None`` — как в system.yaml.
    """
    from functools import partial

    from multiprocess_framework.modules.app_module import AppSpec, apply_env_aliases, run_app, state_path_for

    from multiprocess_prototype.splash.protocol import SPLASH_PORT_ENV, splash_enabled

    # Env-алиасы ПЕРВЫМ делом (до resolve_manifest_path/persist): resolve_manifest_path
    # читает только INSPECTOR_MANIFEST, а persist пишет по нему же — при заданном лишь
    # MULTIPROCESS_MANIFEST без раннего алиаса backend собрал бы дефолтный app.yaml, а
    # GUI-ребёнок (run_app → apply_env_aliases → spawn с алиасом) — кастомный (split-brain).
    apply_env_aliases()

    is_headless = _is_headless(headless)

    manifest_path = resolve_manifest_path()
    effective_override = pipeline_override
    if pipeline_override:
        from multiprocess_prototype.backend.launch import persist_pipeline_choice

        try:
            written = persist_pipeline_choice(manifest_path, pipeline_override)
            print(f"[run] активный рецепт записан в состояние: {state_path_for(manifest_path)} (pipeline: {written})")
            effective_override = None  # файл состояния уже указывает на нужный рецепт
        except Exception as exc:  # noqa: BLE001 — persist не должен валить запуск
            print(
                f"[run] не удалось записать рецепт в файл состояния {state_path_for(manifest_path)} ({exc}); "
                "запускаю бэкенд с CLI-override",
                file=sys.stderr,
            )

    # Task 2.6: порт заставки действителен только тот, что опубликует свой же запуск (``publish_port``);
    # унаследованный из окружения снимается всегда, и при выключенной заставке тоже.
    os.environ.pop(SPLASH_PORT_ENV, None)
    factory_options: dict = {"headless": is_headless, "autostart": autostart}
    if not is_headless and splash_enabled(os.environ):
        factory_options["splash"] = True

    spec = AppSpec(
        manifest_path=manifest_path,
        pipeline_override=effective_override,
        launcher_factory=partial(_prototype_launcher_factory, **factory_options),
    )
    return run_app(spec)


if __name__ == "__main__":
    _argv = sys.argv[1:]
    _headless_flag = "--headless" in _argv
    if _headless_flag:
        _argv = [a for a in _argv if a != "--headless"]
    sys.exit(main(_argv[0] if _argv else None, headless=True if _headless_flag else None))
