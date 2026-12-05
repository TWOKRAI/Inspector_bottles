"""Одно разрешение срока на систему (design.md Д7; задача 1.5, contract-v1 «Дополнения поправки 65»).

- ``resolve_journal_config(l1, recipe_l2)`` — чистое слияние секции ``observability.documents`` слоя
  приложения (L1, ``system.yaml``) и рецепта (L2). Результат одинаков для каждого процесса.
- ``publish_policy(resolved)`` — политика срока и потолка в каждое общее хранилище (``set_policy``).
  Её зовёт запускатель до старта процессов и смена топологии; уборка любого процесса берёт срок
  из ``policy()`` хранилища, а не из своего конфига (``Journal.purge_expired``).

Статического импорта ``Services.documents`` здесь нет: хранилища открываются строкой фабрики.
"""

from __future__ import annotations

import copy
import math
from typing import Any

from multiprocess_framework.modules._fallback import FallbackLogger

from .command_events import build_routes
from .interfaces import (
    DELIVERY_QUEUED,
    FLOOR_FIELDS,
    NEVER_COLLAPSED,
    RESERVED_PREFIX,
    JournalPassport,
    describe_failure,
    limit_rank,
)
from .wiring import _build_storage, _clean_journals, _from_old_form, _resolve_layers, config_revision

_log = FallbackLogger(__name__)

# Фабрика стока журнала: только её секцию разрешение переводит, а публикация читает.
SINK_FACTORY = "Services.journal.wiring:make_journal_sink"


def is_journal_factory(path: Any) -> bool:
    """Строка фабрики называет фабрику стока журнала (1.5m-fix, п.8); не бросает.

    ``True`` — путь равен ``SINK_FACTORY`` или фабрика по этому пути несёт тот самый ``_resolve_layers``
    (другое имя того же объекта, обёртка через ``functools.wraps``). Не строка → ``False``; любое
    ``Exception`` импорта → ``False``. Обёртка, не передавшая атрибут, журналом не считается.
    """
    if not isinstance(path, str):
        return False
    if path == SINK_FACTORY:
        return True
    try:
        from multiprocess_framework.modules.process_module.managers.observability_wiring import resolve_factory

        return getattr(resolve_factory(path), "resolve_layers", None) is _resolve_layers
    except Exception:  # noqa: BLE001 — путь не импортируется: это не фабрика журнала
        return False


# Ключи «только L1» (1.5a, ``contract/protection.md``, «Только слой приложения (L1)»): из рецепта — строка
# ``""/<ключ>/invalid``, значение — L1.
_L1_ONLY = (
    "allow_protected_lowering",
    "protected_floor",
    "commands_floor",
    "clock_gap_max_sec",
    "ts_past_max_sec",
    "ts_future_max_sec",
    "undeclared",
    "author_verifier",
    "l1_fallback",
)
# Ключи, которые кладёт само разрешение: из входов (L1 и рецепта) они не берутся.
_DERIVED = ("protected_floor", "commands_floor", "rejected_overrides", "l1_fallback")


# -- разрешение -------------------------------------------------------------


