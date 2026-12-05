"""Сшивка журнала: фабрика шва, доступ к журналу процесса, ``NullJournal`` (design.md Д5, Д6).

Строка фабрики шва ``observability.documents.factory``:
``Services.journal.wiring:make_journal_sink``.

Статического импорта ``Services.documents`` и ``Services.sql`` здесь нет: хранилища
разрешаются строкой фабрики (``resolve_factory`` фреймворка).
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections.abc import Callable
from typing import Any

from multiprocess_framework.modules._fallback import FallbackLogger

from .interfaces import (
    CLOCK_GAP_MAX_SEC,
    ERROR_NOT_WIRED,
    IAuthorVerifier,
    IJournal,
    IJournalStorage,
    JournalSinkConfig,
    describe_failure,
)
from .journal import Journal, _clear_current, _registered_current

# Вид наблюдаемости, а не голый logging: строки идут в лог процесса (как Services/documents/wiring.py).
_log = FallbackLogger(__name__)

DOCUMENT_SINK_ATTR = "document_sink"

# Строка, а не импорт: сшивка журнала не тянет Services.documents (поправка 35).
_SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
# Ключи старой формы, которые читает фабрика SQL-хранилища (поправка 48).
_SQL_KEYS = ("db_path", "url", "dialect", "busy_timeout_sec")
# Ключи старой формы, которые на верхний уровень новой не переносятся (поправка 61).
_OLD_ONLY_KEYS = (*_SQL_KEYS, "retention_sec", "purge_interval_sec")


def make_journal_sink(config: dict[str, Any]) -> Journal:
    """Фабрика шва: собрать журнал процесса из конфига формы Д6.

    Старая форма ``{db_path, retention_sec}`` переводится в форму Д6 (``_from_old_form``).
    Бросает ``ValueError`` только если ``storages`` пуст или ``default_storage`` не из
    него; исключение фабрики default-хранилища тоже выходит наружу (contract-v1.md).
    Прочие ключи конфига (``purge_interval_sec`` фреймворка) не мешают сборке.

    Откат к L1 (1.5a, ``contract/protection.md``): ключ ``l1_fallback`` (конфиг одного L1, кладёт
    ``resolve_journal_config``) снимается, журнал собирается из остального. Сборка бросила → открытые хранилища
    закрыты, журнал собирается из ``l1_fallback`` со строкой отказа ``""/build`` и одной строкой WARNING с именем
    класса; бросила и она — её исключение наружу. ``config_rev`` удачной сборки — ревизия переданного dict (вместе
    с ``l1_fallback``), журнала отката — ревизия ``l1_fallback``.
    """
    if isinstance(config, JournalSinkConfig):
        config = config.model_dump()
    if not isinstance(config, dict):
        raise ValueError(f"конфиг журнала не dict ({type(config).__name__})")
    config_rev = config_revision(config)  # по переданному dict, до перевода старой формы (поправка 51)
    if "l1_fallback" not in config:
        return _build_sink(config, config_rev)
    fallback = config["l1_fallback"]
    config = {key: value for key, value in config.items() if key != "l1_fallback"}
    if not isinstance(fallback, dict):
        _log.warning("конфиг журнала: 'l1_fallback' не dict (%s) — без отката", type(fallback).__name__)
        return _build_sink(config, config_rev)
    try:
        return _build_sink(config, config_rev)
    except Exception as exc:  # noqa: BLE001 — откат к L1; сообщение и значения в лог не идут
        failed = type(exc).__name__
    rows = fallback.get("rejected_overrides")
    rows = [*(rows if isinstance(rows, list) else []), dict(_ROLLBACK_ROW)]
    fallback = {key: value for key, value in fallback.items() if key != "l1_fallback"}
    try:
        journal = _build_sink({**fallback, "rejected_overrides": rows}, config_revision(fallback))
    except Exception as exc:
        _log.warning("журнал: сборка со слоем выше L1 не удалась (%s), из L1 тоже (%s)", failed, type(exc).__name__)
        raise
    _log.warning("журнал: сборка со слоем выше L1 не удалась (%s) — собран из L1", failed)
    return journal


# Строка отказа отката сборки к L1 (1.5a, решение А).
_ROLLBACK_ROW = {"journal": "", "field": "build", "layer": "recipe", "kind": "invalid"}


def _resolve_layers(app_section: dict | None, overlay_section: Any, overlay_name: str) -> dict:
    """Протокол ``resolve_layers`` фабрики приёмника (1.5m-fix, п.7): секция L1 плюс слои выше → секция сборки.

    Pre: ``app_section`` — секция ``documents`` слоя L1, как её отдал запускатель (обычно уже
        ``resolve_journal_config(L1, …)``); ``overlay_section`` — ``documents`` слоёв выше (L2, поверх L3);
        ``overlay_name`` — ``"recipe"``, ``"companion"`` или ``"runtime"``.
    Post: ``resolve_journal_config(app_section, overlay_section)``; строки отказа, уже лежащие в
        ``app_section["config"]["rejected_overrides"]``, идут первыми и сохраняются (повторное разрешение их
        снимает: ключ производный); новые получают ``layer = overlay_name`` и дописываются после них, полные
        дубли не повторяются. Нет строк — нет ключа. Входы не меняются, общих объектов с ними нет.
    """
    from .policy import resolve_journal_config  # policy импортирует wiring: импорт здесь, иначе цикл

    resolved = resolve_journal_config(app_section, overlay_section)
    config = resolved.get("config") if isinstance(resolved, dict) else None
    if not isinstance(config, dict):
        return resolved
    app_config = app_section.get("config") if isinstance(app_section, dict) else None
    kept = app_config.get("rejected_overrides") if isinstance(app_config, dict) else None
    rows = [dict(row) for row in kept if isinstance(row, dict)] if isinstance(kept, list) else []
    fresh = config.get("rejected_overrides")
    for row in fresh if isinstance(fresh, list) else ():
        if not isinstance(row, dict):
            continue
        named = {**row, "layer": overlay_name}
        if named not in rows:
            rows.append(named)
    if rows:
        config["rejected_overrides"] = rows
    else:
        config.pop("rejected_overrides", None)
    return resolved


# Политика слоёв журнала — атрибут фабрики шва: фреймворк спрашивает его у фабрики L1 (1.5m-fix, п.1).
make_journal_sink.resolve_layers = _resolve_layers  # type: ignore[attr-defined]


def _build_sink(config: dict[str, Any], config_rev: str) -> Journal:
    """Одна попытка сборки: хранилища, проверяющий, ``Journal``; бросила — открытые хранилища закрыты."""
    config = _from_old_form(config)
    storages_raw = config.get("storages")
    if not isinstance(storages_raw, dict) or not storages_raw:
        raise ValueError("конфиг журнала: 'storages' пуст")
    # Ключи имён, спецификаций и паспортов — к str: один кривой ключ не роняет плоскость.
    specs = {str(name): _str_keys(spec) if isinstance(spec, dict) else {} for name, spec in storages_raw.items()}
    default = config.get("default_storage")
    if not isinstance(default, str) or default not in specs:
        raise ValueError(f"конфиг журнала: default_storage={default!r} нет в storages {sorted(specs)}")

    journals = _clean_journals(config.get("journals"))
    verifier_raw = config.get("author_verifier")
    verifier_spec = _str_keys(verifier_raw) if isinstance(verifier_raw, dict) else {}
    node = config.get("node", "")
    if not isinstance(node, str):  # пустой `node:` в YAML — None: плоскость не падает (поправка 19)
        _log.warning("конфиг журнала: 'node' не строка (%s) — пусто", type(node).__name__)  # без значения
        node = ""
    commands = config.get("commands", {})  # после перевода старой формы: он ключ переносит (поправка 61)
    if not isinstance(commands, dict):
        _log.warning("конфиг журнала: 'commands' не dict (%s) — пусто", type(commands).__name__)  # без значения
        commands = {}
    # Группы (1.8, поправка 90): брак типа секции — пусто и строка с именем типа, без счётчика.
    groups = config.get("groups", {})
    if not isinstance(groups, dict):
        _log.warning("конфиг журнала: 'groups' не dict (%s) — пусто", type(groups).__name__)  # без значения
        groups = {}
    classify = config.get("classify", [])
    if not isinstance(classify, list):
        _log.warning("конфиг журнала: 'classify' не list (%s) — пусто", type(classify).__name__)  # без значения
        classify = []
    sink_config = JournalSinkConfig(
        default_storage=default,
        storages=specs,
        journals=journals,
        author_verifier=verifier_spec,
        node=str.__str__(node),
        commands=commands,  # как есть, без _str_keys: ключ не str — брак, а не имя команды
        clock_gap_max_sec=_clock_gap(config),
        undeclared=_undeclared(config),
        ts_past_max_sec=_ts_window(config, "ts_past_max_sec"),
        ts_future_max_sec=_ts_window(config, "ts_future_max_sec"),
        groups=groups,  # как есть, без _str_keys: брак элемента считает журнал (classify.build_table)
        classify=classify,
        allow_protected_lowering=config.get("allow_protected_lowering") is True,
        protected_floor=_str_keys(_dict_key(config, "protected_floor")),
        commands_floor=_dict_key(config, "commands_floor"),
        rejected_overrides=_rows_key(config),
    )

    storages: dict[str, IJournalStorage | None] = {}
    failures: dict[str, BaseException] = {}  # не-default хранилища: причину скажет и запомнит Journal
    try:
        for name, spec in specs.items():
            try:
                storages[name] = _build_storage(spec)
            except Exception as exc:
                if name == default:
                    _mark_failure(exc)  # тот же объект: причину читает шов фреймворка (1.5e)
                    raise
                storages[name] = None
                failures[name] = exc
    except Exception:
        # Журнала не будет — причины уже отказавших прочих хранилищ говорятся здесь (иначе пропадут).
        for name, failure in failures.items():
            reason = " ".join(describe_failure(failure)).strip()
            _log.warning("хранилище журнала %r: открытие не удалось: %s", name, reason)
        _close_all(storages)
        raise
    try:
        if verifier_raw is None or verifier_raw == {}:
            return Journal(sink_config, storages, config_rev=config_rev, storage_failures=failures)
        verifier = _build_verifier(verifier_raw)
        return Journal(
            sink_config,
            storages,
            verifier=verifier,
            no_verifier=verifier is None,
            config_rev=config_rev,
            storage_failures=failures,
        )
    except Exception:
        _close_all(storages)  # журнала не будет: открытые хранилища закрываются (1.5a, проба r98 C)
        raise


def _dict_key(config: dict[str, Any], key: str) -> dict:
    """Ключ защиты (1.5a): нет — ``{}``; не dict — ``{}`` и строка лога с именем типа (фабрика не падает)."""
    value = config.get(key, {})
    if isinstance(value, dict):
        return value
    _log.warning("конфиг журнала: %r не dict (%s) — пусто", key, type(value).__name__)  # без значения
    return {}


def _rows_key(config: dict[str, Any]) -> list[dict[str, Any]]:
    """``rejected_overrides`` (1.5a): строки-dict по порядку; не список — пусто и строка лога."""
    value = config.get("rejected_overrides", [])
    if not isinstance(value, list):
        _log.warning("конфиг журнала: 'rejected_overrides' не list (%s) — пусто", type(value).__name__)
        return []
    return [_str_keys(row) for row in value if isinstance(row, dict)]


def _clock_gap(config: dict[str, Any]) -> float:
    """``clock_gap_max_sec`` (1.5f): нет ключа — умолчание молча; не число, ``bool``, не конечное, < 0, ``None`` —
    умолчание и строка лога (без значения)."""
    if "clock_gap_max_sec" not in config:
        return CLOCK_GAP_MAX_SEC
    value = config["clock_gap_max_sec"]
    seconds = _seconds(value)
    if seconds is not None:
        return seconds
    _log.warning(
        "конфиг журнала: 'clock_gap_max_sec' негоден (%s) — умолчание %s с",
        type(value).__name__,
        int(CLOCK_GAP_MAX_SEC),
    )
    return CLOCK_GAP_MAX_SEC


def _undeclared(config: dict[str, Any]) -> str:
    """``undeclared`` (1.5g): нет ключа — ``"default"``; иное, чем два допустимых слова (и ``None``), —
    ``"reject"`` и строка лога с именем типа (без значения)."""
    if "undeclared" not in config:
        return "default"
    value = config["undeclared"]
    if isinstance(value, str) and str.__str__(value) in ("reject", "default"):
        return str.__str__(value)
    _log.warning("конфиг журнала: 'undeclared' негоден (%s) — reject", type(value).__name__)
    return "reject"


def _ts_window(config: dict[str, Any], key: str) -> float | None:
    """Граница окна ``ts`` писателя (1.5g): нет ключа и ``None`` — выключена молча; не число, ``bool``,
    не конечное, < 0 — выключена и строка лога с ключом и типом (без значения)."""
    value = config.get(key)
    if value is None:
        return None
    seconds = _seconds(value)
    if seconds is not None:
        return seconds
    _log.warning("конфиг журнала: %r негоден (%s) — правило выключено", key, type(value).__name__)
    return None


def _seconds(value: Any) -> float | None:
    """Конечное число секунд >= 0 (не ``bool``) как ``float``; иное, в том числе целое больше float, — ``None``."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            seconds = float(value)
        except OverflowError:
            return None
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    return None


