"""Приёмка задачи 1.5a (слепой RED): защищённые журналы нельзя ослабить.

Источники ожиданий — ``tasks/1.5a.md`` и ``contract/protection.md`` («Литералы тестов защиты», «Литералы маршрутов
и сборки», «Откат сборки к L1») плана ``plans/2026-11-27_journal-unified-service``. Написано до реализации.

Как читать файл:
- L1 — литерал контракта: ``audit`` и ``device_command`` защищены, ``user_action`` и ``command_refusal`` — нет.
  Рецепт — слой выше L1; журнал собирает ``make_journal_sink`` из ``resolve_journal_config(L1, рецепт)["config"]``,
  то есть тем же путём, что запускатель. Ожидаемые значения — литералы контракта, из кода они не считаются.
- Каждый тест несёт несколько «плеч» литерала. Плечо — отдельный блок ``with arms.arm(...)``: его провал
  записывается в общий список, а остальные плечи всё равно выполняются. В конце тест падает, если провалилось
  хоть одно, и в сообщении перечислены ВСЕ упавшие плечи (по одному красному тесту видно, что именно не сделано).
  Ловится только ``AssertionError``: поломка стенда (другое исключение) тест роняет сразу.
- Сборка, которая бросает там, где контракт велит собрать журнал, превращается в ``AssertionError`` с именем
  класса исключения — это отсутствие поведения, а не поломка стенда.
- Журнал и хранилища — временные файлы в ``tmp_path``; cwd — пустой подкаталог (``data/documents.db`` не трогается).
"""

from __future__ import annotations

import contextlib
import copy
import itertools
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor
from Services.documents.wiring import make_journal_storage
from Services.journal import make_journal_sink, policy, wiring
from Services.journal.memory_storage import MemoryStorage
from Services.journal.wiring import reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
MEMORY_FACTORY = "Services.journal.memory_storage:make"
_HERE = "Services.journal.tests.test_protected_policy"

# Журнал строки лога слоя настройки: имена логгеров — ``Services.journal.*``.
_LOGGER = "Services.journal"


# -- двойники для плеч «проверяющий» и «откат сборки» ---------------------------------------------------------


class _OkVerifier:
    """Проверяющий автора из L1 (плечо В): отвечает ``{"check": "ok"}``."""

    def verify(self, request: dict, /) -> dict:
        return {"check": "ok"}


def make_ok_verifier(config: dict) -> _OkVerifier:
    return _OkVerifier()


# Журнал открытий и закрытий «счётных» хранилищ: ("open"|"close", метка, номер экземпляра).
_EVENTS: list[tuple[str, str, int]] = []
_SEQ = itertools.count(1)


class _CountingStorage(MemoryStorage):
    """Хранилище в памяти, которое пишет в ``_EVENTS`` каждое открытие и закрытие."""

    def __init__(self, label: str) -> None:
        super().__init__()
        self.label = label
        self.number = next(_SEQ)
        _EVENTS.append(("open", label, self.number))

    def close(self) -> None:
        _EVENTS.append(("close", self.label, self.number))
        super().close()


def make_counting(config: dict) -> _CountingStorage:
    """Фабрика «счётного» хранилища; метка — ``config["label"]``."""
    return _CountingStorage(str(config.get("label", "")))


# -- инструменты ----------------------------------------------------------------------------------------------


def _bounded(call: Callable[[], Any], timeout: float = 20.0) -> Any:
    """Вызвать в daemon-потоке со сроком: зависший вызов — красный тест, а не зависший прогон."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box["value"]


class _Arms:
    """Плечи литерала: провал плеча записывается, остальные идут дальше; ``check`` падает по списку."""

    def __init__(self) -> None:
        self.failed: list[str] = []
        self.passed: list[str] = []

    @contextlib.contextmanager
    def arm(self, label: str) -> Iterator[None]:
        try:
            yield
        except AssertionError as exc:
            self.failed.append(f"[{label}] {str(exc)[:600]}")
        else:
            self.passed.append(label)

    def check(self) -> None:
        assert not self.failed, f"упало плеч: {len(self.failed)} (прошло {len(self.passed)})\n" + "\n".join(self.failed)


@pytest.fixture(autouse=True)
def _own_cwd(tmp_path, monkeypatch):
    """Пустой cwd: путь по умолчанию ``data/documents.db`` не должен достать ``data/`` репозитория."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


@pytest.fixture(autouse=True)
def _clean_events():
    _EVENTS.clear()
    yield
    _EVENTS.clear()


@pytest.fixture
def build():
    """Собрать журнал из конфига секции; сборка, которая бросила, — ``AssertionError`` с именем класса."""
    journals: list[Any] = []

    def _build(config: Any) -> Any:
        assert isinstance(config, dict), f"config секции не dict: {type(config).__name__}"
        try:
            journal = make_journal_sink(copy.deepcopy(config))
        except Exception as exc:  # noqa: BLE001 — контракт требует собрать журнал, а сборка бросила
            raise AssertionError(f"сборка журнала бросила {type(exc).__name__}") from None
        journals.append(journal)
        return journal

    yield _build
    for journal in journals:
        with contextlib.suppress(Exception):
            _bounded(journal.close)
    reset_current_journal()


@pytest.fixture(scope="module")
def stopped_executor():
    """Настоящий ``KeyedExecutor`` после ``request_stop``: ``submit`` отвечает ``system_stopping``."""
    workers = WorkerManager("wm-protected-policy")
    workers.initialize()
    executor = KeyedExecutor("stopped-protected", worker_manager=workers)
    executor.request_stop()
    try:
        yield executor
    finally:
        _bounded(lambda: executor.shutdown(time.monotonic() + 2.0))
        _bounded(workers.shutdown)


@pytest.fixture
def route_stand(build, stopped_executor):
    """``resolved`` → (``CommandManager``, журнал): журнал из ``resolved["config"]``, подписан на команды."""

    def _stand(resolved: dict) -> tuple[CommandManager, Any]:
        journal = build(resolved.get("config"))
        cm = CommandManager(manager_name="proc_cmd")
        assert cm.initialize()
        cm.add_observer("documents", journal.command_observer)
        return cm, journal

    return _stand


# -- литерал L1 и вход ----------------------------------------------------------------------------------------