def resolve_journal_config(l1: dict | None, recipe_l2: dict | None) -> dict:
    """Секция ``documents`` = L1 ⊕ рецепт; чистая функция, входы не меняются.

    Pre: ``l1`` и ``recipe_l2`` — секция ``{factory, config}`` целиком или ``None`` (пустая секция).
    Post: словари слиты рекурсивно (в том числе ``config.commands.routes``), прочее заменено значением
        ``recipe_l2``. Фабрика результата — ``recipe_l2.factory``, иначе ``l1.factory``; только когда она
        ``SINK_FACTORY``, старая форма ``config`` каждого слоя переводится (``_from_old_form``) ДО
        слияния, ``purge_interval_sec`` после перевода сохраняется. Рецепт старой формы поверх
        непустого L1 меняет только названное в нём (поправка 71, ``_recipe_layer``). ``(None, None)`` → ``{}``.
        Результат не делит объектов со входами. Файлов не открывает.

        Защита (1.5a, ``contract/protection.md``) — после перевода старой формы, по слою рецепта: ключи «только
        L1» и ``config`` не-dict при dict в L1 — всегда; при защищённом журнале в L1 — структура секции, поля
        пола, ``storages.<s>``, ``default_storage``, путь ``commands``. Отвергнутое остаётся из L1, по строке
        ``{journal, field, layer: "recipe", kind}`` в ``config.rejected_overrides`` (нет отказов — нет ключа).
        ``config`` += ``protected_floor``, ``commands_floor`` (только непустые), ``l1_fallback`` (конфиг одного L1;
        только при ``recipe_l2 is not None``). Строк лога об отказах здесь нет: их пишет ``publish_policy``.
    """
    base = _section(l1, "L1")
    over = _section(recipe_l2, "recipe")
    rows: list[dict] = []
    l1_sink = is_journal_factory(base.get("factory")) and isinstance(base.get("config"), dict)
    app_view = _translated(base["config"]) if l1_sink else {}
    protected = _protected_names(app_view)
    if protected:
        if recipe_l2 is not None and not isinstance(recipe_l2, dict):
            rows.append(_row("", "documents"))
        if "factory" in over and over["factory"] != base.get("factory"):
            rows.append(_row("", "factory"))
            del over["factory"]
    factory = over["factory"] if "factory" in over else base.get("factory")
    if not is_journal_factory(factory):
        return _merge(base, over)
    app = base.get("config")
    if isinstance(app, dict):
        translated = _str_names(_translated(app))
        base["config"] = app = {key: value for key, value in translated.items() if key not in _DERIVED}
        if "config" in over and not isinstance(over["config"], dict):
            rows.append(_row("", "config"))  # config слоя выше не dict: конфиг L1 (решение А)
            del over["config"]
    recipe = over.get("config")
    layer: dict = {}
    if isinstance(recipe, dict):
        layer = _str_names(_recipe_layer(_str_names(recipe), app if isinstance(app, dict) else {}))
        over["config"] = layer
    merged = _merge(base, over)
    config = merged.get("config")
    if not isinstance(app, dict) or not isinstance(config, dict):
        return merged
    config.pop("rejected_overrides", None)  # строки отказа кладёт только разрешение
    floor = {name: _floor_of(app, name) for name in sorted(protected)}
    _guard_l1_only(app, layer, config, rows)
    if protected:
        _guard_protected(app, layer, config, floor, rows)
        routes = app.get("commands", {}).get("routes") if isinstance(app.get("commands"), dict) else None
        if isinstance(routes, dict) and routes:
            config["commands_floor"] = copy.deepcopy(routes)
        config["protected_floor"] = floor
    if rows:
        config["rejected_overrides"] = rows
    if recipe_l2 is not None:
        alone = resolve_journal_config(l1, None)
        if is_journal_factory(alone.get("factory")) and isinstance(alone.get("config"), dict):
            config["l1_fallback"] = alone["config"]
    return merged


# -- защита (1.5a) ----------------------------------------------------------


# Ключи, имена в которых сток приводит к ``str`` (``_clean_journals``, ``specs``); ``retention_sec`` — старая форма.
_NAMED_KEYS = ("journals", "storages", "retention_sec")


def _str_names(config: dict) -> dict:
    """Имена журналов и хранилищ — ``str`` в одном месте, до всех сверок (1.5a, ревью 1).

    Правило то же, что у стока: имя — ``str(ключ)``; совпали после приведения (``123`` и ``"123"``) — берётся
    последний по порядку ``dict``. Иначе пол (имена ``str``) и слой с ключом ``int`` не сошлись бы, и сверка
    пропустила бы защищённый журнал. Вход не меняется: копия верхнего уровня и приведённых ``dict``.
    """
    out = dict(config)
    for key in _NAMED_KEYS:
        value = out.get(key)
        if isinstance(value, dict) and not all(isinstance(name, str) for name in value):
            out[key] = {name if isinstance(name, str) else str(name): item for name, item in value.items()}
    return out


def _row(journal: str, field: str, kind: str = "invalid") -> dict:
    return {"journal": journal, "field": field, "layer": "recipe", "kind": kind}


