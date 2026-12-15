"""Слепые приёмочные тесты P6: потеря задания в robot_io — громко.

Источник — ``plans/word-layout.md``, «Task P6» (Design и Acceptance). Реализацию автор
тестов не видел. Все ожидаемые значения — литералы.

Контекст настоящий (``PluginContext`` + ``HealthState``), плоскости логов и ошибок —
разные объекты. Проверяется наблюдаемый эффект: строка в плоскости логов, инцидент в
плоскости ошибок, health, регистры.

Про «строку ровно»: настоящий ``health.report_error`` сам пишет строку уровня warning с
префиксом ``[health] <Тип> @ <context>: ``, а P6 требует одну строку на потерю. Поэтому
принимаются две формы ОДНОЙ строки: литерал из приёмки дословно, либо этот префикс и за
ним литерал дословно. Любая вторая строка уровня warning и выше на ту же потерю — красный.

Гонки детерминированы: чередование навязано подменой ``plugin._deque`` (``self._deque``
назван в Design) и ``plugin._reg``; имён замков тесты не знают. Окно ожидания соперника —
``_RIVAL_WINDOW_S``: при верной реализации соперник стоит на замке, окно истекает и
чередование идёт дальше без взаимной блокировки.
"""

from __future__ import annotations

import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import ObservableMixin
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_io.plugin import RobotIoPlugin

_EVICTED_CONTEXT = "robot_io.forward.evicted"
_NO_CLIENT_CONTEXT = "robot_io.forward.no_client"
_EVICTED_LINE_E2 = "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): вытеснено из очереди"
_NO_CLIENT_LINE_E2 = "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): нет клиента хаба"
_REFUSED = {"status": "error", "message": "робот остановлен: включите серво"}

_RIVAL_WINDOW_S = 0.5
_DEADLINE_S = 5.0


# ------------------------------------------------------------------ #
# Стенд: настоящий PluginContext с двумя плоскостями
# ------------------------------------------------------------------ #


class _Plane:
    """Дубль плоскости: помнит записи логов (уровень, текст) и инциденты ошибок."""

    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []
        self.incidents: list[tuple[str, str, dict]] = []

    def _rec(self, level: str, message: Any) -> None:
        self.records.append((level, str(message)))

    def debug(self, message: Any, **kw: Any) -> None:
        self._rec("DEBUG", message)

    def info(self, message: Any, **kw: Any) -> None:
        self._rec("INFO", message)

    def warning(self, message: Any, **kw: Any) -> None:
        self._rec("WARNING", message)

    def error(self, message: Any, **kw: Any) -> None:
        self._rec("ERROR", message)

    def critical(self, message: Any, **kw: Any) -> None:
        self._rec("CRITICAL", message)

    def track_error(self, exc: BaseException, context: Any = None) -> None:
        self.incidents.append((type(exc).__name__, str(exc), dict(context or {})))


class _StateProxy:
    def __init__(self) -> None:
        self.merges: list[tuple[str, dict]] = []

    def merge(self, path: str, data: dict, *args: Any, **kwargs: Any) -> None:
        self.merges.append((path, dict(data)))


class _Services:
    def __init__(self) -> None:
        self.name = "layout"
        self.logs = _Plane()
        self.errors = _Plane()
        managers = {"logger": self.logs, "error": self.errors}

        class _Host(ObservableMixin):
            def __init__(self, mgrs: dict) -> None:
                ObservableMixin.__init__(self, managers=mgrs)

        self._host = _Host(managers)
        self.worker_manager = None
        self.state_proxy = _StateProxy()

    def log_debug(self, message: str, **kw: Any) -> None:
        self._host._log_debug(message, **kw)

    def log_info(self, message: str, **kw: Any) -> None:
        self._host._log_info(message, **kw)

    def log_warning(self, message: str, **kw: Any) -> None:
        self._host._log_warning(message, **kw)

    def log_error(self, message: str, **kw: Any) -> None:
        self._host._log_error(message, **kw)

    def log_critical(self, message: str, **kw: Any) -> None:
        self._host._log_critical(message, **kw)

    def track_error(self, exc: BaseException, context: Any = None) -> None:
        self._host._track_error(exc, context)


def _make(maxlen: int = 64) -> tuple[RobotIoPlugin, PluginContext, _Services]:
    """Плагин после configure; start не зовётся, поэтому клиента хаба нет."""
    services = _Services()
    ctx = PluginContext(
        services=services,
        config={"device_id": "robot_main", "forward_deque_maxlen": maxlen},
        plugin_name="robot_io",
    )
    ctx.state_proxy = services.state_proxy
    plugin = RobotIoPlugin()
    plugin.configure(ctx)
    return plugin, ctx, services


