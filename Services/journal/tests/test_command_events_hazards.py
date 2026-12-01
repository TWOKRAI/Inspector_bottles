"""Опасности задач 1.3c и 1.3e (автор): наблюдатель отказов не бросает и не теряет счёт.

Нестроковый и необъявленный ``tag``, callback после ``close``, негодный ``ctx``, счётчики из многих
потоков, ссылка на таблицу маршрута без замка, каталог при сбое. Приёмка по контракту — в
``test_command_events.py`` и ``test_command_routes.py``. Ожидаемые значения — литералы.
"""

from __future__ import annotations

import enum
import logging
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
    """Тип ``tag`` фреймворк не проверяет: ``observe`` не бросает, потеря видна в ``command_route_bad``."""
    asked: list[Any] = []
    monkeypatch.setattr(journal, "passport", lambda name: asked.append(name) or {})
    assert observe(journal, "refused", _ctx(tag)) is None
    # Паспорт у нестрокового тега не спрашивают: он давал WARNING со значением тега на каждый отказ.
    assert asked == []

    stats = journal.stats()
    assert (stats["command_route_bad"], stats["bad_records"], stats["command_untagged"]) == (1, 0, 0)
    assert stats["journals"]["verdict"]["accepted"] == 0


def test_none_tag_counts_as_untagged(journal) -> None:
    assert observe(journal, "refused", _ctx(None)) is None

    stats = journal.stats()
    assert (stats["bad_records"], stats["command_untagged"]) == (0, 1)


def test_undeclared_tag_is_not_written_and_counted_as_bad_route(journal) -> None:
    """Необъявленный журнал — негодная цель отказа (1.3e): записи нет, потеря в ``command_route_bad``."""
    assert observe(journal, "refused", _ctx("nobody_declared", {"subject": "S"})) is None

    assert journal.read({"journal": "nobody_declared"})["records"] == []
    stats = journal.stats()
    assert (stats["command_route_bad"], stats["unknown_journal_writes"]) == (1, 0)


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


# --- 1.3e: маршрут отказов -------------------------------------------------------


def _routed(commands: dict, passports: dict | None = None):
    return make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": passports or {"a": {"delivery": "queued"}, "b": {"delivery": "queued"}},
            "commands": commands,
        }
    )


def _written_ops(journal, name: str) -> list[str]:
    assert journal.flush(timeout=5.0)["pending"] == 0
    return [record["op"] for record in journal.read({"journal": name})["records"]]


def _run_threads(count: int, target, threads: list[threading.Thread]) -> None:
    """Запустить и дождаться; потоки кладутся в ``threads`` — по ним тест решает, можно ли ``close``."""
    threads.extend(threading.Thread(target=target, daemon=True) for _ in range(count))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)


def _close_if_finished(journal, threads: list[threading.Thread]) -> None:
    """Зависший поток держит замок журнала: ``close`` повесил бы тест, и он не дошёл бы до отчёта."""
    if not any(thread.is_alive() for thread in threads):
        journal.close()


def test_routes_reference_is_read_once_per_call() -> None:
    """Таблицу меняют между чтениями (1.5a): один вызов видит одну таблицу, а не половину каждой."""
    from Services.journal.command_events import build_routes

    class Swapping:
        """Двойник журнала: каждое чтение ``_routes`` отдаёт следующую таблицу."""

        def __init__(self) -> None:
            self.tables = [build_routes({"default": "first"}), build_routes({"routes": {"recipe.apply": ""}})]
            self.reads = 0
            self.targets: list[Any] = []
            self.written: list[str] = []
            self.off = 0

        @property
        def _routes(self):
            self.reads += 1
            return self.tables[min(self.reads, len(self.tables)) - 1]

        def _command_target(self, target: Any) -> str:
            self.targets.append(target)
            return target

        def _count_command_route_off(self) -> None:
            self.off += 1

        def record(self, journal: str, event: str, /, **fields: Any) -> int:
            self.written.append(journal)
            return 1

    probe = Swapping()
    observe(probe, "refused", _ctx(""))

    assert (probe.reads, probe.targets, probe.written, probe.off) == (1, ["first"], ["first"], 0)


class _NoLock:
    """Любое взятие замка — ошибка."""

    def __enter__(self):
        raise AssertionError("замок на пути выбора годной цели")

    def __exit__(self, *exc_info) -> None:
        return None


