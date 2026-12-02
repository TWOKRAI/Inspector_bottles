"""Опасные места задачи 1.5a (тесты автора): гонка набора непрочитанных маршрутов, нехешируемый ``tag``,
откат сборки, чистота разрешения, негодный пол, порядок сверки ``unknown`` после ``default``.

Ожидаемые значения — литералы ``contract/protection.md``; хранилища — в памяти, cwd — пустой подкаталог.
"""

from __future__ import annotations

import contextlib
import copy
import itertools
import logging
import threading
from collections.abc import Callable
from typing import Any

import pytest

from Services.journal import make_journal_sink, policy, wiring
from Services.journal.memory_storage import MemoryStorage
from Services.journal.wiring import reset_current_journal

SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
MEMORY_FACTORY = "Services.journal.memory_storage:make"
_HERE = "Services.journal.tests.test_protected_policy_hazards"
_ROLLBACK = {"journal": "", "field": "build", "layer": "recipe", "kind": "invalid"}

_EVENTS: list[tuple[str, str, int]] = []
_SEQ = itertools.count(1)


class _CountingStorage(MemoryStorage):
    def __init__(self, label: str) -> None:
        super().__init__()
        self.label = label
        self.number = next(_SEQ)
        _EVENTS.append(("open", label, self.number))

    def close(self) -> None:
        _EVENTS.append(("close", self.label, self.number))
        super().close()


def make_counting(config: dict) -> _CountingStorage:
    return _CountingStorage(str(config.get("label", "")))


def _bounded(call: Callable[[], Any], timeout: float = 20.0) -> Any:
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
    return box.get("value")


@pytest.fixture(autouse=True)
def _own_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    _EVENTS.clear()
    yield
    _EVENTS.clear()
    reset_current_journal()


@pytest.fixture
def journals():
    built: list[Any] = []
    yield built
    for journal in built:
        with contextlib.suppress(Exception):
            _bounded(journal.close)


def _passports() -> dict:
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


def _l1(**extra: Any) -> dict:
    config: dict[str, Any] = {
        "default_storage": "main",
        "storages": {name: {"factory": MEMORY_FACTORY, "config": {}} for name in ("main", "hot")},
        "journals": _passports(),
        "commands": {"default": "command_refusal"},
    }
    config.update(extra)
    return {"factory": SINK_FACTORY, "config": config}


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name.startswith("Services.journal") and r.levelno == logging.WARNING
    ]


def test_ignored_route_warns_once_under_concurrent_refusals(caplog, journals) -> None:
    """Решение Г: 8 потоков по 50 отказов команды с защищённой целью — ровно одна строка WARNING, набор
    ``ignored`` — одна команда; все 400 отказов записаны в защищённый журнал."""
    caplog.set_level(logging.WARNING, logger="Services.journal")
    l1 = _l1()
    l1["config"]["journals"]["device_command"]["collapse_events"] = []  # без схлопывания: каждый отказ — запись
    resolved = policy.resolve_journal_config(l1, {"config": {"commands": {"routes": {"x": ""}}}})
    journal = make_journal_sink(copy.deepcopy(resolved["config"]))
    journals.append(journal)
    ctx = {"command": "x", "tag": "device_command", "refused_by": "key_missing", "data": {}}
    start = threading.Barrier(8)

    def worker() -> None:
        start.wait(5.0)
        for _ in range(50):
            journal.command_observer("refused", dict(ctx))

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20.0)
    assert not any(thread.is_alive() for thread in threads)
    lines = [line for line in _warnings(caplog) if "не читается" in line]
    assert len(lines) == 1, lines
    assert _bounded(journal.journals)["commands"]["ignored"] == {"x": "device_command"}
    outcome = _bounded(lambda: journal.flush(timeout=5.0))
    assert outcome["pending"] == 0
    assert _bounded(journal.stats)["journals"]["device_command"]["written"] == 400