class _Client:
    """Фейковый клиент хаба: ``reply`` — ответ на каждый запрос; исключение — бросается."""

    def __init__(self, reply: Any = None) -> None:
        self.reply = reply if reply is not None else {"status": "ok"}
        self.calls: list[tuple[str, dict]] = []

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        self.calls.append((command, dict(args or {})))
        if isinstance(self.reply, BaseException):
            raise self.reply
        return dict(self.reply)


class _BlockingClient(_Client):
    """Первый запрос висит до ``release``; ``got`` — форвардер уже забрал задание."""

    def __init__(self) -> None:
        super().__init__()
        self.got = threading.Event()
        self.release = threading.Event()

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        reply = super().request(command, args, timeout)
        self.got.set()
        self.release.wait(_DEADLINE_S)
        return reply


def _job(char: str, slot: int, x: float = 0.0) -> dict:
    return {"robot_job": {"pick_x_mm": x, "pick_y_mm": 2.0, "char": char, "slot": slot}}


def _wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


class _Forwarder:
    """Настоящий ``_forwarder_loop`` в daemon-потоке с join-дедлайном."""

    def __init__(self, plugin: RobotIoPlugin) -> None:
        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=plugin._forwarder_loop, args=(self.stop_event, threading.Event()), daemon=True
        )

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=_DEADLINE_S)
        assert not self.thread.is_alive(), "форвардер завис"


def _drain(plugin: RobotIoPlugin) -> None:
    """Прогнать форвардер до пустой очереди и дождаться конца последней итерации."""
    forwarder = _Forwarder(plugin)
    forwarder.start()
    emptied = _wait_until(lambda: len(plugin._deque) == 0)
    forwarder.stop()
    assert emptied, "форвардер не разобрал очередь"


def _in_thread(fn: Callable[[], object]) -> None:
    """Вызов, который может зависнуть: daemon-поток и join с дедлайном."""
    failures: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            failures.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=_DEADLINE_S)
    assert not thread.is_alive(), "вызов завис"
    if failures:
        raise failures[0]


# ------------------------------------------------------------------ #
# Разбор строк
# ------------------------------------------------------------------ #


def _loud_records(services: _Services) -> list[tuple[str, str]]:
    """Записи уровня warning и выше, кроме строк о смене статуса health (breaker)."""
    return [
        (level, text)
        for level, text in list(services.logs.records)
        if level in ("WARNING", "ERROR", "CRITICAL") and not text.startswith("[health] status")
    ]


def _assert_loss_records(services: _Services, context: str, literals: list[str]) -> None:
    """Ровно по одной warning-строке на потерю, в порядке потерь, текст — литерал."""
    records = _loud_records(services)
    assert len(records) == len(literals), f"строк {len(records)}, ожидалось {len(literals)}: {records}"
    prefix = r"(?:\[health\] \w+ @ " + re.escape(context) + r": )?"
    for (level, text), literal in zip(records, literals, strict=True):
        assert level == "WARNING", f"уровень {level}: {text}"
        assert re.fullmatch(prefix + re.escape(literal), text), f"строка {text!r}, ожидался литерал {literal!r}"


def _incident_contexts(services: _Services) -> list[str | None]:
    return [payload.get("context") for _etype, _msg, payload in list(services.errors.incidents)]


def _lost_labels(services: _Services) -> list[str]:
    """Подписи из строк «задание потеряно (<подпись>): <причина>»."""
    out = []
    for _level, text in _loud_records(services):
        found = re.search(r"RobotIoPlugin: задание потеряно \((.+)\): (?:вытеснено из очереди|нет клиента хаба)$", text)
        if found:
            out.append(found.group(1))
    return out


# ================================================================== #
# Вытеснение при переполнении
# ================================================================== #


def _evict_e2() -> tuple[RobotIoPlugin, PluginContext, _Services]:
    """maxlen=2; третье задание вытесняет первое — «буква 'Е', ячейка 2»."""
    plugin, ctx, services = _make(maxlen=2)
    plugin.process([_job("Е", 2, 1.0)])
    plugin.process([_job("Т", 3, 2.0)])
    plugin.process([_job("А", 4, 3.0)])
    return plugin, ctx, services