def _l1_journals() -> dict:
    """Паспорта L1 контракта («Литералы тестов защиты»)."""
    return {
        "audit": {"storage": "main", "retention_sec": 31536000, "cap_rows": 1000, "protected": True},
        "device_command": {
            "storage": "hot",
            "delivery": "queued",
            "queue": 4096,
            "retention_sec": 7776000,
            "cap_rows": 500000,
            "protected": True,
            "collapse_events": ["refuse"],
            "exclude_ops": ["jog_hold"],
        },
        "user_action": {"storage": "hot", "delivery": "queued"},
        "command_refusal": {"storage": "hot", "delivery": "queued"},
    }


def _l1(
    root: Path,
    *,
    journals: dict | None = None,
    commands: dict | None = None,
    memory: bool = False,
    storages: dict | None = None,
    extra: dict | None = None,
) -> dict:
    """Секция ``{factory, config}`` слоя приложения: ``default_storage: main``, ``main`` и ``hot`` — SQL в ``root``
    (``memory=True`` — хранилища в памяти, для плеч, где файл не наблюдается)."""
    root.mkdir(parents=True, exist_ok=True)
    if storages is None:
        storages = {
            name: {"factory": MEMORY_FACTORY, "config": {}}
            if memory
            else {"factory": SQL_FACTORY, "config": {"db_path": str(root / f"{name}.db")}}
            for name in ("main", "hot")
        }
    config: dict[str, Any] = {
        "default_storage": "main",
        "storages": storages,
        "journals": _l1_journals() if journals is None else journals,
        "commands": {"default": "command_refusal"} if commands is None else commands,
    }
    config.update(extra or {})
    return {"factory": SINK_FACTORY, "config": config}


def _recipe(**config: Any) -> dict:
    """Слой рецепта: секция ``{config: {...}}``."""
    return {"config": config}


def _resolve(l1: dict, recipe: dict | None) -> dict:
    return policy.resolve_journal_config(copy.deepcopy(l1), copy.deepcopy(recipe))


def _commands_l1(root: Path, **commands: Any) -> dict:
    """L1 литералов с заданной секцией ``commands`` и хранилищами в памяти."""
    return _l1(root, commands=commands, memory=True)


# -- чтение результата ----------------------------------------------------------------------------------------


def _row(journal: str, field: str, kind: str, layer: str = "recipe") -> dict:
    return {"journal": journal, "field": field, "layer": layer, "kind": kind}


def _sorted(rows: Any) -> Any:
    """Строки отказа без учёта порядка (контракт его не задаёт); не список — как есть, для понятного провала."""
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return rows
    return sorted(rows, key=lambda r: (r.get("journal"), r.get("field"), r.get("layer"), r.get("kind")))


def _rows(resolved: dict) -> Any:
    """``rejected_overrides`` результата разрешения; нет ключа — пустой список."""
    config = resolved.get("config")
    assert isinstance(config, dict), f"config результата не dict: {type(config).__name__}"
    return config.get("rejected_overrides", [])


def _cfg(resolved: dict) -> dict:
    config = resolved.get("config")
    assert isinstance(config, dict), f"config результата не dict: {type(config).__name__}"
    return config


def _stat(journal: Any, key: str) -> Any:
    """Счётчик ``stats()``; нет ключа — ``None`` (отсутствие поведения видно как расхождение, а не как ``KeyError``)."""
    return _bounded(journal.stats).get(key)


def _passport(journal: Any, name: str, *fields: str) -> tuple:
    passport = _bounded(lambda: journal.passport(name))
    return tuple(passport.get(field, "<нет поля>") for field in fields)


def _policy_of(path: Path) -> dict:
    store = make_journal_storage({"db_path": str(path)})
    try:
        return store.policy()
    finally:
        store.close()


def _warnings(caplog: pytest.LogCaptureFixture, start: int = 0) -> list[str]:
    """Строки WARNING сервиса журнала с позиции ``start`` в ``caplog.records``."""
    return [
        record.getMessage()
        for record in caplog.records[start:]
        if record.name.startswith(_LOGGER) and record.levelno == logging.WARNING
    ]


def _flush_read(journal: Any, name: str) -> list[dict]:
    outcome = _bounded(lambda: journal.flush(timeout=5.0))
    assert outcome["pending"] == 0, outcome
    page = _bounded(lambda: journal.read({"journal": name, "limit": 1000}))
    assert page["error"] is None, page
    return page["records"]


def _keyed(cm: CommandManager, executor: Any, *names: str, **metadata: Any) -> None:
    """Команды с исполнителем и ключом ``data["robot"]``: без ключа — отказ ``key_missing``."""
    for name in names:
        assert cm.register_command(
            name, lambda data: {"status": "ok"}, metadata=dict(metadata), executor=executor, key_from="robot"
        )


def _refuse(cm: CommandManager, name: str) -> None:
    """Отказ ``key_missing`` до обработчика."""
    response = _bounded(lambda: cm.handle_command({"command": name, "data": {}}))
    assert response == {"success": False, "error": "key_missing", "command": name}


def _refuse_unknown(cm: CommandManager, name: str) -> None:
    """Команда без обработчика: отказ ``unknown_command``."""
    response = _bounded(lambda: cm.handle_command({"command": name}))
    assert response == {"status": "error", "reason": f"No handler for key '{name}'"}


# ===============================================================================================================
# Литералы 1, 2, 3, 6 — паспорт защищённого журнала
# ===============================================================================================================