def _mark_failure(exc: BaseException) -> None:
    """Дописать исключению ``failure_cause``/``failure_code``; не вышло — исключение идёт как есть."""
    cause, code = describe_failure(exc)
    try:
        exc.failure_cause = cause  # type: ignore[attr-defined]
        exc.failure_code = code  # type: ignore[attr-defined]
    except Exception as error:  # noqa: BLE001 — исключение без записи атрибутов
        _log.warning("причина отказа не дописана к исключению (%s)", type(error).__name__)


def _from_old_form(config: dict[str, Any]) -> dict[str, Any]:
    """Старая форма ``{db_path, retention_sec: {род: с}}`` → форма Д6 (1.4b); прочий вход — как есть.

    Признак старой формы: нет ключа ``storages``, есть ``db_path`` или ``retention_sec``.
    Хранилище ``main`` — SQL-файл, на каждый род ``retention_sec`` — ``sync``-журнал в нём; явный
    паспорт ``journals`` с тем же именем заменяет порождённый целиком. Ключи старой формы
    (``_OLD_ONLY_KEYS``) не переносятся, прочие (``node``, ``author_verifier``) — как есть (поправка 61).
    Вход не меняется.
    """
    if "storages" in config or not ("db_path" in config or "retention_sec" in config):
        return config
    retention = config.get("retention_sec")
    if not isinstance(retention, dict):
        if retention is not None:
            _log.warning("конфиг журнала: 'retention_sec' не dict (%s) — журналов нет", type(retention).__name__)
        retention = {}
    journals: dict[Any, Any] = {
        kind: {"storage": "main", "delivery": "sync", "retention_sec": _old_retention(kind, value)}
        for kind, value in retention.items()
    }
    explicit = config.get("journals")
    if isinstance(explicit, dict):
        journals.update(explicit)
    elif explicit is not None:
        _log.warning("конфиг журнала: 'journals' не dict (%s) — только журналы retention_sec", type(explicit).__name__)
    return {
        **{key: value for key, value in config.items() if key not in _OLD_ONLY_KEYS},
        "default_storage": "main",
        "storages": {"main": {"factory": _SQL_FACTORY, "config": {k: config[k] for k in _SQL_KEYS if k in config}}},
        "journals": journals,
    }


