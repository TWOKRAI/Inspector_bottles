"""Тесты автора задачи 1.3g: вход (``origin``) и отправитель (``author``) команды.

Источник: ``plans/2026-11-27_journal-unified-service/contract-v1.md``, «Дополнения поправки 92» и
«Дополнения поправки 93» (новее); карточка ``tasks/1.3g.md``, REDS 1–10. Ожидаемые значения — литералы.
Процесс окна назван ``w1``, а не ``gui``: перестановка ``origin`` и ``author`` видна.

Настоящие объекты: билдеры конверта, ``CommandSender``, ``SocketBridgeAdapter``, ``CommandManager``,
``KeyedExecutor`` (остановлен: отказ без исполнения), ``Journal`` с хранилищем в памяти,
``ProcessManagerProcess._handle_process_command`` и ``_cmd_process_relay``, ``RouterManager``,
``ProcessCommunication``, ``ObservabilityAudit``.

Дублёры и что они заменяют:

* ``_Window`` — транспорт процесса окна: списки отправленного вместо очередей и ``router.request``;
* ``_Host`` — ``RouterManager`` хоста сокета: ``request`` отдаёт копию сообщения в ``CommandManager``
  цели (без очередей и ожидания ответа);
* ``_Queues`` — ``queue_registry``: копия билета в список по имени процесса;
* ``_Processes`` — реестр процессов PM (``shared_resources``): знает только названные цели;
* PM собран через ``__new__`` без старта процесса, логи — пустые функции.

В каждом тесте сначала проверки шагов 1–5 карточки (конверт, ``ctx``), потом — записи журнала
(шаги 6–7): по строке падения видно, какой шаг не сделан.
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
from multiprocess_framework.modules.process_module.configs.observability_audit import ObservabilityAudit
from multiprocess_framework.modules.router_module.adapters.socket_bridge_adapter import SocketBridgeAdapter
from multiprocess_framework.modules.router_module.core.router_manager import RouterManager
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor
from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

MEMORY = {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}}
COMMAND = "robot.move"  # исполнитель с ключом data["robot"]: без ключа — key_missing, с ключом — system_stopping
NO_KEY = "<нет ключа>"
CTX_KEYS = [
    "command",
    "data",
    "dur_ms",
    "ok",
    "origin",
    "phase",
    "preempt_repeat",
    "refused_by",
    "result",
    "sender",
    "tag",
]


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
    return box.get("value")


@pytest.fixture(scope="module")
def stopped_executor():
    """Настоящий ``KeyedExecutor`` после ``request_stop``: команда с ключом получает отказ исполнителя."""
    workers = WorkerManager("wm-origin-author")
    workers.initialize()
    executor = KeyedExecutor("origin-author-stopped", worker_manager=workers)
    executor.request_stop()
    try:
        yield executor
    finally:
        executor.shutdown(time.monotonic() + 2.0)
        workers.shutdown()


@pytest.fixture
def target(stopped_executor):
    """Фабрика: ``CommandManager`` с командой ``robot.move`` и подписанный на него журнал в памяти."""
    journals: list[Any] = []

    def build(**passport: Any) -> tuple[CommandManager, Any]:
        journal = make_journal_sink(
            {
                "default_storage": "mem",
                "storages": MEMORY,
                "journals": {"verdict": {"delivery": "queued", **passport}},
                "commands": {"default": "verdict"},
            }
        )
        journals.append(journal)
        cm = _manager()
        cm.add_observer("documents", journal.command_observer)
        assert cm.register_command(COMMAND, lambda data: {"status": "ok"}, executor=stopped_executor, key_from="robot")
        return cm, journal

    try:
        yield build
    finally:
        for journal in journals:
            _bounded(journal.close)
        reset_current_journal()


def _manager() -> CommandManager:
    cm = CommandManager(manager_name="cm_origin_author")
    assert cm.initialize()
    return cm


def _rows(journal: Any, name: str = "verdict") -> list[dict]:
    outcome = _bounded(lambda: journal.flush(timeout=5.0))
    assert outcome["pending"] == 0, outcome
    page = journal.read({"journal": name})
    assert page["error"] is None, page
    return page["records"]


def _pairs(journal: Any) -> list[tuple[str, str]]:
    """``(origin, author)`` записей по порядку."""
    return [(row["origin"], row["author"]) for row in _rows(journal)]


def _send(cm: CommandManager, command: str = COMMAND, data: dict | None = None, **top: Any) -> Any:
    """Сообщение команды с заданными ключами верха; ``data`` по умолчанию пуст (отказ ``key_missing``).

    С ``reply`` команда с ключом уходит остановленному исполнителю и получает отказ ``system_stopping``
    (без ``reply`` менеджер исполнил бы её на месте, отказа нет).
    """
    message = {"command": command, "data": {} if data is None else data, **top}
    replies: list[Any] = []
    result = _bounded(lambda: cm.handle_command(message, reply=replies.append))
    return replies[0] if replies else result


class _Window:
    """Процесс окна ``w1``: транспорт заменён списками отправленного."""

    name = "w1"

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.requested: list[dict] = []
        self.router_manager = SimpleNamespace(request=self._request)

    def send_message(self, target: str, msg: dict) -> None:
        self.sent.append((target, copy.deepcopy(msg)))

    def _request(self, msg: dict, timeout: float = 5.0) -> dict:
        self.requested.append(copy.deepcopy(msg))
        return {"success": True}


class _Host:
    """``RouterManager`` хоста сокета: ``request`` зовёт ``CommandManager`` цели с копией сообщения."""

    process = SimpleNamespace(name="ProcessManager")

    def __init__(self, cm: CommandManager) -> None:
        self._cm = cm
        self.inbound: list[dict] = []
        self.responses: list[dict] = []

    def request(self, msg: dict, timeout: float = 5.0) -> Any:
        self.inbound.append(copy.deepcopy(msg))
        return self._cm.handle_command(copy.deepcopy(msg))

    def send(self, response: dict) -> dict:
        self.responses.append(response)
        return {"status": "success"}


class _Queues:
    """``queue_registry``: копия билета в список по имени процесса."""

    def __init__(self) -> None:
        self.by_process: dict[str, list[dict]] = {}

    def send_to_queue(self, process: str, qtype: str, msg: dict, *args: Any, **kwargs: Any) -> bool:
        self.by_process.setdefault(process, []).append(copy.deepcopy(msg))
        return True

    def take(self, process: str) -> dict:
        waiting = self.by_process.get(process, [])
        assert waiting, f"очередь {process!r} пуста; очереди: { {k: len(v) for k, v in self.by_process.items()} }"
        return waiting.pop(0)


class _Processes:
    """Реестр процессов PM: зарегистрированы только названные цели."""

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
    """Билдер: ``origin`` сразу после ``data``, без аргумента ключа нет; ``CommandSender`` ставит ``gui``."""
    # без аргумента — форма прежняя байт в байт
    assert list(build_command_message("cam_x", "a.b", {"v": 1}, sender="w1", request_id="r1").items()) == [
        ("type", "command"),
        ("command", "a.b"),
        ("data_type", "a.b"),
        ("sender", "w1"),
        ("targets", ["cam_x"]),
        ("data", {"v": 1}),
        ("request_id", "r1"),
    ]
    assert list(build_system_command_message({"cmd": "a.b"}, sender="w1", origin=None).items()) == [
        ("type", "command"),
        ("command", "process.command"),
        ("data_type", "process.command"),
        ("sender", "w1"),
        ("targets", ["ProcessManager"]),
        ("data", {"cmd": "a.b"}),
    ]
    # с аргументом — ключ сразу после data, перед полями ответа
    assert list(
        build_command_message("cam_x", "a.b", {"v": 1}, sender="w1", origin="line", request_id="r1", reply_to="w1")
    ) == ["type", "command", "data_type", "sender", "targets", "data", "origin", "request_id", "reply_to"]
    system = build_system_command_message({"cmd": "a.b"}, sender="w1", origin="line")
    assert list(system.items())[-2:] == [("data", {"cmd": "a.b"}), ("origin", "line")]

    window = _Window()
    sender = CommandSender(window)
    sender.send_command("w1", "a.own", {"v": 1})  # свой процесс — напрямую
    sender.send_command("cam_x", "a.foreign", {"v": 2})  # чужой — через process.relay
    sender.send_action_command("cam_y", "a.action")  # тот же send_command
    sender.send_system_command({"cmd": "a.system"})
    _bounded(lambda: sender.request_command("cam_x", "a.request", {"v": 3}))
    _bounded(lambda: sender.request_system_command({"cmd": "a.request_system"}))

    assert [target for target, _ in window.sent] == ["w1", "ProcessManager", "ProcessManager", "ProcessManager"]
    own, relay, action, system_sent = (message for _, message in window.sent)
    request, request_system = window.requested
    inner, action_inner = relay["data"]["inner_message"], action["data"]["inner_message"]
    assert (relay["data"]["cmd"], inner["command"], action_inner["command"]) == (
        "process.relay",
        "a.foreign",
        "a.action",
    )
    stamped = {
        "own": own,
        "relay": relay,
        "relay_inner": inner,
        "action": action,
        "action_inner": action_inner,
        "system": system_sent,
        "request": request,
        "request_system": request_system,
    }
    assert {name: message.get("origin", NO_KEY) for name, message in stamped.items()} == {
        "own": "gui",
        "relay": "gui",
        "relay_inner": "gui",
        "action": "gui",
        "action_inner": "gui",
        "system": "gui",
        "request": "gui",
        "request_system": "gui",
    }
    head = ["type", "command", "data_type", "sender", "targets", "data", "origin"]
    assert {name: list(message) for name, message in stamped.items()} == {
        "own": head,
        "relay": [*head, "request_id"],
        "relay_inner": head,
        "action": [*head, "request_id"],
        "action_inner": head,
        "system": [*head, "request_id"],
        "request": head,
        "request_system": head,
    }
    assert [inner["data"], action_inner["data"], request["data"]] == [{"v": 2}, {}, {"v": 3}]

    # метка — аргумент конструктора, а не литерал в методах
    panel = _Window()
    CommandSender(panel, origin="panel").send_command("cam_x", "a.foreign", {})
    [(_, envelope)] = panel.sent
    assert (envelope["origin"], envelope["data"]["inner_message"]["origin"]) == ("panel", "panel")


# ---------------------------------------------------------------------------
# 2. сокет
# ---------------------------------------------------------------------------


def test_socket_path_end_to_end(target) -> None:
    """Сокет ставит имя канала, если метки нет; метку клиента не перетирает; автор — ``sender`` клиента."""
    cm, journal = target()
    host = _Host(cm)

    plain = build_command_message("cam_x", COMMAND, {}, sender="backend_ctl", request_id="r1")
    _bounded(lambda: SocketBridgeAdapter(host, "backend_ctl").on_inbound(plain))
    marked = build_command_message("cam_x", COMMAND, {}, sender="backend_ctl", origin="gui", request_id="r2")
    _bounded(lambda: SocketBridgeAdapter(host, "backend_ctl").on_inbound(marked))
    # имя канала не равно имени отправителя: метка — из канала
    other = build_command_message("cam_x", COMMAND, {}, sender="backend_ctl", request_id="r3")
    _bounded(lambda: SocketBridgeAdapter(host, "ctl_b").on_inbound(other))

    assert [(m.get("origin", NO_KEY), m["sender"]) for m in host.inbound] == [
        ("backend_ctl", "backend_ctl"),
        ("gui", "backend_ctl"),
        ("ctl_b", "backend_ctl"),
    ]
    assert [m["data"] for m in host.inbound] == [{}, {}, {}]
    assert [r["result"]["error"] for r in host.responses] == ["key_missing"] * 3
    assert _pairs(journal) == [
        ("backend_ctl", "backend_ctl"),
        ("gui", "backend_ctl"),
        ("ctl_b", "backend_ctl"),
    ]


# ---------------------------------------------------------------------------
# 3. ctx наблюдателя
# ---------------------------------------------------------------------------


def test_ctx_origin_and_author(target) -> None:
    """``ctx["origin"]`` — только ``str``; ``ctx["sender"]`` — ``author`` (``str``), иначе ``sender``, иначе ``""``."""
    cm, _journal = target()
    seen: list[tuple[Any, Any]] = []
    keys: list[list[str]] = []

    def spy(phase: str, ctx: dict) -> None:
        keys.append(sorted(ctx))
        seen.append((ctx.get("origin", NO_KEY), ctx["sender"]))

    cm.add_observer("spy", spy)

    _send(cm, sender="w1", origin="gui")
    _send(cm, sender="w1", origin=5)
    _send(cm, sender="w1")
    _send(cm, sender="ProcessManager", author="w1", origin="gui")  # после реле PM
    _send(cm, sender="w1", author=["w2"])  # author не str — берётся sender
    _send(cm, sender=5, author=None)
    _send(cm, author="w1")
    _send(cm, sender="w1", author="")  # author — str: он и берётся
    _send(cm, "no.such.command", sender="ProcessManager", author="w1", origin="gui")  # неизвестная — тот же ctx
    _send(cm, data={"robot": "r1"}, sender="w1", origin="gui")  # отказ исполнителя — тот же ctx

    assert seen == [
        ("gui", "w1"),
        ("", "w1"),
        ("", "w1"),
        ("gui", "w1"),
        ("", "w1"),
        ("", ""),
        ("", "w1"),
        ("", ""),
        ("gui", "w1"),
        ("gui", "w1"),
    ]
    assert keys == [CTX_KEYS] * 10


# ---------------------------------------------------------------------------
# 4, 5. запись отказа
# ---------------------------------------------------------------------------


def test_refusal_origin_is_input_author_is_sender(target) -> None:
    """``key_missing`` и отказ исполнителя: ``origin`` — вход, ``author`` — отправитель."""
    cm, journal = target()

    _send(cm, sender="w1", origin="gui")
    _send(cm, data={"robot": "r1"}, sender="w1", origin="gui")

    rows = _rows(journal)
    assert [(r["reason_code"], r["origin"], r["author"]) for r in rows] == [
        ("key_missing", "gui", "w1"),
        ("system_stopping", "gui", "w1"),
    ]


def test_no_mark_is_system_empty_author(target) -> None:
    """Нет метки — ``system``; нет отправителя — ``""``; ``author`` никогда не ``system``."""
    cm, journal = target()

    _send(cm)
    _send(cm, origin="", sender="")
    _send(cm, origin=5, sender=5)
    _send(cm, sender="w1")
    _send(cm, origin="gui")

    assert _pairs(journal) == [
        ("system", ""),
        ("system", ""),
        ("system", ""),
        ("system", "w1"),
        ("gui", ""),
    ]


# ---------------------------------------------------------------------------
# 6. пересылка process.command в PM
# ---------------------------------------------------------------------------


def test_pm_command_keeps_outer_sender_origin(target) -> None:
    """Внутреннее сообщение PM несёт ``sender``/``origin`` внешнего конверта; из ``data`` они не берутся."""
    cm, journal = target()  # здесь это CommandManager самого PM
    seen: list[tuple[Any, Any, Any]] = []
    cm.add_observer("spy", lambda phase, ctx: seen.append((ctx.get("origin", NO_KEY), ctx["sender"], ctx["data"])))
    shutdown_data: list[dict] = []
    assert cm.register_command("system.shutdown", lambda data: shutdown_data.append(dict(data)) or {"status": "ok"})
    replies: list[Any] = []
    pm = _pm(cm, SimpleNamespace(reply_to_request=lambda msg, result, **kw: replies.append(result)))

    window = _Window()
    sender = CommandSender(window)
    sender.send_system_command({"cmd": COMMAND})
    sender.send_system_command({"cmd": COMMAND, "sender": "mallory", "origin": "line", "author": "eve"})
    bare = build_system_command_message({"cmd": COMMAND, "sender": "mallory", "origin": "line"}, sender="x")
    del bare["sender"]
    junk = build_system_command_message({"cmd": COMMAND}, sender="x", origin="x")
    junk["sender"], junk["origin"] = ["w1"], 5
    for message in [*(m for _, m in window.sent), bare, junk]:
        _bounded(lambda message=message: pm._handle_process_command(message))

    in_data = {"sender": "mallory", "origin": "line"}
    assert seen == [
        ("gui", "w1", {}),
        ("gui", "w1", {**in_data, "author": "eve"}),
        ("", "", in_data),
        ("", "", {}),
    ]
    assert [r["error"] for r in replies] == ["key_missing"] * 4

    # system.shutdown — как прежде: отправитель конверта в data["_sender"], чужое значение перекрыто
    window.sent.clear()
    sender.send_system_command({"cmd": "system.shutdown", "_sender": "mallory"})
    _bounded(lambda: pm._handle_process_command(window.sent[0][1]))
    assert shutdown_data == [{"_sender": "w1"}]

    assert _pairs(journal) == [("gui", "w1"), ("gui", "w1"), ("system", ""), ("system", "")]


# ---------------------------------------------------------------------------
# 7. обрезка
# ---------------------------------------------------------------------------


def test_cuts_both_to_128(target) -> None:
    """Оба поля режутся до 128 у ``key_missing``, у отказа исполнителя и у неизвестной команды."""
    cm, journal = target()
    long_sender, long_origin = "s" * 129 + "S" * 171, "o" * 129 + "O" * 171

    _send(cm, sender=long_sender, origin=long_origin)
    _send(cm, data={"robot": "r1"}, sender=long_sender, origin=long_origin)
    _send(cm, "no.such.command", sender=long_sender, origin=long_origin)

    rows = _rows(journal)
    assert [r["reason_code"] for r in rows] == ["key_missing", "system_stopping", "unknown_command"]
    assert [(r["origin"], r["author"]) for r in rows] == [("o" * 128, "s" * 128)] * 3


# ---------------------------------------------------------------------------
# 8. ключ серии
# ---------------------------------------------------------------------------


def test_series_split_by_author(target) -> None:
    """Один вход, два отправителя — две серии; один отправитель — одна серия."""
    cm, journal = target(collapse_events=["refuse"])

    _send(cm, sender="a", origin="gui")
    _send(cm, sender="b", origin="gui")

    rows = _rows(journal)  # flush закрыл обе серии; повторов не было — сводок нет
    assert [(r["author"], r["repeats"]) for r in rows] == [("a", 1), ("b", 1)]
    assert [r["origin"] for r in rows] == ["gui", "gui"]
    assert journal.stats()["journals"]["verdict"]["collapsed"] == 0

    # положительный контроль: тот же отправитель дважды — повтор схлопнут
    _send(cm, sender="a", origin="gui")
    _send(cm, sender="a", origin="gui")
    assert journal.stats()["journals"]["verdict"]["collapsed"] == 1


# ---------------------------------------------------------------------------
# 9. документ аудита
# ---------------------------------------------------------------------------


def test_audit_mechanism_in_data() -> None:
    """Механизм — в ``data["mechanism"]``; ``origin`` документа ``""`` у ``command:*``, иначе ``system``."""
    journal = make_journal_sink(
        {"default_storage": "mem", "storages": MEMORY, "journals": {"audit": {"delivery": "sync"}}}
    )
    try:
        journal.bind_process("proc_a")
        audit = ObservabilityAudit(sink=journal.append, source="proc_a")
        mechanisms = ["ttl-sweeper", "command:logger.level", "watcher:app", "command:"]
        for number, mechanism in enumerate(mechanisms):
            entry = audit.record("set", origin=mechanism, key=f"k{number}")
            assert "document_failed" not in entry, entry

        rows = _rows(journal, "audit")
        assert [(r["origin"], r["author"], r["data"].get("mechanism", NO_KEY)) for r in rows] == [
            ("system", "", "ttl-sweeper"),
            ("", "", "command:logger.level"),
            ("system", "", "watcher:app"),
            ("", "", "command:"),
        ]
        # кольцо прежнее: origin — механизм, ключа mechanism нет
        assert [(e["origin"], "mechanism" in e) for e in audit.entries()] == [(m, False) for m in mechanisms]
    finally:
        _bounded(journal.close)
        reset_current_journal()


# Крупная смена: 400 имён ключей (~12 КБ JSON) и ошибка 20 000 знаков кириллицей (~37 КБ UTF-8) —
# каждое больше потолка data журнала (8192 байт) и payload документов (8192 знака).
_MANY_KEYS = [f"metrics.counter_{n:03d}.enabled" for n in range(400)]
_LONG_ERROR = "ошибка сериализации " * 1000


def _big_events(audit: ObservabilityAudit) -> None:
    """Три крупные смены (ключи, ошибка, оба сразу) и одна малая — контроль формы без обрезки."""
    audit.record("clear", origin="ttl-sweeper", keys=_MANY_KEYS)
    audit.record("set", origin="command:logger.level", key="log_level", ok=False, error=_LONG_ERROR)
    audit.record("touch", origin="watcher:app", keys=_MANY_KEYS, ok=False, error=_LONG_ERROR)
    audit.record("set", origin="switch", key="k", value=1)


def _cut_view(fields: dict) -> list[Any]:
    """Что видно в полях документа: механизм, у ``keys`` — (обрезан?, всего), у ``error`` — (обрезан?, размер)."""
    keys, error = fields.get("keys"), fields.get("error")
    return [
        fields.get("mechanism", NO_KEY),
        (keys.get("_truncated"), keys.get("count")) if isinstance(keys, dict) else keys,
        (error.get("_truncated"), error.get("size")) if isinstance(error, dict) else error,
    ]


_BIG_EXPECTED = [
    ["ttl-sweeper", (True, 400), None],
    ["command:logger.level", None, (True, 20002)],
    ["watcher:app", (True, 400), (True, 20002)],
    ["switch", None, None],
]


def test_audit_mechanism_survives_large_event_in_journal() -> None:
    """Крупная смена: ``data["mechanism"]`` читается; обрезанное помечено (всего ключей, размер); кольцо целое."""
    journal = make_journal_sink(
        {"default_storage": "mem", "storages": MEMORY, "journals": {"audit": {"delivery": "sync"}}}
    )
    try:
        journal.bind_process("proc_a")
        audit = ObservabilityAudit(sink=journal.append, source="proc_a")
        _big_events(audit)

        rows = _rows(journal, "audit")
        assert [r["origin"] for r in rows] == ["system", "", "system", "system"]
        assert [_cut_view({"keys": None, "error": None, **r["data"]}) for r in rows] == _BIG_EXPECTED
        assert [r["data"].get("_truncated", NO_KEY) for r in rows] == [NO_KEY] * 4  # data не свёрнута журналом
        assert rows[0]["data"]["keys"]["head"].startswith('["metrics.counter_000.enabled", ')
        assert rows[3]["data"] == {"action": "set", "key": "k", "value": 1, "ok": True, "seq": 4, "mechanism": "switch"}
        # кольцо прежнее: полные значения, ключа mechanism нет
        ring = audit.entries()
        assert [(e["origin"], "mechanism" in e) for e in ring] == [
            ("ttl-sweeper", False),
            ("command:logger.level", False),
            ("watcher:app", False),
            ("switch", False),
        ]
        assert (ring[0]["keys"], ring[1]["error"], ring[2]["keys"], ring[2]["error"]) == (
            _MANY_KEYS,
            _LONG_ERROR,
            _MANY_KEYS,
            _LONG_ERROR,
        )
    finally:
        _bounded(journal.close)
        reset_current_journal()


def test_audit_mechanism_survives_large_event_in_documents(tmp_path) -> None:
    """То же через сток ``Services.documents``: payload не свёрнут, механизм и пометки обрезки читаются."""
    from Services.documents.wiring import make_document_sink

    store = make_document_sink({"db_path": str(tmp_path / "documents.db")})
    try:
        audit = ObservabilityAudit(sink=store.append, source="proc_d")
        _big_events(audit)

        docs = sorted(store.query("audit"), key=lambda d: d.get("seq", 0))
        assert [d.get("_truncated", NO_KEY) for d in docs] == [NO_KEY] * 4  # payload не свёрнут стоком
        assert [d["origin"] for d in docs] == ["system", "", "system", "system"]
        assert [_cut_view({"keys": None, "error": None, **d}) for d in docs] == _BIG_EXPECTED
    finally:
        store.close()


def _audit_journal() -> Any:
    journal = make_journal_sink(
        {"default_storage": "mem", "storages": MEMORY, "journals": {"audit": {"delivery": "sync"}}}
    )
    journal.bind_process("proc_a")
    return journal


def test_audit_fit_survives_lone_surrogate() -> None:
    """Одиночный суррогат (клиент сокета может прислать): смена не бросает, строка аудита есть, крупная — ужата."""
    from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
    from multiprocess_framework.modules.process_module.configs.observability_layers import (
        process_observability_layers,
    )
    from multiprocess_framework.modules.process_module.managers.observability_wiring import DOCUMENT_SINK_ATTR
    from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices

    journal = _audit_journal()
    try:
        svc = MockProcessServices(name="proc_s")
        svc._log_debug = svc.log_debug
        svc.command_manager = _manager()
        setattr(svc, DOCUMENT_SINK_ATTR, journal)
        audit = process_observability_layers(svc).audit
        audit.sink = journal.append

        reply = _bounded(lambda: BuiltinCommands(svc)._cmd_journal_record({"journal": "a\ud800"}))
        assert reply.get("reason") == "undeclared", reply
        entries = [
            _bounded(lambda: audit.record("set", origin="switch", key="k\ud800")),
            _bounded(lambda: audit.record("clear", origin="ttl-sweeper", key="k\ud800", keys=_MANY_KEYS)),
        ]
        assert [e.get("document_failed", NO_KEY) for e in entries] == [NO_KEY, NO_KEY]

        rows = _rows(journal, "audit")
        assert [(r["origin"], r["data"]["mechanism"], r["data"].get("error", NO_KEY)) for r in rows] == [
            ("", "command:journal.record", "undeclared"),
            ("system", "switch", NO_KEY),
            ("system", "ttl-sweeper", NO_KEY),
        ]
        assert [r["data"].get("_truncated", NO_KEY) for r in rows] == [NO_KEY] * 3
        assert (rows[2]["data"]["keys"]["_truncated"], rows[2]["data"]["keys"]["count"]) == (True, 400)
    finally:
        _bounded(journal.close)
        reset_current_journal()


def test_audit_fit_leaves_unmeasurable_document_as_before() -> None:
    """Ключ dict не строка — документ не измерить: он уходит как до подгонки, смена не бросает."""
    documents: list[dict] = []
    audit = ObservabilityAudit(sink=documents.append)
    _bounded(lambda: audit.record("set", origin="switch", key="k", value={(1, 2): 3}))
    _bounded(lambda: audit.record("clear", origin="ttl-sweeper", keys=_MANY_KEYS, value={(1, 2): 3}))

    assert [(d["mechanism"], d["value"]) for d in documents] == [("switch", {(1, 2): 3}), ("ttl-sweeper", {(1, 2): 3})]
    assert documents[1]["keys"] == _MANY_KEYS  # не измерен — не тронут

    journal = _audit_journal()  # тот же вход через журнал: строка пишется, как до подгонки
    try:
        entry = _bounded(
            lambda: ObservabilityAudit(sink=journal.append).record("set", origin="switch", key="k", value={(1, 2): 3})
        )
        assert "document_failed" not in entry, entry
        assert [r["data"]["mechanism"] for r in _rows(journal, "audit")] == ["switch"]
    finally:
        _bounded(journal.close)
        reset_current_journal()


def test_audit_fit_never_grows_small_fields() -> None:
    """220 коротких полей: маркер длиннее поля — поле остаётся как есть, документ не растёт."""
    extras = {f"x{n:03d}": "abcdefghijkl" for n in range(220)}
    documents: list[dict] = []
    ObservabilityAudit(sink=documents.append).record("set", origin="switch", key="k", **extras)

    [document] = documents
    assert document["mechanism"] == "switch"
    assert {name: document[name] for name in extras} == extras


# ---------------------------------------------------------------------------
# 10. команда окна в чужой процесс через реле PM
# ---------------------------------------------------------------------------


def test_window_command_via_relay(target) -> None:
    """Окно -> PM (``process.command``/``process.relay``) -> цель: вход ``gui``, отправитель ``w1``."""
    target_cm, journal = target()
    queues = _Queues()
    window_comm = ProcessCommunication("w1", {}, RouterManager("w1", queue_registry=queues))
    sender = CommandSender(SimpleNamespace(name="w1", send_message=window_comm.send_message))

    pm_cm = _manager()
    pm_router = RouterManager("ProcessManager", queue_registry=queues)
    pm = _pm(
        pm_cm,
        pm_router,
        communication=ProcessCommunication("ProcessManager", {}, pm_router),
        shared_resources=_Processes("cam_x"),
    )
    assert pm_cm.register_command("process.relay", pm._cmd_process_relay)

    def relay(**spoil: Any) -> dict:
        """Одна команда окна через PM; ``spoil`` правит ``inner_message`` в пути. Вернуть билет цели."""
        sender.send_command("cam_x", COMMAND, {})
        envelope = queues.take("ProcessManager")
        assert (envelope["sender"], envelope["data"]["cmd"]) == ("w1", "process.relay")
        envelope["data"]["inner_message"].update(spoil)
        _bounded(lambda: pm._handle_process_command(envelope))
        return queues.take("cam_x")

    delivered = relay()
    forged = relay(author="mallory")
    unnamed = relay(sender=5, author="mallory")

    tops = [(m["sender"], m.get("origin", NO_KEY), m.get("author", NO_KEY)) for m in (delivered, forged, unnamed)]
    assert tops == [
        ("ProcessManager", "gui", "w1"),
        ("ProcessManager", "gui", "w1"),
        ("ProcessManager", "gui", NO_KEY),
    ]
    assert [m["data"] for m in (delivered, forged, unnamed)] == [{}, {}, {}]

    for ticket in (delivered, forged, unnamed):
        _send_ticket = copy.deepcopy(ticket)
        _bounded(lambda t=_send_ticket: target_cm.handle_command(t))

    # без author отправителем остаётся тот, кто переписал sender
    assert _pairs(journal) == [("gui", "w1"), ("gui", "w1"), ("gui", "ProcessManager")]