def test_recipe_cannot_weaken_protected_passport(tmp_path, build) -> None:
    """Литералы 1, 2, 3, 6: рецепт не понижает срок и потолок, не снимает защиту и включённость, не меняет
    остальные поля пола защищённого журнала; у незащищённого — меняет (контроль)."""
    arms = _Arms()

    with arms.arm("1 lower: срок и потолок остаются из L1, 2 строки lower, policy_rejected 2, политика хранилища"):
        l1 = _l1(tmp_path / "a1")
        resolved = _resolve(l1, _recipe(journals={"audit": {"retention_sec": 2592000, "cap_rows": 10}}))
        audit = _cfg(resolved)["journals"]["audit"]
        assert (audit.get("retention_sec"), audit.get("cap_rows")) == (31536000, 1000)
        assert _sorted(_rows(resolved)) == _sorted(
            [_row("audit", "retention_sec", "lower"), _row("audit", "cap_rows", "lower")]
        )
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec", "cap_rows") == (31536000, 1000)
        assert _stat(journal, "policy_rejected") == 2
        _bounded(lambda: policy.publish_policy(resolved))
        assert _policy_of(tmp_path / "a1" / "main.db")["journals"]["audit"] == {
            "retention_sec": 31536000.0,
            "cap_rows": 1000,
        }

    with arms.arm("2a unset: L1 без срока и потолка, рецепт {315360000, 0} → None, None; 2 строки lower"):
        journals = _l1_journals()
        journals["audit"] = {"storage": "main", "protected": True}
        resolved = _resolve(
            _l1(tmp_path / "a2a", journals=journals),
            _recipe(journals={"audit": {"retention_sec": 315360000, "cap_rows": 0}}),
        )
        assert _sorted(_rows(resolved)) == _sorted(
            [_row("audit", "retention_sec", "lower"), _row("audit", "cap_rows", "lower")]
        )
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec", "cap_rows") == (None, None)

    with arms.arm("2b unset: L1 срок 100, рецепт 0 → 100, lower"):
        journals = _l1_journals()
        journals["audit"] = {"storage": "main", "retention_sec": 100, "protected": True}
        resolved = _resolve(_l1(tmp_path / "a2b", journals=journals), _recipe(journals={"audit": {"retention_sec": 0}}))
        assert _sorted(_rows(resolved)) == [_row("audit", "retention_sec", "lower")]
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec") == (100,)

    with arms.arm("2c unset: L1 срок 100, рецепт -1 → 100, invalid"):
        journals = _l1_journals()
        journals["audit"] = {"storage": "main", "retention_sec": 100, "protected": True}
        resolved = _resolve(
            _l1(tmp_path / "a2c", journals=journals), _recipe(journals={"audit": {"retention_sec": -1}})
        )
        assert _sorted(_rows(resolved)) == [_row("audit", "retention_sec", "invalid")]
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec") == (100,)

    with arms.arm("3a unprotect: protected false и enabled false → True, True; строки unprotect и disable"):
        resolved = _resolve(_l1(tmp_path / "a3a"), _recipe(journals={"audit": {"protected": False, "enabled": False}}))
        assert _sorted(_rows(resolved)) == _sorted(
            [_row("audit", "protected", "unprotect"), _row("audit", "enabled", "disable")]
        )
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "protected", "enabled") == (True, True)

    with arms.arm("3b enabled: null → True, строка enabled/invalid"):
        resolved = _resolve(_l1(tmp_path / "a3b"), _recipe(journals={"audit": {"enabled": None}}))
        assert _sorted(_rows(resolved)) == [_row("audit", "enabled", "invalid")]
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "enabled") == (True,)

    fields = {
        "collapse_events": [],
        "collapse_sec": 3600,
        "exclude_ops": ["move"],
        "delivery": "sync",
        "queue": 1,
        "retry": 0,
    }
    with arms.arm("6 поля пола device_command: паспорт [refuse], 60.0, [jog_hold], queued, 4096, 3; 6 строк invalid"):
        resolved = _resolve(_l1(tmp_path / "a6"), _recipe(journals={"device_command": dict(fields)}))
        assert _sorted(_rows(resolved)) == _sorted([_row("device_command", name, "invalid") for name in fields])
        journal = build(resolved["config"])
        assert _passport(
            journal, "device_command", "collapse_events", "collapse_sec", "exclude_ops", "delivery", "queue", "retry"
        ) == (["refuse"], 60.0, ["jog_hold"], "queued", 4096, 3)
        assert _stat(journal, "policy_rejected") == 6

    with arms.arm("6 КОНТРОЛЬ: те же поля у user_action применены, строк отказа нет"):
        resolved = _resolve(_l1(tmp_path / "a6c"), _recipe(journals={"user_action": dict(fields)}))
        assert _rows(resolved) == []
        journal = build(resolved["config"])
        assert _passport(
            journal, "user_action", "collapse_events", "collapse_sec", "exclude_ops", "delivery", "queue", "retry"
        ) == ([], 3600.0, ["move"], "sync", 1, 0)
        assert _stat(journal, "policy_rejected") == 0

    arms.check()


# ===============================================================================================================
# Литералы 4, 5 — структура секции и хранилища
# ===============================================================================================================


def test_recipe_cannot_replace_structure_or_move_storage(tmp_path, build) -> None:
    """Литералы 4, 5: рецепт не заменяет паспорт, фабрику секции, хранилище защищённого и ``default_storage``;
    новое хранилище можно; старая форма рецепта проверяется ПОСЛЕ перевода (не обходит запрет)."""
    arms = _Arms()
    base = _l1_journals()

    with arms.arm('4а journals.audit: null → паспорт L1, строка audit/""/invalid'):
        l1 = _l1(tmp_path / "s4a")
        resolved = _resolve(l1, _recipe(journals={"audit": None}))
        assert _cfg(resolved)["journals"]["audit"] == base["audit"]
        assert _sorted(_rows(resolved)) == [_row("audit", "", "invalid")]
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "protected", "retention_sec") == (True, 31536000)

    with arms.arm('4б factory: x:y → фабрика L1, строка ""/factory/invalid'):
        l1 = _l1(tmp_path / "s4b")
        resolved = _resolve(l1, {"factory": "x:y"})
        assert resolved.get("factory") == SINK_FACTORY
        assert _cfg(resolved)["journals"] == base
        assert _sorted(_rows(resolved)) == [_row("", "factory", "invalid")]

    with arms.arm("4в audit.storage: hot → main, строка audit/storage/invalid"):
        l1 = _l1(tmp_path / "s4c")
        resolved = _resolve(l1, _recipe(journals={"audit": {"storage": "hot"}}))
        assert _sorted(_rows(resolved)) == [_row("audit", "storage", "invalid")]
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "storage") == ("main",)

    with arms.arm('4г default_storage: hot → main, строка ""/default_storage/invalid'):
        l1 = _l1(tmp_path / "s4d")
        resolved = _resolve(l1, _recipe(default_storage="hot"))
        assert _cfg(resolved)["default_storage"] == "main"
        assert _sorted(_rows(resolved)) == [_row("", "default_storage", "invalid")]

    with arms.arm('4д storages.main.factory: memory → хранилище L1, строка ""/storages.main/invalid'):
        l1 = _l1(tmp_path / "s4e")
        resolved = _resolve(l1, _recipe(storages={"main": {"factory": MEMORY_FACTORY}}))
        assert _cfg(resolved)["storages"]["main"] == l1["config"]["storages"]["main"]
        assert _sorted(_rows(resolved)) == [_row("", "storages.main", "invalid")]

    with arms.arm("4 КОНТРОЛЬ: новое storages.extra принято без строк"):
        l1 = _l1(tmp_path / "s4x")
        resolved = _resolve(l1, _recipe(storages={"extra": {"factory": MEMORY_FACTORY, "config": {}}}))
        assert _cfg(resolved)["storages"].get("extra") == {"factory": MEMORY_FACTORY, "config": {}}
        assert _rows(resolved) == []

    with arms.arm(
        '5 старая форма: срок audit 1 → 31536000, db_path L1; строки audit/retention_sec/lower, ""/storages.main'
    ):
        l1 = _l1(tmp_path / "s5")
        other = tmp_path / "s5" / "other.db"
        resolved = _resolve(l1, _recipe(retention_sec={"audit": 1}, db_path=str(other)))
        config = _cfg(resolved)
        assert config["journals"]["audit"]["retention_sec"] == 31536000
        assert config["storages"]["main"]["config"]["db_path"] == str(tmp_path / "s5" / "main.db")
        assert _sorted(_rows(resolved)) == _sorted(
            [_row("audit", "retention_sec", "lower"), _row("", "storages.main", "invalid")]
        )
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec") == (31536000,)

    arms.check()


