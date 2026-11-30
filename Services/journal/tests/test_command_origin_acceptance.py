"""Приёмка задачи 1.3g (слепой RED): вход (``origin``) и отправитель (``author``) команды в журнале.

Источники: ``plans/2026-11-27_journal-unified-service/contract-v1.md``, «Дополнения поправки 92» и
«Дополнения поправки 93» (новее). Написано до реализации. Ожидаемые значения — литералы. Процесс окна
назван ``w1``, а не ``gui``: перестановка ``origin`` и ``author`` видна.

Настоящие: билдеры конверта, ``CommandSender``, ``SocketBridgeAdapter``, ``CommandManager``,
``KeyedExecutor``, ``Journal`` (память), ``ProcessManagerProcess._handle_process_command`` и
``_cmd_process_relay``, ``RouterManager``, ``ProcessCommunication``, ``ObservabilityAudit`` через шов.

Дублёры и что они заменяют:

* ``_Window`` — транспорт процесса окна: складывает то, что ушло бы в ``send_message`` или
  ``router.request``;
* ``_HostRouter`` — ``RouterManager`` хоста сокета: ``request`` отдаёт копию сообщения прямо в
  ``CommandManager`` цели (вместо очередей и ожидания ответа);
* ``_Bus`` — ``queue_registry`` с межпроцессными очередями: копия билета в список по имени процесса;
* ``_Registry`` — реестр процессов PM (``shared_resources``): знает одну цель;
* PM собран через ``__new__`` (без старта процесса), ``process.relay`` зарегистрирован без исполнителя
  ``pm-transition-gate``;
* ``_AuditSvc`` — процесс для шва документов: плоский конфиг и имя.
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.frontend_module.bridge.command_sender import CommandSender
from multiprocess_framework.modules.message_module import (
    build_command_message,
    build_system_command_message,
)
from multiprocess_framework.modules.process_manager_module.process.process_manager_process import (
    ProcessManagerProcess,
)
from multiprocess_framework.modules.process_module.communication.process_communication import (
    ProcessCommunication,
)
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    unwire_document_sink,
    wire_document_sink,
)
from multiprocess_framework.modules.router_module.adapters.socket_bridge_adapter import SocketBridgeAdapter
from multiprocess_framework.modules.router_module.core.router_manager import RouterManager
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor
from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

MEMORY_FACTORY = "Services.journal.memory_storage:make"
COMMAND = "robot.move"  # команда с исполнителем и ключом data["robot"]: без ключа — отказ key_missing
_NO_KEY = "<нет ключа>"


def _bounded(call: Callable[[], Any], timeout: float = 10.0) -> Any:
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


@pytest.fixture(scope="module")
def stopped_executor():
    """Настоящий ``KeyedExecutor`` после ``request_stop``: до ``submit`` отказ ``key_missing`` не доходит."""
    workers = WorkerManager("wm-command-origin")
    workers.initialize()
    executor = KeyedExecutor("stopped-origin", worker_manager=workers)
    executor.request_stop()
    try:
        yield executor
    finally:
        executor.shutdown(time.monotonic() + 2.0)
        workers.shutdown()


@pytest.fixture
def stand(stopped_executor):
    """Настоящие ``CommandManager`` цели (с командой ``robot.move``) и ``Journal``-наблюдатель."""
    journals: list[Any] = []

    def build(**passport: Any) -> tuple[CommandManager, Any]:
        journal = make_journal_sink(
            {
                "default_storage": "mem",
                "storages": {"mem": {"factory": MEMORY_FACTORY, "config": {}}},
                "journals": {"verdict": {"delivery": "queued", **passport}},
                "commands": {"default": "verdict"},
            }
        )
        journals.append(journal)
        cm = _command_manager()
        cm.add_observer("documents", journal.command_observer)
        assert cm.register_command(COMMAND, lambda data: {"status": "ok"}, executor=stopped_executor, key_from="robot")
        return cm, journal

    try:
        yield build
    finally:
        for journal in journals:
            _bounded(journal.close)
        reset_current_journal()


def _command_manager() -> CommandManager:
    cm = CommandManager(manager_name="proc_cmd")
    assert cm.initialize()
    return cm


def _records(journal: Any, name: str = "verdict") -> list[dict]:
    outcome = _bounded(lambda: journal.flush(timeout=5.0))
    assert outcome["pending"] == 0, outcome
    page = journal.read({"journal": name})
    assert page["error"] is None, page
    return page["records"]


def _who(journal: Any) -> list[tuple[str, str]]:
    """``(origin, author)`` записей отказов по порядку."""
    return [(r["origin"], r["author"]) for r in _records(journal)]


def _handle(cm: CommandManager, message: dict) -> Any:
    return _bounded(lambda: cm.handle_command(message))


def _refuse(cm: CommandManager, command: str = COMMAND, **top: Any) -> None:
    """Команда без ключа (``data == {}``) с заданными ключами верха сообщения."""
    _handle(cm, {"command": command, "data": {}, **top})


class _Window:
    """Процесс окна ``w1``: транспорт заменён списками отправленного."""

    name = "w1"

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.requested: list[dict] = []
        self.router_manager = SimpleNamespace(request=self._request)

    def send_message(self, target: str, msg: dict) -> None:
        self.sent.append(copy.deepcopy(msg))

    def _request(self, msg: dict, timeout: float = 5.0) -> dict:
        self.requested.append(copy.deepcopy(msg))
        return {"success": True}


class _HostRouter:
    """Хост сокета: ``request`` зовёт ``CommandManager`` цели с копией сообщения."""

    process = SimpleNamespace(name="ProcessManager")

    def __init__(self, cm: CommandManager) -> None:
        self._cm = cm
        self.responses: list[dict] = []

    def request(self, msg: dict, timeout: float = 5.0) -> Any:
        return self._cm.handle_command(copy.deepcopy(msg))

    def send(self, response: dict) -> dict:
        self.responses.append(response)
        return {"status": "success"}


class _Bus:
    """Межпроцессные очереди (``queue_registry``): копия билета в список по имени процесса."""

    def __init__(self) -> None:
        self.queues: dict[str, list[dict]] = {}

    def send_to_queue(self, process: str, qtype: str, msg: dict, *args: Any, **kwargs: Any) -> bool:
        self.queues.setdefault(process, []).append(copy.deepcopy(msg))
        return True

    def take(self, process: str) -> dict:
        waiting = self.queues.get(process, [])
        assert waiting, f"в очереди {process!r} пусто; очереди: { {k: len(v) for k, v in self.queues.items()} }"
        return waiting.pop(0)


class _Registry:
    """Реестр процессов PM: зарегистрирована только названная цель."""

    def __init__(self, *names: str) -> None:
        self._names = set(names)

    def get_process_data(self, name: str) -> Any:
        return SimpleNamespace(name=name) if name in self._names else None


def _pm(command_manager: CommandManager, router: Any, **attrs: Any) -> ProcessManagerProcess:
    """Настоящий класс PM без старта процесса: только то, что читают два обработчика."""
    pm = ProcessManagerProcess.__new__(ProcessManagerProcess)
    pm.name = "ProcessManager"
    pm.command_manager = command_manager
    pm.router_manager = router
    for log in ("_log_info", "_log_warning", "_log_error", "_log_debug"):
        setattr(pm, log, lambda *a, **kw: None)
    for key, value in attrs.items():
        setattr(pm, key, value)
    return pm


# ---------------------------------------------------------------------------
# 1. метка в конверте
# ---------------------------------------------------------------------------


def test_gui_sender_stamps_gui() -> None:
    """Билдеры: ``origin`` сразу после ``data``, без аргумента ключа нет; ``CommandSender`` ставит ``gui``."""
    head = ["type", "command", "data_type", "sender", "targets", "data"]
    tail = ["request_id", "reply_to"]
    reply = {"request_id": "r1", "reply_to": "w1"}

    # без аргумента — форма прежняя
    assert list(build_command_message("cam_x", "a.b", {}, sender="w1")) == head
    assert list(build_command_message("cam_x", "a.b", {}, sender="w1", **reply)) == head + tail
    assert list(build_system_command_message({"cmd": "a.b"}, sender="w1")) == head
    assert list(build_system_command_message({"cmd": "a.b"}, sender="w1", **reply)) == head + tail

    # с аргументом — ключ сразу после data
    direct = build_command_message("cam_x", "a.b", {}, sender="w1", origin="line", **reply)
    system = build_system_command_message({"cmd": "a.b"}, sender="w1", origin="line", **reply)
    assert list(direct) == head + ["origin"] + tail
    assert list(system) == head + ["origin"] + tail
    assert (direct["origin"], system["origin"]) == ("line", "line")
    assert "origin" not in direct["data"] and "origin" not in system["data"]

    window = _Window()
    sender = CommandSender(window)
    sender.send_command("w1", "a.own", {})  # свой процесс
    sender.send_command("cam_x", "a.foreign", {})  # чужой — через process.relay
    sender.send_system_command({"cmd": "a.system"})
    _bounded(lambda: sender.request_command("cam_x", "a.request", {}))
    _bounded(lambda: sender.request_system_command({"cmd": "a.request_system"}))

    own, relay, system_sent = window.sent
    request, request_system = window.requested
    inner = relay["data"]["inner_message"]
    assert (relay["command"], relay["data"]["cmd"], inner["command"]) == (
        "process.command",
        "process.relay",
        "a.foreign",
    )
    marks = {
        "own": own.get("origin", _NO_KEY),
        "relay_envelope": relay.get("origin", _NO_KEY),
        "relay_inner": inner.get("origin", _NO_KEY),
        "system": system_sent.get("origin", _NO_KEY),
        "request": request.get("origin", _NO_KEY),
        "request_system": request_system.get("origin", _NO_KEY),
    }
    assert marks == {
        "own": "gui",
        "relay_envelope": "gui",
        "relay_inner": "gui",
        "system": "gui",
        "request": "gui",
        "request_system": "gui",
    }
    for message in (own, relay, inner, system_sent, request, request_system):
        assert "origin" not in message["data"], message

    # аргумент конструктора, а не литерал в методах
    other = _Window()
    CommandSender(other, origin="panel").send_command("w1", "a.own", {})
    assert other.sent[0]["origin"] == "panel"


# ---------------------------------------------------------------------------
# 2. сокет
# ---------------------------------------------------------------------------


def test_socket_path_end_to_end(stand) -> None:
    """Сокет заполняет пустую метку именем своего канала и не перетирает метку клиента."""
    cm, journal = stand()
    host = _HostRouter(cm)
    adapter = SocketBridgeAdapter(host, "backend_ctl")

    unmarked = build_command_message("cam_x", COMMAND, {}, sender="backend_ctl", request_id="r1")
    _bounded(lambda: adapter.on_inbound(unmarked))
    marked = build_command_message("cam_x", COMMAND, {}, sender="backend_ctl", request_id="r2")
    marked["origin"] = "gui"  # клиент поставил метку сам
    _bounded(lambda: adapter.on_inbound(marked))
    # имя канала отличается от имени отправителя: метка берётся из канала
    other = build_command_message("cam_x", COMMAND, {}, sender="backend_ctl", request_id="r3")
    _bounded(lambda: SocketBridgeAdapter(host, "gateway_two").on_inbound(other))

    assert [r["result"]["error"] for r in host.responses] == ["key_missing"] * 3  # все три дошли до цели
    assert _who(journal) == [
        ("backend_ctl", "backend_ctl"),
        ("gui", "backend_ctl"),
        ("gateway_two", "backend_ctl"),
    ]


# ---------------------------------------------------------------------------
# 3. ctx наблюдателя
# ---------------------------------------------------------------------------


def test_ctx_origin_and_author(stand) -> None:
    """``ctx["origin"]`` — только ``str``; ``ctx["sender"]`` — ``author``, иначе ``sender``, иначе ``""``."""
    cm, _journal = stand()
    seen: list[tuple[Any, Any]] = []
    cm.add_observer("spy", lambda phase, ctx: seen.append((ctx.get("origin", _NO_KEY), ctx["sender"])))

    _refuse(cm, sender="w1", origin="gui")
    _refuse(cm, sender="w1", origin=5)
    _refuse(cm, sender="w1")
    _refuse(cm, sender="ProcessManager", author="w1", origin="gui")
    _refuse(cm, sender="w1", author=7)
    _refuse(cm, sender=7, author=7)
    _refuse(cm, author="w1")

    assert seen == [
        ("gui", "w1"),
        ("", "w1"),
        ("", "w1"),
        ("gui", "w1"),
        ("", "w1"),
        ("", ""),
        ("", "w1"),
    ]


# ---------------------------------------------------------------------------
# 4, 5. запись отказа
# ---------------------------------------------------------------------------


def test_refusal_origin_is_input_author_is_sender(stand) -> None:
    cm, journal = stand()

    _refuse(cm, sender="w1", origin="gui")

    [record] = _records(journal)
    assert record["reason_code"] == "key_missing"
    assert (record["origin"], record["author"]) == ("gui", "w1")


def test_no_mark_is_system_empty_author(stand) -> None:
    """Нет метки и нет отправителя — ``system`` и пустой автор; метка без отправителя остаётся."""
    cm, journal = stand()

    _refuse(cm)
    _refuse(cm, origin="")
    _refuse(cm, origin=5, sender=5)
    _refuse(cm, sender="w1")  # отправитель без метки: вход system, отправитель назван

    assert _who(journal) == [("system", ""), ("system", ""), ("system", ""), ("system", "w1")]


# ---------------------------------------------------------------------------
# 6. пересылка process.command в PM
# ---------------------------------------------------------------------------


def test_pm_command_keeps_outer_sender_origin(stand) -> None:
    """Внутреннее сообщение несёт ``sender``/``origin`` внешнего конверта; из ``data`` они не берутся."""
    cm, journal = stand()  # здесь это CommandManager самого PM
    datas: list[Any] = []
    cm.add_observer("spy", lambda phase, ctx: datas.append(ctx["data"]))
    shutdown_data: list[dict] = []
    assert cm.register_command("system.shutdown", lambda data: shutdown_data.append(data) or {"status": "ok"})
    pm = _pm(cm, SimpleNamespace(reply_to_request=lambda *a, **kw: None))

    window = _Window()
    sender = CommandSender(window)
    sender.send_system_command({"cmd": COMMAND})
    sender.send_system_command({"cmd": COMMAND, "sender": "mallory", "origin": "line"})
    # конверт без своих полей и конверт с не-str полями: подставить из data нечего
    bare = build_system_command_message({"cmd": COMMAND, "sender": "mallory", "origin": "line"}, sender="x")
    del bare["sender"]
    bare.pop("origin", None)
    junk = build_system_command_message({"cmd": COMMAND}, sender="x")
    junk["sender"] = 5
    junk["origin"] = 5
    for message in [*window.sent, bare, junk]:
        _bounded(lambda message=message: pm._handle_process_command(message))

    assert _who(journal) == [("gui", "w1"), ("gui", "w1"), ("system", ""), ("system", "")]
    # одноимённые ключи data остались в data
    in_data = {"sender": "mallory", "origin": "line"}
    assert datas == [{}, in_data, in_data, {}]

    # system.shutdown — как прежде: отправитель конверта в data["_sender"], чужое значение перекрыто
    window.sent.clear()
    sender.send_system_command({"cmd": "system.shutdown", "_sender": "mallory"})
    _bounded(lambda: pm._handle_process_command(window.sent[0]))
    assert shutdown_data == [{"_sender": "w1"}]


# ---------------------------------------------------------------------------
# 7. обрезка
# ---------------------------------------------------------------------------


def test_cuts_both_to_128(stand) -> None:
    cm, journal = stand()

    _refuse(cm, sender="s" * 300, origin="o" * 300)
    _refuse(cm, command="no.such.command", sender="s" * 300, origin="o" * 300)

    records = _records(journal)
    assert [r["reason_code"] for r in records] == ["key_missing", "unknown_command"]
    assert [(len(r["origin"]), len(r["author"])) for r in records] == [(128, 128), (128, 128)]
    assert [(r["origin"], r["author"]) for r in records] == [("o" * 128, "s" * 128)] * 2


# ---------------------------------------------------------------------------
# 8. ключ серии
# ---------------------------------------------------------------------------


def test_series_split_by_author(stand) -> None:
    """Один вход, два отправителя — две серии: у каждой своя первая запись."""
    cm, journal = stand(collapse_events=["refuse"])

    _refuse(cm, sender="a", origin="gui")
    _refuse(cm, sender="b", origin="gui")

    rows = _records(journal)  # flush закрыл обе серии; повторов в них не было — сводок нет
    assert [(r["author"], r["repeats"]) for r in rows] == [("a", 1), ("b", 1)]
    assert [r["origin"] for r in rows] == ["gui", "gui"]

    # положительный контроль: схлопывание в этом паспорте работает — новые две серии, по повтору в каждой
    for author in ("a", "b", "a", "b"):
        _refuse(cm, sender=author, origin="gui")
    assert journal.stats()["journals"]["verdict"]["collapsed"] == 2


# ---------------------------------------------------------------------------
# 9. документ аудита
# ---------------------------------------------------------------------------


class _AuditSvc:
    """Процесс для шва документов: плоский конфиг и имя."""

    name = "proc_audit"

    def __init__(self) -> None:
        documents = {
            "factory": "Services.journal.wiring:make_journal_sink",
            "config": {
                "default_storage": "mem",
                "storages": {"mem": {"factory": MEMORY_FACTORY, "config": {}}},
                "journals": {"audit": {"delivery": "sync"}},
            },
        }
        self._data = {"observability_app": {"documents": documents}}
        self.warnings: list[str] = []

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_info(self, message: Any, **kwargs: Any) -> None:
        return None

    def _log_warning(self, message: Any, **kwargs: Any) -> None:
        self.warnings.append(str(message))


def test_audit_mechanism_in_data() -> None:
    """Механизм — в ``data["mechanism"]``; ``origin`` документа ``""`` у ``command:*``, иначе ``system``."""
    mechanisms = ["ttl-sweeper", "command:config.reload", "watcher:app", "switch"]
    svc = _AuditSvc()
    sink = wire_document_sink(svc)
    try:
        assert sink is not None, svc.warnings
        sink.bind_process(svc.name)
        audit = process_observability_layers(svc).audit
        for number, mechanism in enumerate(mechanisms):
            entry = audit.record("set", origin=mechanism, key=f"key_{number}")
            assert "document_failed" not in entry, entry

        records = _records(sink, "audit")
        assert [(r["summary"], r["origin"], r["data"].get("mechanism", _NO_KEY)) for r in records] == [
            ("set key_0", "system", "ttl-sweeper"),
            ("set key_1", "", "command:config.reload"),
            ("set key_2", "system", "watcher:app"),
            ("set key_3", "system", "switch"),
        ]
        assert [r["author"] for r in records] == ["", "", "", ""]

        # кольцо в памяти прежнее: origin — механизм, ключа mechanism нет
        ring = audit.entries()
        assert [e["origin"] for e in ring] == mechanisms
        assert [sorted(e) for e in ring] == [["action", "key", "ok", "origin", "seq", "ts"]] * 4
    finally:
        unwire_document_sink(svc)
        reset_current_journal()


# ---------------------------------------------------------------------------
# 10. команда окна в чужой процесс, сквозной путь
# ---------------------------------------------------------------------------


def test_window_command_via_relay(stand) -> None:
    """Окно -> PM (``process.command``/``process.relay``) -> цель: вход ``gui``, отправитель ``w1``."""
    target_cm, journal = stand()
    bus = _Bus()
    window_comm = ProcessCommunication("w1", {}, RouterManager("w1", queue_registry=bus))
    window = SimpleNamespace(name="w1", send_message=window_comm.send_message)
    sender = CommandSender(window)

    pm_cm = _command_manager()
    pm_router = RouterManager("ProcessManager", queue_registry=bus)
    pm = _pm(
        pm_cm,
        pm_router,
        communication=ProcessCommunication("ProcessManager", {}, pm_router),
        shared_resources=_Registry("cam_x"),
    )
    assert pm_cm.register_command("process.relay", pm._cmd_process_relay)

    def relay(spoil: dict | None = None) -> dict:
        """Одна команда окна через PM; вернуть билет, доставленный цели. ``spoil`` правит ``inner_message``."""
        sender.send_command("cam_x", COMMAND, {})
        envelope = bus.take("ProcessManager")
        assert (envelope["command"], envelope["data"]["cmd"]) == ("process.command", "process.relay")
        envelope["data"]["inner_message"].update(spoil or {})
        _bounded(lambda: pm._handle_process_command(envelope))
        return bus.take("cam_x")

    delivered = relay()
    assert delivered["sender"] == "ProcessManager"  # доставка переписала sender — прежнее поведение
    assert (delivered.get("origin", _NO_KEY), delivered.get("author", _NO_KEY)) == ("gui", "w1")
    _handle(target_cm, delivered)

    forged = relay({"author": "mallory"})
    assert forged.get("author", _NO_KEY) == "w1"
    _handle(target_cm, forged)

    assert _who(journal) == [("gui", "w1"), ("gui", "w1")]

    unnamed = relay({"sender": 5, "author": "mallory"})
    assert unnamed["sender"] == "ProcessManager"
    assert "author" not in unnamed, unnamed