def test_eviction_writes_one_exact_warning_line() -> None:
    """Вытеснение: одна warning-строка с подписью ВЫТЕСНЕННОГО задания (не нового)."""
    _plugin, _ctx, services = _evict_e2()

    _assert_loss_records(services, _EVICTED_CONTEXT, [_EVICTED_LINE_E2])


def test_eviction_sets_last_dropped_job() -> None:
    """Вытеснение: регистр last_dropped_job и jobs_dropped."""
    plugin, _ctx, _services = _evict_e2()

    assert plugin._reg.last_dropped_job == "буква 'Е', ячейка 2: вытеснено из очереди"
    assert plugin._reg.jobs_dropped == 1


def test_eviction_reports_to_health_with_evicted_context() -> None:
    """Вытеснение: инцидент в плоскости ошибок и в health с context robot_io.forward.evicted."""
    _plugin, ctx, services = _evict_e2()

    assert _incident_contexts(services) == ["robot_io.forward.evicted"]
    assert ctx.health.error_count == 1
    snapshot = services._health_state.snapshot()
    assert snapshot["last_error"] is not None
    assert snapshot["last_error"]["context"] == "robot_io.forward.evicted"


def test_five_jobs_maxlen_two_give_three_lines_for_first_three() -> None:
    """Приёмка: maxlen 2, 5 заданий -> 3 строки с буквами первых трёх; два последних уходят в хаб."""
    plugin, ctx, services = _make(maxlen=2)
    for x, (char, slot) in enumerate([("К", 0), ("О", 1), ("Е", 2), ("Т", 3), ("А", 4)]):
        plugin.process([_job(char, slot, float(x))])

    _assert_loss_records(
        services,
        _EVICTED_CONTEXT,
        [
            "RobotIoPlugin: задание потеряно (буква 'К', ячейка 0): вытеснено из очереди",
            "RobotIoPlugin: задание потеряно (буква 'О', ячейка 1): вытеснено из очереди",
            "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): вытеснено из очереди",
        ],
    )
    assert plugin._reg.jobs_dropped == 3
    assert plugin._reg.last_dropped_job == "буква 'Е', ячейка 2: вытеснено из очереди"
    assert _incident_contexts(services) == ["robot_io.forward.evicted"] * 3
    assert ctx.health.error_count == 3

    client = _Client()
    plugin._client = client
    _drain(plugin)
    assert [args["x_mm"] for _command, args in client.calls] == [3.0, 4.0]


def test_several_evictions_in_one_process_call_each_loud() -> None:
    """Один вызов process() с четырьмя дисками при maxlen 1 -> три потери, три строки."""
    plugin, _ctx, services = _make(maxlen=1)
    plugin.process([_job("М", 0), _job("И", 1), _job("Р", 2), _job("Ы", 3)])

    _assert_loss_records(
        services,
        _EVICTED_CONTEXT,
        [
            "RobotIoPlugin: задание потеряно (буква 'М', ячейка 0): вытеснено из очереди",
            "RobotIoPlugin: задание потеряно (буква 'И', ячейка 1): вытеснено из очереди",
            "RobotIoPlugin: задание потеряно (буква 'Р', ячейка 2): вытеснено из очереди",
        ],
    )
    assert plugin._reg.jobs_dropped == 3


def test_evicted_return_job_is_labelled_with_command_name() -> None:
    """Вытесненное задание возврата: подпись — имя команды."""
    plugin, _ctx, services = _make(maxlen=1)
    plugin.process([{"robot_return_jobs": [{"x_mm": 1.0, "y_mm": 1.0}]}])
    plugin.process([_job("М", 1, 2.0)])

    _assert_loss_records(
        services, _EVICTED_CONTEXT, ["RobotIoPlugin: задание потеряно (robot_return_job): вытеснено из очереди"]
    )
    assert plugin._reg.last_dropped_job == "robot_return_job: вытеснено из очереди"


def test_oversize_return_batch_reports_every_rejected_job():
    plugin, _ctx, services = _make(maxlen=1)
    plugin.process([{"robot_return_jobs": [{"x_mm": 1.0, "y_mm": 1.0}, {"x_mm": 2.0, "y_mm": 2.0}]}])
    assert not plugin._deque and plugin._reg.jobs_dropped == 2
    _assert_loss_records(
        services,
        "robot_io.forward.batch",
        ["RobotIoPlugin: задание потеряно (robot_return_job): партия возврата отклонена"] * 2,
    )