def _old_retention(kind: Any, value: Any) -> float | None:
    """Срок старой формы, разбор как у старого стора (``float(v)``); без срока → ``None``.

    ``None`` и ``<= 0`` — ``None`` молча: старый стор понимал 0 как «не удалять никогда», паспорт
    понимает 0 как «удалить всё». ``bool``, не разобранное и не конечное — ``None`` и строка лога
    с именем рода и типом, без значения (поправка 61).
    """
    if value is None:
        return None
    seconds = math.nan
    if isinstance(value, int | float | str) and not isinstance(value, bool):
        try:
            seconds = float(value)
        except (ValueError, OverflowError):
            pass
    if not math.isfinite(seconds):
        _log.warning("конфиг журнала: срок рода %r негоден (%s) — без срока", kind, type(value).__name__)
        return None
    return seconds if seconds > 0 else None


def config_revision(config: dict[str, Any]) -> str:
    """Ревизия конфига журнала: первые 12 hex ``sha256`` канонического JSON (contract-v1, поправка 14).

    Все ключи верхнего уровня входят; ключи вложенных ``dict`` (и внутри списков) → ``str``; затем
    ``json.dumps(sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)`` и
    ``encode("utf-8", "replace")``. Одинаковый конфиг — одинаковая ревизия в каждом процессе.
    Канонизация не удалась → ``""`` и строка лога (только имя класса исключения).
    """
    try:
        text = json.dumps(_canonical(config), sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]
    except Exception as exc:  # noqa: BLE001 — сборка журнала из-за ревизии не падает
        _log.warning("ревизия конфига журнала не посчитана (%s) — config_rev пуст", type(exc).__name__)
        return ""