@pytest.mark.parametrize(
    ("commands", "tag"),
    [({"routes": {"recipe.apply": "a"}}, ""), ({"default": "a"}, ""), ({}, "a")],
    ids=["route", "default", "tag"],
)
def test_choosing_a_good_target_takes_no_lock(monkeypatch, commands: dict, tag: str) -> None:
    """Отказ исполнителя идёт на потоке ``submit``/``request_stop``: выбор и проверка цели замков не берут."""
    journal = _routed(commands)
    seen: list[str] = []
    try:
        monkeypatch.setattr(journal, "record", lambda *args, **kwargs: seen.append(args[0]) or 1)
        real = (journal._stats_lock, journal._states_lock, journal._gate)
        journal._stats_lock = journal._states_lock = journal._gate = _NoLock()
        try:
            observe(journal, "refused", _ctx(tag))
        finally:
            journal._stats_lock, journal._states_lock, journal._gate = real

        assert seen == ["a"]
    finally:
        journal.close()


def test_table_swapped_under_load_loses_no_refusal() -> None:
    """Дымовой тест замены ссылки под нагрузкой: ни один отказ не пропал и не стал браком.

    Чего НЕ ловит: повторное чтение ``_routes`` за вызов (обе таблицы дают годную цель), половинчатую
    таблицу, и не доказывает, что замена вообще пришлась на середину вызова. Однократное чтение держит
    ``test_routes_reference_is_read_once_per_call``.
    """
    from Services.journal.command_events import build_routes

    journal = _routed({"default": "a"}, {name: {"delivery": "queued", "queue": 10000} for name in ("a", "b")})
    tables = [build_routes({"default": "a"}), build_routes({"default": "b"})]
    stop = threading.Event()

    def swap() -> None:
        turn = 0
        while not stop.is_set():
            turn += 1
            journal._routes = tables[turn % 2]

    swapper = threading.Thread(target=swap, daemon=True)
    threads: list[threading.Thread] = []
    swapper.start()
    try:
        _run_threads(8, lambda: [journal.command_observer("refused", _ctx("")) for _ in range(250)], threads)
        stop.set()
        swapper.join(timeout=20)
        assert not swapper.is_alive()
        assert journal.flush(timeout=10.0)["pending"] == 0
        stats = journal.stats()
        assert stats["journals"]["a"]["accepted"] + stats["journals"]["b"]["accepted"] == 2000
        assert (stats["command_untagged"], stats["command_route_bad"]) == (0, 0)
    finally:
        stop.set()
        swapper.join(timeout=20)
        _close_if_finished(journal, [*threads, swapper])


def test_bad_target_warns_once_and_counts_exactly_from_many_threads(caplog) -> None:
    """Проверка «уже предупреждали» и счётчик — под одним замком: одна строка на цель, счёт точный."""
    journal = _routed({})
    start = threading.Barrier(8)

    def hammer() -> None:
        start.wait(timeout=10)
        for index in range(500):
            journal.command_observer("refused", _ctx("nobody" if index % 2 else 7))

    threads: list[threading.Thread] = []
    try:
        caplog.set_level(logging.WARNING, logger="Services.journal")
        caplog.clear()
        _run_threads(8, hammer, threads)

        lines = [r.getMessage() for r in caplog.records if r.name.startswith("Services.journal")]
        assert len(lines) == 2, lines
        assert journal.stats()["command_route_bad"] == 4000
    finally:
        _close_if_finished(journal, threads)


def test_bad_target_warning_is_logged_outside_the_stats_lock() -> None:
    """Обработчик логов, зовущий ``stats()`` и сам вызывающий отказ, не вешает поток отказа."""
    journal = _routed({})
    seen: list[int] = []

    class Reentrant(logging.Handler):
        def createLock(self) -> None:
            self.lock = None  # замок обработчика у зависшего потока повесил бы logging.shutdown на выходе

        def emit(self, record: logging.LogRecord) -> None:
            seen.append(journal.stats()["command_route_bad"])  # под обычным замком счётчиков здесь тупик
            if len(seen) == 1:
                journal.command_observer("refused", _ctx("nobody"))

    logger = logging.getLogger("Services.journal.journal")
    handler = Reentrant(level=logging.WARNING)
    logger.addHandler(handler)
    threads: list[threading.Thread] = []
    try:
        _run_threads(1, lambda: journal.command_observer("refused", _ctx("nobody")), threads)

        assert seen == [1]
        assert journal.stats()["command_route_bad"] == 2
    finally:
        logger.removeHandler(handler)
        _close_if_finished(journal, threads)