def test_evicted_legacy_job_without_label_uses_command_name() -> None:
    """Вытесненное задание без char/slot: подпись — robot_enqueue_job."""
    plugin, _ctx, services = _make(maxlen=1)
    plugin.process([{"robot_job": {"x_mm": 1.0, "y_mm": 1.0}}])
    plugin.process([_job("А", 4)])

    _assert_loss_records(
        services, _EVICTED_CONTEXT, ["RobotIoPlugin: задание потеряно (robot_enqueue_job): вытеснено из очереди"]
    )
    assert plugin._reg.last_dropped_job == "robot_enqueue_job: вытеснено из очереди"


def test_filling_queue_to_maxlen_is_not_a_loss() -> None:
    """Граница: заданий ровно maxlen — ни строки, ни инцидента, ни счётчика."""
    plugin, ctx, services = _make(maxlen=2)
    plugin.process([_job("Е", 2)])
    plugin.process([_job("Т", 3)])

    assert _loud_records(services) == []
    assert services.errors.incidents == []
    assert ctx.health.error_count == 0
    assert plugin._reg.jobs_dropped == 0
    assert plugin._reg.last_dropped_job == ""


def test_eviction_during_hub_request_does_not_block_and_names_oldest_waiting() -> None:
    """Форвардер висит в запросе к хабу: process() не блокируется, вытеснено старшее ЖДУЩЕЕ."""
    plugin, _ctx, services = _make(maxlen=2)
    client = _BlockingClient()
    plugin._client = client
    plugin.process([_job("К", 0, 0.0)])
    forwarder = _Forwarder(plugin)
    forwarder.start()
    try:
        assert client.got.wait(3.0), "форвардер не забрал первое задание"

        returned = threading.Event()

        def produce() -> None:
            plugin.process([_job("Е", 2, 1.0), _job("Т", 3, 2.0), _job("А", 4, 3.0)])
            returned.set()

        producer = threading.Thread(target=produce, daemon=True)
        producer.start()
        assert returned.wait(2.0), "process() заблокирован на время запроса к хабу"

        _assert_loss_records(services, _EVICTED_CONTEXT, [_EVICTED_LINE_E2])
    finally:
        client.release.set()
        _wait_until(lambda: len(plugin._deque) == 0)
        forwarder.stop()


# ================================================================== #
# Нет клиента хаба
# ================================================================== #


def _lose_e2_without_client() -> tuple[RobotIoPlugin, PluginContext, _Services]:
    plugin, ctx, services = _make()
    plugin.process([_job("Е", 2)])
    _drain(plugin)
    return plugin, ctx, services


def test_no_client_writes_one_exact_warning_line() -> None:
    """Нет клиента хаба: одна warning-строка с подписью и причиной."""
    _plugin, _ctx, services = _lose_e2_without_client()

    _assert_loss_records(services, _NO_CLIENT_CONTEXT, [_NO_CLIENT_LINE_E2])


def test_no_client_sets_last_dropped_job_and_counter() -> None:
    plugin, _ctx, _services = _lose_e2_without_client()

    assert plugin._reg.jobs_dropped == 1
    assert plugin._reg.last_dropped_job == "буква 'Е', ячейка 2: нет клиента хаба"


def test_no_client_reports_to_health_with_no_client_context() -> None:
    _plugin, ctx, services = _lose_e2_without_client()

    assert _incident_contexts(services) == ["robot_io.forward.no_client"]
    assert ctx.health.error_count == 1
    snapshot = services._health_state.snapshot()
    assert snapshot["last_error"] is not None
    assert snapshot["last_error"]["context"] == "robot_io.forward.no_client"


def test_no_client_every_job_is_loud_including_return_job() -> None:
    """Три потери подряд — три строки (окно голоса не схлопывает); возврат подписан именем команды."""
    plugin, ctx, services = _make()
    plugin.process([_job("М", 0)])
    plugin.process([_job("И", 1)])
    plugin.process([{"robot_return_jobs": [{"x_mm": 5.0, "y_mm": 1.0}]}])

    _drain(plugin)

    _assert_loss_records(
        services,
        _NO_CLIENT_CONTEXT,
        [
            "RobotIoPlugin: задание потеряно (буква 'М', ячейка 0): нет клиента хаба",
            "RobotIoPlugin: задание потеряно (буква 'И', ячейка 1): нет клиента хаба",
            "RobotIoPlugin: задание потеряно (robot_return_job): нет клиента хаба",
        ],
    )
    assert plugin._reg.jobs_dropped == 3
    assert plugin._reg.last_dropped_job == "robot_return_job: нет клиента хаба"
    assert _incident_contexts(services) == ["robot_io.forward.no_client"] * 3
    assert ctx.health.error_count == 3