def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {key if isinstance(key, str) else str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_canonical(item) for item in value]
    return value


def _build_verifier(spec: Any) -> IAuthorVerifier | None:
    """Проверяющий автора по строке фабрики; не вышло → ``None`` (``no_verifier``) и строка лога.

    Строка лога несёт только имя класса исключения: сообщение, ``config`` и спецификация могут
    нести секрет (contract-v1, «Порт проверки автора, края»).
    """
    from multiprocess_framework.modules.process_module.managers.observability_wiring import resolve_factory

    if not isinstance(spec, dict):
        _log.warning("проверяющий автора: author_verifier не dict (%s) — no_verifier", type(spec).__name__)
        return None
    factory_path = spec.get("factory")
    if not isinstance(factory_path, str) or not factory_path.strip():
        _log.warning("проверяющий автора: нет строки 'factory' — no_verifier")
        return None
    config = spec.get("config")
    try:
        verifier = resolve_factory(factory_path)(dict(config) if isinstance(config, dict) else {})
    except Exception as exc:  # noqa: BLE001 — построение журнала не падает
        _log.warning("проверяющий автора не построен (%s) — no_verifier", type(exc).__name__)
        return None
    if not isinstance(verifier, IAuthorVerifier):
        _log.warning("фабрика проверяющего вернула %s, а не IAuthorVerifier — no_verifier", type(verifier).__name__)
        return None
    return verifier


