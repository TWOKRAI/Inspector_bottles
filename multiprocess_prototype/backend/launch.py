"""Сборка системы из главного конфига: фундамент ⊕ pipeline → SystemLauncher.

``SystemBuilder`` — app-слой: знает про манифест (app.yaml), оркестратор прототипа
и state bootstrap. Точка входа (``main.py``) остаётся тонкой и лишь вызывает билдер.

Заметка на будущее: универсальную часть (blueprint dict → SystemLauncher) можно
позже вынести во framework (``process_manager_module/launcher``), когда дойдём до
фазы извлечения общих частей. Прототип-специфика (манифест, orchestrator_class_path,
state bootstrap) останется здесь.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from multiprocess_framework.modules.process_manager_module.process.run_config import RUN_CONFIG_KEYS
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    orchestrator_observability_config,
)
from multiprocess_framework.modules.recipe.detect import has_top_level_blueprint

if TYPE_CHECKING:
    from multiprocess_framework.modules.process_manager_module.launcher.system_launcher import (
        SystemLauncher,
    )

    from .config.manifest import AppManifest
    from .config.schemas import SystemConfig

# Корень проекта (Inspector_bottles) — для резолва путей плагинов.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

_ORCHESTRATOR_CLASS_PATH = "multiprocess_prototype.orchestrator.ProcessManagerProcessApp"

#: Имя ЭТОГО приложения — то же, что у GUI-идентичности (``frontend/app.py``:
#: ``AppIdentity(app_name="Inspector Bottles")``). Фреймворк своего продукта не знает
#: (D4): он берёт имя из env ``MPF_APP_NAME``, а объявляет его композиционный корень.
APP_NAME = "Inspector Bottles"


# ---------------------------------------------------------------------------
# Чистые помощники работы с топологиями
# ---------------------------------------------------------------------------


def _exclude_start_actions(blueprint: dict) -> None:
    """Отфильтровать итог сборки. Вложенный config имеет приоритет над плоскими параметрами."""
    from multiprocess_framework.modules.logger_module import get_std_logger

    log = get_std_logger(__name__)
    warned = set()
    for process in blueprint.get("processes") or ():
        if not isinstance(process, dict):
            continue
        for plugin in process.get("plugins") or ():
            if not isinstance(plugin, dict):
                continue
            for source in (plugin, plugin.get("config")):
                if not isinstance(source, dict):
                    continue
                for device in source.get("recipe_devices") or ():
                    params = device.get("params") if isinstance(device, dict) else None
                    if not isinstance(params, dict) or "on_run_start" not in params:
                        continue
                    device["params"] = {key: value for key, value in params.items() if key != "on_run_start"}
                    dev_id = str(device.get("id", "?"))
                    if dev_id not in warned:
                        warned.add(dev_id)
                        log.warning("run_autostart: у %s on_run_start выключен — сочетание запрещено", dev_id)


def _env_log_dir_override(env: "dict | Any") -> "str | None":
    """Волеизъявление оператора про корень логов; порядок ключей — как у ``log_paths``."""
    return env.get("MULTIPROCESS_LOG_DIR") or env.get("INSPECTOR_LOG_DIR")


#: Снято ОДИН раз при импорте, а не читается живьём на каждом build().
#: Причина: ``build()`` сам пишет резолвнутый АБСОЛЮТНЫЙ путь в
#: ``INSPECTOR_LOG_DIR`` (для hot-swap, детей и PM), и живое чтение env
#: на втором build() того же процесса принимало бы СВОЮ ЖЕ запись за волю
#: оператора. Поймано характеризацией сборки: снапшот менялся от того, какой
#: build в процессе был первым. env фиксируется на старте процесса — снимок при
#: импорте и есть то, что задал оператор. Есть снимок — env хозяин, build() его
#: не перезаписывает; нет снимка — build() ПРИСВАИВАЕТ свой каталог (Task 0.2
#: gui-graceful-close: при setdefault второй прогон харнесса с другим log_dir
#: писал логи PM в каталог первого).
_ENV_LOG_DIR_OVERRIDE: "str | None" = _env_log_dir_override(os.environ)


def resolve_log_dir_root(system_log_dir: "str | None") -> str:
    """Корень дерева логов: env главнее yaml, yaml главнее дефолта (Ф2.х, Н6).

    До этой правки env читали только PM (``managers_from_log_dir``) и fallback
    горячей замены, а дети получали ``system.log_dir`` из yaml через ассемблер:
    запуск с ``INSPECTOR_LOG_DIR`` раскалывал дерево логов на ДВА корня —
    воспроизведено live-прогоном 2026-08-04 (PM в env-каталоге, дети в
    ``logs/prototype_2``). env-переопределение на то и переопределение, что
    слышат его все.
    """
    return _ENV_LOG_DIR_OVERRIDE or system_log_dir or "logs"


def unwrap_recipe(raw: dict) -> dict:
    """Свести GUI-рецепт (editor-слой) к запускаемой топологии.

    Модель владельца: GUI лишь формирует топологию, бэкенд её запускает — и без GUI.
    Рецепт v3 держит топологию во вложенном ``blueprint:`` (processes/wires), а привязки
    дисплеев — на верхнем уровне (``display_bindings``). Сырая topology имеет
    ``processes:`` на верхнем уровне. Эта функция разворачивает рецепт в плоскую
    топологию (тот же dict-контракт, что грузит ``SystemBuilder``), оставляя сырые
    топологии без изменений (backward-compat).

    Ключи на границе (Dict-at-Boundary):
      - ``displays`` (в bp) — **привязки** (list[dict], node_id/display_id),
        секция ``blueprint.displays`` рецепта.
      - ``display_definitions`` — **определения** дисплеев (list[dict], id/name/width/...),
        top-level секция ``displays`` рецепта. Не путать с привязками.

    ``inspector`` под ``metadata`` (GUI-save quirk — домен-entity ``Process`` не имеет
    типизир. поля ``inspector``) здесь больше НЕ поднимается в прямой ключ (снят костыль
    ``_hoist_inspector_from_metadata``, Ф4.7): join теперь выводится структурно из
    ``wires`` в ``BlueprintAssembler.assemble()`` →
    ``SystemBlueprint.infer_missing_collectors()``, независимо от расположения поля.
    """
    if not (has_top_level_blueprint(raw) and "processes" not in raw):
        return raw
    bp = dict(raw["blueprint"])
    # display_bindings рецепта (node_id/display_id) == секция displays топологии.
    if raw.get("display_bindings") and not bp.get("displays"):
        bp["displays"] = raw["display_bindings"]
    # Определения дисплеев (top-level displays рецепта) → display_definitions на границе.
    # display_definitions — list[dict] (Dict-at-Boundary, НЕ Pydantic).
    if raw.get("displays"):
        bp["display_definitions"] = list(raw["displays"])
    # Task 5.12: слой L2 живёт на ВЕРХНЕМ уровне рецепта — рядом с displays, а не
    # внутри blueprint: человек пишет «наблюдаемость этого конвейера», а не «узел
    # графа». Без подъёма секция молча терялась бы здесь, и рецепт выглядел бы
    # настроенным, ничего не настраивая — ровно класс уже пойманной ловушки
    # `inspector` под `metadata`. Вложенная (blueprint.observability) побеждает
    # верхнеуровневую поключевым merge: правило «частное поверх общего» то же,
    # что у всех остальных слоёв, и ни один ключ не пропадает молча.
    if raw.get("observability") is not None:
        from multiprocess_framework.modules.data_schema_module import deep_merge

        bp["observability"] = deep_merge(raw["observability"] or {}, bp.get("observability") or {})
    return bp


def _load_raw_dict(bp_path: Path) -> dict:
    """Прочитать YAML/JSON-файл в raw dict (без unwrap).

    Полезно для извлечения top-level секций (``devices:``) до unwrap_recipe.
    """
    if not bp_path.exists():
        print(f"[launch] ОШИБКА: топология не найдена: {bp_path}", file=sys.stderr)
        sys.exit(1)
    with open(bp_path, encoding="utf-8") as f:
        if bp_path.suffix in (".yaml", ".yml"):
            return yaml.safe_load(f) or {}
        return json.load(f)


def load_topology_dict(bp_path: Path) -> dict:
    """Прочитать YAML/JSON-топологию ИЛИ рецепт в dict (с проверкой существования).

    Рецепт (вложенный ``blueprint:``) разворачивается в топологию через
    :func:`unwrap_recipe` — так бэкенд запускает и сырую topology, и GUI-рецепт.
    """
    return unwrap_recipe(_load_raw_dict(bp_path))


def compose_recipe_topology(raw: dict, base_topologies=(), presentation_overlay: dict | None = None) -> dict:
    """Собрать изолированную топологию по конфигурации запуска и рецепту."""
    topology = unwrap_recipe(raw)
    for base in base_topologies:
        topology = merge_topologies(base, topology)
    if presentation_overlay:
        topology = apply_presentation_overlay(topology, presentation_overlay)
    return copy.deepcopy(topology)


def merge_topologies(base_dict: dict, pipeline_dict: dict) -> dict:
    """Суммировать фундамент и pipeline в одну топологию.

    Фундамент (``base``) даёт always-on процессы (презентация и пр.), ``pipeline`` —
    полезную нагрузку. При коллизии имён процессов побеждает фундамент
    (дубль из pipeline отбрасывается с предупреждением). Pipeline задаёт
    ``name``/``description`` результата. Pipeline адресует процессы фундамента
    по имени (``chain_targets``), поэтому отдельные wires к ним не нужны.
    """
    base_procs = list(base_dict.get("processes") or [])
    base_names = {p.get("process_name") for p in base_procs}

    merged_procs = list(base_procs)
    for proc in pipeline_dict.get("processes") or []:
        if proc.get("process_name") in base_names:
            print(
                f"[launch] процесс '{proc.get('process_name')}' уже есть в фундаменте — дубль из pipeline пропущен",
                file=sys.stderr,
            )
            continue
        merged_procs.append(proc)

    merged_wires = list(base_dict.get("wires") or []) + list(pipeline_dict.get("wires") or [])
    # displays (привязки узлов к дисплеям) — такая же суммируемая секция, как wires.
    # Без этого display-боксы из pipeline-топологии терялись бы при merge, и в
    # GUI-редакторе пайплайн не имел бы Display-ноды-стока на выходе.
    merged_displays = list(base_dict.get("displays") or []) + list(pipeline_dict.get("displays") or [])
    # display_definitions (определения дисплеев) — суммируются из фундамента и pipeline.
    # Простая конкатенация; дедупликация по id — задача Task 1.2.
    merged_defs = list(base_dict.get("display_definitions") or []) + list(
        pipeline_dict.get("display_definitions") or []
    )
    # metadata (gui_positions и пр.) — pipeline переопределяет фундамент.
    merged_metadata = {**(base_dict.get("metadata") or {}), **(pipeline_dict.get("metadata") or {})}

    merged: dict[str, Any] = {
        "name": pipeline_dict.get("name", "pipeline"),
        "description": pipeline_dict.get("description", ""),
        "processes": merged_procs,
        "wires": merged_wires,
        "displays": merged_displays,
    }
    if merged_defs:
        merged["display_definitions"] = merged_defs
    if merged_metadata:
        merged["metadata"] = merged_metadata
    # Task 5.12: слой L2 суммируется как metadata — pipeline поверх фундамента.
    # Без этой строки секция, поднятая unwrap_recipe, терялась бы ровно на
    # паре «фундамент + pipeline», то есть на штатной раскладке прототипа.
    merged_obs = _merge_observability(base_dict.get("observability"), pipeline_dict.get("observability"))
    if merged_obs is not None:
        merged["observability"] = merged_obs
    return merged


#: Вход, поднимающий окно. Назван в голосе ниже дословно: без него сообщение
#: «окна не будет» оставляет оператора ровно там, где он застрял (S-22).
PRESENTATION_ENTRY_POINT = "multiprocess_prototype/frontend/run.py"

#: Имя процесса презентации. Тот же ключ, которым его патчит overlay.
_PRESENTATION_PROCESS = "gui"

#: Класс, который overlay подставляет процессу презентации. Продублирован здесь
#: НЕ из лени: голос обязан отличать «рисовать некому» от «топология объявила
#: Qt-класс сама», а в ветке «overlay не задан» файла overlay'я на руках нет —
#: сравнивать не с чем. Дрейф константы против ``frontend/presentation.yaml``
#: сторожит отдельный контракт-тест (``test_presentation_voice.py``), потому что
#: константа, которую никто не сверяет, врёт ровно так же тихо, как молчание.
PRESENTATION_PROCESS_CLASS = "multiprocess_prototype.frontend.process.GuiProcess"


def presentation_window_expected(topology: dict) -> bool:
    """Даст ли топология окно: процесс ``gui`` объявлен Qt-классом презентации (одно правило на всех)."""
    declared = next(
        (
            proc
            for proc in topology.get("processes") or []
            if isinstance(proc, dict) and proc.get("process_name") == _PRESENTATION_PROCESS
        ),
        None,
    )
    return declared is not None and str(declared.get("process_class") or "") == PRESENTATION_PROCESS_CLASS


def announce_presentation_absent(
    topology: dict,
    *,
    overlay_declared: bool,
    headless_flag: bool,
    overlay_path: "Path | None",
) -> None:
    """Сказать вслух, что презентационный overlay не наложен, и назвать ПОЧЕМУ (S-22).

    Молчание здесь неотличимо от штатного бута: процессы живые, команды отвечают,
    Гц идут — а окна нет и не будет. Замер по журналу ПМ на 2026-08-18: **174**
    создания ``gui`` в дренирующем воплощении против **6** в Qt-шном, и ни одно
    не было названо вслух; диагностика упиралась в Qt и зонд, хотя класс лежал
    строкой в журнале.

    **Поводов ТРИ, а не два** (ревью 2026-08-18, находка с воспроизведением).
    Отрицание ``include_presentation and app.presentation`` распадается на три
    состояния, и первая редакция складывала третье в первое, отчего оператор
    получал совет, который ему не помогал:

    ==================== ============ ====================================
    overlay задан        headless-флаг повод
    ==================== ============ ====================================
    нет                  нет          взят не тот вход → назвать верный
    да                   да           осознанный headless → подтвердить
    нет                  да           И то, и другое → назвать оба шага
    ==================== ============ ====================================

    **Исход выводится из топологии, а не из повода.** «Окна не будет» — это
    утверждение о классе процесса, и первая редакция печатала его константой:
    на топологии, которая объявила ``gui`` Qt-классом сама (``topology/archive/
    gui.yaml``, и то же может сделать рука в редакторе рецептов), голос уверенно
    говорил «окна не будет» ровно там, где окно будет. Тот же класс дефекта, что
    чинится, только с обратным знаком.

    **Совет печатается, только если сработает.** Вход ``frontend/run.py``
    бесполезен, когда процесса ``gui`` в топологии нет вовсе, и обманчив, когда
    в окружении висит ``INSPECTOR_HEADLESS``: тот вход выставит overlay, а флаг
    всё равно останется главнее — оператор потратил бы бут, чтобы узнать это.
    """
    declared = next(
        (
            proc
            for proc in topology.get("processes") or []
            if isinstance(proc, dict) and proc.get("process_name") == _PRESENTATION_PROCESS
        ),
        None,
    )
    declared_class = str((declared or {}).get("process_class") or "")
    window_anyway = presentation_window_expected(topology)

    if overlay_declared and headless_flag:
        head = (
            f"[launch] presentation: overlay {overlay_path} задан, но перебит headless-флагом "
            "вызывающего (--headless / INSPECTOR_HEADLESS)"
        )
        advice = " Снимите headless-флаг (--headless / INSPECTOR_HEADLESS), чтобы overlay применился."
    elif headless_flag:
        head = (
            "[launch] presentation: overlay не задан И выставлен headless-флаг вызывающего "
            "(--headless / INSPECTOR_HEADLESS) — два повода сразу"
        )
        advice = (
            " Снимите headless-флаг (--headless / INSPECTOR_HEADLESS) И возьмите вход "
            f"{PRESENTATION_ENTRY_POINT} — одного из двух шагов не хватит."
        )
    else:
        head = "[launch] presentation: overlay не задан (ни манифестом, ни env INSPECTOR_PRESENTATION)"
        advice = f" Окно даёт отдельный вход: {PRESENTATION_ENTRY_POINT}"

    if declared is None:
        outcome = f" — процесса '{_PRESENTATION_PROCESS}' в активной топологии нет вовсе, рисовать нечему"
        advice = ""
    elif window_anyway:
        outcome = (
            f" — но топология объявила '{_PRESENTATION_PROCESS}' Qt-классом "
            f"{declared_class} сама, поэтому окно всё-таки будет"
        )
        advice = ""
    elif not declared_class:
        outcome = (
            f" — окна не будет: класс процесса '{_PRESENTATION_PROCESS}' "
            "в топологии не задан (поедет тем, что подставит схема)"
        )
    else:
        outcome = f" — окна не будет: процесс '{_PRESENTATION_PROCESS}' поедет классом {declared_class}"

    print(head + outcome + advice, file=sys.stderr)


def apply_presentation_overlay(topology: dict, overlay: dict) -> dict:
    """Наложить презентационный overlay ПАТЧЕМ на слитую топологию (план D8, 2026-08-10).

    Отличие от :func:`merge_topologies` принципиальное, поэтому это отдельная
    функция, а не флаг: там фундамент и pipeline — два СЛАГАЕМЫХ, и при коллизии
    имён побеждает фундамент. Здесь overlay — ПАТЧ: одноимённый процесс
    ПЕРЕОПРЕДЕЛЯЕТСЯ пополям (``gui`` получает Qt-класс вместо headless-класса,
    объявленного рецептом).

    **Патч не добавляет процессов.** Рецепт, не объявивший презентацию, окна не
    получает и с overlay'ем: добавлять приёмник, которому никто не шлёт, значило
    бы поднимать процесс зря. Несовпавшее объявление overlay'я НАЗЫВАЕТСЯ
    предупреждением — молчаливый пропуск читался бы как «презентация включена».

    Чистая функция над dict-контрактом (Dict-at-Boundary): вход не мутируется.
    """
    procs = list(topology.get("processes") or [])
    index = {p.get("process_name"): i for i, p in enumerate(procs) if isinstance(p, dict)}

    for patch in overlay.get("processes") or []:
        if not isinstance(patch, dict):
            continue
        name = patch.get("process_name")
        position = index.get(name)
        if position is None:
            print(
                f"[launch] presentation-overlay: процесс '{name}' не объявлен активной "
                f"топологией — патч не применён (окна для него не будет)",
                file=sys.stderr,
            )
            continue
        procs[position] = {**procs[position], **patch}

    patched = dict(topology)
    patched["processes"] = procs
    # Остальные секции — суммируются: overlay может добавить свои провода/дисплеи,
    # но не отменяет то, что объявила активная топология.
    for section in ("wires", "displays", "display_definitions"):
        summed = list(topology.get(section) or []) + list(overlay.get(section) or [])
        if summed or section in topology:
            patched[section] = summed
    return patched


def _merge_observability(base: dict | None, pipeline: dict | None) -> dict | None:
    """Слить секции ``observability`` фундамента и pipeline (pipeline побеждает)."""
    if base is None and pipeline is None:
        return None
    from multiprocess_framework.modules.data_schema_module import deep_merge

    return deep_merge(base or {}, pipeline or {})


def sys_config_for_orchestrator(sys_config: "SystemConfig") -> dict:
    """Дамп ``SystemConfig`` для переезда в процесс ProcessManager (S-24).

    ``exclude_unset=True`` здесь — не экономия байтов, а условие существования
    слоёв наблюдаемости на ТОЙ стороне границы. ПМ пересобирает топологию у
    себя и берёт слой L1 как ``observability.model_dump(exclude_unset=True)``.
    Но ``exclude_unset`` отвечает не на вопрос «что написано в файле», а на
    «какие поля были заданы при валидации ЭТОЙ модели»: после round-trip
    модель → dict → модель полный дамп делает заданными ВСЕ поля схемы, и
    слой перестаёт уметь молчать.

    Измерено на боевом ``system.yaml``: у лончера L1 — **12** ключей, у ПМ
    после полного дампа — **23**; из ниоткуда появлялись ``flight``,
    ``events``, ``scopes``, ``commands``, ``log_directory``, ``session_ttl_sec``,
    ``compress_rotated`` и четыре ``sampling_*``.

    Что при этом ломалось — сказано точно, потому что соблазн сказать шире
    велик и один раз уже сработал. Переопределить ключ рецептом было можно и
    так: ``LAYER_ORDER`` кладёт L2 **над** L1, и ``resolve()`` отдаёт значение
    рецепта при любой толщине L1 (воспроизведено ревью: значение совпадает,
    расходится только объяснение). Ломались двое других: ``provenance`` называл
    дефолт схемы слоем ``app`` с адресом ``system.yaml`` — то есть врал про
    происхождение, — и **дефолт фреймворка становился недостижим**: вернуться к
    нему, сняв ключ из рецепта, было уже нельзя, L1 держал своё значение всегда.
    Ровно то, что запрещает комментарий у ``obs_section`` в
    :meth:`SystemBuilder.build` словами «слой обязан уметь молчать».

    Значения при этом не теряются: недостающие ключи восстанавливает та же
    схема при ``model_validate`` на той стороне. Проверено — полный дамп
    пересозданной модели равен полному дампу исходной.

    Отдельной функцией, а не выражением по месту, чтобы шов был назван: это
    единственная точка, где ``SystemConfig`` пересекает границу процессов, и
    тест обязан наблюдать именно её, а не свою копию правила.
    """
    return sys_config.model_dump(exclude_unset=True)


def _resolve_pipeline(app: "AppManifest", override: str | None) -> Path:
    """Активный pipeline: CLI-override (имя или путь) > ``app.pipeline``."""
    if not override:
        return app.pipeline
    p = Path(override)
    if p.is_absolute() or p.suffix or ("/" in override) or ("\\" in override):
        return p
    # Голое имя ('inspection_basic') — резолвим в каталоге рецептов манифеста, а не от
    # app.pipeline.parent: активный pipeline может прийти из состояния (<stem>.state.yaml)
    # и лежать вне recipes/ — иначе голые имена ломались бы от невидимого в git файла.
    return app.recipes / f"{override}.yaml"


def _manifest_pipeline_value(override: str) -> str:
    """Нормализовать CLI-override к строке ``pipeline`` для файла состояния.

    Голое имя рецепта → ``recipes/<name>.yaml`` (та же форма, что пишет GUI при
    активации рецепта, см. ``app.py::_persist_active_recipe``). Явный путь — как
    есть, с нормализацией разделителей (манифест резолвит относительный путь от
    своего каталога, абсолютный — как есть).
    """
    if Path(override).is_absolute() or Path(override).suffix or ("/" in override) or ("\\" in override):
        return override.replace("\\", "/")
    return f"recipes/{override}.yaml"


def persist_pipeline_choice(manifest_path: Path, override: str) -> str:
    """Записать выбранный CLI-рецепт в файл состояния ``<stem>.state.yaml``.

    Делает CLI-override (`run.py <recipe>`) «последним активным рецептом»: и
    бэкенд (``main`` → ``build_launcher``), и дочерний GUI-процесс
    (``frontend/app.py`` читает ``resolve_manifest_path().pipeline``) после записи
    видят ОДИН и тот же рецепт. Без этой записи override доходил только
    до бэкенда, а GUI читал прежний активный рецепт — рецепты расходились
    (маршрутизация дисплеев не совпадала, дисплеи пустые).

    ``app.yaml`` не меняется (байты и mtime): там остаётся умолчание (ADR-APP-008).
    Файл состояния лежит рядом с манифестом (``app.state.yaml``) и в ``.gitignore``.
    Если он уже равен записываемому значению — его не трогаем (не дёргаем mtime).

    Args:
        manifest_path: путь к ``app.yaml``.
        override: CLI-аргумент (имя рецепта или путь к топологии).

    Returns:
        Строка, записанная (или уже бывшая) в ``pipeline:`` — для логов.

    Raises:
        FileNotFoundError: рецепт не существует — манифест НЕ трогается
            (Ф6.х.6: прежде persist шёл ДО проверки, и опечатка в CLI ломала
            и следующий запуск без аргументов — ``app.yaml`` уже указывал на
            битый путь).
    """
    value = _manifest_pipeline_value(override)

    # Ф6.х.6: валидация ДО записи. Резолв — по правилу самого манифеста:
    # относительный путь считается от каталога app.yaml, абсолютный — как есть.
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = manifest_path.parent / candidate
    if not candidate.is_file():
        raise FileNotFoundError(
            f"рецепт не найден: {candidate} — манифест не изменён "
            f"(проверьте имя: run.py <recipe> ищет recipes/<recipe>.yaml)"
        )

    # NEW-1 (Ф5.11): запись через ManifestStore — единственная сериализованная точка
    # записи манифеста, под межпроцессным локом (закрывает гонку backend↔GUI: тот же
    # store использует GUI ``_persist_active_recipe``). set_pipeline пишет в
    # <stem>.state.yaml, а не в app.yaml, и сам пропускает запись, если значение
    # уже совпадает (не дёргаем mtime).
    from multiprocess_framework.modules.app_module import ManifestStore

    return ManifestStore(manifest_path).set_pipeline(value)


# ---------------------------------------------------------------------------
# SystemBuilder — сборка SystemLauncher
# ---------------------------------------------------------------------------


class SystemBuilder:
    """Собирает ``SystemLauncher`` из system-конфига и dict-топологии.

    Состояние резолвится фабриками (``from_manifest`` / ``from_topology_path``)
    и хранится в полях — ``build()`` не требует параметров.
    """

    def __init__(
        self,
        *,
        sys_config: "SystemConfig",
        blueprint: dict,
        topology_path: Path,
        manifest_path: Path | None = None,
        system_path: Path | None = None,
        theme: str | None = None,
        presentation_overlay: dict | None = None,
        base_topologies: tuple[dict, ...] = (),
    ) -> None:
        self._sys_config = sys_config
        self._blueprint = blueprint
        self._topology_path = topology_path
        self._manifest_path = manifest_path
        self._system_path = system_path
        self._theme = theme
        self._base_topologies = base_topologies
        # Overlay, РЕАЛЬНО наложенный на boot-топологию (или None). Едет в
        # оркестратор, потому что горячая замена пересобирает топологию заново и
        # обязана наложить тот же патч: иначе `gui` получил бы класс из рецепта,
        # то есть дренирующее воплощение — окно умерло бы посреди работы, а
        # сегодня, пока `gui` protected во всех рецептах, это же расхождение
        # вечно горит в сигнале конфликта.
        self._presentation_overlay = presentation_overlay

    # --- Фабрики ---

    @classmethod
    def from_manifest(
        cls,
        app: "AppManifest",
        pipeline_override: str | None = None,
        *,
        include_presentation: bool = True,
        run_autostart: bool | None = None,
    ) -> "SystemBuilder":
        """Из главного конфига: system.yaml + (фундамент ⊕ presentation ⊕ активный pipeline).

        Args:
            app: загруженный манифест.
            pipeline_override: CLI-override активного pipeline (имя рецепта или путь).
            include_presentation: единственный резолвер презентации (Ф2 T1.2/T2.2) —
                presentation-патч накладывается ⟺ ``app.presentation`` задан И
                ``include_presentation`` истинен. ``False`` — headless-флаг
                (``INSPECTOR_HEADLESS``/``--headless``) перебивает presentation, даже
                если тот задан в манифесте/env-overlay. Headless при этом означает
                не «нет процесса презентации», а «он в дренирующем воплощении»
                (план D8): процесс объявляет рецепт, патч лишь меняет ему класс.
            run_autostart: CLI ``--autostart`` (Task 2.7 S3c′): ``None`` — как в system.yaml /
                user_overrides.yaml; ``True``/``False`` — перебивает их (ключ уходит в PM).
        """
        from .config.schemas import load_system_config

        sys_config = load_system_config(app.system)
        if run_autostart is not None:
            # Приём ``harness.py``: присваивание полю — validate_assignment ловит не-bool и помечает поле
            # заданным, поэтому ключ проходит ``exclude_unset`` и доезжает до orchestrator_config.
            sys_config.run_autostart = run_autostart
        bp_path = _resolve_pipeline(app, pipeline_override)

        # Извлекаем raw для device-секции ДО unwrap (Р11 device-hub)
        raw = _load_raw_dict(bp_path)
        base_topologies = tuple(load_topology_dict(fragment) for fragment in app.base)
        presentation_overlay = (
            load_topology_dict(app.presentation) if include_presentation and app.presentation else None
        )
        blueprint = compose_recipe_topology(raw, base_topologies, presentation_overlay)
        if not (include_presentation and app.presentation):
            # S-22: overlay не наложен — сказать это ровно один раз за сборку.
            # `else`, а не два `if`: из ЭТОГО места тихого пути нет. Но поводов
            # внутри ТРИ (см. докстринг функции) — оба флага передаются сырыми,
            # и разбор состояний живёт там, а не здесь.
            announce_presentation_absent(
                blueprint,
                overlay_declared=bool(app.presentation),
                headless_flag=not include_presentation,
                overlay_path=app.presentation,
            )

        # Boot-инжект recipe_devices в конфиг device_hub (Р11 device-hub)
        from multiprocess_prototype.recipes.devices_sync import (
            extract_recipe_devices,
            validate_operation_routes,
            inject_recipe_devices,
        )

        validate_operation_routes(raw, blueprint)
        recipe_devices = extract_recipe_devices(raw)
        if recipe_devices:
            # `or`, а не дефолт словаря: `name:` без значения даёт ключ со
            # значением None, и `raw.get("name", bp_path.stem)` возвращал бы
            # None — происхождение молча не проставлялось. Горячая дорога
            # (orchestrator_hooks) на том же рецепте имя файла подставляла, и
            # `devices` расходился с живым при каждом switch. Найдено ревью.
            recipe_name = raw.get("name") or bp_path.stem
            blueprint = inject_recipe_devices(blueprint, recipe_devices, recipe_name)

        if sys_config.run_autostart is True:
            _exclude_start_actions(blueprint)

        return cls(
            sys_config=sys_config,
            blueprint=blueprint,
            topology_path=bp_path,
            manifest_path=app.source,
            system_path=app.system,
            theme=app.styles.active if app.styles else None,
            presentation_overlay=presentation_overlay,
            base_topologies=base_topologies,
        )

    @classmethod
    def from_topology_path(
        cls, system_path: Path, topology_path: Path, *, run_gate: bool | None = None
    ) -> "SystemBuilder":
        """LEGACY: из явного system.yaml + topology (без манифеста/фундамента).

        **Презентации эта дорога не знает никогда.** Overlay накладывает только
        :meth:`from_manifest`, поэтому собранная здесь система окна не даёт при
        любом окружении — и голоса S-22 тоже не подаёт, потому что подавать его
        не о чем: выбора между воплощениями тут не делается. Вызывающие —
        ``main.bootstrap()`` (пробы ``backend_ctl/probes`` и ``tools/otel_stand``, тесты, README PM);
        решение «звать ли голос и отсюда» остаётся открытым.

        ``run_gate`` (Task 2.1, коммит B): ``None`` — как в ``system.yaml``; ``True``/``False`` перебивает его
        (``main.bootstrap()`` передаёт ``False``: скрипты без кнопки ЗАПУСТИТЬ не встают в ``ready`` без кадров).
        """
        from .config.schemas import load_system_config

        sys_config = load_system_config(system_path)
        if run_gate is not None:
            sys_config.run_gate = run_gate
        return cls(
            sys_config=sys_config,
            blueprint=load_topology_dict(topology_path),
            topology_path=topology_path,
            system_path=system_path,
        )

    @property
    def presentation_window_expected(self) -> bool:
        """Будет ли окно у собранной топологии (после overlay презентации); решает, нужна ли заставка."""
        return presentation_window_expected(self._blueprint)

    # --- Сборка ---

    def build(self) -> "SystemLauncher":
        """Собрать готовый к запуску ``SystemLauncher``.

        Сборка proc_dict делегирована ``BlueprintAssembler`` (единая дорога для
        boot и switch).  Boot-only side effects (PluginRegistry.discover,
        build_initial_state, throttle_rules, MPF_APP_NAME + INSPECTOR_LOG_DIR env,
        баннер, SystemLauncher-конструктор, orchestrator_config) остаются здесь.
        """
        # Имя приложения объявляет композиционный корень: фреймворк нейтрален и
        # своего продукта не знает (D4). По нему он называет ``app_name`` логгера и
        # файл pid-реестра, поэтому объявление обязано случиться ДО сборки менеджеров
        # и до spawn (дети наследуют env). Здесь, а не в ``main()``: в бэкенд входят
        # и мимо него (тесты, инструменты, характеризация), а имя должно быть одно.
        # ``setdefault`` — явно заданный env (второе приложение, стенд) приоритетнее.
        os.environ.setdefault("MPF_APP_NAME", APP_NAME)
        from multiprocess_framework.modules.process_manager_module.launcher import (
            assemble_launcher,
        )
        from multiprocess_prototype.backend.state.bootstrap import build_initial_state
        from multiprocess_prototype.backend.state.manager_setup import build_throttle_rules

        from .assembly import BlueprintAssembler, BlueprintInvalid
        from .assembly.assembler import topology_structure
        from .assembly.normalize import normalize_blueprint

        sys_config = self._sys_config

        # Автообнаружение плагинов: пути из sys_config.discovery.plugin_paths
        plugin_paths = [
            str(PROJECT_ROOT / p) if not Path(p).is_absolute() else p
            for p in (sys_config.discovery.plugin_paths if sys_config.discovery.auto_discover else [])
        ]
        # A6 (Ф5.11): единый framework-helper discover() вместо прямого вызова
        # PluginRegistry.discover в двух местах (здесь + orchestrator switch-путь).
        from multiprocess_framework.modules.app_module import discover as app_discover

        discovered = app_discover(plugin_paths=plugin_paths, service_paths=[]).plugins_discovered

        # Нормализация: per-category defaults из SystemConfig → plugin-конфиги.
        # normalize_blueprint используется НАПРЯМУЮ (не build_proc_dicts), чтобы
        # не нормализовать дважды — initial_state нужен нормализованный bp_dict.
        bp_dict = normalize_blueprint(self._blueprint, sys_config)

        initial_state = build_initial_state(bp_dict, sys_config.model_dump())
        # PC 2.1: правила центрального троттла — из telemetry.throttle конфига
        # (fallback на хардкод-дефолты внутри build_throttle_rules, если пусто).
        throttle_rules = build_throttle_rules(sys_config)

        log_dir = resolve_log_dir_root(sys_config.system.log_dir)

        # Зафиксировать log_dir в env: дочерние процессы наследуют его (spawn), и при
        # ГОРЯЧЕЙ замене рецепта процессы, у которых cfg.log_dir пуст, резолвят его
        # через INSPECTOR_LOG_DIR (process_launch_config._resolve_log_dir) → пишут
        # в ту же папку, а не в ./logs (fallback). Обратного влияния на build() нет:
        # env-переопределение снято при импорте (см. _ENV_LOG_DIR_OVERRIDE).
        # Каталог задан явно (system.log_dir: yaml или харнесс), а env оператора при
        # импорте не было — ПРИСВОИТЬ: PM и лаунчер читают env, и setdefault оставлял
        # бы каталог первого build() процесса. Env оператора есть — он хозяин, setdefault.
        resolved_log_dir = str(Path(log_dir).resolve())
        if _ENV_LOG_DIR_OVERRIDE is None and sys_config.system.log_dir:
            os.environ["INSPECTOR_LOG_DIR"] = resolved_log_dir
        else:
            os.environ.setdefault("INSPECTOR_LOG_DIR", resolved_log_dir)

        # Слой L1 — секция observability из system.yaml, СЫРАЯ. Раскладку делает
        # assembler per-process, поверх слоя L2 рецепта (Task 5.12).
        #
        # `exclude_unset=True` — не оптимизация, а условие существования слоёв:
        # полный model_dump() материализует ВСЕ дефолты схемы, и L1 начинает
        # владеть каждым ключом наблюдаемости. Тогда «в рецепте нет — подтянется
        # дефолтный» превращается в «дефолт фреймворка недостижим», а provenance
        # никогда не отвечает `framework`. Слой обязан уметь молчать.
        obs_section = sys_config.observability.model_dump(exclude_unset=True)

        # Задача 1.5c (design.md Д7): секция журнала разрешается ОДИН раз на систему — L1 ⊕
        # documents рецепта (короткая форма и `defaults`). Тот же `resolved` получает каждый процесс
        # и PM, а `documents` вынимается из КОПИИ секции рецепта: иначе слой процесса L2
        # (`processes.cam….retention_sec: 7`) побеждал бы L1 у одного процесса, и срок уборки зависел
        # бы от того, чья уборка прошла последней. Политику build() не публикует и файлов не
        # трогает — это делает фабрика launcher'а в main.py, до старта процессов.
        from .orchestrator_hooks import observability_with_journal, resolve_recipe_journal

        journal_documents, recipe_observability, dropped = resolve_recipe_journal(
            obs_section.get("documents"), bp_dict.get("observability")
        )
        for name in dropped:
            print(
                f"[launch] журнал: observability.processes.{name}.documents рецепта отброшен — "
                "секция журнала одна на систему (defaults или короткая форма)",
                file=sys.stderr,
            )
        obs_section = observability_with_journal(obs_section, journal_documents)
        if "observability" in bp_dict:
            bp_dict = {**bp_dict, "observability": recipe_observability}

        # PC 1.3: глобальный дефолт telemetry.publish → assembler (per-process
        # override живёт в самом blueprint, assembler читает его сам). None, если
        # секция в system.yaml не задана — backward-compat: assembler НЕ кладёт
        # ключ 'telemetry' ни в один proc_dict (см. TelemetrySection в schemas.py).
        telemetry_publish = sys_config.telemetry.publish
        telemetry_dict = telemetry_publish.model_dump() if telemetry_publish is not None else None

        # BlueprintAssembler: stateless сборщик — та же цепочка, что была инлайн
        # (validate → check → build_configs → log_dir → process → merge_managers →
        # merge_with_defaults).  Невалидный blueprint → BlueprintInvalid (не sys.exit).
        #
        # ФР-3: спутник рецепта (machine-owned слой L2) в СЕКЦИЮ здесь НЕ мержится.
        # Секция становится базой слоя у каждого процесса (`observability_override`)
        # и живёт в его конфиге; спутник кладёт поверх `compose_over_base` — уже на
        # процессе и последним. Домержи мы его сюда (так было до ФР-3), снятый из
        # спутника ключ остался бы в базе навсегда, тогда как generic-дорога
        # (`app_module.SystemBuilder`, она спутника не мержит) честно возвращала бы
        # значение рецепта. Один дефект — две разные системы.
        #
        # Читаем спутник всё же здесь, и только ради ОТКАЗА: на boot битый файл
        # обязан уронить старт, а не стартовать без сохранённых настроек. Каждый
        # процесс дальше глотает эту ошибку в лог (падать на старте из-за спутника
        # ему нельзя), поэтому громким отказ остаётся ровно в одной точке — этой.
        recipe_path = str(self._topology_path) if self._topology_path else ""
        if recipe_path:
            from multiprocess_framework.modules.process_module.configs.observability_companion import (
                load_companion,
            )

            load_companion(recipe_path)

        assembler = BlueprintAssembler(
            observability_section=obs_section,
            log_dir=log_dir,
            telemetry_dict=telemetry_dict,
            recipe_path=recipe_path,
            app_config_path=str(self._system_path) if self._system_path else "",
        )
        try:
            proc_dicts = assembler.assemble(bp_dict)
        except BlueprintInvalid as exc:
            # Сохранить ТОЧНО прежний UX: печать ошибок → sys.exit(1).
            print("[launch] ОШИБКИ валидации topology:", file=sys.stderr)
            for err in exc.errors:
                print(f"  ✗ {err}", file=sys.stderr)
            sys.exit(1)

        self._print_banner(n_processes=len(proc_dicts), n_plugins=discovered, log_dir=log_dir)

        # Universal-шов вынесен во framework (E3/Task 5.2): конструктор
        # SystemLauncher + add_process-цикл. Прототип-специфика — orchestrator_class_path
        # (DI-параметр, а не хардкод во framework) и содержимое orchestrator_config.
        launcher = assemble_launcher(
            proc_dicts,
            orchestrator_class_path=_ORCHESTRATOR_CLASS_PATH,
            orchestrator_config={
                "initial_state": initial_state,
                "state_throttle_rules": throttle_rules,
                "backend_ctl": sys_config.backend_ctl.model_dump(),
                # Task 1.4m: манифест pre_stop (читает PM, parse_pre_stop); ключ есть всегда,
                # глубокая копия — Dict at Boundary, вложенный args не общий с sys_config.
                "pre_stop": copy.deepcopy(sys_config.shutdown.pre_stop),
                # Task 2.1: гейт запуска линии (system.yaml: run_gate). PM читает ключ один раз
                # в _create_components(); плоский ключ orchestrator_config склеивается в конфиг PM как есть.
                "run_gate": sys_config.run_gate,
                # Task 2.7: остальные ключи RunConfig — только заданные в system.yaml (exclude_unset);
                # незаданный в PM не идёт, PM берёт умолчание RunConfig.
                **sys_config.model_dump(include=set(RUN_CONFIG_KEYS) - {"run_gate"}, exclude_unset=True),
                # Task 5.13: слои наблюдаемости оркестратора — общий шов с generic-дорогой.
                # Здесь L1 (сырая секция system.yaml), адрес L1 для provenance, адрес L2
                # (рецепт + спутник рядом, нужен watcher'у и observability.persist) и
                # ДОЛЬКА рецепта, названная именем оркестратора. Последней до 5.13 не было
                # вовсе: PM получал адрес слоя без содержимого. Раскладка живёт одной
                # функцией на обе дороги — третья копия разошлась бы с первыми двумя.
                **orchestrator_observability_config(
                    app_section=obs_section,
                    recipe_section=bp_dict.get("observability"),
                    app_config_path=str(self._system_path) if self._system_path else "",
                    recipe_path=recipe_path,
                ),
                # Манифест — существующая истина «какой рецепт активен» (его пишет
                # GUI при активации). Нужен для ретаргета L2-watcher после switch,
                # когда инициатор не передал путь явно.
                "manifest_path": str(self._manifest_path) if self._manifest_path else "",
                # Дебаунс hot-swap: коалесинг повторных/наложенных кликов 3 точек входа
                # (Recipes «Загрузить», Pipeline «Запустить»/«Перезапустить») → не «тасуем»
                # процессы. Меряется от завершения предыдущей замены. 0 = выключено (тесты).
                "replace_debounce_s": 1.0,
                # SystemConfig dict для configure_topology_engine (Dict at Boundary —
                # пиклится через spawn). Планировщик использует его для нормализации
                # blueprint (per-category defaults) + observability overlay + log_dir.
                # Дамп — ТОЛЬКО через шов: полный model_dump() материализует слой L1
                # на той стороне и рецепт перестаёт что-либо переопределять (S-24).
                "sys_config": sys_config_for_orchestrator(sys_config),
                "base_topologies": list(self._base_topologies),
                "applied_topology_structure": topology_structure(bp_dict),
                "device_change": sys_config.device_change.model_dump(),
                # Тот же патч презентации, что лёг на boot-топологию (или None).
                # Горячая замена собирает топологию с нуля из рецепта, а рецепт
                # объявляет `gui` в дренирующем воплощении — без патча switch
                # раздал бы пересобранному процессу headless-класс.
                "presentation_overlay": self._presentation_overlay,
            },
            stop_timeout=sys_config.system.stop_timeout,
        )
        # Задача 1.5c: разрешённая секция журнала (без секции — `{}`) для фабрики launcher'а —
        # она публикует политику срока до `launcher.run()` (`main._prototype_launcher_factory`).
        launcher.journal_documents = journal_documents
        return launcher

    def _print_banner(self, *, n_processes: int, n_plugins: Any, log_dir: str) -> None:
        """Единый startup-баннер: какие файлы реально подхвачены."""
        bar = "=" * 54
        lines = [bar, " Inspector Bottles", bar]
        if self._manifest_path is not None:
            lines.append(f" manifest : {self._manifest_path}")
        if self._system_path is not None:
            lines.append(f" system   : {self._system_path.name}")
        lines.append(f" pipeline : {self._topology_path.name}")
        if self._theme is not None:
            lines.append(f" theme    : {self._theme}")
        lines.append(f" plugins  : {n_plugins}")
        lines.append(f" log_dir  : {Path(log_dir).resolve()}")
        lines.append(f" processes: {n_processes}")
        lines.append(bar)
        print("\n".join(lines))
