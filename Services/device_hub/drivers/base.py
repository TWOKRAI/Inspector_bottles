"""BaseDeviceDriver — базовый класс драйверов устройств (Р5/У7).

Наследует BaseManager + ObservableMixin (правило владельца: все компоненты
через BaseManager). Инъекции clock/sleep — как у RobotClient — для
детерминированных тестов.

Quality codes (ревью Р8): каждый snapshot несёт quality + ts:
    good  — последний tick успешен
    stale — драйвер сам пометил (напр. carrier busy)
    bad   — последний tick упал / нет соединения

Stats: tx_ok, tx_err, reconnects, last_latency_ms — диагностические счётчики.
"""

from __future__ import annotations

import inspect
import math
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import time
from typing import Any, ClassVar

from multiprocess_framework.modules.base_manager import BaseManager, ObservableMixin
from multiprocess_framework.modules.process_module.health import FRAMEWORK_CODES, check_action, merge_codes
from multiprocess_framework.modules.logger_module import get_std_logger
from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow
from Services.device_hub.operation_gate import ordered_key_number
from Services.device_hub.spi import OperationReceipt, OpSpec

#: Писатель драйверов. НЕ ``self._log_*`` миксина: слоты ``logger``/``error``/
#: ``stats`` драйверу никто не регистрирует (проверено grep'ом по
#: ``Services/device_hub``: ни одного ``register_manager``), поэтому вызов миксина
#: тихо возвращает ``None`` и считает отказ в ``manager_call_failures`` — запись не
#: доезжает никуда. Через вид над единственным писателем она доезжает; так же
#: устроен соседний ``Services/modbus/sdk/client.py``. Разъём драйверов —
#: отдельный долг, не эта правка.
logger = get_std_logger(__name__)

#: Операции, допустимые как действие паузы (``pause_action`` драйвера и ``params.pause_action`` записи). Правило
#: ``immediate=True`` каталога операций не годится одно: ``park`` (возит робота «домой») и ``jog_hold`` (движение)
#: тоже ``immediate``. Остановка — только ``stop`` и ``abort``.
PAUSE_OPS: frozenset[str] = frozenset({"stop", "abort"})


class OperationLease(threading.Event):
    """Проверяется и под замком транспорта. Обновляется только владельцем очереди."""

    def __init__(self, clock: Any, until: float) -> None:
        super().__init__()
        self._clock = clock
        self.until = until

    def is_set(self) -> bool:
        return super().is_set() or self._clock() >= self.until


@dataclass(frozen=True, slots=True)
class Operation:
    """Immutable identity, kept by the executor through retries and cancellation."""

    key: str
    op: str
    owner: str
    arm: str
    token: str
    revoked: threading.Event
    receipt: OperationReceipt | None = None