def _restore(target: dict, source: dict, key: Any) -> None:
    """Значение ``key`` — из L1; в L1 его нет — нет и в ``target``.

    Без копии: ``source`` — своя глубокая копия L1 (``_section``), а отвергнутое значение в результате больше нигде
    не стоит — общих объектов внутри результата не появляется.
    """
    if key in source:
        target[key] = source[key]
    else:
        target.pop(key, None)


def _protected_names(app: dict) -> set[str]:
    """Защищённые журналы L1: ``protected`` после разбора по полю, как его примет сток."""
    return {name for name, raw in _declared(app.get("journals")).items() if _field(raw, "protected") is True}


def _storage_of(app: dict, name: Any, storages: Any) -> str:
    """Разрешённое имя хранилища: пусто или нет в ``storages`` — ``default_storage`` L1 (как ``Journal._resolve``)."""
    default = app.get("default_storage")
    default = default if isinstance(default, str) else ""
    name = name or default
    return name if isinstance(storages, dict) and name in storages else default


def _floor_of(app: dict, name: str) -> dict:
    """Пол защищённого журнала: значения L1, как их примет сток (раздел «Пол»)."""
    raw = _declared(app.get("journals"))[name]
    limits = _limits(raw)
    return {
        "retention_sec": limits["retention_sec"],
        "cap_rows": limits["cap_rows"],
        "storage": _storage_of(app, _field(raw, "storage"), app.get("storages")),
        "delivery": _field(raw, "delivery"),
        "queue": _field(raw, "queue"),
        "retry": _field(raw, "retry"),
        "enabled": True,
        "collapse_events": [e for e in _field(raw, "collapse_events") if e not in NEVER_COLLAPSED],
        "collapse_sec": _field(raw, "collapse_sec"),
        "exclude_ops": _field(raw, "exclude_ops"),  # разбор pydantic даёт новый список: с паспортом не общий
    }


def _guard_l1_only(app: dict, layer: dict, config: dict, rows: list[dict]) -> None:
    """Девять ключей «только L1»: из рецепта — строка, значение L1 (нет в L1 — нет в результате)."""
    for key in _L1_ONLY:
        if key in layer:
            rows.append(_row("", key))
            _restore(config, app, key)  # производные ключи в app уже сняты: кладёт их само разрешение


def _guard_protected(app: dict, layer: dict, config: dict, floor: dict[str, dict], rows: list[dict]) -> None:
    """Защищённые журналы L1: структура, поля пола, хранилища, путь ``commands`` (разделы «Пол», «Структура»)."""
    app_journals = app.get("journals") if isinstance(app.get("journals"), dict) else {}
    if "journals" in layer and not isinstance(layer["journals"], dict):
        rows.append(_row("", "journals"))
        _restore(config, app, "journals")
    given = layer.get("journals") if isinstance(layer.get("journals"), dict) else {}
    merged = config.get("journals")
    allow = app.get("allow_protected_lowering") is True
    for name in sorted(floor):
        if name not in given or name not in app_journals or not isinstance(merged, dict):
            continue
        if not isinstance(given[name], dict) or not isinstance(merged.get(name), dict):
            rows.append(_row(name, ""))
            _restore(merged, app_journals, name)
            continue
        for key in (*FLOOR_FIELDS, "protected"):
            if key not in given[name]:
                continue
            kind = _refusal(key, given[name][key], floor[name], allow, app, config.get("storages"))
            if kind is not None:
                rows.append(_row(name, key, kind))
                _restore(merged[name], app_journals[name], key)
    over_storages = layer.get("storages")
    storages = config.get("storages")
    app_storages = app.get("storages") if isinstance(app.get("storages"), dict) else {}
    if isinstance(over_storages, dict) and isinstance(storages, dict):  # не-dict storages — откат сборки
        for name in sorted({entry["storage"] for entry in floor.values()}):
            if name in over_storages and storages.get(name) != app_storages.get(name):
                rows.append(_row("", f"storages.{name}"))
                _restore(storages, app_storages, name)
    if "default_storage" in layer and config.get("default_storage") != app.get("default_storage"):
        rows.append(_row("", "default_storage"))
        _restore(config, app, "default_storage")
    if "commands" in layer:
        _guard_commands(app, layer["commands"], config, set(floor), rows)


