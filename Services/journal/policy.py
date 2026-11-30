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
from .interfaces import DELIVERY_QUEUED, RESERVED_PREFIX, JournalPassport, describe_failure
from .wiring import _build_storage, _clean_journals, _from_old_form, config_revision

_log = FallbackLogger(__name__)

# Фабрика стока журнала: только её секцию разрешение переводит, а публикация читает.
SINK_FACTORY = "Services.journal.wiring:make_journal_sink"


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
    """
    base = _section(l1, "L1")
    over = _section(recipe_l2, "recipe")
    factory = over["factory"] if "factory" in over else base.get("factory")
    if factory == SINK_FACTORY:
        app = base.get("config")
        if isinstance(app, dict):
            base["config"] = app = _translated(app)
        recipe = over.get("config")
        if isinstance(recipe, dict):
            over["config"] = _recipe_layer(recipe, app if isinstance(app, dict) else {})
    return _merge(base, over)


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
    if not isinstance(out, dict) or out.get("factory") != SINK_FACTORY or not isinstance(out.get("config"), dict):
        return out
    config = _from_old_form(out["config"])
    if config is out["config"]:
        config = copy.deepcopy(config)
    out["config"] = config
    before: dict[str, dict] = {}
    if (
        isinstance(previous, dict)
        and previous.get("factory") == SINK_FACTORY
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
        if not isinstance(resolved, dict) or resolved.get("factory") != SINK_FACTORY:
            return {"published": [], "failed": {}, "bad_routes": []}
        raw_config = resolved.get("config")
        if not isinstance(raw_config, dict):
            _log.warning("политика срока: config секции не dict (%s) — не публикуется", type(raw_config).__name__)
            return {"published": [], "failed": {}, "bad_routes": []}
        rev = config_revision(raw_config)  # по переданному dict, как config_rev стока (поправка 51)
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
    default = JournalPassport.model_fields[key].default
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