# ================================================================== #
# Гонка: popleft форвардера между проверкой «полна» и вставкой
# ================================================================== #


class _InterleavingDeque(deque):
    """deque, пускающий соперника в выбранной точке потока-производителя (один раз)."""

    def __init__(self, maxlen: int) -> None:
        super().__init__(maxlen=maxlen)
        self.point: str | None = None
        self.producer: int | None = None
        self.rival: Callable[[], None] | None = None
        self.fired = False

    def _maybe_fire(self, point: str) -> None:
        if self.point == point and threading.get_ident() == self.producer and not self.fired:
            self.fired = True
            assert self.rival is not None
            self.rival()

    def __len__(self) -> int:
        length = super().__len__()
        self._maybe_fire("after_len")  # длина уже прочитана и вот-вот устареет
        return length

    def append(self, item: Any) -> None:
        self._maybe_fire("before_append")
        super().append(item)


@pytest.mark.parametrize("point", ["after_len", "before_append"])
def test_popleft_between_full_check_and_insert_keeps_accounting_true(point: str) -> None:
    """Каждое задание — либо ушло в хаб, либо названо потерянным; ни то и другое сразу.

    Очередь полна (К, Е). Производитель вставляет Т; в выбранной точке форвардер пытается
    забрать голову. Без общего замка он забирает К, вставка уже никого не вытесняет, а
    производитель всё равно считает потерю.
    """
    plugin, _ctx, services = _make(maxlen=2)
    queue = _InterleavingDeque(maxlen=2)
    plugin._deque = queue
    client = _BlockingClient()
    plugin._client = client
    plugin.process([_job("К", 0, 0.0)])
    plugin.process([_job("Е", 2, 1.0)])
    forwarder = _Forwarder(plugin)

    def rival() -> None:
        forwarder.start()
        client.got.wait(_RIVAL_WINDOW_S)

    def produce() -> None:
        queue.producer = threading.get_ident()
        queue.rival = rival
        queue.point = point
        plugin.process([_job("Т", 3, 2.0)])

    try:
        _in_thread(produce)
    finally:
        client.release.set()
    assert queue.fired, f"точка чередования {point} не достигнута: очередь устроена иначе, тест ничего не проверил"
    emptied = _wait_until(lambda: len(plugin._deque) == 0)
    forwarder.stop()
    assert emptied, "форвардер не разобрал очередь"

    labels_by_x = {0.0: "буква 'К', ячейка 0", 1.0: "буква 'Е', ячейка 2", 2.0: "буква 'Т', ячейка 3"}
    sent = [labels_by_x[args["x_mm"]] for _command, args in client.calls]
    assert len(sent) + plugin._reg.jobs_dropped == 3, (
        f"учёт не сходится: в хаб ушло {sent}, jobs_dropped={plugin._reg.jobs_dropped}, заданий 3"
    )
    lost = _lost_labels(services)
    assert len(lost) == plugin._reg.jobs_dropped, f"строки потерь {lost}, jobs_dropped={plugin._reg.jobs_dropped}"
    assert set(lost) & set(sent) == set(), f"названо потерянным то, что ушло в хаб: {set(lost) & set(sent)}"
    assert sorted(lost + sent) == sorted(labels_by_x.values())


# ================================================================== #
# Гонка счётчика jobs_dropped при двух писателях
# ================================================================== #


class _PausingRegisters:
    """Обёртка регистров: первую запись jobs_dropped из потока ``first`` держит, пуская соперника.

    Значение к этому моменту уже вычислено, но не записано — классическое окно потерянного
    обновления.
    """

    def __init__(self, real: Any) -> None:
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "first", None)
        object.__setattr__(self, "rival", None)
        object.__setattr__(self, "fired", False)
        object.__setattr__(self, "rival_wrote", threading.Event())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("first", "rival"):
            object.__setattr__(self, name, value)
            return
        if name != "jobs_dropped":
            setattr(self._real, name, value)
            return
        current = threading.current_thread()
        if current is self.first and not self.fired:
            object.__setattr__(self, "fired", True)
            self.rival()
            setattr(self._real, name, value)
            return
        setattr(self._real, name, value)
        if current is not self.first:
            self.rival_wrote.set()


_FORWARDER_LOSSES = {
    "no_client": None,
    "refused": lambda: _Client(dict(_REFUSED)),
    "exception": lambda: _Client(RuntimeError("таймаут IPC")),
}