def _refusal(key: str, value: Any, floor: dict, allow: bool, app: dict, storages: Any) -> str | None:
    """Вид отказа поля паспорта защищённого журнала из рецепта или ``None`` (поле принято)."""
    if key in ("protected", "enabled"):
        if not isinstance(value, bool):
            return "invalid"
        if value:
            return None
        return "unprotect" if key == "protected" else "disable"
    try:
        parsed = getattr(JournalPassport.model_validate({key: value}), key)
    except Exception:  # noqa: BLE001 — негодное значение: вид invalid, значение в строку не идёт
        return "invalid"
    if key in ("retention_sec", "cap_rows"):
        return "lower" if not allow and limit_rank(parsed) < limit_rank(floor[key]) else None
    if key == "storage":
        return None if _storage_of(app, parsed, storages) == floor["storage"] else "invalid"
    if key == "collapse_events":
        parsed = [event for event in parsed if event not in NEVER_COLLAPSED]
    return None if parsed == floor[key] else "invalid"


def _command_target(value: Any) -> str:
    """Цель ``default`` / ``unknown``, как её разбирает ``build_routes``: строка, прочее — ``""``."""
    return value if isinstance(value, str) else ""


def _route_target(routes: Any, command: str) -> str | None:
    """Цель ``routes.<c>``: строка — она, ``False`` — ``""``, нет ключа или брак — цели нет."""
    if not isinstance(routes, dict) or command not in routes:
        return None
    value = routes[command]
    if value is False:
        return ""
    return value if isinstance(value, str) else None


def _guard_commands(app: dict, over: Any, config: dict, protected: set[str], rows: list[dict]) -> None:
    """Путь ``commands``: слой выше L1 не уводит цель из защищённого журнала и не делает его новой целью."""
    app_commands = app.get("commands") if isinstance(app.get("commands"), dict) else {}
    if not isinstance(over, dict) or not isinstance(config.get("commands"), dict):
        rows.append(_row("", "commands"))
        _restore(config, app, "commands")
        return
    commands = config["commands"]

    def check(field: str, before: str | None, after: str | None, restore: Any) -> None:
        if before == after:
            return
        if isinstance(before, str) and before in protected:
            rows.append(_row(before, field, "disable"))
        elif isinstance(after, str) and after in protected:
            rows.append(_row(after, field, "invalid"))  # новая защищённая цель (решение Б)
        else:
            return
        restore()

    if "routes" in over and not isinstance(over["routes"], dict):
        rows.append(_row("", "commands.routes"))
        _restore(commands, app_commands, "routes")
    check(
        "commands.default",
        _command_target(app_commands.get("default")),
        _command_target(commands.get("default")),
        lambda: _restore(commands, app_commands, "default"),
    )
    check(  # unknown — после default: его цель без своего значения — default
        "commands.unknown",
        _command_target(app_commands.get("unknown")) or _command_target(app_commands.get("default")),
        _command_target(commands.get("unknown")) or _command_target(commands.get("default")),
        lambda: _restore(commands, app_commands, "unknown"),
    )
    over_routes = over.get("routes")
    routes = commands.get("routes")
    if not isinstance(over_routes, dict) or not isinstance(routes, dict):
        return
    app_routes = app_commands.get("routes") if isinstance(app_commands.get("routes"), dict) else {}
    for command in list(over_routes):
        if not (isinstance(command, str) and command):
            continue  # брак ключа: build_routes его выбросит, цели нет
        check(
            f"commands.routes.{command}",
            _route_target(app_routes, command),
            _route_target(routes, command),
            lambda command=command: _restore(routes, app_routes, command),
        )