# ===============================================================================================================
# Литерал 7 — повышение разрешено и переживает сборку журнала
# ===============================================================================================================


def test_raise_allowed_and_survives_journal_build(tmp_path, build) -> None:
    """Литерал 7: повышенные срок и потолок остаются и после сверки с полом при сборке; пол несёт значения L1;
    ``allow_protected_lowering`` из L1 разрешает понижение."""
    arms = _Arms()
    expected_floor = {
        "retention_sec": 31536000.0,
        "cap_rows": 1000,
        "storage": "main",
        "delivery": "sync",
        "queue": 1024,
        "retry": 3,
        "enabled": True,
        "collapse_events": [],
        "collapse_sec": 60.0,
        "exclude_ops": [],
    }

    with arms.arm("7 raise: 315360000 и 2000 в результате и в паспорте; policy_rejected 0; пол audit; ключа строк нет"):
        l1 = _l1(tmp_path / "r7")
        resolved = _resolve(l1, _recipe(journals={"audit": {"retention_sec": 315360000, "cap_rows": 2000}}))
        config = _cfg(resolved)
        audit = config["journals"]["audit"]
        assert (audit["retention_sec"], audit["cap_rows"]) == (315360000, 2000)
        assert "rejected_overrides" not in config
        assert config.get("protected_floor", {}).get("audit") == expected_floor
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec", "cap_rows") == (315360000, 2000)
        assert _stat(journal, "policy_rejected") == 0
        assert _stat(journal, "rejected_overrides") == []

    with arms.arm(
        "7 плечо: allow_protected_lowering в L1, рецепт {2592000, 10} → паспорт 2592000, 10; policy_rejected 0"
    ):
        l1 = _l1(tmp_path / "r7b", extra={"allow_protected_lowering": True})
        resolved = _resolve(l1, _recipe(journals={"audit": {"retention_sec": 2592000, "cap_rows": 10}}))
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec", "cap_rows") == (2592000, 10)
        assert _stat(journal, "policy_rejected") == 0

    arms.check()


# ===============================================================================================================
# Литерал 8 — отвергнутое значение не печатается
# ===============================================================================================================


def test_rejected_value_never_printed(tmp_path, build, caplog) -> None:
    """Литерал 8: значение отвергнутого поля нет ни в логах (``resolve``, ``publish_policy``, сборка), ни в
    ``stats()["rejected_overrides"]``; КОНТРОЛЬ: ``publish_policy`` дал 3 WARNING с названиями полей."""
    secret = "SECRET9137"
    caplog.set_level(logging.DEBUG)
    l1 = _l1(tmp_path / "p8")
    recipe = _recipe(
        journals={"audit": {"retention_sec": 1, "exclude_ops": [secret]}},
        storages={"main": {"config": {"db_path": f"{secret}.db"}}},
    )
    resolved = _resolve(l1, recipe)

    before_publish = len(caplog.records)
    _bounded(lambda: policy.publish_policy(resolved))
    publish_lines = _warnings(caplog, before_publish)

    journal = build(resolved.get("config"))
    rows = _stat(journal, "rejected_overrides")

    arms = _Arms()
    with arms.arm("8 строки отказа в stats: retention_sec/lower, exclude_ops/invalid, storages.main/invalid"):
        assert _sorted(rows) == _sorted(
            [
                _row("audit", "retention_sec", "lower"),
                _row("audit", "exclude_ops", "invalid"),
                _row("", "storages.main", "invalid"),
            ]
        )
    with arms.arm("8 значение не в stats()[rejected_overrides] и не в строках результата"):
        # Не пусто: проверка на пустом списке ничего не доказывает.
        assert isinstance(rows, list) and len(rows) == 3, rows
        assert secret not in json.dumps(rows, default=str)
        resolved_rows = _rows(resolved)
        assert len(resolved_rows) == 3, resolved_rows
        assert secret not in json.dumps(resolved_rows, default=str)
    with arms.arm("8 значение не в логах resolve, publish_policy и сборки"):
        assert secret not in caplog.text
    with arms.arm("8 КОНТРОЛЬ: publish_policy дал 3 WARNING с retention_sec, exclude_ops, storages.main"):
        assert len(publish_lines) == 3, publish_lines
        for field in ("retention_sec", "exclude_ops", "storages.main"):
            assert any(field in line for line in publish_lines), (field, publish_lines)
    arms.check()


# ===============================================================================================================
# Литерал 9 — ключи «только L1»
# ===============================================================================================================