def _clean_journals(raw: Any) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        _log.warning("конфиг журнала: 'journals' не dict (%s) — журналов паспорта нет", type(raw).__name__)
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, passport in raw.items():
        name = name if isinstance(name, str) else str(name)
        if not name:
            _log.warning("конфиг журнала: пустое имя журнала — пропущено")
            continue
        if passport is None:
            passport = {}
        if not isinstance(passport, dict):
            _log.warning("журнал %r: паспорт не dict (%s) — умолчания", name, type(passport).__name__)
            passport = {}
        out[name] = _str_keys(passport)
    return out


def _str_keys(raw: dict) -> dict[str, Any]:
    return {key if isinstance(key, str) else str(key): value for key, value in raw.items()}


def _build_storage(spec: dict[str, Any]) -> IJournalStorage:
    from multiprocess_framework.modules.process_module.managers.observability_wiring import resolve_factory

    factory_path = spec.get("factory")
    if not isinstance(factory_path, str) or not factory_path.strip():
        raise ValueError(f"хранилище без строки 'factory': {spec!r}")
    storage_config = spec.get("config")
    storage = resolve_factory(factory_path)(dict(storage_config) if isinstance(storage_config, dict) else {})
    if not isinstance(storage, IJournalStorage):
        raise TypeError(f"{factory_path!r} вернула {type(storage).__name__}, а не IJournalStorage")
    return storage