def _recipe_layer(recipe: dict, app: dict) -> dict:
    """Слой рецепта к слиянию; старая форма поверх непустого L1 меняет только названное (поправка 71).

    ``retention_sec.<имя>`` журнала из L1 → только ``journals.<имя>.retention_sec`` (хранилище и доставка
    L1 остаются); имени нет в L1 → паспорт перевода (``main``, ``sync``). Ключи SQL → только
    ``storages.main.config.<ключ>`` (фабрика L1 прежняя); ``main`` нет в L1 → хранилище перевода целиком.
    ``default_storage`` не задаётся, пока он есть в L1. Явный паспорт ``journals.<имя>`` журнала из L1
    сливается со сроком рецепта (свой ``retention_sec`` паспорта сильнее), дальше — обычное слияние с L1;
    имени нет в L1 — явный паспорт заменяет порождённый (поправка 72). «Слой приложения пуст» — после
    перевода в нём нет ``storages``: тогда рецепт переводится целиком, как у слоя приложения.
    """
    app_storages = app.get("storages")
    if not (isinstance(app_storages, dict) and app_storages):  # «слой приложения пуст» (поправка 72)
        return _translated(recipe)
    stripped = {key: value for key, value in recipe.items() if key != "journals"}
    translated = _translated(stripped)  # без явных journals: в нём только паспорта из retention_sec
    if translated is stripped:
        return recipe  # не старая форма: слой как есть
    over = {key: value for key, value in translated.items() if key not in ("default_storage", "storages", "journals")}
    if "default_storage" not in app:
        over["default_storage"] = translated["default_storage"]
    main = translated["storages"]["main"]
    if main["config"]:  # ключи SQL названы в рецепте
        over["storages"] = {"main": {"config": main["config"]} if isinstance(app_storages.get("main"), dict) else main}
    app_journals = app.get("journals") if isinstance(app.get("journals"), dict) else {}
    journals: dict[Any, Any] = {
        name: {"retention_sec": passport["retention_sec"]} if name in app_journals else passport  # срок, и только он
        for name, passport in translated["journals"].items()
    }
    explicit = recipe.get("journals")
    if isinstance(explicit, dict):
        for name, given in explicit.items():
            if name in app_journals and name in journals and isinstance(given, dict):
                journals[name] = {**journals[name], **given}  # срок рецепта остаётся, если паспорт его не задал
            else:
                journals[name] = given
    elif explicit is not None:
        _log.warning("рецепт: 'journals' не dict (%s) — только журналы retention_sec", type(explicit).__name__)
    if journals:
        over["journals"] = journals
    return over