@pytest.mark.parametrize("kind", list(_FORWARDER_LOSSES))
def test_counter_race_forwarder_loss_inside_eviction_increment(kind: str) -> None:
    """Потеря форвардера посреди инкремента вытеснения: все три потери сосчитаны."""
    plugin, _ctx, _services = _make(maxlen=2)
    factory = _FORWARDER_LOSSES[kind]
    plugin._client = factory() if factory else None
    plugin.process([_job("К", 0)])
    plugin.process([_job("Е", 2)])
    regs = _PausingRegisters(plugin._reg)
    plugin._reg = regs
    forwarder = _Forwarder(plugin)

    def rival() -> None:
        forwarder.start()
        regs.rival_wrote.wait(_RIVAL_WINDOW_S)

    def produce() -> None:
        regs.rival = rival
        regs.first = threading.current_thread()
        plugin.process([_job("Т", 3)])

    _in_thread(produce)
    assert regs.fired, "вытеснение не записало jobs_dropped из потока process()"
    emptied = _wait_until(lambda: len(plugin._deque) == 0)
    forwarder.stop()
    assert emptied, "форвардер не разобрал очередь"

    # Одно вытеснение и две потери форвардера.
    assert regs.jobs_dropped == 3


@pytest.mark.parametrize("kind", list(_FORWARDER_LOSSES))
def test_counter_race_eviction_inside_forwarder_increment(kind: str) -> None:
    """Вытеснение посреди инкремента форвардера: все четыре задания потеряны и сосчитаны."""
    plugin, _ctx, _services = _make(maxlen=2)
    factory = _FORWARDER_LOSSES[kind]
    plugin._client = factory() if factory else None
    plugin.process([_job("К", 0)])
    regs = _PausingRegisters(plugin._reg)
    plugin._reg = regs
    forwarder = _Forwarder(plugin)
    produced = threading.Event()

    def produce() -> None:
        plugin.process([_job("Е", 2), _job("Т", 3), _job("А", 4)])
        produced.set()

    producer = threading.Thread(target=produce, daemon=True)

    def rival() -> None:
        producer.start()
        regs.rival_wrote.wait(_RIVAL_WINDOW_S)

    regs.rival = rival
    regs.first = forwarder.thread
    forwarder.start()
    done = produced.wait(_DEADLINE_S)
    emptied = _wait_until(lambda: len(plugin._deque) == 0)
    forwarder.stop()
    assert regs.fired, "форвардер не записал jobs_dropped"
    assert done, "process() завис"
    assert emptied, "форвардер не разобрал очередь"

    # Клиент отказывает всегда: каждое из четырёх заданий потеряно ровно один раз.
    assert regs.jobs_dropped == 4


# ------------------------------------------------------------------ #
# Приёмка: 2 потока x 1000 заданий
# ------------------------------------------------------------------ #


@pytest.fixture
def _tight_switching():
    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        yield
    finally:
        sys.setswitchinterval(previous)


def _run_all(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60.0)
    assert not any(thread.is_alive() for thread in threads), "производитель завис"


def _producer(plugin: RobotIoPlugin, char: str) -> threading.Thread:
    def run() -> None:
        for slot in range(1000):
            plugin.process([_job(char, slot)])

    return threading.Thread(target=run, daemon=True)


def test_two_producers_thousand_jobs_counter_equals_lines(_tight_switching) -> None:
    """2 потока x 1000 заданий, maxlen 2: 1998 потерь, jobs_dropped равен числу строк."""
    plugin, ctx, services = _make(maxlen=2)

    _run_all([_producer(plugin, "А"), _producer(plugin, "Б")])

    lost = _lost_labels(services)
    assert len(lost) == 1998
    assert len(set(lost)) == 1998
    assert plugin._reg.jobs_dropped == 1998
    assert ctx.health.error_count == 1998


def test_producer_and_forwarder_thousand_jobs_counter_equals_lines(_tight_switching) -> None:
    """process() x 1000 против форвардера без клиента: каждое задание потеряно один раз."""
    plugin, ctx, services = _make(maxlen=2)
    forwarder = _Forwarder(plugin)
    forwarder.start()

    _run_all([_producer(plugin, "А")])
    emptied = _wait_until(lambda: len(plugin._deque) == 0, timeout=30.0)
    forwarder.stop()
    assert emptied, "форвардер не разобрал очередь"

    lost = _lost_labels(services)
    assert len(lost) == 1000
    assert len(set(lost)) == 1000
    assert plugin._reg.jobs_dropped == 1000
    assert ctx.health.error_count == 1000
