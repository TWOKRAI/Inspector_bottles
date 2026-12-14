# -*- coding: utf-8 -*-
"""Хазард-тесты автора F1c (teamlead): гонки, повторный вход, закрытие, наблюдатель, порядок ответов снятых.

Стенд — тот же, что у приёмки (``test_preempt_stop``): настоящие ``CommandManager``, ``KeyedExecutor``,
``ExecutorManager``, ``WorkerManager``; двойники — обработчики прибора и слоты ``logger`` / ``stats``.
Всё, что может зависнуть, — в daemon-потоке с дедлайном. Ожидаемые значения — литералы.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.tests.test_preempt_stop import (
    HOLD_S,
    PREEMPTED,
    STOP_OK,
    WAIT_S,
    Gate,
    Observer,
    Reply,
    Stand,
    _Abort,
    bounded,
)

_ERRORS = "command_manager.command.execution.errors"
_OBSERVER_ERRORS = "command_manager.observer.errors"


@pytest.fixture
def stand() -> Iterator[Stand]:
    instance = Stand()
    try:
        yield instance
    finally:
        instance.close()


def _stop_message(device: str) -> dict:
    return {"command": "stop", "data": {"device_id": device}}


# ---------------------------------------------------------------------------
# Гонки: СТОП на потоке приёма против повтора на рабочем; два потока на один ключ
# ---------------------------------------------------------------------------


def test_h1_stop_while_repeat_runs_gets_own_repeat(stand: Stand) -> None:
    """Повтор СТОП исполняется на рабочем; новый СТОП того же прибора на потоке приёма идёт ПАРАЛЛЕЛЬНО ему
    (остаток ADR: обработчик стоп-класса обязан быть потокобезопасным) и ставит свой повтор — после первого."""
    stand.executor()
    stand.ordinary("move")
    repeat_gate = Gate()
    stand.extra_releases.append(repeat_gate.release)
    calls: list[int] = []

    def stop(data: dict) -> dict:
        calls.append(1)
        number = len(calls)
        stand.wire("D").append(f"stop{number}")
        if number == 2:  # первый повтор держится на рабочем
            repeat_gate.started.set()
            repeat_gate.release.wait(HOLD_S)
        return STOP_OK

    stand.stop_class("stop", handler=stop)
    stand.running("move", "D")
    assert stand.call("stop", "D") == STOP_OK
    stand.release("move", "D")
    assert repeat_gate.started.wait(WAIT_S), "повтор не взят рабочим"

    assert stand.call("stop", "D") == STOP_OK  # поток приёма, пока повтор держится

    repeat_gate.release.set()
    stand.drain()
    assert stand.wire("D") == ["stop1", "move", "stop2", "stop3", "stop4"]
    assert stand.log.of("warning") == []
    assert stand.stats.of(_ERRORS) == []


def test_h2_two_threads_one_key_one_repeat(stand: Stand) -> None:
    """Два СТОП одного прибора из двух потоков разом: оба обработчика вызваны, повтор один (замена по имени)."""
    stand.executor()
    stand.ordinary("move")
    stand.stop_class("stop")
    stand.running("move", "D")
    barrier = threading.Barrier(2)
    answers: list[Any] = []

    def one() -> None:
        barrier.wait(WAIT_S)
        answers.append(stand.cm.handle_command(_stop_message("D")))

    threads = [threading.Thread(target=one, name=f"h2-{i}", daemon=True) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT_S)
        assert not thread.is_alive(), "СТОП из второго потока завис"

    assert answers == [STOP_OK, STOP_OK]
    stand.release_all()
    stand.drain()
    assert stand.wire("D") == ["stop", "stop", "move", "stop"]
    assert stand.log.of("warning") == []
    assert stand.stats.of(_ERRORS) == []


# ---------------------------------------------------------------------------
# Повторный вход
# ---------------------------------------------------------------------------


def test_h3_stop_handler_reenters_other_stop_class(stand: Stand) -> None:
    """Обработчик ``stop`` на потоке приёма зовёт ``clear_queue`` того же прибора: вложенный повтор поставлен
    раньше внешнего (его ``finally`` раньше) — на проводе после ``move`` сначала ``clear_queue``, потом ``stop``."""
    stand.executor()
    stand.ordinary("move")
    stand.stop_class("clear_queue")

    def stop(data: dict) -> dict:
        stand.wire("D").append("stop")
        if stand.wire("D").count("stop") == 1:
            nested = stand.cm.handle_command({"command": "clear_queue", "data": {"device_id": "D"}})
            assert nested == {"success": True, "did": "clear_queue"}
        return STOP_OK

    stand.stop_class("stop", handler=stop)
    stand.running("move", "D")

    assert stand.call("stop", "D") == STOP_OK
    stand.release_all()
    stand.drain()

    assert stand.wire("D") == ["stop", "clear_queue", "move", "clear_queue", "stop"]
    assert stand.log.of("warning") == []


class _ReenterReply:
    """``reply`` снятой команды, который сам шлёт СТОП того же прибора (на потоке снятия)."""

    def __init__(self, stand: Stand, device: str) -> None:
        self.stand = stand
        self.device = device
        self.payloads: list[Any] = []
        self.nested: list[Any] = []

    def __call__(self, payload: Any) -> None:
        self.payloads.append(payload)
        self.nested.append(self.stand.cm.handle_command(_stop_message(self.device)))


def test_h3b_stop_from_reply_of_preempted(stand: Stand) -> None:
    """``reply`` снятой ``run`` A шлёт ``stop`` A (повторный вход в снятие): без зависания; внешний повтор
    заменяет вложенный — на проводе после ``status`` один ``stop``."""
    stand.executor()
    stand.ordinary("status", "run")
    stand.stop_class("stop")
    stand.running("status", "A")
    reenter = _ReenterReply(stand, "A")
    stand.queue("run", "A", reply=reenter)

    assert stand.call("stop", "A") == STOP_OK

    assert reenter.payloads == [PREEMPTED]
    assert reenter.nested == [STOP_OK]
    stand.release_all()
    stand.drain()
    assert stand.wire("A") == ["stop", "stop", "status", "stop"]


# ---------------------------------------------------------------------------
# Закрытие и should_reject между снятием и повтором
# ---------------------------------------------------------------------------


class _RefusedSignal(Observer):
    def __init__(self) -> None:
        super().__init__()
        self.refused = threading.Event()

    def __call__(self, phase: str, ctx: dict) -> None:
        super().__call__(phase, ctx)
        if phase == "refused" and ctx["command"] == "stop":
            self.refused.set()


def test_h4_should_reject_drops_waiting_repeat_one_warning(stand: Stand) -> None:
    """Повтор поставлен, затем ``should_reject`` -> ``True``: повтор снят ``system_stopping`` на рабочем —
    один WARNING о повторе, одна метрика ошибки, фаза ``refused`` с ``preempt_repeat`` ``True``."""
    rejecting = threading.Event()
    stand.executor(should_reject=rejecting.is_set)
    stand.ordinary("move")
    stand.stop_class("stop", metadata={"observe": "full"})
    observer = _RefusedSignal()
    stand.cm.add_observer("h4", observer)
    move = stand.running("move", "D")

    assert stand.call("stop", "D") == STOP_OK
    rejecting.set()
    stand.release("move", "D")

    assert move.wait() == [{"success": True, "did": "move"}]
    assert observer.refused.wait(WAIT_S), "отказ повтора не пришёл"
    warnings = stand.log.of("warning")
    assert len(warnings) == 1 and "system_stopping" in warnings[0], warnings
    assert stand.stats.of(_ERRORS) == [{"command": "stop"}]
    assert observer.marks("stop") == [
        ("received", "", False),
        ("finished", "", False),
        ("refused", "system_stopping", True),
    ]
    assert stand.wire("D") == ["stop", "move"]


# ---------------------------------------------------------------------------
# Наблюдатель бросает во время повтора
# ---------------------------------------------------------------------------


def test_h5_observer_exception_during_repeat(stand: Stand) -> None:
    """Наблюдатель бросает ``Exception`` на фазах повтора: повтор исполнен, сбой учтён (метрика на каждый,
    WARNING раз на имя), ответ СТОП прежний."""
    stand.executor()
    stand.ordinary("move")
    stand.stop_class("stop", metadata={"observe": "full"})

    def observer(phase: str, ctx: dict) -> None:
        if ctx["preempt_repeat"]:
            raise RuntimeError("observer broke")

    stand.cm.add_observer("h5", observer)
    stand.running("move", "D")

    assert stand.call("stop", "D") == STOP_OK
    stand.release_all()
    stand.drain()

    assert stand.wire("D") == ["stop", "move", "stop"]
    assert stand.stats.of(_OBSERVER_ERRORS) == [{"observer": "h5"}, {"observer": "h5"}]
    assert len(stand.log.of("warning")) == 1


def test_h5b_observer_base_exception_during_repeat_keeps_executor(stand: Stand) -> None:
    """Сбой наблюдателя не отменяет повтор и не закрывает исполнитель другого прибора."""
    stand.executor(max_workers=1)
    stand.ordinary("move", "status")
    stand.stop_class("stop", metadata={"observe": "full"})

    def observer(phase: str, ctx: dict) -> None:
        if ctx["preempt_repeat"]:
            raise _Abort("observer")

    stand.cm.add_observer("h5b", observer)
    stand.running("move", "D")

    assert stand.call("stop", "D") == STOP_OK
    stand.release_all()
    stand.drain()
    other = stand.queue("status", "E")

    assert other.wait() == [{"success": True, "did": "status"}]
    assert stand.wire("D") == ["stop", "move", "stop"]
    assert stand.stats.of(_OBSERVER_ERRORS) == [{"observer": "h5b"}] * 2
    assert len(stand.log.of("warning")) == 1
    assert not stand.log.of("error")
    assert [text for level, text in stand.ex_logs["io"].records if level == "ERROR"] == []


@pytest.mark.parametrize("broken_phase", ["received", "finished"])
def test_stop_executor_survives_observer_abort(stand: Stand, broken_phase: str) -> None:
    """Один рабочий обслуживает обе команды. После сбоя первый ответ и следующий СТОП обязательны."""
    stand.executor()
    stand.executor("stop_ex", max_workers=1)
    stand.park_all(executor="stop_ex", metadata={"observe": "full"})

    def abort(phase: str, ctx: dict) -> None:
        if phase == broken_phase:
            raise _Abort("private")

    healthy = Observer()
    stand.cm.add_observer("broken", abort)
    stand.cm.add_observer("healthy", healthy)
    first = stand.queue("park_all", "A")
    first.wait()
    second = stand.queue("park_all", "B")
    second.wait()
    stand.drain("stop_ex")

    assert first.got() == second.got() == [{"success": True, "did": "park_all"}]
    assert stand.wire("R") == ["park", "park"]
    assert healthy.marks("park_all") == [("received", "", False), ("finished", "", False)] * 2
    assert stand.stats.of(_OBSERVER_ERRORS) == [{"observer": "broken"}] * 2
    assert not stand.stats.of(_ERRORS)
    warnings = stand.log.of("warning")
    assert len(warnings) == 1 and "_Abort" in warnings[0] and "private" not in warnings[0]


# ---------------------------------------------------------------------------
# Порядок ответов снятых
# ---------------------------------------------------------------------------


class _Tagged:
    def __init__(self, tag: str, order: list[tuple[str, Any, int]]) -> None:
        self.tag = tag
        self.order = order

    def __call__(self, payload: Any) -> None:
        self.order.append((self.tag, payload, threading.get_ident()))


def test_h6_preempted_replies_in_submit_order_before_handler(stand: Stand) -> None:
    """Снятые отвечены в порядке подачи, все — до входа в обработчик и на потоке ``handle_command``."""
    stand.executor()
    stand.ordinary("status", "run", "move")
    order: list[tuple[str, Any, int]] = []

    def stop(data: dict) -> dict:
        order.append(("handler", None, threading.get_ident()))
        return STOP_OK

    stand.stop_class("stop", handler=stop)
    stand.running("status", "A")
    for name in ("run", "move", "status"):
        stand.queue(name, "A", reply=_Tagged(name, order))

    assert bounded(lambda: stand.cm.handle_command(_stop_message("A"))) == STOP_OK

    assert [(tag, payload) for tag, payload, _ident in order] == [
        ("run", PREEMPTED),
        ("move", PREEMPTED),
        ("status", PREEMPTED),
        ("handler", None),
    ]
    assert len({ident for _tag, _payload, ident in order}) == 1
    stand.release_all()


def test_h7_targets_all_cancel_before_own_executor_submit(stand: Stand) -> None:
    """Д2(а) для ``targets="all"`` со своим исполнителем: снятие ДО подачи. Зонд — ``should_reject`` исполнителя
    ``stop_ex``: его первый вызов идёт внутри ``submit`` на потоке ``handle_command`` и видит, снята ли уже
    ждущая ``run`` A (приёмка 14 этого не различает: она смотрит только к возврату ``handle_command``)."""
    run_box: dict[str, Reply] = {}
    seen_at_submit: list[list[Any]] = []

    def probe() -> bool:
        if "run" in run_box:
            seen_at_submit.append(run_box["run"].got())
        return False

    stand.executor("io")
    stand.executor("stop_ex", should_reject=probe)
    stand.ordinary("status", "run")
    stand.park_all(executor="stop_ex")
    stand.running("status", "A")
    run_box["run"] = stand.queue("run", "A")
    park = Reply()

    assert stand.call("park_all", data={}, reply=park) is DEFERRED

    assert seen_at_submit[0] == [PREEMPTED]
    assert park.wait() == [{"success": True, "did": "park_all"}]
    stand.release_all()


# ---------------------------------------------------------------------------
# Ревью стадии 5: самоотвечающий стоп; стоп изнутри своего повтора
# ---------------------------------------------------------------------------


def test_h8_manages_own_reply_with_key_from_refused(stand: Stand) -> None:
    """``preempts`` + ``key_from`` + ``metadata.manages_own_reply`` — отказ: ``False``, один WARNING, команды нет
    (повтор ответил бы на тот же запрос второй раз). Контроль: тот же флаг с ``targets="all"`` (повтора нет) принят."""
    stand.executor()
    before = len(stand.log.of("warning"))

    refused = stand.cm.register_command(
        "self_reply_stop",
        lambda d: d,
        preempts="io",
        key_from="device_id",
        metadata={"manages_own_reply": True},
    )

    assert refused is False
    assert len(stand.log.of("warning")) - before == 1, stand.log.of("warning")
    assert stand.cm.get_command_info("self_reply_stop") is None
    accepted = stand.cm.register_command(
        "self_reply_park", lambda d: d, preempts="io", targets="all", metadata={"manages_own_reply": True}
    )
    assert accepted is True


def test_h9_stop_calling_itself_from_repeat_does_not_loop(stand: Stand) -> None:
    """Обработчик ``stop`` зовёт свой же ``stop`` того же прибора (охрана от рекурсии — на потоке). На потоке приёма
    вложенный повтор ставится как раньше; изнутри повтора — нет: повторы конечны, следующий ``run`` D исполнен."""
    stand.executor()
    stand.ordinary("move", "run")
    inside = threading.local()

    def stop(data: dict) -> dict:
        stand.wire("D").append("stop")
        if not getattr(inside, "on", False):
            inside.on = True
            try:
                assert stand.cm.handle_command(_stop_message("D")) == STOP_OK
            finally:
                inside.on = False
        return STOP_OK

    stand.stop_class("stop", handler=stop)
    stand.running("move", "D")

    assert stand.call("stop", "D") == STOP_OK
    stand.release_all()
    stand.drain()
    later = stand.queue("run", "D")

    assert later.wait() == [{"success": True, "did": "run"}]
    stand.drain()
    assert stand.wire("D") == ["stop", "stop", "move", "stop", "stop", "run"]


def test_h10_a_stop_b_stop_a_stop_one_key(stand: Stand) -> None:
    """``A`` -> ``B`` -> ``A`` на одном ключе (переход по полю ``hop``). Поток приёма ставит повторы ``B`` и ``A``
    (внешний ``A`` заменяет вложенный); изнутри повторов новых повторов нет."""
    stand.executor()
    stand.ordinary("move")

    def chain(name: str) -> Callable[[dict], dict]:
        def handler(data: dict) -> dict:
            hop = data.get("hop", 0)
            stand.wire("D").append(f"{name}{hop}")
            if hop < 2:
                nxt = "stop_b" if name == "stop_a" else "stop_a"
                stand.cm.handle_command({"command": nxt, "data": {"device_id": "D", "hop": hop + 1}})
            return STOP_OK

        return handler

    stand.stop_class("stop_a", handler=chain("stop_a"))
    stand.stop_class("stop_b", handler=chain("stop_b"))
    stand.running("move", "D")

    assert stand.call("stop_a", data={"device_id": "D", "hop": 0}) == STOP_OK
    stand.release_all()
    stand.drain()

    assert stand.wire("D") == [
        "stop_a0",
        "stop_b1",
        "stop_a2",
        "move",
        "stop_b1",
        "stop_a2",
        "stop_a0",
        "stop_b1",
        "stop_a2",
    ]


def test_h11_stop_of_other_key_from_repeat_still_repeats(stand: Stand) -> None:
    """Метка — по пересечению ключа: повтор ``stop`` D зовёт ``stop`` E при исполняемой ``move`` E — повтор E
    ставится (ключ E повтором D не занят)."""
    stand.executor()
    stand.ordinary("move")
    calls_d: list[int] = []
    called_e = threading.Event()

    def stop(data: dict) -> dict:
        device = data["device_id"]
        stand.wire(device).append("stop")
        if device == "D":
            calls_d.append(1)
            if len(calls_d) == 2:  # повтор D
                assert stand.cm.handle_command(_stop_message("E")) == STOP_OK
                called_e.set()
        return STOP_OK

    stand.stop_class("stop", handler=stop)
    stand.running("move", "D")
    stand.running("move", "E")

    assert stand.call("stop", "D") == STOP_OK
    stand.release("move", "D")
    assert called_e.wait(WAIT_S), "повтор D не позвал stop E"
    stand.release("move", "E")
    stand.drain()

    assert stand.wire("D") == ["stop", "move", "stop"]
    assert stand.wire("E") == ["stop", "move", "stop"]


def test_h12_same_key_other_executor_from_repeat_still_repeats(stand: Stand) -> None:
    """Метка — пара (исполнитель, ключ): повтор ``stop`` D на ``io`` зовёт ``stop2`` D, чей ``preempts`` — ``io2``
    с исполняемой ``move2`` D. Повтор ``stop2`` ставится: операцию на ``io2`` повтор на ``io`` не держит."""
    stand.executor("io")
    stand.executor("io2")
    stand.ordinary("move")
    assert stand.cm.register_command("move2", stand.device("move2"), executor="io2", key_from="device_id") is True
    assert stand.cm.register_command("stop2", stand.device("stop2"), preempts="io2", key_from="device_id") is True
    calls: list[int] = []
    called = threading.Event()

    def stop(data: dict) -> dict:
        stand.wire("D").append("stop")
        calls.append(1)
        if len(calls) == 2:  # повтор stop на io
            assert stand.cm.handle_command({"command": "stop2", "data": {"device_id": "D"}}) == {
                "success": True,
                "did": "stop2",
            }
            called.set()
        return STOP_OK

    stand.stop_class("stop", handler=stop)
    stand.running("move", "D")
    stand.running("move2", "D")

    assert stand.call("stop", "D") == STOP_OK
    stand.release("move", "D")
    assert called.wait(WAIT_S), "повтор stop не позвал stop2"
    stand.release("move2", "D")
    stand.drain("io")
    stand.drain("io2")

    assert stand.wire("D") == ["stop", "move", "stop", "stop2", "move2", "stop2"]


def test_h13_repeat_mark_cleared_after_repeat(stand: Stand) -> None:
    """Метка повтора снимается после него: на том же (единственном) рабочем следующая операция D, зовущая ``stop`` D
    (форма приёмки 18), получает свой повтор — ``['stop','move','stop']`` во второй фазе."""
    stand.executor(max_workers=1)
    stand.ordinary("move")
    stand.stop_class("stop")
    stand.running("move", "D")
    assert stand.call("stop", "D") == STOP_OK
    stand.release_all()
    stand.drain()
    assert stand.wire("D") == ["stop", "move", "stop"]  # фаза 1: повтор исполнен на рабочем

    def op(data: dict) -> dict:
        stand.cm.handle_command(_stop_message("D"))
        stand.wire("D").append("move")
        return {"success": True, "did": "op"}

    assert stand.cm.register_command("op", op, executor="io", key_from="device_id") is True
    assert stand.queue("op", "D").wait() == [{"success": True, "did": "op"}]
    stand.drain()

    assert stand.wire("D")[3:] == ["stop", "move", "stop"]


def test_h14_update_metadata_refuses_manages_own_reply(stand: Stand) -> None:
    """``update_command_metadata`` не создаёт отказанную пару: стоп-класс с ``key_from`` + ``manages_own_reply`` ->
    ``False``, один WARNING, метаданные прежние."""
    stand.executor()
    stand.stop_class("stop", metadata={"description": "d"})
    before = len(stand.log.of("warning"))

    assert stand.cm.update_command_metadata("stop", {"manages_own_reply": True}) is False

    assert len(stand.log.of("warning")) - before == 1, stand.log.of("warning")
    assert stand.cm.get_command_info("stop")["metadata"] == {"description": "d", "preempts": "io"}
