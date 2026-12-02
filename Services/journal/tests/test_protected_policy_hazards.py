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


class _GateDict(dict):
    """``__contains__`` ждёт второй поток до 2 с: без замка оба потока проходят проверку «первый ли» вместе."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Barrier(2)
        self.hits = 0

    def __contains__(self, key: object) -> bool:
        # Ответ берём ДО барьера: иначе поток A успел бы записать ключ раньше проверки потока B.
        result = super().__contains__(key)
        self.hits += 1
        with contextlib.suppress(threading.BrokenBarrierError):
            self.gate.wait(timeout=2.0)
        return result


def test_ignored_route_warns_once_when_two_threads_race(caplog, journals) -> None:
    """Решение Г, детерминированно: два потока отказывают команду ``x`` одновременно. Проверка «первый ли» под
    ``_stats_lock``: второй поток ждёт замок, пока первый стоит в ``__contains__`` (барьер ломается по сроку),
    — ровно одна строка WARNING. Без замка оба прошли бы барьер вместе — две строки."""
    caplog.set_level(logging.WARNING, logger="Services.journal")
    l1 = _l1()
    l1["config"]["journals"]["device_command"]["collapse_events"] = []  # без схлопывания: каждый отказ — запись
    resolved = policy.resolve_journal_config(l1, {"config": {"commands": {"routes": {"x": ""}}}})
    journal = make_journal_sink(copy.deepcopy(resolved["config"]))
    journals.append(journal)
    gate_dict = _GateDict()
    journal._ignored_routes = gate_dict
    ctx = {"command": "x", "tag": "device_command", "refused_by": "key_missing", "data": {}}
    threads = [
        threading.Thread(target=journal.command_observer, args=("refused", dict(ctx)), daemon=True) for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10.0)
    assert not any(thread.is_alive() for thread in threads)
    lines = [line for line in _warnings(caplog) if "не читается" in line]
    assert gate_dict.hits == 2, gate_dict.hits  # подмена сработала: оба потока дошли до проверки
    assert len(lines) == 1, lines
    assert _bounded(journal.journals)["commands"]["ignored"] == {"x": "device_command"}
    assert _bounded(lambda: journal.flush(timeout=5.0))["pending"] == 0
    assert _bounded(journal.stats)["journals"]["device_command"]["written"] == 2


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


# -- ревью 1: имена не str, огромные числа, вторая линия (сверка в журнале) -----------------------------------


def _one_journal_l1(journals: dict) -> dict:
    return {
        "factory": SINK_FACTORY,
        "config": {
            "default_storage": "main",
            "storages": {"main": {"factory": MEMORY_FACTORY, "config": {}}},
            "journals": journals,
        },
    }


@pytest.mark.parametrize("recipe_key", [123, "123"])
def test_non_str_journal_name_is_still_guarded(recipe_key, journals) -> None:
    """Защищённый журнал с ключом 123 в L1: рецепт с ключом 123 или "123" не понижает срок; имя — "123"."""
    l1 = _one_journal_l1({123: {"protected": True, "retention_sec": 100}})
    resolved = policy.resolve_journal_config(l1, {"config": {"journals": {recipe_key: {"retention_sec": 1}}}})
    config = resolved["config"]
    assert config["journals"] == {"123": {"protected": True, "retention_sec": 100}}
    assert config["rejected_overrides"] == [
        {"journal": "123", "field": "retention_sec", "layer": "recipe", "kind": "lower"}
    ]
    assert config["protected_floor"]["123"]["retention_sec"] == 100.0
    journal = make_journal_sink(copy.deepcopy(config))
    journals.append(journal)
    assert journal.passport("123")["retention_sec"] == 100


def test_int_and_str_name_collision_last_wins_like_sink(journals) -> None:
    """Совпали после приведения к ``str`` — берётся последний по порядку ключ, как у стока (``_clean_journals``)."""
    protected_last = _one_journal_l1({123: {"retention_sec": 5}, "123": {"protected": True, "retention_sec": 100}})
    resolved = policy.resolve_journal_config(protected_last, {"config": {"journals": {"123": {"retention_sec": 1}}}})
    assert resolved["config"]["journals"] == {"123": {"protected": True, "retention_sec": 100}}
    assert resolved["config"]["rejected_overrides"] == [
        {"journal": "123", "field": "retention_sec", "layer": "recipe", "kind": "lower"}
    ]
    plain_last = _one_journal_l1({"123": {"protected": True, "retention_sec": 100}, 123: {"retention_sec": 5}})
    resolved = policy.resolve_journal_config(plain_last, {"config": {"journals": {"123": {"retention_sec": 1}}}})
    assert resolved["config"]["journals"] == {"123": {"retention_sec": 1}}
    assert "rejected_overrides" not in resolved["config"] and "protected_floor" not in resolved["config"]
    journal = make_journal_sink(copy.deepcopy(plain_last["config"]))  # сток видит то же: последний ключ
    journals.append(journal)
    assert journal.passport("123")["protected"] is False


@pytest.mark.parametrize(
    ("huge", "retention_rows"),
    [
        (10**308, []),
        (10**309, [{"journal": "audit", "field": "retention_sec", "layer": "recipe", "kind": "invalid"}]),
        (10**400, [{"journal": "audit", "field": "retention_sec", "layer": "recipe", "kind": "invalid"}]),
    ],
)
def test_huge_limits_never_raise(huge, retention_rows) -> None:
    """Огромное целое в сроке или потолке — не исключение: потолок защищённого — повышение, срок не ``float`` —
    ``invalid``; у незащищённого — как дан."""
    given = {"audit": {"cap_rows": huge}, "user_action": {"cap_rows": huge, "retention_sec": huge}}
    resolved = policy.resolve_journal_config(_l1(), {"config": {"journals": given}})
    config = resolved["config"]
    assert config["journals"]["audit"]["cap_rows"] == huge
    assert (config["journals"]["user_action"]["cap_rows"], config["journals"]["user_action"]["retention_sec"]) == (
        huge,
        huge,
    )
    assert "rejected_overrides" not in config
    resolved = policy.resolve_journal_config(_l1(), {"config": {"journals": {"audit": {"retention_sec": huge}}}})
    assert resolved["config"].get("rejected_overrides", []) == retention_rows


def test_huge_l1_cap_and_lower_recipe(journals) -> None:
    """L1 ``cap_rows`` ``10**400``, рецепт 5 — понижение: строка ``lower``, потолок L1; журнал собирается."""
    l1 = _l1()
    l1["config"]["journals"]["audit"]["cap_rows"] = 10**400
    resolved = policy.resolve_journal_config(l1, {"config": {"journals": {"audit": {"cap_rows": 5}}}})
    assert resolved["config"]["journals"]["audit"]["cap_rows"] == 10**400
    assert resolved["config"]["rejected_overrides"] == [
        {"journal": "audit", "field": "cap_rows", "layer": "recipe", "kind": "lower"}
    ]
    journal = make_journal_sink(copy.deepcopy(resolved["config"]))
    journals.append(journal)
    assert journal.passport("audit")["cap_rows"] == 10**400
    assert _bounded(journal.stats)["policy_rejected"] == 1


def _floor_config(floor: dict, passport: dict) -> dict:
    return {
        "default_storage": "main",
        "storages": {name: {"factory": MEMORY_FACTORY, "config": {}} for name in ("main", "hot")},
        "journals": {"v": passport},
        "protected_floor": {"v": floor},
    }


def _process_rows(*pairs: tuple[str, str]) -> list[dict]:
    return sorted(
        ({"journal": "v", "field": field, "layer": "process", "kind": kind} for field, kind in pairs),
        key=lambda row: row["field"],
    )


def test_journal_returns_every_floor_field_with_process_row(journals) -> None:
    """Вторая линия: паспорт отличается от пола в каждом из 10 полей и в ``protected`` — журнал берёт каждое из
    пола, по строке слоя ``process`` на поле, ``policy_rejected`` 11."""
    floor = {
        "retention_sec": 1000.0,
        "cap_rows": 100,
        "storage": "main",
        "delivery": "queued",
        "queue": 4096,
        "retry": 5,
        "enabled": True,
        "collapse_events": ["refuse"],
        "collapse_sec": 30.0,
        "exclude_ops": ["jog"],
    }
    passport = {
        "storage": "hot",
        "delivery": "sync",
        "queue": 10,
        "retry": 0,
        "enabled": False,
        "collapse_events": ["set"],
        "collapse_sec": 5.0,
        "exclude_ops": ["x"],
        "retention_sec": 1,
        "cap_rows": 1,
        "protected": False,
    }
    journal = make_journal_sink(_floor_config(copy.deepcopy(floor), passport))
    journals.append(journal)
    got = journal.passport("v")
    assert {key: got[key] for key in floor} == {
        "retention_sec": 1000.0,
        "cap_rows": 100,
        "storage": "main",
        "delivery": "queued",
        "queue": 4096,
        "retry": 5,
        "enabled": True,
        "collapse_events": ["refuse"],
        "collapse_sec": 30.0,
        "exclude_ops": ["jog"],
    }
    assert got["protected"] is True
    stats = _bounded(journal.stats)
    assert stats["policy_rejected"] == 11
    assert sorted(stats["rejected_overrides"], key=lambda row: row["field"]) == _process_rows(
        ("retention_sec", "lower"),
        ("cap_rows", "lower"),
        ("storage", "invalid"),
        ("delivery", "invalid"),
        ("queue", "invalid"),
        ("retry", "invalid"),
        ("enabled", "disable"),
        ("collapse_events", "invalid"),
        ("collapse_sec", "invalid"),
        ("exclude_ops", "invalid"),
        ("protected", "unprotect"),
    )


@pytest.mark.parametrize(
    ("floor_limits", "given", "expected", "rows"),
    [
        ((None, None), (1, 5), (None, None), [("retention_sec", "lower"), ("cap_rows", "lower")]),
        ((100.0, 10), (200, 20), (200, 20), []),
        ((100.0, 10), (None, None), (None, None), []),
    ],
)
def test_journal_limits_none_is_widest(floor_limits, given, expected, rows, journals) -> None:
    """Вторая линия, срок и потолок: ``None`` — +∞. Пол ``None`` и паспорт 1 / 5 — из пола (``None``), строки
    ``lower``; повышение и ``None`` в паспорте остаются без строк."""
    floor = {
        "retention_sec": floor_limits[0],
        "cap_rows": floor_limits[1],
        "storage": "main",
        "delivery": "sync",
        "queue": 1024,
        "retry": 3,
        "enabled": True,
        "collapse_events": [],
        "collapse_sec": 60.0,
        "exclude_ops": [],
    }
    passport = {"storage": "main", "protected": True, "retention_sec": given[0], "cap_rows": given[1]}
    journal = make_journal_sink(_floor_config(floor, passport))
    journals.append(journal)
    got = journal.passport("v")
    assert (got["retention_sec"], got["cap_rows"]) == expected
    stats = _bounded(journal.stats)
    assert sorted(stats["rejected_overrides"], key=lambda row: row["field"]) == _process_rows(*rows)
    assert stats["policy_rejected"] == len(rows)