class OperationLedger:
    """All transitions run under the owner's one queue lock. No I/O or background work."""

    def __init__(self, subject: str, specs: dict[str, OpSpec], clock: Any) -> None:
        self.subject = subject
        self.specs = specs
        self.clock = clock
        self.lock = threading.Lock()
        self.window = EventWindow()
        self.owner = self.arm = self.closed_reason = ""
        self.token: str = ""  # nosec B105 — пустой идентификатор закрытого прогона
        self.revoked = OperationLease(clock, 0.0)
        self.revoked.set()
        self.unresolved_reason = ""  # Сверка после unknown. Смена допуска и park не являются сверкой.
        self.activity_revision = 0
        self.reconciliation: tuple[str, str] | None = None
        self.recovery_pending = False
        self.writer: OperationWriter | None = None
        self.draining = False
        self._high = 0
        self._tickets: set[str] = set()
        self.observers: dict[str, OperationReceipt] = {}
        self._active: dict[str, tuple[Operation, dict, dict]] = {}
        self._finished: OrderedDict[str, tuple[dict, dict]] = OrderedDict()

    def accepting(self) -> bool:
        return not self.revoked.is_set()

    def drained(self) -> bool:
        """Под общим замком. Учитывает и интервал от создания квитанции до admit."""
        return not (self._active or self.observers or self.unresolved_reason or self.recovery_pending)

    def quiescent(self) -> bool:
        return not self.accepting() and not self._active

    def recovery_revision(self, writer: OperationWriter) -> int | None:
        """Под замком очереди. Наличие unknown допускается, незакрытой квитанции — нет."""
        if self.writer is not writer or self.draining or self.observers or not self.quiescent():
            return None
        return self.activity_revision

    def reconcile(self, writer: OperationWriter, revision: int, recovery_id: str) -> bool:
        """Под тем же замком после проверки остановки. Не выдаёт нового допуска."""
        if type(revision) is not int or not recovery_id or self.recovery_revision(writer) != revision:
            return False
        if self.reconciliation and self.reconciliation[0] == recovery_id:
            return False
        self.reconciliation = recovery_id, self.unresolved_reason
        self.recovery_pending = True
        self.unresolved_reason = ""
        self.activity_revision += 1
        return True

    def open(self, owner: str, arm: str, token: str, until: float) -> bool:
        if not all(type(v) is str and v.strip() and len(v) <= 128 for v in (owner, arm, token)):
            return False
        if type(until) not in (int, float) or not math.isfinite(until) or until <= self.clock():
            return False
        if self.unresolved_reason or self.recovery_pending:
            return False
        if token == self.token:
            if (owner, arm) != (self.owner, self.arm) or not self.accepting():
                return False
            self.revoked.until = until
            return True
        if self.draining or self.accepting() or self._active or arm == self.arm:
            return False
        if owner != self.owner:
            self._high = 0
            self._tickets.clear()
        self.owner, self.arm, self.token = owner, arm, token
        self.activity_revision += 1
        self.closed_reason = ""
        self.revoked = OperationLease(self.clock, until)
        return True

    def _record(self, item: Operation, stage: str, reason: str = "", **extra: Any) -> dict:
        record = dict(
            subject=self.subject,
            op=item.op,
            owner=item.owner,
            arm=item.arm,
            run_token=item.token,
            stage=stage,
            reason_code=reason,
            reason=reason,
            **extra,
        )
        record[self.specs[item.op].result_key] = item.key
        self.window.append(record)
        self.activity_revision += 1
        return record

    def admit(self, op: str, args: dict, *, check_only: bool = False) -> tuple[Operation | None, dict]:
        spec = self.specs[op]
        key = args.get(spec.result_key)
        token = args.get("run_token")

        def refuse(code: str, stage: str = "refused") -> tuple[None, dict]:
            if stage == "unknown":
                # Противоречие ключа обнаруживается и при предварительной проверке до admit.
                self.hold(code)
            return None, dict(
                status="error",
                stage=stage,
                reason_code=code,
                message=code,
                **{spec.result_key: key if isinstance(key, str) else ""},
            )

        if (
            not self.accepting()
            or token != self.token
            or type(key) is not str
            or not key
            or len(key) > 128
            or not key.isprintable()
            or key.strip() != key
        ):
            return refuse("operation.not_admitted")
        if key in self._active or key in self._finished:
            prev, record = self._active[key][1:] if key in self._active else self._finished[key]
            if prev != args or record["op"] != op:
                return refuse("operation.key_conflict", "unknown")
            return None, dict(record, status="ok", duplicate=True)
        if self.draining:
            return refuse("operation.draining")
        if spec.ordered_key:
            n = ordered_key_number(key, self.owner)
            if n is None:
                return refuse("operation.key_invalid")
            if n <= self._high:
                return refuse("operation.history_lost", "unknown")
            if check_only:
                return None, {}
            self._high = n
        else:
            if key in self._tickets or len(self._tickets) >= 64:
                return refuse("operation.ticket_limit", "unknown")
            if check_only:
                return None, {}
            self._tickets.add(key)
        receipt = self.observers.get(key)
        item = Operation(key, op, self.owner, self.arm, self.token, self.revoked, receipt)
        record = self._record(item, "queued")
        self._active[key] = item, deepcopy(args), record
        if receipt is not None:
            receipt.accepted = True
        return item, dict(status="ok", stage="queued", **{spec.result_key: key})

    def transition(self, item: Operation, stage: str, reason: str = "", **extra: Any) -> bool:
        current = self._active.get(item.key)
        if current is None or current[0] is not item:
            return False
        _, args, previous = current
        if stage not in ("sent", "done", "refused", "cancelled", "unknown"):
            raise ValueError("invalid operation stage")
        if stage == "done" and previous["stage"] != "sent":
            return False
        if stage == "sent" and previous["stage"] != "queued":
            return False
        if stage in ("refused", "cancelled", "unknown") and not reason:
            raise ValueError("missing terminal reason")
        if previous["stage"] == "sent" and stage in ("refused", "cancelled"):
            stage = "unknown"
        record = self._record(item, stage, reason, **extra)
        if stage == "sent":
            self._active[item.key] = item, args, record
            return True
        if item.receipt is not None:
            item.receipt.terminal = record.copy()
        del self._active[item.key]
        self._finished[item.key] = args, record
        if len(self._finished) > 64:
            self._finished.popitem(last=False)
        if stage == "unknown":
            self.hold(reason)
        return True

    def hold(self, reason: str) -> None:
        """Сохранить первую неопределённость до сверки даже при последующей остановке."""
        self.unresolved_reason = self.unresolved_reason or reason
        self.activity_revision += 1
        self.close(self.unresolved_reason)

    def close(self, reason: str) -> None:
        """Снятие из очереди делает исполнитель под этим же замком. Финал в полёте определяет он."""
        self.revoked.set()
        self.closed_reason = reason

    def snapshot(self, now: float) -> list[dict]:
        return self.window.snapshot(
            now,
            owner=self.owner,
            arm=self.arm,
            run_token=self.token,
            accepting=self.accepting(),
            closed_reason=self.unresolved_reason or self.closed_reason,
            active=[entry[2] for entry in self._active.values()],
        )