def test_catalog_keeps_commands_when_assembly_fails(monkeypatch) -> None:
    class Broken:
        def __enter__(self):
            raise RuntimeError("сборка каталога")

        def __exit__(self, *exc_info) -> None:
            return None

    journal = _routed({"default": "a", "routes": {"x.y": False}})
    try:
        with monkeypatch.context() as patched:
            patched.setattr(journal, "_states_lock", Broken())
            catalog = journal.journals()

        assert (catalog["journals"], catalog["storages"]) == ({}, {})
        assert catalog["commands"] == {"default": "a", "routes": {"x.y": ""}, "unknown": ""}
    finally:
        journal.close()


def test_refusals_after_close_keep_route_counters() -> None:
    """Callback после ``close``: годная цель — ``rejected_closed``, «не писать» и брак — свои счётчики."""
    journal = _routed({"default": "a", "routes": {"off.cmd": "", "bad.cmd": "nobody"}})
    journal.close()

    for command in ("recipe.apply", "off.cmd", "bad.cmd"):
        assert journal.command_observer("refused", {**_ctx(""), "command": command}) is None

    stats = journal.stats()
    assert stats["journals"]["a"]["rejected_closed"] == 1
    assert (stats["command_route_off"], stats["command_route_bad"], stats["command_untagged"]) == (1, 1, 0)


@pytest.mark.parametrize("command", [["recipe.apply"], {"c": 1}, None, 5], ids=["list", "dict", "none", "int"])
def test_non_string_command_skips_routes_and_does_not_raise(command: Any) -> None:
    """Имя команды не ``str`` (в том числе нехешируемое): таблица не смотрится, дальше ``default``."""
    journal = _routed({"default": "a", "routes": {"recipe.apply": "b"}})
    try:
        assert observe(journal, "refused", {**_ctx(""), "command": command}) is None

        assert len(_written_ops(journal, "a")) == 1
        assert _written_ops(journal, "b") == []
    finally:
        journal.close()


def test_str_enum_target_is_written_under_its_value() -> None:
    """``observe_tag`` из ``str``-Enum (как у ``record``): журнал — по значению, не по ``str(member)``."""

    class Name(str, enum.Enum):
        A = "a"

    journal = _routed({})
    try:
        assert observe(journal, "refused", _ctx(Name.A)) is None

        assert _written_ops(journal, "a") == ["recipe.apply"]
        assert journal.stats()["command_route_bad"] == 0
    finally:
        journal.close()


def test_old_config_form_keeps_commands_and_its_sync_journals_are_unfit(tmp_path) -> None:
    """Старая форма (поправка 62, п. 7): построенные по родам журналы ``sync`` — цель негодна."""
    journal = make_journal_sink(
        {
            "db_path": str(tmp_path / "old.db"),
            "retention_sec": {"verdict": 60},
            "journals": {"refusals": {"delivery": "queued"}},
            "commands": {"routes": {"to.sync": "verdict", "to.queued": "refusals"}},
        }
    )
    try:
        for command in ("to.sync", "to.queued"):
            journal.command_observer("refused", {**_ctx(""), "command": command})

        assert _written_ops(journal, "refusals") == ["to.queued"]
        assert _written_ops(journal, "verdict") == []
        assert journal.stats()["command_route_bad"] == 1
    finally:
        journal.close()


def test_long_bad_target_name_is_cut_in_the_warning(caplog) -> None:
    """Строка WARNING несёт не больше 128 символов имени; счётчик и дедупликация — по полному имени."""
    journal = _routed({})

    def lines() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name.startswith("Services.journal")]

    try:
        caplog.set_level(logging.WARNING, logger="Services.journal")
        caplog.clear()
        for _ in range(2):
            journal.command_observer("refused", _ctx("n" * 5000))

        assert len(lines()) == 1, len(lines())
        assert "n" * 128 in lines()[0]
        assert "n" * 129 not in lines()[0]

        # то же начало, другое имя — своя строка: ключ не обрезается
        journal.command_observer("refused", _ctx("n" * 5001))
        assert len(lines()) == 2
        assert journal.stats()["command_route_bad"] == 3
    finally:
        journal.close()