def _section(raw: Any, layer: str) -> dict:
    """Глубокая копия секции слоя; ``None`` — пустая секция, не-dict — пустая и строка лога."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        _log.warning("секция documents слоя %s не dict (%s) — пустая", layer, type(raw).__name__)  # без значения
        return {}
    return copy.deepcopy(raw)


def _translated(config: dict) -> dict:
    """Старая форма → форма Д6; ``purge_interval_sec`` (его ``_from_old_form`` выбрасывает) остаётся."""
    converted = _from_old_form(config)
    if converted is not config and "purge_interval_sec" in config:
        converted["purge_interval_sec"] = config["purge_interval_sec"]
    return converted


def _merge(base: dict, over: dict) -> dict:
    """Рекурсивное слияние: dict с dict — по ключам, прочее — значение ``over``."""
    out = dict(base)
    for key, value in over.items():
        current = out.get(key)
        out[key] = _merge(current, value) if isinstance(value, dict) and isinstance(current, dict) else value
    return out


# -- переходная политика ----------------------------------------------------


def widen_policy(previous: dict | None, new: dict) -> dict:
    """Переходный конфиг на время смены топологии: ``new``, где срок и потолок не уже ``previous`` (поправка 80).

    Pre: ``previous`` — последний применённый ``resolved`` или ``None`` (прежней нет); ``new`` — ``resolved``
        нового рецепта. Входы не меняются.
    Post: фабрика ``new`` не ``SINK_FACTORY`` или ``config`` не ``dict`` → глубокая копия ``new``. Иначе копия ``new``
        с ``config`` в форме Д6, где у каждого журнала ``retention_sec`` и ``cap_rows`` (разобранные, как в
        ``publish_policy``) решены по отдельности: новое ``None`` → ``None``; прежнего журнала нет или прежнее
        ``None`` → ``None``; прежнее больше нового → прежнее; иначе новое. ``None`` — самое широкое, ``0`` —
        самое узкое. Прежняя не своей фабрики или без ``config`` — журналов в ней нет. Файлов не открывает.
    """
    out = copy.deepcopy(new)
    if (
        not isinstance(out, dict)
        or not is_journal_factory(out.get("factory"))
        or not isinstance(out.get("config"), dict)
    ):
        return out
    config = _from_old_form(out["config"])
    if config is out["config"]:
        config = copy.deepcopy(config)
    out["config"] = config
    before: dict[str, dict] = {}
    if (
        isinstance(previous, dict)
        and is_journal_factory(previous.get("factory"))
        and isinstance(previous.get("config"), dict)
    ):
        before = {
            name: _limits(raw) for name, raw in _declared(_from_old_form(previous["config"]).get("journals")).items()
        }
    journals = config.get("journals")
    if not isinstance(journals, dict):
        return out
    for name, raw in journals.items():
        if not isinstance(raw, dict):
            continue
        limits = _limits(raw)
        old = before.get(name if isinstance(name, str) else str(name))
        for key in ("retention_sec", "cap_rows"):
            raw[key] = _wider(old.get(key) if old is not None else None, limits[key], known=old is not None)
    return out


def _wider(old: Any, new: Any, *, known: bool) -> Any:
    """Из двух значений срока или потолка — более широкое; ``None`` шире любого числа."""
    if new is None or not known or old is None:
        return None
    return old if old > new else new


# -- публикация -------------------------------------------------------------


def publish_policy(resolved: dict) -> dict:
    """Опубликовать срок и потолок всех журналов ``resolved`` в каждое общее хранилище; не бросает.

    Pre: ``resolved`` — результат ``resolve_journal_config`` (секция ``{factory, config}``).
    Post: ``{"published": [имя], "failed": {имя: "<причина> <код>"}, "bad_routes": [str]}``.
        Фабрика секции не ``SINK_FACTORY`` → всё пусто, файлы не трогаются. Иначе каждое хранилище
        ``storages`` открывается своей фабрикой (миграция файла 1.4 — здесь), общее с уборкой получает
        ``set_policy({"rev", "journals": {имя: {retention_sec, cap_rows}}})`` со ВСЕМИ журналами и
        закрывается. ``rev = config_revision(resolved["config"])``. Хранилище в памяти и с
        ``retention=False`` не входит ни в ``published``, ни в ``failed``. Отказ одного хранилища не
        мешает другим; строка лога — имя и класс, без путей, url и значений. ``published`` по алфавиту;
        ``bad_routes`` — отсортированные имена целей ``commands`` без повторов, не объявленные или не
        ``queued``. Записей журнала ``_policy`` нет (поправка 13).
    """
    published: list[str] = []
    failed: dict[str, str] = {}
    bad_routes: list[str] = []
    try:
        if not isinstance(resolved, dict) or not is_journal_factory(resolved.get("factory")):
            return {"published": [], "failed": {}, "bad_routes": []}
        raw_config = resolved.get("config")
        if not isinstance(raw_config, dict):
            _log.warning("политика срока: config секции не dict (%s) — не публикуется", type(raw_config).__name__)
            return {"published": [], "failed": {}, "bad_routes": []}
        rev = config_revision(raw_config)  # по переданному dict, как config_rev стока (поправка 51)
        _warn_rejected(raw_config.get("rejected_overrides"))
        config = _from_old_form(raw_config)
        journals = _declared(config.get("journals"))
        bad_routes = _bad_routes(config.get("commands"), journals)
        if bad_routes:
            _log.warning("политика срока: цели отказов не объявлены или не queued: %s", bad_routes)  # только имена
        policy = {"rev": rev, "journals": {name: _limits(raw) for name, raw in journals.items()}}
        storages = config.get("storages")
        if not isinstance(storages, dict):
            _log.warning("политика срока: storages не dict (%s) — публиковать некуда", type(storages).__name__)
            storages = {}
        for name, spec in storages.items():
            name = name if isinstance(name, str) else str(name)
            outcome = _publish_one(name, spec, policy)
            if outcome == _PUBLISHED:
                published.append(name)
            elif outcome != _SKIPPED:
                failed[name] = outcome
                _log.warning("политика срока: хранилище %r её не получило (%s)", name, outcome)
    except Exception as exc:  # noqa: BLE001 — публикация не бросает; трассировка могла бы нести значения
        _log.warning("публикация политики срока прервана (%s)", type(exc).__name__)
    return {"published": sorted(published), "failed": failed, "bad_routes": bad_routes}


def _warn_rejected(rows: Any) -> None:
    """Строка лога на каждый отказ разрешения (1.5a): слой, журнал, поле, вид — без значения."""
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        shown = [str.__str__(v)[:128] if isinstance(v, str) else type(v).__name__ for v in _row_parts(row)]
        _log.warning("политика срока: отказ слоя %s — журнал %r, поле %s, вид %s", *shown)


def _row_parts(row: dict) -> tuple:
    return row.get("layer"), row.get("journal"), row.get("field"), row.get("kind")


_PUBLISHED = "\x00published"
_SKIPPED = "\x00skipped"


def _publish_one(name: str, spec: Any, policy: dict) -> str:
    """Открыть, отдать политику, закрыть. Исход — ``_PUBLISHED``, ``_SKIPPED`` или причина и код отказа."""
    try:
        storage = _build_storage(spec if isinstance(spec, dict) else {})
    except Exception as exc:  # noqa: BLE001 — сообщение может нести путь, url и пароль
        return " ".join(describe_failure(exc)).strip()
    try:
        caps = storage.capabilities()
        if not isinstance(caps, dict):
            raise TypeError("capabilities() не dict")
        if caps.get("shared") is not True or not caps.get("retention"):
            return _SKIPPED  # память убирается своим паспортом; retention=False не убирается вовсе
        storage.set_policy(copy.deepcopy(policy))
        return _PUBLISHED
    except Exception as exc:  # noqa: BLE001
        return " ".join(describe_failure(exc)).strip()
    finally:
        try:
            storage.close()
        except Exception as exc:  # noqa: BLE001 — политика уже записана или отказ уже учтён
            _log.warning("политика срока: хранилище %r не закрылось (%s)", name, type(exc).__name__)


def _declared(raw: Any) -> dict[str, dict]:
    """Журналы паспорта, как их примет сток: имена к ``str``, пустые и служебные (``_…``) — вон."""
    return {name: passport for name, passport in _clean_journals(raw).items() if not name.startswith(RESERVED_PREFIX)}


def _field(raw: dict, key: str) -> Any:
    """Поле паспорта после разбора по одному полю, как ``Journal._resolve``: негодное — умолчание.

    Строки лога нет: тот же паспорт разбирает каждый процесс на сборке и пишет её сам.
    """
    default = JournalPassport.model_fields[key].get_default(call_default_factory=True)  # списки — свежие
    if key not in raw:
        return default
    try:
        return getattr(JournalPassport.model_validate({key: raw[key]}), key)
    except Exception:  # noqa: BLE001 — значение в строку лога не идёт
        return default


def _limits(raw: dict) -> dict:
    retention = _field(raw, "retention_sec")
    # Не конечный срок (.inf, nan) — «без срока»: set_policy (allow_nan=False) отверг бы всю политику (поправка 72).
    finite = retention is not None and math.isfinite(retention)
    return {"retention_sec": float(retention) if finite else None, "cap_rows": _field(raw, "cap_rows")}


def _bad_routes(commands: Any, journals: dict[str, dict]) -> list[str]:
    """Цели ``commands.default``, ``unknown`` и ``routes``, не объявленные или не ``queued``; ``""`` — не цель."""
    if not isinstance(commands, dict):
        return []
    routes = build_routes(commands)
    targets = {routes.default, routes.unknown, *routes.routes.values()} - {""}
    bad = {t for t in targets if t not in journals or _field(journals[t], "delivery") != DELIVERY_QUEUED}
    return sorted(bad)