def test_unhashable_tag_with_protected_floor_counts_bad_target(caplog, journals) -> None:
    """Защищённой бывает только цель ``str``: нехешируемый ``tag`` при поле не бросает ``TypeError`` (иначе его
    проглотил бы наблюдатель и отказ пропал), а идёт прежним путём — ``command_route_bad`` +1."""
    caplog.set_level(logging.WARNING, logger="Services.journal")
    resolved = policy.resolve_journal_config(_l1(), None)
    journal = make_journal_sink(copy.deepcopy(resolved["config"]))
    journals.append(journal)
    before = _bounded(journal.stats)["command_route_bad"]
    journal.command_observer("refused", {"command": "x", "tag": ["device_command"], "refused_by": "key_missing"})
    assert _bounded(journal.stats)["command_route_bad"] == before + 1
    assert not [line for line in _warnings(caplog) if "не отработал" in line]


def test_commands_floor_false_means_do_not_write(journals) -> None:
    """``commands_floor[c] is False`` — «не писать»: ``command_route_off`` 1, записи нет ни в одном журнале."""
    resolved = policy.resolve_journal_config(_l1(commands={"default": "command_refusal", "routes": {"x": False}}), None)
    assert resolved["config"]["commands_floor"] == {"x": False}
    journal = make_journal_sink(copy.deepcopy(resolved["config"]))
    journals.append(journal)
    journal.command_observer("refused", {"command": "x", "tag": "device_command", "refused_by": "key_missing"})
    stats = _bounded(journal.stats)
    assert stats["command_route_off"] == 1
    assert stats["journals"]["device_command"]["written"] == 0
    assert stats["journals"]["command_refusal"]["written"] == 0


def test_rollback_closes_first_attempt_and_names_only_class(caplog, monkeypatch, journals) -> None:
    """Откат: ``Journal(...)`` бросил раз — оба хранилища первой попытки закрыты до первого открытия второй,
    журнал из L1 (срок ``user_action`` не применён), строка отката, одна WARNING с ``RuntimeError`` без сообщения."""
    caplog.set_level(logging.WARNING, logger="Services.journal")
    storages = {name: {"factory": f"{_HERE}:make_counting", "config": {"label": name}} for name in ("hot", "main")}
    l1 = _l1(storages=storages)
    for passport in l1["config"]["journals"].values():
        passport.pop("protected", None)
    resolved = policy.resolve_journal_config(l1, {"config": {"journals": {"user_action": {"retention_sec": 5}}}})
    real = wiring.Journal
    calls: list[int] = []

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("SECRET-4471")
        return real(*args, **kwargs)

    monkeypatch.setattr(wiring, "Journal", flaky)
    journal = make_journal_sink(copy.deepcopy(resolved["config"]))
    journals.append(journal)
    second_build = [i for i, e in enumerate(_EVENTS) if e[0] == "open"][2]  # первая попытка открыла два
    assert [e[0] for e in _EVENTS[:second_build]] == ["open", "open", "close", "close"], _EVENTS
    assert journal.passport("user_action")["retention_sec"] is None
    assert _bounded(journal.stats)["rejected_overrides"] == [_ROLLBACK]
    lines = [line for line in _warnings(caplog) if "не удалась" in line]
    assert len(lines) == 1 and "RuntimeError" in lines[0], lines
    assert "SECRET-4471" not in caplog.text


def test_rollback_of_rollback_raises_and_closes_both_attempts(monkeypatch) -> None:
    """Сборка из L1 тоже бросила — её исключение наружу; хранилища обеих попыток закрыты (4 закрытия)."""
    storages = {name: {"factory": f"{_HERE}:make_counting", "config": {"label": name}} for name in ("hot", "main")}
    resolved = policy.resolve_journal_config(
        _l1(storages=storages), {"config": {"journals": {"user_action": {"retention_sec": 5}}}}
    )

    def always(*args: Any, **kwargs: Any) -> Any:
        raise KeyError("boom")

    monkeypatch.setattr(wiring, "Journal", always)
    with pytest.raises(KeyError):
        make_journal_sink(copy.deepcopy(resolved["config"]))
    assert sum(1 for e in _EVENTS if e[0] == "open") == 4
    assert sum(1 for e in _EVENTS if e[0] == "close") == 4