def test_l1_only_keys_recipe_cannot_set(tmp_path, build) -> None:
    """Литерал 9: девять ключей «только L1» из рецепта отвергаются (по строке на ключ, значения L1); проверяющий
    автора рецептом не подменяется (плечо В); КОНТРОЛЬ: ключ L1 разрешает срок и потолок, но не ``protected: false``."""
    arms = _Arms()
    nine = {
        "allow_protected_lowering": True,
        "author_verifier": None,
        "protected_floor": {"audit": {"retention_sec": 1.0}},
        "commands_floor": {"x": "audit"},
        "clock_gap_max_sec": 5,
        "ts_past_max_sec": 5,
        "ts_future_max_sec": 5,
        "undeclared": "reject",
        "l1_fallback": {"junk": 1},
    }
    absent_in_l1 = (
        "allow_protected_lowering",
        "author_verifier",
        "commands_floor",
        "clock_gap_max_sec",
        "ts_past_max_sec",
        "ts_future_max_sec",
        "undeclared",
    )

    with arms.arm('9 девять ключей: 9 строк ""/<ключ>/invalid; значения L1; нет ключа в L1 — нет в результате'):
        l1 = _l1(tmp_path / "k9")
        resolved = _resolve(l1, _recipe(**nine))
        config = _cfg(resolved)
        assert _sorted(_rows(resolved)) == _sorted([_row("", key, "invalid") for key in nine])
        for key in absent_in_l1:
            assert key not in config, key
        floor = config.get("protected_floor")
        assert isinstance(floor, dict) and set(floor) == {"audit", "device_command"}, floor
        assert floor["audit"]["retention_sec"] == 31536000.0
        fallback = config.get("l1_fallback")
        assert isinstance(fallback, dict), type(fallback).__name__
        assert "junk" not in fallback and "l1_fallback" not in fallback
        assert fallback["journals"] == _l1_journals()
        assert fallback["storages"] == l1["config"]["storages"]
        assert fallback["default_storage"] == "main"

    with arms.arm("9 журнал из результата: policy_rejected 9, undeclared остался default (запись принята)"):
        l1 = _l1(tmp_path / "k9b")
        resolved = _resolve(l1, _recipe(**nine))
        journal = build(resolved["config"])
        assert _stat(journal, "policy_rejected") == 9
        assert _bounded(lambda: journal.record("never_declared", "set")) > 0
        assert _stat(journal, "undeclared_rejected") == 0

    with arms.arm("9 recipe allow_protected_lowering не открывает понижение: срок остаётся 31536000"):
        l1 = _l1(tmp_path / "k9c")
        resolved = _resolve(
            l1,
            _recipe(allow_protected_lowering=True, journals={"audit": {"retention_sec": 1}}),
        )
        assert _sorted(_rows(resolved)) == _sorted(
            [_row("", "allow_protected_lowering", "invalid"), _row("audit", "retention_sec", "lower")]
        )
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec") == (31536000,)

    with arms.arm("9 плечо В: фабрика проверяющего из рецепта отвергнута, запись несёт author_check ok"):
        verifier = {"factory": f"{_HERE}:make_ok_verifier"}
        l1 = _l1(tmp_path / "k9v", extra={"author_verifier": verifier})
        resolved = _resolve(l1, _recipe(author_verifier={"factory": "nosuch_mod:make"}))
        assert _cfg(resolved).get("author_verifier") == verifier
        assert _sorted(_rows(resolved)) == [_row("", "author_verifier", "invalid")]
        journal = build(resolved["config"])
        assert _bounded(lambda: journal.record("user_action", "set")) > 0
        assert [r["author_check"] for r in _flush_read(journal, "user_action")] == ["ok"]

    with arms.arm("9 КОНТРОЛЬ: ключ в L1 разрешает срок и потолок; protected: false всё равно отвергнут"):
        l1 = _l1(tmp_path / "k9k", extra={"allow_protected_lowering": True})
        resolved = _resolve(l1, _recipe(journals={"audit": {"retention_sec": 1, "cap_rows": 10, "protected": False}}))
        assert _sorted(_rows(resolved)) == [_row("audit", "protected", "unprotect")]
        journal = build(resolved["config"])
        assert _passport(journal, "audit", "retention_sec", "cap_rows", "protected") == (1, 10, True)

    arms.check()


# ===============================================================================================================
# Литерал 10 — маршрут отказов: цель защищённая по тегу
# ===============================================================================================================