class OperationWriter:
    """Право одного экземпляра менять учёт маршрута. Вызывается под общим замком очереди."""

    def __init__(self, ledger: OperationLedger) -> None:
        self.ledger = ledger
        self.lock = ledger.lock

    @property
    def current(self) -> bool:
        return self.ledger.writer is self

    @property
    def token(self) -> str:
        return self.ledger.token if self.current else ""

    @property
    def revoked(self) -> OperationLease:
        return self.ledger.revoked

    @property
    def closed_reason(self) -> str:
        return self.ledger.closed_reason

    @property
    def unresolved_reason(self) -> str:
        return self.ledger.unresolved_reason

    def accepting(self) -> bool:
        # Действие допуска уже принятого задания и разрешение новой выдачи различаются.
        return self.current and self.ledger.accepting()

    def open(self, owner: str, arm: str, token: str, until: float) -> bool:
        return self.current and self.ledger.open(owner, arm, token, until)

    def close(self, reason: str) -> None:
        if self.current:
            self.ledger.close(reason)

    def admit(self, op: str, args: dict, *, check_only: bool = False) -> tuple[Operation | None, dict]:
        if not self.current:
            key = self.ledger.specs[op].result_key
            return None, dict(
                status="error",
                stage="refused",
                reason_code="operation.replaced",
                message="operation.replaced",
                **{key: args.get(key, "")},
            )
        return self.ledger.admit(op, args, check_only=check_only)

    def transition(self, item: Operation, stage: str, reason: str = "", **extra: Any) -> bool:
        return self.current and self.ledger.transition(item, stage, reason, **extra)