def test_resolve_is_pure_with_refusals() -> None:
    """Входы не меняются и тогда, когда отказы возвращают значения L1 на место (``_restore``)."""
    l1 = _l1()
    recipe = {"config": {"journals": {"device_command": {"exclude_ops": ["move"]}}, "commands": None}}
    l1_copy, recipe_copy = copy.deepcopy(l1), copy.deepcopy(recipe)
    resolved = policy.resolve_journal_config(l1, recipe)
    assert len(resolved["config"]["rejected_overrides"]) == 2
    assert (l1, recipe) == (l1_copy, recipe_copy)


def test_journal_passport_does_not_hold_caller_floor_list(journals) -> None:
    """Пол несёт списки: паспорт, взятый из пола при сборке, — копия. ``JournalSinkConfig`` держит списки пола
    вызывающего по ссылке, ``model_copy`` их не разбирает — без копии правка конфига вызывающего после сборки
    поменяла бы паспорт журнала."""
    floor = {
        "retention_sec": None,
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
    config = {
        "default_storage": "main",
        "storages": {"main": {"factory": MEMORY_FACTORY, "config": {}}},
        "journals": {"verdict": {"protected": True, "exclude_ops": ["x"], "collapse_events": ["set"]}},
        "protected_floor": {"verdict": floor},
    }
    journal = make_journal_sink(config)
    journals.append(journal)
    assert journal.passport("verdict")["exclude_ops"] == []
    floor["exclude_ops"].append("leak")
    floor["collapse_events"].append("leak")
    passport = journal.passport("verdict")
    assert (passport["exclude_ops"], passport["collapse_events"]) == ([], [])


def test_junk_floor_does_not_break_factory(journals) -> None:
    """Не-dict ``protected_floor`` — журнал собран, пола нет; не-dict элемент пола — имя всё равно защищено."""
    base = copy.deepcopy(_l1()["config"])
    base["journals"]["audit"]["protected"] = False
    journal = make_journal_sink({**base, "protected_floor": "junk"})
    journals.append(journal)
    assert journal.passport("audit")["protected"] is False
    assert _bounded(journal.stats)["policy_rejected"] == 0
    journal = make_journal_sink({**base, "protected_floor": {"audit": None}})
    journals.append(journal)
    assert journal.passport("audit")["protected"] is True
    assert _bounded(journal.stats)["rejected_overrides"] == [
        {"journal": "audit", "field": "protected", "layer": "process", "kind": "unprotect"}
    ]


def test_unknown_checked_after_default_gives_one_row() -> None:
    """Отказ ``default`` сверяется первым: ``unknown`` без своего значения его не повторяет — одна строка."""
    resolved = policy.resolve_journal_config(_l1(), {"config": {"commands": {"default": "audit"}}})
    assert resolved["config"]["commands"] == {"default": "command_refusal"}
    assert resolved["config"]["rejected_overrides"] == [
        {"journal": "audit", "field": "commands.default", "layer": "recipe", "kind": "invalid"}
    ]


def test_recipe_rows_and_same_factory_are_not_refusals() -> None:
    """Строки отказа рецепта не берутся из входа; та же фабрика в рецепте — не отказ; без рецепта нет отката."""
    resolved = policy.resolve_journal_config(
        _l1(), {"factory": SINK_FACTORY, "config": {"rejected_overrides": [{"journal": "audit"}]}}
    )
    assert "rejected_overrides" not in resolved["config"]
    assert "l1_fallback" in resolved["config"]
    alone = policy.resolve_journal_config(_l1(), None)
    assert "l1_fallback" not in alone["config"] and "rejected_overrides" not in alone["config"]