def _close_all(storages: dict[str, IJournalStorage | None]) -> None:
    for storage in storages.values():
        if storage is None:
            continue
        try:
            storage.close()
        except Exception as exc:  # noqa: BLE001 — уборка после отказа сборки
            _log.warning("хранилище не закрылось: %s", type(exc).__name__)


def journal_of(services: Any) -> IJournal:
    """Журнал из services процесса: атрибут ``document_sink``.

    Нет атрибута или у объекта нет ``record`` и ``read`` → ``NullJournal``.
    """
    try:
        sink = getattr(services, DOCUMENT_SINK_ATTR, None)
    except Exception:  # noqa: BLE001
        sink = None
    if callable(getattr(sink, "record", None)) and callable(getattr(sink, "read", None)):
        return sink
    return _NULL


def current_journal() -> IJournal:
    """Журнал своего процесса (его ставит ``bind_process``); до привязки — ``NullJournal``."""
    journal = _registered_current()
    return journal if journal is not None else _NULL


def reset_current_journal() -> None:
    """Сбросить журнал процесса (для тестов): дальше ``current_journal()`` → ``NullJournal``.

    1.5j: обнуляет и счёт несшитого журнала — ``_NULL.dropped`` и счёт процесса фреймворка
    (``reset_unwired_journal_writes``).
    """
    _clear_current()
    _NULL._reset_dropped()
    _reset_unwired()


def _note_unwired(journal: str, count: int) -> None:
    """``on_drop`` журнала «не сшит»: счёт процесса во фреймворке (1.5j). Импорт ленивый — при первом отказе."""
    from multiprocess_framework.modules.process_module.managers.observability_wiring import (
        note_unwired_journal_write,
    )

    note_unwired_journal_write(journal, count)


def _reset_unwired() -> None:
    from multiprocess_framework.modules.process_module.managers.observability_wiring import (
        reset_unwired_journal_writes,
    )

    reset_unwired_journal_writes()


def status_report() -> dict[str, Any]:
    """Пишет ли журнал своего процесса (contract-v1, «Дополнения поправки 46» и «47»).

    Pre: нет.
    Post: всегда девять ключей — ``name, writing, process, boot, config_rev, journals, written, lost, summary``.
        ``writing`` — журнал привязан (``bind_process``) и не закрыт. Кэша нет, каждый вызов читает заново.
        Исключений нет; ``stats()`` вернул ``{}`` — счётчики 0, ``process``, ``boot``, ``config_rev`` пустые,
        ``summary`` без имени процесса.
        1.5j: ``lost`` во всех ветках включает ``_NULL.dropped`` (записи, пока журнал не сшит); у сшитого —
        ещё ``undeclared_rejected``. Закрытый с записями «в полёте на закрытии» называет их число.
    """
    null_lost = _NULL.dropped
    report: dict[str, Any] = {
        "name": "journal",
        "writing": False,
        "process": "",
        "boot": "",
        "config_rev": "",
        "journals": 0,
        "written": 0,
        "lost": null_lost,
        "summary": "не пишет: журнал процесса не сшит",
    }
    journal = _registered_current()
    if journal is None:
        if null_lost:
            report["summary"] = f"не пишет: журнал процесса не сшит, потеряно {null_lost}"
        return report
    report["writing"] = not journal._closed
    stats = journal.stats()
    if not stats:  # stats() не собрался: счётчики остаются нулями, имени процесса нет
        report["summary"] = "пишет: счётчики недоступны" if report["writing"] else "не пишет: журнал процесса закрыт"
        return report
    report.update({key: stats[key] for key in ("process", "boot", "config_rev")})
    # Объявленные паспортом, а не все имена из stats(): там есть и увиденные только на записи.
    report["journals"] = sum(1 for e in journal.journals()["journals"].values() if e["declared"])
    report["written"] = sum(c["written"] for c in stats["journals"].values())
    # Journal.dropped отказы необъявленным не включает (1.5g) — статус складывает их сам.
    report["lost"] = journal.dropped + int(stats.get("undeclared_rejected", 0) or 0) + null_lost
    if report["writing"]:
        report["summary"] = (
            f"пишет: процесс «{report['process']}», записано {report['written']}, потеряно {report['lost']}"
        )
    else:
        inflight = sum(int(c.get("inflight_on_close", 0) or 0) for c in stats["journals"].values())
        report["summary"] = f"не пишет: журнал процесса «{report['process']}» закрыт"
        if inflight:
            report["summary"] += f"; в полёте на закрытии {inflight}"
    return report