class BaseDeviceDriver(BaseManager, ObservableMixin):
    """Базовый драйвер устройства.

    Подклассы обязаны реализовать:
        kind       — строка ("robot", "vfd", ...)
        connect()  — установить соединение
        disconnect() — закрыть соединение
        is_connected — property
        tick(stop_event) -> dict | None — один шаг поллинга
        call(op, args) -> dict — диспетчер операций

    Args:
        entry:    DeviceEntry описывающий устройство.
        protocol: DeviceProtocol или None (hikvision).
        clock:    Источник монотонного времени (для тестов).
        sleep:    Функция паузы (для тестов).
    """

    kind: str = ""

    # Умолчания контракта ``DeviceDriver`` (``Services/device_hub/spi.py``). Атрибуты класса, не ``property``:
    # подкласс вправе присвоить имя в ``__init__`` или перекрыть его своим свойством.
    OP_SPECS: ClassVar[tuple[OpSpec, ...]] = ()
    CONDITION_CODES: ClassVar[Mapping[str, str]] = {}
    CONDITION_ACTIONS: ClassVar[Mapping[str, dict]] = {}
    config_warnings: tuple[str, ...] = ()

    def conditions(self) -> list[dict]:
        """Текущие условия готовности. Чтение снимка не захватывает замки."""
        return []

    pause_requires_echo: ClassVar[bool] = False
    ASYNC_OPS: ClassVar[frozenset[str]] = frozenset()
    stop_aware: ClassVar[bool] = False  # True — драйвер получает стоп фазы 1 остановки (request_stop)
    # Действие паузы: (операция из PAUSE_OPS, аргументы) или None — драйвер паузой не останавливается (ADR-DH-015)
    pause_action: ClassVar[tuple[str, dict] | None] = None
    run_start_action: tuple[str, dict] | None = None
    transport: Any = None  # транспорт регистров или None
    disconnect_pending: bool = False  # «Отключить» нажато, disconnect() не кончился (C-29)
    stop_unconfirmed: bool = False
    stop_unconfirmed_text: str | None = None
    # Незаписанный стоп ПЧ. Второй флаг разрешает паузе передать stop напрямую драйверу
    # при потере готовности (ПЧ и подтверждённый v2). Хаб проверяет is True. Вне Protocol SPI.
    stop_write_pending: bool = False
    stop_without_link: bool = False
    last_io: dict | None = None
    RECONNECT_THROTTLE_S: ClassVar[float] = 2.0  # минимальный интервал между попытками переподключения, с

    def __init__(
        self,
        entry: Any,
        protocol: Any = None,
        *,
        clock: Any = None,
        sleep: Any = None,
        operation_ledger: OperationLedger | None = None,
    ) -> None:
        BaseManager.__init__(self, manager_name=f"driver_{entry.id}")
        ObservableMixin.__init__(self)
        self.entry = entry
        self.protocol = protocol
        params = getattr(entry, "params", None)
        if isinstance(params, dict) and "on_run_start" in params:
            self.run_start_action = self._parse_run_start(params["on_run_start"])
            if self.run_start_action is None:
                logger.warning("прибор '%s': params.on_run_start негоден — действия при пуске нет", entry.id)
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        specs = {spec.name: spec for spec in self.OP_SPECS if spec.name in self.ASYNC_OPS}
        if specs.keys() != self.ASYNC_OPS or any(not s.result_key for s in specs.values()):
            raise ValueError("ASYNC_OPS requires declared result keys")
        self.operations: OperationWriter | None = None
        if operation_ledger is not None and (entry.id != operation_ledger.subject or specs != operation_ledger.specs):
            raise ValueError("Несовместимый профиль операций маршрута")
        if specs:
            ledger = operation_ledger or OperationLedger(entry.id, specs, self._clock)
            self.operations = OperationWriter(ledger)
            with ledger.lock:
                if ledger.writer is None:
                    ledger.writer = self.operations

        # Диагностические счётчики (Р8)
        self._stats: dict[str, Any] = {
            "tx_ok": 0,
            "tx_err": 0,
            "reconnects": 0,
            "last_latency_ms": 0.0,
        }
        # Последнее качество (для snapshot)
        self._last_quality: str = "bad"

        # НР-1/НР-2: desired-state — проставляется плагином-supervisor'ом.
        # Драйвер НЕ должен реконнектиться при desired_connected=False.
        # Runtime-атрибут, НЕ persist.
        self.desired_connected: bool = False

        # Лимит подряд-неудачных попыток (ре)подключения. После исчерпания драйвер
        # перестаёт реконнектиться (desired_connected=False, reconnect_exhausted=True)
        # и ждёт ручного «Подключить» — иначе при отсутствии железа идёт бесконечный
        # спам connect раз в throttle. 0 = без лимита (старое бесконечное поведение).
        _params = getattr(entry, "params", {}) or {}
        self.max_reconnect_attempts: int = int(_params.get("max_reconnect_attempts", 3))
        self._reconnect_attempts: int = 0
        # Драйвер «сдался»: исчерпал попытки, ждёт ручного подключения (для conn="failed").
        self.reconnect_exhausted: bool = False
        # Метка последней попытки переподключения (часы ``self._clock``); подкласс вправе задать иное начало
        self._last_reconnect: float = 0.0

    @contextmanager
    def observe_operation(self, op: str, args: dict) -> Iterator[OperationReceipt]:
        """Наблюдатель регистрируется до вызова. Публикация и обмен всегда вне замка."""
        writer = self.operations
        if writer is None:
            raise ValueError("synchronous operation")
        ledger = writer.ledger
        with ledger.lock:
            _, prior = writer.admit(op, args, check_only=True)
            receipt = OperationReceipt(prior=prior or None)
            key = args.get(ledger.specs[op].result_key)
            if not prior:
                if key in ledger.observers:
                    ledger.hold("operation.concurrent")
                    receipt.prior = dict(status="error", stage="unknown", reason_code="operation.concurrent")
                else:
                    ledger.observers[key] = receipt
                    ledger.activity_revision += 1
        try:
            yield receipt
        finally:
            if receipt.prior is None:
                with ledger.lock:
                    ledger.observers.pop(key, None)

    def matches_identity(self, params: dict) -> bool:
        """Переопределить, если физический адрес задаётся также вне transport."""
        return True

    def confirm_handoff(self) -> bool:
        """Подтвердить новое соединение до выдачи. Для видов без периодического опроса нужен свой способ."""
        if not self.is_connected:
            return False
        sample = self.tick()
        return bool(sample and sample.get("quality") == "good" and self.is_connected)

    def handoff_released(self) -> bool:
        """Подтвердить освобождение физического сеанса вне замка очереди."""
        if self.is_connected or self.stop_unconfirmed or self.stop_write_pending:
            return False
        return self.transport is None or not self.transport.is_connected

    def handoff_idle_locked(self) -> bool:
        """Дополнительная проверка драйвера под замком очереди, без обмена и ожидания."""
        return True

    def operation_snapshot(self, now: float) -> list[dict] | None:
        if self.operations is None:
            return None
        with self.operations.lock:
            return self.operations.ledger.snapshot(now)

    def open_operations(self, owner: str, arm: str, token: str, until: float) -> bool:
        if self.operations is None:
            return False
        with self.operations.lock:
            return self.operations.open(owner, arm, token, until)

    def close_operations(self, reason: str) -> None:
        if self.operations is not None:
            with self.operations.lock:
                self.operations.close(reason)

    def recovery_session(self) -> object | None:
        """Идентификатор соединения, участвовавшего в подтверждённой остановке."""
        return None

    def stationary(self) -> bool:
        """Свежее измерение по запросу сверки. Неизвестный тип запрещает сверку."""
        return False

    def operations_quiescent(self) -> bool:
        """Допуск закрыт, нет операций в очереди и в исполнении. Только память, без опроса прибора."""
        if self.operations is None:
            return True
        with self.operations.lock:
            return self.operations.current and self.operations.ledger.quiescent()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Громко отказать классу, у которого ``request_stop`` и ``stop_aware`` не совпадают.

        Менеджер шлёт стоп фазы 1 только драйверам с ``stop_aware``: метод без флага стоп молча не получит, флаг без
        метода даст ``AttributeError`` на каждой остановке. Проверка — при определении класса, для любого вида.
        """
        super().__init_subclass__(**kwargs)
        # Стоп — способность класса: флаг — простой bool, найденный по MRO без вызова дескрипторов (property или
        # дескриптор миксина читался бы с класса как объект и всегда был бы истинным)
        flag = inspect.getattr_static(cls, "stop_aware")
        if type(flag) is not bool:
            raise TypeError(f"{cls.__name__}: stop_aware должен быть bool атрибутом класса, задан {flag!r}")
        if hasattr(cls, "request_stop") != flag:
            raise TypeError(
                f"{cls.__name__}: stop_aware={flag!r}, а метод request_stop "
                f"{'есть' if hasattr(cls, 'request_stop') else 'отсутствует'} — задай stop_aware = True ровно "
                f"драйверу с request_stop"
            )
        cls._check_pause_action()
        cls._check_conditions()
        if not cls.ASYNC_OPS <= {s.name for s in cls.OP_SPECS if s.result_key}:
            raise TypeError("async operation must declare a key and output")

    @classmethod
    def _check_conditions(cls) -> None:
        if not isinstance(cls.CONDITION_CODES, Mapping) or not isinstance(cls.CONDITION_ACTIONS, Mapping):
            raise TypeError(f"{cls.__name__}: ожидались словари условий и действий")
        try:
            merge_codes(FRAMEWORK_CODES, cls.CONDITION_CODES)
        except ValueError as exc:
            raise TypeError(f"{cls.__name__}: {exc}") from exc
        for code, action in cls.CONDITION_ACTIONS.items():
            if code not in cls.CONDITION_CODES or type(action) is not dict or set(action) != {"op", "args", "label"}:
                raise TypeError(f"{cls.__name__}: неверное действие для {code!r}")
            button = {"command": action["op"], "args": action["args"], "label": action["label"]}
            errors = check_action(button, {spec.name for spec in cls.OP_SPECS}, button=True)
            if errors or "device_id" in action["args"]:
                raise TypeError(f"{cls.__name__}: {code}: {errors or 'адрес прибора задаёт хаб'}")

    @classmethod
    def _check_pause_action(cls) -> None:
        """Громко отказать классу с негодным ``pause_action``: допустимы ``None`` или ``(op, args)``.

        ``op`` — из ``PAUSE_OPS``; при непустом ``OP_SPECS`` класса у операции есть описание с ``immediate=True``
        (пустой ``OP_SPECS`` — тестовые двойники — членство не проверяет). Чтение — без вызова дескрипторов.
        """
        action = inspect.getattr_static(cls, "pause_action")
        if action is None:
            return
        well_formed = isinstance(action, tuple) and len(action) == 2
        if not (well_formed and isinstance(action[0], str) and isinstance(action[1], dict)):
            raise TypeError(f"{cls.__name__}: pause_action — None или кортеж (op: str, args: dict), задан {action!r}")
        op = action[0]
        if op not in PAUSE_OPS:
            raise TypeError(f"{cls.__name__}: pause_action {op!r} вне PAUSE_OPS {sorted(PAUSE_OPS)}")
        specs = inspect.getattr_static(cls, "OP_SPECS")
        if isinstance(specs, tuple) and specs and not any(spec.name == op and spec.immediate is True for spec in specs):
            raise TypeError(f"{cls.__name__}: pause_action {op!r} — в OP_SPECS нет операции {op!r} с immediate=True")

    def _reconnect_due(self) -> bool:
        """Затвор попыток переподключения: True и метка = «сейчас», если прошло ``RECONNECT_THROTTLE_S``.

        Только затвор: счётчик попыток (``_record_reconnect``), сам ``connect`` и замки — у вызывающего драйвера.
        Вызывать из одного потока тика; v2 зовёт под ``_param_lock``.
        """
        now = self._clock()
        if now - self._last_reconnect < self.RECONNECT_THROTTLE_S:
            return False
        self._last_reconnect = now
        return True

    # ------------------------------------------------------------------ #
    # Контракт BaseManager
    # ------------------------------------------------------------------ #

    def initialize(self) -> bool:
        """Инициализация менеджера."""
        self.is_initialized = True
        return True

    def _on_shutdown(self) -> bool:
        """Остановка менеджера."""
        self.disconnect()
        self.is_initialized = False
        return True

    # ------------------------------------------------------------------ #
    # Контракт драйвера (переопределить в подклассах)
    # ------------------------------------------------------------------ #

    @property
    def is_connected(self) -> bool:
        """Установлено ли соединение."""
        return False

    def connect(self) -> bool:
        """Установить соединение. Возвращает True при успехе."""
        raise NotImplementedError

    def disconnect(self) -> None:
        """Закрыть соединение."""
        raise NotImplementedError

    def tick(self, stop_event: Any = None) -> dict | None:
        """Один шаг поллинга -> snapshot или None."""
        raise NotImplementedError

    def call(self, op: str, args: dict) -> dict:
        """Диспетчер операций."""
        return {"status": "error", "message": f"Неизвестная операция: {op!r}"}

    def request_disconnect(self) -> None:
        """«Отключить» нажато (C-29): умолчание — ничего; без ввода-вывода."""
        return None

    def safe_stop(self, deadline: float) -> dict | None:
        """Безопасная остановка прибора до срока (F1s). Умолчание — None: безопасной остановки у вида нет.

        Pre: ``deadline`` — абсолютный ``time.monotonic()``, может быть <= now; зовёт поток исполнителя, не тик
        и не под замками драйвера. Post: ``None``, либо dict со ``status`` в {"ok","error"}; при ``error`` —
        ``code`` из ``spi.SAFE_STOP_CODES``; не бросает. Возврат не позже ``deadline`` плюс время приёма остановки
        прибором (у робота v2 — приём park): приём синхронный и сроком не ограничен; общий срок держит вызывающий.
        Хаб прибор с ответом ``None`` пропускает. Мгновенный стоп нового вида зовётся ``stop`` или ``abort``
        (``PAUSE_OPS``, ``base.py:37``); ``pause_action`` с другим именем (``halt``) -> ``TypeError``
        (``base.py:152-153``).
        """
        return None

    def set_degraded(self) -> bool:
        """Носитель моста отключён. True — драйвер перешёл в деградацию (менеджер публикует ``disconnected``).

        Умолчание — деградации нет (False), без ``disconnect()``: у зависимого на мосте транспорт общий с носителем.
        """
        return False

    def servo_state(self) -> str | None:
        """Состояние серво (2.15a): ``"ready"`` | ``"off"`` | ``"locked"`` или None. Умолчание — None: у вида нет серво.

        Данные для конкретного драйвера. Хаб читает только conditions().
        """
        return None

    def _parse_run_start(self, raw: Any) -> tuple[str, dict] | None:
        """Действие адресовано своему прибору. Проверка аргументов операции принадлежит драйверу."""
        if type(raw) is not dict or set(raw) - {"op", "args"}:
            return None
        op = raw.get("op")
        args = {} if raw.get("args") is None else raw["args"]
        if check_action({"command": op, "args": args}, {spec.name for spec in self.OP_SPECS}):
            return None
        if "device_id" in args or not self._run_start_args_ok(op, args):
            return None
        return op, dict(args)

    @staticmethod
    def _run_start_args_ok(op: str, args: dict) -> bool:
        return True

    def on_run_start(self) -> dict | None:
        """Исполнить объявленную операцию через тот же контракт, что у обычной команды."""
        if self.run_start_action is None:
            return None
        op, args = self.run_start_action
        return self.call(op, dict(args))

    # ------------------------------------------------------------------ #
    # Stats и snapshot
    # ------------------------------------------------------------------ #

    @property
    def stats(self) -> dict[str, Any]:
        """Снимок диагностических счётчиков."""
        return dict(self._stats)

    def snapshot(self, data: dict | None = None, quality: str | None = None) -> dict:
        """Обёртка snapshot: добавляет quality + ts + stats.

        Args:
            data:    Kind-специфичные данные (None -> пустой dict).
            quality: ``good`` | ``stale`` | ``bad``. Если None — берётся
                     последнее сохранённое значение.

        Returns:
            Полный snapshot: {quality, ts, stats, ...data}.
        """
        if quality is not None:
            self._last_quality = quality
        result: dict[str, Any] = {
            "quality": self._last_quality,
            "ts": time.time(),
            "stats": dict(self._stats),
        }
        if data:
            result.update(data)
        return result

    def _record_ok(self, latency_ms: float = 0.0) -> None:
        """Зафиксировать успешную операцию."""
        self._stats["tx_ok"] += 1
        self._stats["last_latency_ms"] = latency_ms

    def _record_err(self) -> None:
        """Зафиксировать ошибку операции."""
        self._stats["tx_err"] += 1

    def _record_reconnect(self) -> None:
        """Зафиксировать переподключение."""
        self._stats["reconnects"] += 1

    # ------------------------------------------------------------------ #
    # Лимит попыток реконнекта (общий для всех драйверов)
    # ------------------------------------------------------------------ #

    def reset_reconnect(self) -> None:
        """Сбросить счётчик попыток и флаг «сдался».

        Зовётся при успешном connect и при ручном «Подключить» (supervisor),
        чтобы дать драйверу заново полный лимит попыток.
        """
        self._reconnect_attempts = 0
        self.reconnect_exhausted = False

    def _note_reconnect_failed(self) -> bool:
        """Учесть неудачную попытку (ре)подключения.

        Returns:
            True — лимит не исчерпан, можно пытаться дальше.
            False — лимит исчерпан: выставляет ``desired_connected=False`` и
            ``reconnect_exhausted=True``, чтобы драйвер замолчал до ручного
            «Подключить». При ``max_reconnect_attempts <= 0`` — всегда True
            (без лимита, прежнее бесконечное поведение).
        """
        if self.max_reconnect_attempts <= 0:
            return True
        self._reconnect_attempts += 1
        if self._reconnect_attempts >= self.max_reconnect_attempts:
            self.desired_connected = False
            self.reconnect_exhausted = True
            # ЕДИНСТВЕННОЕ громкое уведомление за всю серию. До 2026-08-12
            # исчерпание лимита не логировалось вообще: оператор видел россыпь
            # одинаковых WARNING от попыток, а потом тишину — и не мог отличить
            # «сдались» от «всё наладилось». Живой стенд: 12 строк на одно
            # недоступное устройство и ни одной про итог.
            logger.warning(
                f"устройство {getattr(self.entry, 'id', '?')!r} ({self._transport_addr()}) недоступно — "
                f"сдались после {self._reconnect_attempts} попыток; переподключение прекращено "
                f"до ручного «Подключить»"
            )
            return False
        return True

    def _transport_addr(self) -> str:
        """Адрес устройства для сообщений оператору (best-effort, без падений)."""
        transport = getattr(self.entry, "transport", None) or {}
        if not isinstance(transport, dict):
            return "адрес неизвестен"
        kind = transport.get("type", "?")
        host, port = transport.get("host"), transport.get("port")
        if host:
            unit = transport.get("unit_id")
            tail = f"#unit{unit}" if unit is not None else ""
            return f"{kind}://{host}:{port}{tail}"
        serial_port = transport.get("port_name") or transport.get("serial_port")
        return f"{kind}://{serial_port}" if serial_port else f"{kind}://адрес неизвестен"