def test_recipe_route_cannot_leave_protected_tag(tmp_path, route_stand, stopped_executor, caplog) -> None:
    """Литерал 10 (а)-(г) и КОНТРОЛЬ: маршрут рецепта не уводит отказ команды с тегом ``device_command`` из
    защищённого журнала; непрочитанный маршрут — одна строка WARNING и ``journals()["commands"]["ignored"]``;
    путь ``commands`` рецепта не уводит цель защищённой."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    arms = _Arms()

    with arms.arm('10а рецепт {x: ""}, в L1 маршрута нет → запись в device_command; ignored: нет до отказа, потом x'):
        resolved = _resolve(
            _commands_l1(tmp_path / "t10a", default="command_refusal"), _recipe(commands={"routes": {"x": ""}})
        )
        cm, journal = route_stand(resolved)
        _keyed(cm, stopped_executor, "x", observe_tag="device_command")
        assert "ignored" not in _bounded(journal.journals)["commands"]
        start = len(caplog.records)
        _refuse(cm, "x")
        _refuse(cm, "x")
        ops = [r["op"] for r in _flush_read(journal, "device_command")]
        assert ops and set(ops) == {"x"}, ops
        assert _flush_read(journal, "command_refusal") == []
        lines = [line for line in _warnings(caplog, start) if "'x'" in line and "не читается" in line]
        assert len(lines) == 1, lines
        assert _bounded(journal.journals)["commands"].get("ignored") == {"x": "device_command"}

    with arms.arm('10б L1 {x: command_refusal}, рецепт {x: ""} → запись в command_refusal'):
        l1 = _commands_l1(tmp_path / "t10b", default="command_refusal", routes={"x": "command_refusal"})
        resolved = _resolve(l1, _recipe(commands={"routes": {"x": ""}}))
        cm, journal = route_stand(resolved)
        _keyed(cm, stopped_executor, "x", observe_tag="device_command")
        _refuse(cm, "x")
        assert [r["op"] for r in _flush_read(journal, "command_refusal")] == ["x"]
        assert _flush_read(journal, "device_command") == []

    with arms.arm(
        '10в L1 {y: device_command}, рецепт {y: ""} → значение L1, строка device_command/commands.routes.y/disable'
    ):
        l1 = _commands_l1(tmp_path / "t10c", default="command_refusal", routes={"y": "device_command"})
        resolved = _resolve(l1, _recipe(commands={"routes": {"y": ""}}))
        assert _cfg(resolved)["commands"]["routes"]["y"] == "device_command"
        assert _sorted(_rows(resolved)) == [_row("device_command", "commands.routes.y", "disable")]

    with arms.arm('10г L1 default: device_command, рецепт default: "" → значение L1, поле commands.default'):
        resolved = _resolve(
            _commands_l1(tmp_path / "t10d", default="device_command"), _recipe(commands={"default": ""})
        )
        assert _cfg(resolved)["commands"]["default"] == "device_command"
        assert _sorted(_rows(resolved)) == [_row("device_command", "commands.default", "disable")]

    with arms.arm("10 КОНТРОЛЬ: маршрут L1 для команды без тега действует"):
        resolved = _resolve(
            _commands_l1(tmp_path / "t10k", default="command_refusal", routes={"z": "user_action"}), None
        )
        cm, journal = route_stand(resolved)
        _keyed(cm, stopped_executor, "z")
        _refuse(cm, "z")
        assert [r["op"] for r in _flush_read(journal, "user_action")] == ["z"]
        assert _flush_read(journal, "command_refusal") == []

    arms.check()


# ===============================================================================================================
# Литерал 12 (а), (б), (д), (е), (ж), (з) — путь ``commands``
# ===============================================================================================================


def test_recipe_cannot_move_unknown_or_replace_commands(tmp_path) -> None:
    """Литерал 12 (а), (б), (д), (е), (ж), (з): рецепт не уводит ``commands.default``, ``unknown`` и
    ``routes.<c>`` из защищённого журнала и не делает защищённый журнал новой целью; не-dict ``commands`` и
    ``commands.routes`` слоя выше отбрасываются."""
    arms = _Arms()

    with arms.arm(
        '12а L1 {default: command_refusal, unknown: device_command}, рецепт unknown: "" → unknown из L1; disable'
    ):
        l1 = _commands_l1(tmp_path / "c12a", default="command_refusal", unknown="device_command")
        resolved = _resolve(l1, _recipe(commands={"unknown": ""}))
        assert _cfg(resolved)["commands"]["unknown"] == "device_command"
        assert _sorted(_rows(resolved)) == [_row("device_command", "commands.unknown", "disable")]

    with arms.arm("12б L1 {default: device_command}, рецепт unknown: command_refusal → ключа unknown нет; disable"):
        l1 = _commands_l1(tmp_path / "c12b", default="device_command")
        resolved = _resolve(l1, _recipe(commands={"unknown": "command_refusal"}))
        assert "unknown" not in _cfg(resolved)["commands"]
        assert _sorted(_rows(resolved)) == [_row("device_command", "commands.unknown", "disable")]

    with arms.arm('12д1 L1 {default: device_command}, рецепт commands: null → default из L1; ""/commands/invalid'):
        l1 = _commands_l1(tmp_path / "c12d1", default="device_command")
        resolved = _resolve(l1, _recipe(commands=None))
        commands = _cfg(resolved).get("commands")
        assert isinstance(commands, dict) and commands.get("default") == "device_command", commands
        assert _sorted(_rows(resolved)) == [_row("", "commands", "invalid")]

    with arms.arm(
        '12д2 L1 routes {y: command_refusal}, рецепт routes: null → маршрут y из L1; ""/commands.routes/invalid'
    ):
        l1 = _commands_l1(tmp_path / "c12d2", default="device_command", routes={"y": "command_refusal"})
        resolved = _resolve(l1, _recipe(commands={"routes": None}))
        commands = _cfg(resolved).get("commands")
        assert isinstance(commands, dict) and commands.get("routes") == {"y": "command_refusal"}, commands
        assert _sorted(_rows(resolved)) == [_row("", "commands.routes", "invalid")]

    with arms.arm("12е L1 {default: command_refusal, unknown: user_action}, три ключа на защищённые"):
        l1 = _commands_l1(tmp_path / "c12e", default="command_refusal", unknown="user_action")
        resolved = _resolve(
            l1, _recipe(commands={"default": "audit", "unknown": "device_command", "routes": {"x": "device_command"}})
        )
        commands = _cfg(resolved)["commands"]
        assert (commands["default"], commands["unknown"]) == ("command_refusal", "user_action")
        assert "x" not in commands.get("routes", {}), commands
        assert _sorted(_rows(resolved)) == _sorted(
            [
                _row("audit", "commands.default", "invalid"),
                _row("device_command", "commands.unknown", "invalid"),
                _row("device_command", "commands.routes.x", "invalid"),
            ]
        )

    with arms.arm('12ж L1 {default: device_command, unknown: user_action}, рецепт unknown: "" → user_action; invalid'):
        l1 = _commands_l1(tmp_path / "c12z", default="device_command", unknown="user_action")
        resolved = _resolve(l1, _recipe(commands={"unknown": ""}))
        assert _cfg(resolved)["commands"]["unknown"] == "user_action"
        assert _sorted(_rows(resolved)) == [_row("device_command", "commands.unknown", "invalid")]

    with arms.arm("12з L1 {default: device_command, unknown: user_action}, рецепт unknown: 5 → user_action; invalid"):
        l1 = _commands_l1(tmp_path / "c12h", default="device_command", unknown="user_action")
        resolved = _resolve(l1, _recipe(commands={"unknown": 5}))
        assert _cfg(resolved)["commands"]["unknown"] == "user_action"
        assert _sorted(_rows(resolved)) == [_row("device_command", "commands.unknown", "invalid")]

    arms.check()


# ===============================================================================================================
# Литерал 12 (в), (г), КОНТРОЛЬ — цель без маршрута защищённая
# ===============================================================================================================


def test_recipe_route_cannot_leave_protected_default(tmp_path, route_stand, stopped_executor) -> None:
    """Литерал 12 (в), (г), КОНТРОЛЬ: маршрут рецепта не уводит отказ, у которого цель без маршрута — защищённая
    по ``default`` или по ``unknown``; для незащищённой цели маршрут рецепта принимается."""
    arms = _Arms()

    with arms.arm(
        '12в L1 {default: device_command}, рецепт routes {z: ""} → строк нет; отказ z без тега пишется в device_command'
    ):
        l1 = _commands_l1(tmp_path / "d12v", default="device_command")
        resolved = _resolve(l1, _recipe(commands={"routes": {"z": ""}}))
        assert _rows(resolved) == []
        cm, journal = route_stand(resolved)
        _keyed(cm, stopped_executor, "z")
        _refuse(cm, "z")
        assert [r["op"] for r in _flush_read(journal, "device_command")] == ["z"]
        assert _stat(journal, "command_route_off") == 0

    with arms.arm(
        '12г L1 {default: command_refusal, unknown: device_command}, рецепт routes {nosuch: ""} → записан unknown'
    ):
        l1 = _commands_l1(tmp_path / "d12g", default="command_refusal", unknown="device_command")
        resolved = _resolve(l1, _recipe(commands={"routes": {"nosuch": ""}}))
        cm, journal = route_stand(resolved)
        _refuse_unknown(cm, "nosuch")
        records = _flush_read(journal, "device_command")
        assert [(r["op"], r["reason_code"]) for r in records] == [("nosuch", "unknown_command")]
        assert _stat(journal, "command_route_off") == 0

    with arms.arm(
        "12 КОНТРОЛЬ 1: незащищённые цели — значения рецепта приняты, строк нет; отказ z не пишется, route_off 1"
    ):
        l1 = _commands_l1(tmp_path / "d12k1", default="command_refusal", unknown="user_action")
        resolved = _resolve(l1, _recipe(commands={"unknown": "command_refusal", "routes": {"z": ""}}))
        commands = _cfg(resolved)["commands"]
        assert commands["unknown"] == "command_refusal" and commands["routes"] == {"z": ""}, commands
        assert _rows(resolved) == []
        cm, journal = route_stand(resolved)
        _keyed(cm, stopped_executor, "z")
        _refuse(cm, "z")
        for name in ("command_refusal", "user_action", "device_command"):
            assert _flush_read(journal, name) == [], name
        assert _stat(journal, "command_route_off") == 1

    with arms.arm("12 КОНТРОЛЬ 2: L1 {default: device_command}, рецепт unknown: device_command → принято, строк нет"):
        l1 = _commands_l1(tmp_path / "d12k2", default="device_command")
        resolved = _resolve(l1, _recipe(commands={"unknown": "device_command"}))
        assert _cfg(resolved)["commands"]["unknown"] == "device_command"
        assert _rows(resolved) == []

    arms.check()


# ===============================================================================================================
# Литерал 11 и floor_reaches — сверка с полом при сборке журнала
# ===============================================================================================================


def test_journal_clamps_protected_passport_without_resolve(tmp_path, build, route_stand, stopped_executor) -> None:
    """Литерал 11 и floor_reaches: журнал сам сверяет паспорт имени из ``protected_floor`` с полом (без
    ``resolve``): строки слоя ``process``, ``policy_rejected``; пол и ``commands_floor`` доходят из ``resolve``
    до журнала."""
    arms = _Arms()
    floor = {
        "retention_sec": 315360000.0,
        "cap_rows": None,
        "storage": "main",
        "delivery": "sync",
        "queue": 1024,
        "retry": 3,
        "enabled": True,
        "collapse_events": [],
        "collapse_sec": 60.0,
        "exclude_ops": [],
    }
    storages = {"main": {"factory": MEMORY_FACTORY, "config": {}}}

    def config(passports: dict, with_floor: bool = True) -> dict:
        out: dict[str, Any] = {"default_storage": "main", "storages": copy.deepcopy(storages), "journals": passports}
        if with_floor:
            out["protected_floor"] = {"verdict": copy.deepcopy(floor)}
        return out

    given = {
        "verdict": {
            "storage": "main",
            "protected": True,
            "enabled": False,
            "exclude_ops": ["x"],
            "collapse_events": ["set"],
            "retention_sec": 1,
        }
    }

    with arms.arm(
        "11 clamp: record > 0; enabled True, exclude_ops [], collapse_events [], срок 315360000.0; 4 строки process"
    ):
        journal = build(config(copy.deepcopy(given)))
        assert _bounded(lambda: journal.record("verdict", "set")) > 0
        assert _passport(journal, "verdict", "enabled", "exclude_ops", "collapse_events", "retention_sec") == (
            True,
            [],
            [],
            315360000.0,
        )
        assert _stat(journal, "policy_rejected") == 4
        rows = _stat(journal, "rejected_overrides")
        assert _sorted(rows) == _sorted(
            [
                _row("verdict", "enabled", "disable", "process"),
                _row("verdict", "exclude_ops", "invalid", "process"),
                _row("verdict", "collapse_events", "invalid", "process"),
                _row("verdict", "retention_sec", "lower", "process"),
            ]
        )

    with arms.arm("11 плечо: паспорта нет → protected True, policy_rejected 1, строка слоя process"):
        journal = build(config({}))
        assert _passport(journal, "verdict", "protected") == (True,)
        assert _stat(journal, "policy_rejected") == 1
        rows = _stat(journal, "rejected_overrides")
        assert isinstance(rows, list) and [r.get("layer") for r in rows] == ["process"], rows

    with arms.arm("11 КОНТРОЛЬ: без пола паспорт как дан, policy_rejected 0"):
        journal = build(config(copy.deepcopy(given), with_floor=False))
        assert _passport(journal, "verdict", "enabled", "exclude_ops", "collapse_events", "retention_sec") == (
            False,
            ["x"],
            ["set"],
            1,
        )
        assert _stat(journal, "policy_rejected") == 0

    with arms.arm("floor_reaches: policy_rejected 1; отказ x с тегом: 1 в device_command, 0 в command_refusal"):
        l1 = _commands_l1(tmp_path / "f11", default="command_refusal")
        resolved = _resolve(
            l1,
            _recipe(
                journals={"device_command": {"retention_sec": 1}},
                commands={"routes": {"x": "command_refusal"}},
            ),
        )
        cm, journal = route_stand(resolved)
        assert _stat(journal, "policy_rejected") == 1
        _keyed(cm, stopped_executor, "x", observe_tag="device_command")
        _refuse(cm, "x")
        assert [r["op"] for r in _flush_read(journal, "device_command")] == ["x"]
        assert _flush_read(journal, "command_refusal") == []

    arms.check()


# ===============================================================================================================
# Литерал 13 — откат сборки к L1
# ===============================================================================================================


def _counting_storages() -> dict:
    """Хранилища L1 откат-плеч (б), (в): по порядку ``hot``, ``main`` — «счётные»."""
    return {name: {"factory": f"{_HERE}:make_counting", "config": {"label": name}} for name in ("hot", "main")}


def _unprotected_journals() -> dict:
    journals = _l1_journals()
    for passport in journals.values():
        passport.pop("protected", None)
    return journals


def _closes_before_second_open() -> int:
    """Сколько закрытий «счётных» хранилищ случилось до второй сборки. Вторая сборка начинается с первого
    открытия хранилища, уже открывавшегося раньше (первая сборка могла открыть несколько хранилищ подряд)."""
    seen: set = set()
    start = None
    for index, event in enumerate(_EVENTS):
        if event[0] != "open":
            continue
        if event[1] in seen:
            start = index
            break
        seen.add(event[1])
    assert start is not None, f"второй сборки не было: {_EVENTS}"
    return sum(1 for event in _EVENTS[:start] if event[0] == "close")


_ROLLBACK = {"journal": "", "field": "build", "layer": "recipe", "kind": "invalid"}


def test_recipe_build_failure_falls_back_to_l1(tmp_path, build, caplog, monkeypatch) -> None:
    """Литерал 13 (а)-(ж): сборка со слоем выше L1 бросила → журнал из L1, строка отката, одна WARNING с именем
    класса, открытые хранилища закрыты; сборка из L1 бросила — исключение наружу; негодное поле паспорта —
    по полю, без отката; публикация политики и сборка с ``l1_fallback`` дают одну ревизию."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    arms = _Arms()

    def one_rollback_line(start: int, exc_name: str) -> None:
        lines = [line for line in _warnings(caplog, start) if "не удалась" in line]
        assert len(lines) == 1, lines
        assert exc_name in lines[0], lines[0]

    for index, broken in enumerate((None, [], "x")):
        with arms.arm(f"13а storages={broken!r}: журнал из L1, строка отката, WARNING ValueError"):
            l1 = _l1(tmp_path / f"b13a{index}")
            resolved = _resolve(l1, _recipe(storages=broken, journals={"user_action": {"retention_sec": 5}}))
            start = len(caplog.records)
            journal = build(resolved.get("config"))
            assert _passport(journal, "audit", "protected") == (True,)
            assert _passport(journal, "user_action", "retention_sec") == (None,)
            assert _stat(journal, "rejected_overrides") == [_ROLLBACK]
            assert _stat(journal, "policy_rejected") == 1
            one_rollback_line(start, "ValueError")

    with arms.arm(
        "13б не-default хранилище первой попытки закрыто до второй сборки (close 1), журнал из L1, ModuleNotFoundError"
    ):
        l1 = _l1(tmp_path / "b13b", journals=_unprotected_journals(), storages=_counting_storages(), memory=True)
        resolved = _resolve(l1, _recipe(storages={"main": {"factory": "nosuch_mod:make"}}))
        start = len(caplog.records)
        journal = build(resolved.get("config"))
        assert _stat(journal, "rejected_overrides") == [_ROLLBACK]
        assert _stat(journal, "policy_rejected") == 1
        one_rollback_line(start, "ModuleNotFoundError")
        assert _closes_before_second_open() == 1, _EVENTS

    with arms.arm("13в Journal(...) бросил при первой сборке: закрыты оба хранилища (close 2), журнал из L1"):
        _EVENTS.clear()
        l1 = _l1(tmp_path / "b13c", journals=_unprotected_journals(), storages=_counting_storages(), memory=True)
        resolved = _resolve(l1, _recipe(journals={"user_action": {"retention_sec": 5}}))
        real_journal = wiring.Journal
        calls: list[int] = []

        def flaky(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("SECRET-BOOM-4471")
            return real_journal(*args, **kwargs)

        monkeypatch.setattr(wiring, "Journal", flaky)
        start = len(caplog.records)
        try:
            journal = build(resolved.get("config"))
        finally:
            monkeypatch.setattr(wiring, "Journal", real_journal)
        assert len(calls) == 2, calls
        assert _closes_before_second_open() == 2, _EVENTS
        assert _passport(journal, "user_action", "retention_sec") == (None,)
        assert _stat(journal, "rejected_overrides") == [_ROLLBACK]
        one_rollback_line(start, "RuntimeError")
        assert "SECRET-BOOM-4471" not in caplog.text

    with arms.arm("13г main L1 с несуществующей фабрикой: сборка бросает ModuleNotFoundError (как сегодня)"):
        storages = {
            "hot": {"factory": MEMORY_FACTORY, "config": {}},
            "main": {"factory": "nosuch_mod:make", "config": {}},
        }
        l1 = _l1(tmp_path / "b13d", storages=storages)
        resolved = _resolve(l1, _recipe(journals={"user_action": {"retention_sec": 5}}))
        raised: list[str] = []
        try:
            journal = make_journal_sink(copy.deepcopy(_cfg(resolved)))
        except Exception as exc:  # noqa: BLE001
            raised.append(type(exc).__name__)
        else:
            with contextlib.suppress(Exception):
                journal.close()
        assert raised == ["ModuleNotFoundError"], raised

    for label, passport, expected in (
        ("queue 10**20", {"queue": 10**20}, ("queue", 1024)),
        ("retry 11", {"retry": 11}, ("retry", 3)),
    ):
        with arms.arm(f"13д {label}: умолчание поля, passport_bad_values 1, строки отката нет"):
            l1 = _l1(tmp_path / f"b13e_{expected[0]}")
            resolved = _resolve(l1, _recipe(journals={"user_action": dict(passport)}))
            journal = build(resolved.get("config"))
            assert _passport(journal, "user_action", expected[0]) == (expected[1],)
            assert _stat(journal, "passport_bad_values") == 1
            assert _stat(journal, "rejected_overrides") == []
            assert _stat(journal, "policy_rejected") == 0

    with arms.arm("13д КОНТРОЛЬ: queue 2**63 - 1 и retry 10 приняты, passport_bad_values 0"):
        l1 = _l1(tmp_path / "b13e_ok")
        resolved = _resolve(l1, _recipe(journals={"user_action": {"queue": 2**63 - 1, "retry": 10}}))
        journal = build(resolved.get("config"))
        assert _passport(journal, "user_action", "queue", "retry") == (2**63 - 1, 10)
        assert _stat(journal, "passport_bad_values") == 0

    with arms.arm('13е recipe {config: null}, L1 без protected → resolve отдаёт конфиг L1 и строку ""/config/invalid'):
        l1 = _l1(tmp_path / "b13f", journals=_unprotected_journals(), memory=True)
        resolved = _resolve(l1, {"config": None})
        config = _cfg(resolved)
        assert config["journals"] == _unprotected_journals()
        assert config["default_storage"] == "main"
        assert config["storages"] == l1["config"]["storages"]
        assert _sorted(_rows(resolved)) == [_row("", "config", "invalid")]

    with arms.arm("13ж publish_policy по полной секции, затем сборка: policy_current True, строки отката нет"):
        l1 = _l1(tmp_path / "b13g")
        resolved = _resolve(l1, _recipe(journals={"user_action": {"retention_sec": 5}}))
        _bounded(lambda: policy.publish_policy(resolved))
        journal = build(resolved.get("config"))
        assert _bounded(journal.stats)["storages"]["hot"]["policy_current"] is True
        assert _stat(journal, "rejected_overrides") == []

    arms.check()
