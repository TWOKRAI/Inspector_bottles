"""Опасности задачи 1.3c (автор): наблюдатель отказов не бросает и не теряет счёт.

Нестроковый и необъявленный ``tag``, callback после ``close``, негодный ``ctx``, счётчик из многих
потоков. Приёмка по контракту — в ``test_command_events.py``. Ожидаемые значения — литералы.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.managers.observability_wiring import wire_document_sink
from Services.journal import make_journal_sink
from Services.journal.command_events import observe
from Services.journal.wiring import reset_current_journal


@pytest.fixture
def journal():
    built = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": {"verdict": {"delivery": "queued"}},
        }
    )
    try:
        yield built
    finally:
        built.close()
        reset_current_journal()


def _ctx(tag: Any, data: Any = None) -> dict:
    return {
        "command": "recipe.apply",
        "phase": "refused",
        "refused_by": "key_missing",
        "tag": tag,
        "sender": "",
        "data": data,
        "result": None,
        "ok": False,
        "dur_ms": 0.0,
    }


@pytest.mark.parametrize("tag", [123, ["verdict"], {"j": "verdict"}, b"verdict"], ids=["int", "list", "dict", "bytes"])
def test_non_string_tag_does_not_raise_and_is_counted(journal, monkeypatch, tag: Any) -> None:
    """Тип ``tag`` фреймворк не проверяет: ``observe`` не бросает, потеря видна в ``bad_records``."""
    asked: list[Any] = []
    monkeypatch.setattr(journal, "passport", lambda name: asked.append(name) or {})
    assert observe(journal, "refused", _ctx(tag)) is None
    # Паспорт у нестрокового тега не спрашивают: он давал WARNING со значением тега на каждый отказ.
    assert asked == []

    stats = journal.stats()
    assert (stats["bad_records"], stats["command_untagged"]) == (1, 0)
    assert stats["journals"]["verdict"]["accepted"] == 0


def test_none_tag_counts_as_untagged(journal) -> None:
    assert observe(journal, "refused", _ctx(None)) is None

    stats = journal.stats()
    assert (stats["bad_records"], stats["command_untagged"]) == (0, 1)


def test_undeclared_tag_is_written_and_counted_as_unknown(journal) -> None:
    """Необъявленный журнал: паспорт по умолчанию включён — запись идёт и видна в счётчике."""
    assert observe(journal, "refused", _ctx("nobody_declared", {"subject": "S"})) is None

    page = journal.read({"journal": "nobody_declared"})
    assert [(r["event"], r["op"], r["subject"], r["origin"]) for r in page["records"]] == [
        ("refuse", "recipe.apply", "S", "system")
    ]
    assert journal.stats()["unknown_journal_writes"] == 1


def test_callback_after_close_does_not_raise(journal) -> None:
    """``remove_observer`` не ждёт идущих вызовов: фаза может прийти после ``close``."""
    journal.close()

    assert journal.command_observer("refused", _ctx("verdict")) is None
    assert journal.command_observer("refused", _ctx("")) is None

    stats = journal.stats()
    assert stats["journals"]["verdict"]["rejected_closed"] == 1
    assert stats["journals"]["verdict"]["accepted"] == 0
    assert stats["command_untagged"] == 1


class _RaisingData(dict):
    def get(self, key: Any, default: Any = None) -> Any:
        raise RuntimeError("чужой dict бросает")


@pytest.mark.parametrize(
    "ctx",
    [{}, {"tag": "verdict"}, None, _ctx("verdict", _RaisingData(subject="S"))],
    ids=["empty", "tag_only", "not_a_dict", "raising_data"],
)
def test_observer_never_raises_on_broken_ctx(journal, ctx: Any) -> None:
    """Наблюдатель стоит на потоке команды: что бы ни пришло, исключение наружу не выходит."""
    assert journal.command_observer("refused", ctx) is None


@pytest.mark.parametrize("phase", ["received", "finished", "", None])
def test_other_phases_touch_nothing(journal, phase: Any) -> None:
    assert observe(journal, phase, _ctx("verdict")) is None
    assert observe(journal, phase, _ctx("")) is None

    stats = journal.stats()
    assert (stats["command_untagged"], stats["journals"]["verdict"]["accepted"]) == (0, 0)


def test_bad_observe_value_at_boot_warns_and_keeps_switch_on() -> None:
    """Негодное ``commands.observe`` на старте: WARNING без значения, наблюдатели остаются включены."""

    class Svc:
        name = "proc_bad_switch"

        def __init__(self, cm: CommandManager) -> None:
            self.command_manager = cm
            self.warnings: list[str] = []

        def get_config(self, key: str, default: Any = None) -> Any:
            return {"commands": {"observe": "может быть"}} if key == "observability_app" else default

        def _log_info(self, message: Any, **kwargs: Any) -> None:
            return None

        def _log_warning(self, message: Any, **kwargs: Any) -> None:
            self.warnings.append(str(message))

    cm = CommandManager(manager_name="proc_bad_switch")
    assert cm.initialize()
    phases: list[str] = []
    cm.add_observer("probe", lambda phase, ctx: phases.append(phase))
    assert cm.register_command("probe.cmd", lambda data: {"status": "ok"}, metadata={"observe": "full"})
    svc = Svc(cm)

    assert wire_document_sink(svc) is None

    assert svc.warnings == ["[observability] commands.observe не применён (ValidationError)"]
    cm.handle_command({"command": "probe.cmd", "data": {}})
    assert phases == ["received", "finished"]


def test_untagged_counter_exact_from_many_threads(journal) -> None:
    """Отказы идут с потоков команд и исполнителей разом: счётчик под замком."""
    start = threading.Barrier(8)

    def hammer() -> None:
        start.wait(timeout=10)
        for _ in range(500):
            journal.command_observer("refused", _ctx(""))

    threads = [threading.Thread(target=hammer, daemon=True) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert not any(thread.is_alive() for thread in threads)
    assert journal.stats()["command_untagged"] == 4000