_ZERO_OUTCOME = {"written": 0, "lost": 0, "pending": 0}


class NullJournal:
    """Журнал «не сшит»: ничего не пишет, считает отказы в ``dropped``.

    Контракт методов — ``IJournal``; литералы возвратов — contract-v1.md.

    1.5j: ``on_drop(journal, count)`` — кому сказать об отказе (у журнала процесса ``_NULL`` — счёт
    процесса во фреймворке, ``documents.without_sink``). Зовётся вне ``_lock``; его исключение
    ловится (строка — раз на экземпляр). ``journal`` — имя из ``record``; у ``append`` и
    ``append_records`` — ``""``.
    """

    def __init__(self, *, on_drop: Callable[[str, int], Any] | None = None) -> None:
        self._lock = threading.Lock()
        self._dropped = 0
        self._on_drop = on_drop
        self._on_drop_failed = False

    @property
    def dropped(self) -> int:
        return self._dropped

    def _reset_dropped(self) -> None:
        with self._lock:
            self._dropped = 0

    def _drop(self, count: int, journal: str = "") -> None:
        with self._lock:
            self._dropped += count
        on_drop = self._on_drop
        if on_drop is None:
            return
        try:
            on_drop(journal, count)
        except Exception as exc:  # noqa: BLE001 — отказ счёта не роняет пишущего
            with self._lock:  # флаг под замком ДО строки, строка — вне замка
                first, self._on_drop_failed = not self._on_drop_failed, True
            if first:
                _log.warning("журнал «не сшит»: on_drop отказал (%s) — счёт процесса неполон", type(exc).__name__)

    def append(self, record: dict) -> bool:
        self._drop(1)
        return False

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        self._drop(1, journal if isinstance(journal, str) else "")
        return 0

    def append_records(self, records: list[dict]) -> int:
        try:
            count = len(records)
        except TypeError:
            count = 1
        self._drop(count)
        return 0

    def read(self, q: dict) -> dict:
        after = q.get("after") if isinstance(q, dict) else None
        return {
            "v": 1,
            "records": [],
            "next": after if isinstance(after, str) else "",
            "has_more": False,
            "lost": False,
            "dropped": 0,
            "error": {"code": ERROR_NOT_WIRED, "detail": "журнал процесса не сшит"},
        }

    def capabilities(self, journal: str) -> dict:
        return {}

    def passport(self, journal: str) -> dict:
        return {}

    def purge_expired(self, now: float | None = None, *, journal: str | None = None) -> int:
        return 0

    def flush(self, timeout: float = 2.0) -> dict:
        return dict(_ZERO_OUTCOME)

    def close(self, timeout: float = 2.0) -> dict:
        return dict(_ZERO_OUTCOME)

    def bind_process(self, name: str) -> None:
        return None

    def stats(self) -> dict:
        return {}

    def journals(self, q: dict | None = None, /) -> dict:
        return {}

    def reconfigure(self, section: dict, /) -> dict:
        return {"applied": [], "needs_restart": [], "rejected": {}, "config_rev": ""}

    def command_observer(self, phase: str, ctx: dict, /) -> None:
        return None


# Журнал процесса «не сшит»: отказы видны в documents.without_sink и в status_report (1.5j).
_NULL = NullJournal(on_drop=_note_unwired)
