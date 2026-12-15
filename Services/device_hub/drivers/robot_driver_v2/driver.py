"""RobotDriverV2 — драйвер хаба для робота протокола Delta v2 (T5.1, plans/robot-protocol-v2/tasks/T5.1.md).

Purpose:
    Драйвер ``device_hub`` поверх ``RobotClientV2``: подключение (транспорт -> ``probe`` -> ``sync_params`` ->
    действия при подключении), тик хаба (пульс ``HB_PC`` каждый тик, блок телеметрии, сверка метки параметров,
    асинхронные ошибки в ``devices.state.<id>.last_error``), удержание jog с поводком и явным стопом,
    исполнитель программ в своём потоке (состояние — ``devices.state.<id>.program``). Фабрика хаба выбирает этот
    класс по ``entry.protocol == "delta_v2"``; драйвер v1 (``robot_driver.py``) не меняется.

Public API:
    Ядро ``_RobotDriverCore`` (в ``__init__`` пакета собирается с миксинами в ``RobotDriverV2``):
    ``_RobotDriverCore(entry, protocol=None, *, transport=None, publish=None, param_source=None, clock=None,
    sleep=None, spawn=None)``; ``connect() -> bool``, ``disconnect()``, ``request_stop()``, ``is_connected``,
    ``tick(stop_event)``,
    ``call(op, args)`` с операциями ``jog_hold`` {dir, spd}, ``jog_release``, ``get_telemetry``,
    ``enqueue_job`` {x_mm, y_mm, z_mm?, e_capture?, place_x?, place_y?, place_z?, place_rz?} (T3.7: CVT_JOB;
    ``place_rz`` — доворот к ``P_PICK_RZ``; ответ ``queue_len``), ``return_job`` {x_mm, y_mm, z_mm?} (T3.7:
    программа ``return_slot``; ответ ``return_queue_len``); ``start_program(program, points, frames=None, *, name)``,
    ``start_return(slot, **kw)``, ``start_toolchange(current, target, points, **kw)``; ``snapshot`` со счётчиками
    ``jobs_*`` / ``returns_*``; свойство ``transport`` (свой ``ModbusDevice``).
    ``param_source`` — точка подключения T5.2: ``() -> (сырые значения {имя: int} без P_CONFIG_EPOCH, метка)``.
    ``spawn`` — T5.3a: ``(target, *, name) -> IHandle`` (``IScope.spawn`` области плагина), ``target(event)``. Драйвер
    корней не открывает и ``Thread`` не создаёт (T5.3 круг 2): без ``spawn`` операции с потоком (``jog_hold``, запуск
    программы / возврата / смены инструмента) бросают ``RuntimeError``; без потоков драйвер работает как прежде.
    ``call("abort", {mode})`` — стоп оператора: пишется всегда, защёлка стопа процесса его не блокирует.
    T5.3d d1: ``store=`` (``RobotDataStore``) и операции ``stop`` {level}, ``servo``, ``do_set``, ``jog_step``,
    ``point_capture``, ``param_set``, ``param_apply``, ``program_run``, ``program_abort``; плохие аргументы —
    ``TEXT_BAD_ARGS``; ``param_set`` / ``param_apply`` берут ``_param_lock`` не блокируя.

Stability: lite

Привод (R2-S1). Включает его только оператор («серво ВКЛ»). ``on_connect.servo`` по умолчанию ``false``: новое
подключение выключает серво, снимает очереди и ставит защёлку (``RobotState``); робот, занятый в этот момент, получает
SERVO 0 из тика, когда освободится. ``servo: true`` — для стендов и тестов, ``null`` — серво при подключении не
трогается. Замок серво ``_servo_lock`` (порядок: ``_param_lock`` -> ``_servo_lock`` -> замок mailbox клиента; замок
состояния листовой) сериализует операцию ``servo`` с отложенным «ВЫКЛ» тика и с участком ``connect`` от действий при
подключении до готовности; тик берёт его не блокируя (занят — подключение или запись следующим тиком),
``request_stop`` и ``disconnect`` не берут, с ``_jog_tx_lock`` не держится. «Серво ВКЛ» берёт поколение подключения до
замка: ждавшее новое подключение роботу не пишется.

Потоки (DESIGN п.9). Состояние драйвера — ``RobotState`` (T5.3f): поля и переходы под одним листовым замком
состояния (программа, ``_last_hold``, состояние jog, множество своих стопов, защёлка, очереди); вокруг вызовов клиента
он не держится: ``ModbusDevice`` сериализует RLock-ом, а
``stop`` / ``kick_heartbeat`` / ``jog_lease`` / ``poll_errors`` нарочно минуют замок mailbox клиента. Второй замок
``_jog_tx_lock`` — только для переходов jog: ``client.jog_cont`` в ``jog_hold`` и ``client.stop(SOFT)`` стопа jog.
Тик, исполнитель и ``poll_errors`` его не берут. Путь ``connect`` и повторная синхронизация не идут, пока жив поток
поводка или исполнителя.

Задания (T3.7). Очереди заданий и возвратов дренирует тик: одно действие за тик, только при свободном захвате.
Флаг ``job_active`` — в ``RobotState``, ставится одним переходом с проверкой программы / jog и взятием задания,
ДО ``cvt_job``; при нём ``jog_hold`` и запуск программы отвечают «робот выполняет задание». Тик блокируется на
``wait_done`` до исхода задания; пульс ``HB_PC`` в это время — ``on_poll``. ``connect`` при задании не идёт. Новых
потоков нет: возврат идёт программой на потоке исполнителя.

Сеанс допуска (R2-S1a). ``call()`` берёт ``transport.session`` до обработчика и держит его контекстом клиента: записи
команды, буфера программы и аренды jog после обрыва не уходят по новому соединению. Потоки программы и поводка берут
значение один раз при запуске; ``enqueue_job`` / ``return_job`` хранят его в записи очереди; park — до своих шагов в
тике; действия при подключении — сеанс этого подключения. ``STOP_REQ`` и ``HB_PC`` сеанс не проверяют. STOP при
обрыве: простому роботу он пишется, пока клиент проверен, даже без связи. После законченного ``disconnect()``
``request_stop`` и повторный ``disconnect`` не пишут и ничего не сообщают; связь, потерянную тиком, это не касается
(попытка и «стоп не подтверждён роботом»).

Остановка (T5.3a, круг 2). ``request_stop(deadline)`` — фаза 1 остановки плагина: защёлка ``_shutdown`` и ОДНА запись
стопа на сильнейшем нужном уровне (задание / программа — HARD, jog — SOFT), без ожидания эха и потоков. Защёлка стопа
(на робота) помнит сильнейший записанный уровень и «последняя запись упала»: стоп процесса не пишется, если уровень не
ниже уже записан; упавшая запись повторяется ровно один раз и только если успевает до срока (не больше двух
попыток на поколение). Защёлка сбрасывается ПОСЛЕ записи движения (JOG_CONT) и при захвате программы / задания
(поколение прогона), в ``connect()`` и первым запросом выключения (``request_stop`` / ``disconnect``: один стоп на
выключение, прежние стопы его не покрывают); jog без записанного стопа пишется мимо неё. Исключение из «одна
запись»: JOG_CONT, вернувшийся после стопа процесса (замок перехода не взят), получает свой стоп (H-B).
Повтор стопа исполнителя в ``on_progress`` (микроокно К1) идёт мимо защёлки: он привязан к прогону (один раз на
прогон). Простой подключённый робот (ничего не исполняется) получает один SOFT (решение владельца 2026-10-19:
выключаемый робот получает стоп и в покое; при остановке процесса стоп получают все подключённые, при
``disconnect()`` одного робота — только он). ``disconnect()`` после ``request_stop`` стоп не пишет: одна проверка эха
(нет эха — ``last_error`` «стоп не подтверждён роботом»; нет времени на чтение, срок меньше бюджета записи, —
«эхо не читалось (нет окна)»), ожидание потоков, закрытие транспорта. Обычный ``disconnect()`` (без остановки
плагина): задание (HARD), jog и программа — стоп с ожиданием эха; простой подключённый робот — только запись SOFT,
без чтения эха и без ``last_error`` (T5.3c c3); защёлку ``_shutdown`` он не ставит. Упавшая запись любого стопа этого
``disconnect()`` повторяется ровно один раз; обе упали — ``stop_unconfirmed`` и «стоп не подтверждён роботом».
Потоки поводка и исполнителя живут в области (``spawn``): имя ``<entry.id>-lease-<k>`` / ``<entry.id>-prog-<k>``,
``k`` — счётчик модуля ``texts.py``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from multiprocess_framework.modules.base_manager.interfaces import IHandle, ScopeClosedError

from Services.device_hub.drivers.base import BaseDeviceDriver, OperationLedger, logger
from Services.device_hub.drivers.exchange_log import TEXT_BAD_CONFIG, ExchangeLog, ExchangeLogTransport
from Services.device_hub.drivers.robot_driver_v2.args import _StoreIOError
from Services.device_hub.drivers.robot_driver_v2.park import ParkMachine, safe_stop_via_park
from Services.device_hub.drivers.robot_driver_v2.state import RobotState
from Services.device_hub.drivers.robot_driver_v2.texts import (
    TEXT_CONNECT_DROPPED,
    TEXT_DEFERRED_OFF_FAILED,
    TEXT_DISCONNECTING,
    TEXT_NO_SPAWN,
    TEXT_QUEUE_DROPPED,
    TEXT_SCOPE_CLOSED,
    TEXT_SPAWN_FAILED,
    TEXT_SPAWN_NAME_BUSY,
    TEXT_THREAD_SURVIVED,
    TEXT_WDG_INTERVAL,
    _ACTIVITY_FAULT,
    _ACTIVITY_IDLE,
    _CLIENT_KEYS,
    _DO_CHANNELS,
    _HUB_POLL_DEFAULT_S,
    _JOB_QUEUE_MAXLEN,
    _LEASE_JOIN_S,
    _ON_CONNECT_DEADLINE_S,
    _ON_CONNECT_POLL_S,
    _PROGRAM_JOIN_S,
    _RECONNECT_THROTTLE_SEC,
    _TLM_BASE,
    _TLM_COUNT,
)
from Services.device_hub.drivers.robot_driver_v2.tlm import _parse_tlm, _w
from Services.device_hub.robot_data_ops import TEXT_STORE_ERROR
from Services.robot_comm.core.client_v2 import ClientV2Config, RobotClientV2
from Services.robot_comm.core.params_v2 import PARAMS, PARAM_ID, to_eng
from Services.robot_comm.core.protocol_v2 import ERR, STOP_LEVEL
from Services.robot_comm.errors import RobotNak, RobotTimeout
from Services.robot_comm.programs import Point
from Services.robot_comm.store import RobotDataStore

__all__ = ["_RobotDriverCore"]


class _RobotDriverCore(BaseDeviceDriver):
    """Драйвер робота Delta v2 (DESIGN п.1-10 брифа T5.1).

    Args:
        entry:        DeviceEntry с ``kind="robot"``, ``protocol="delta_v2"``.
        protocol:     DeviceProtocol или None (не используется: адреса — из ``protocol_v2``).
        transport:    Инъекция транспорта (тесты); иначе ``build_transport`` в ``connect()``.
        publish:      ``(path, payload) -> None`` — публикация ``last_error`` и ``program`` (Л5).
        param_source: ``() -> (values, epoch)`` — источник параметров (T5.2); None — умолчания словаря
                      с переопределениями ``entry.params["robot_params"]`` и меткой ``entry.params["config_epoch"]``.
        clock/sleep:  Инъекция времени.
        spawn:        ``(target, *, name) -> IHandle`` — потоки поводка и исполнителя берутся у области плагина
                      (T5.3a). None — драйвер без потоков: ``jog_hold`` и запуск программы бросают ``RuntimeError``.
        store:        ``RobotDataStore`` данных робота (T5.3d): точки, программы, параметры для ``point_capture``,
                      ``program_run``, ``param_set``; None — эти операции отвечают «хранилище данных робота не задано».
        client_factory: ``(transport, cfg) -> RobotClientV2`` — шов тестов (SPI.f): класс клиента, не экземпляр; зовётся
                      один раз в первом ``connect`` с транспортом драйвера и ``ClientV2Config``, собранным из
                      ``entry.params``. None — ``RobotClientV2`` (прод; ``DeviceManager`` фабрику не передаёт).

    Raises:
        ValueError: некорректные поля конфига клиента, ``robot_params`` или ``on_connect``.
    """

    kind = "robot"
    RECONNECT_THROTTLE_S = _RECONNECT_THROTTLE_SEC

    _OPS: dict[str, Callable[[_RobotDriverCore, dict], dict]]  # заполняется после класса

    def __init__(
        self,
        entry: Any,
        protocol: Any = None,
        *,
        transport: Any = None,
        publish: Callable[[str, Any], None] | None = None,
        param_source: Callable[[], tuple[Mapping[str, int], int]] | None = None,
        clock: Any = None,
        sleep: Any = None,
        spawn: Callable[..., IHandle] | None = None,
        store: RobotDataStore | None = None,
        client_factory: Callable[[Any, ClientV2Config], RobotClientV2] | None = None,
        operation_ledger: OperationLedger | None = None,
    ) -> None:
        super().__init__(entry, protocol, clock=clock, sleep=sleep, operation_ledger=operation_ledger)
        params: Mapping[str, Any] = getattr(entry, "params", None) or {}
        self._params = params
        self._release_failed = False
        policy = params.get("servo_off_running")
        self._servo_policy = "warning" if policy == "warning" else "stop"
        if policy not in (None, "stop", "warning"):
            self.config_warnings = ("params.servo_off_running негоден — в работе остановка",)

        cfg: dict[str, Any] = {key: params[key] for key in _CLIENT_KEYS if key in params}
        if "client_poll_interval_s" in params:
            cfg["poll_interval_s"] = params["client_poll_interval_s"]
        self._cfg = ClientV2Config.from_dict(cfg)  # ValueError — ошибка конфига

        self._transport: Any = transport
        self._client: RobotClientV2 | None = None
        self._client_factory = client_factory
        self._pub: Callable[[str, Any], None] = publish or (lambda _p, _d: None)
        self._param_source = param_source
        self._values, self._epoch = self._load_params()
        self._servo_on, self._do_on_connect = self._parse_on_connect(params.get("on_connect"))
        servo_off_on_stop = self._parse_servo_off_on_stop(params.get("servo_off_on_stop"), entry.id)
        self._hub_poll_s = float(params.get("poll_interval_s", _HUB_POLL_DEFAULT_S))

        self._last_resync = 0.0
        # R2-S1a: сеанс допуска идущего park (шаги выполняет тик) и признак «связь закрыта намеренно»: конец
        # disconnect() ставит, подъём транспорта в connect снимает; _link_lost и закрытие старого сокета не трогают
        self._park_session: int | None = None
        self._closed_by_disconnect = False

        # Замок перехода jog: client.jog_cont и стоп jog; с замком состояния — только снаружи (он листовой)
        self._jog_tx_lock = threading.Lock()
        # Третий замок (T5.3d): только вокруг param_set / param_apply (и синхронизации, d2); берётся не блокируя.
        # Порядок: _param_lock -> замок состояния; вместе с _jog_tx_lock не держится
        self._param_lock = threading.Lock()
        # Замок серво (R2-S1): операция servo против отложенного «ВЫКЛ» тика и connect (порядок — в докстринге модуля)
        self._servo_lock = threading.Lock()
        self._connect_postponed = False  # тик не взял замок серво посреди connect: это не неудачная попытка
        self._servo_off_reported = 0  # поколение, о чьём неудавшемся отложенном «ВЫКЛ» уже сообщено
        self._store = store  # единственный RobotDataStore процесса (фабрика); None — автономный драйвер
        self._spawn: Callable[..., IHandle] | None = spawn

        # Состояние (T5.3f): флаги, jog, защёлка стопа, очереди заданий и возвратов — поля RobotState под его замком
        # Задания CVT_JOB и возвраты (T3.7 DESIGN п.1): очереди — паритет v1, дренаж — тик, по одному действию
        maxlen = int(params.get("job_queue_maxlen", _JOB_QUEUE_MAXLEN))
        self._state = RobotState(clock=self._clock, queue_maxlen=maxlen, operations=self.operations)
        # Основная остановка (T5.3e, В2): автомат в тике, единственный писатель devices.state.<id>.park
        self._park = ParkMachine(
            state=self._state,
            clock=self._clock,
            publish=lambda value: self._pub(f"devices.state.{self.entry.id}.park", value),
            home_point=self._home_point,
            launch_home=self.start_park_home,
            servo_off=self._park_servo_off,
            heartbeat=lambda: self._client.kick_heartbeat(),
            record_err=self._record_err,
            log_id=self.entry.id,
            keep_servo=not servo_off_on_stop,
        )
        self._pick_lead_mm = float(params.get("pick_lead_mm", 0.0))
        self.jobs_sent = 0
        self.jobs_done = 0
        self.jobs_failed = 0

        # Журнал обмена (T5.6): живёт столько же, сколько драйвер; ручки — entry.params["exchange_log"]
        log_cfg = params.get("exchange_log")
        if isinstance(log_cfg, bool):  # сокращение: false — журнал выключен, true — умолчания
            log_cfg = {"enabled": log_cfg}
        try:
            if log_cfg is not None and not isinstance(log_cfg, Mapping):
                raise ValueError(TEXT_BAD_CONFIG)
            log_cfg = log_cfg or {}
            self._exchange_log = ExchangeLog(
                entry.id, enabled=log_cfg.get("enabled", True), periodic=log_cfg.get("periodic", False)
            )
        except ValueError:  # плохой конфиг журнала не мешает создать драйвер: умолчания и предупреждение
            logger.warning(f"робот {entry.id!r}: {TEXT_BAD_CONFIG}")
            self._exchange_log = ExchangeLog(entry.id)
        if self._transport is not None:  # внедрённый транспорт (тесты); иначе обёртка — в connect()
            self._transport = ExchangeLogTransport(self._transport, self._exchange_log)

    # ------------------------------------------------------------------ #
    # Параметры и конфиг подключения
    # ------------------------------------------------------------------ #

    def _load_params(self) -> tuple[dict[str, int], int]:
        """Сырые значения всех параметров (без P_CONFIG_EPOCH) и метка ПК (Л1)."""
        if self._param_source is not None:
            values, epoch = self._param_source()
            return {name: int(raw) for name, raw in values.items()}, int(epoch)
        values = {name: int(PARAMS[pid]["default"]) for name, pid in PARAM_ID.items() if name != "P_CONFIG_EPOCH"}
        overrides = self._params.get("robot_params") or {}
        for name, raw in overrides.items():
            if name not in values:
                raise ValueError(f"robot_params: неизвестный параметр {name!r}")
            values[name] = int(raw)
        return values, int(self._params.get("config_epoch", 1))

    @staticmethod
    def _parse_on_connect(raw: Any) -> tuple[bool | None, dict[int, bool]]:
        """``{"servo": bool, "do": {"<канал 1..16>": bool}}`` (Л2); умолчание — серво выключить, DO нет."""
        spec = {"servo": False, "do": {}} if raw is None else dict(raw)
        servo = spec.get("servo", False)
        do: dict[int, bool] = {}
        for channel, on in (spec.get("do") or {}).items():
            ch = int(channel)
            if ch not in _DO_CHANNELS:
                raise ValueError("on_connect.do: канал вне 1..16")
            do[ch] = bool(on)
        return (None if servo is None else bool(servo)), do

    @staticmethod
    def _parse_servo_off_on_stop(raw: Any, dev_id: str) -> bool:
        """``params.servo_off_on_stop`` (2.15c): True — park пишет SERVO 0 (как до 2.15c), False — серво оставить.

        Нет ключа и ``null`` — True без предупреждения; не ``bool`` — True и одна WARNING (ключ безопасности на
        негодном значении закрывает, как ``servo_off_running`` 2.15a2).
        """
        if raw is None:
            return True
        if isinstance(raw, bool):
            return raw
        logger.warning(f"робот {dev_id!r}: params.servo_off_on_stop негоден — серво после park выключается")
        return True

    def _ws_params(self) -> dict[str, float]:
        """Инженерные значения параметров для ``compile_program`` / ``run_chunks``: ``to_eng`` (raw / scale)."""
        return {name: to_eng(name, raw) for name, raw in self._values.items()}

    def _home_point(self) -> Point:
        v = self._values
        return Point(
            name="home",
            x=to_eng("P_HOME_X", v["P_HOME_X"]),
            y=to_eng("P_HOME_Y", v["P_HOME_Y"]),
            z=to_eng("P_HOME_Z", v["P_HOME_Z"]),
            rz=to_eng("P_HOME_RZ", v["P_HOME_RZ"]),
            hand=int(v["P_HAND"]),
        )

    # ------------------------------------------------------------------ #
    # Соединение
    # ------------------------------------------------------------------ #

    @property
    def transport(self) -> Any:
        """Свой ``ModbusDevice`` (Д2); None до первого ``connect()``, если транспорт не внедрён."""
        return self._transport

    @property
    def _ready(self) -> bool:
        """Последний ``connect()`` прошёл целиком; хранит ``RobotState`` (T5.3g), чтение без замка."""
        return self._state.ready

    @_ready.setter
    def _ready(self, value: bool) -> None:
        self._state.set_ready(value)

    @property
    def is_connected(self) -> bool:
        transport = self._transport
        return self._ready and transport is not None and bool(transport.is_connected)

    def conditions(self) -> list[dict]:
        """Причины готовности робота. Не дожидаемся такта и не читаем транспорт."""
        result = []
        state = self.servo_state()
        soft = state == "ready" and self._state.park_keep_view()
        if state == "ready":
            # C20. Выключение между чтениями могло снять мягкую защёлку.
            state = "locked" if soft else self.servo_state()
        if state in ("off", "locked"):
            code = f"servo.{state}"
            result.append(
                {
                    "code": code,
                    "text": f"{self.entry.id}: {self.CONDITION_CODES[code]} — нажмите «Серво ВКЛ»",
                    "on_run": self._servo_policy,
                    "blocks_start": not soft and self.run_start_action != ("servo", {"on": True}),
                }
            )
        hold = self._state.operation_hold
        if hold:
            text = f"{self.CONDITION_CODES['park.failed']}, {hold}" if self._state.park_failed else hold
            return [{"code": "operation.unresolved", "text": f"{self.entry.id}: {text}", "on_run": "stop"}]
        if self.operations is not None and self.operations.ledger.recovery_pending:
            result.append(
                dict(
                    code="operation.unresolved",
                    text=f"{self.entry.id}: после сверки подтвердите возврат домой",
                    on_run="stop",
                )
            )
        if self._state.park_failed:
            result.append(
                {
                    "code": "park.failed",
                    "text": f"{self.entry.id}: {self.CONDITION_CODES['park.failed']}",
                    "on_run": "warning",
                }
            )
        return result

    def servo_state(self) -> str | None:
        """Серво робота (2.15a): ``"ready"`` | ``"off"`` | ``"locked"``; связи нет — None. Без замков и ввода-вывода.

        По последнему TLM и защёлке R2-S1: защёлка стоит и TLM_SERVO = 1 — ``"locked"``; TLM_SERVO не 1 (или после
        нового подключения TLM ещё не читался) — ``"off"``; иначе ``"ready"``. Своя запись SERVO с ACK ставит
        значение сразу («ВКЛ» оператора; SERVO 0 оператора, park, отложенного «ВЫКЛ» и действий при подключении);
        SERVO 1 действий при подключении — нет, его берёт следующий такт. Следующий TLM значение поправит; такт,
        занятый заданием, кормит его из ожидания ``wait_done``. Из команд ПК без ACK значение не выводится.
        """
        if not self.is_connected:
            return None
        return self._state.servo_view()

    def park_keep_latched(self) -> bool:
        """Стоит мягкая защёлка park, оставившего серво (R215 Д6): ``True`` — START её снимет. Без замков и I/O.

        В ``conditions`` при ``servo_state() == "ready"`` в работе «Домой» в «Работает» оставил серво,
        но движение заблокировано до «серво ВКЛ» или START. Строгая защёлка (подключение, «ВЫКЛ» оператора) —
        ``False``: её вид ``servo_state()`` уже ``"locked"``.
        """
        return self._state.park_keep_view()

    @staticmethod
    def _run_start_args_ok(op: str, args: dict) -> bool:
        return op != "servo" or (set(args) == {"on"} and type(args["on"]) is bool)

    def on_run_start(self) -> dict | None:
        """Снять только мягкую защёлку при живой связи и исполнить действие рецепта, если есть."""
        if self._state.operation_hold or self._state.park_failed:
            return {"status": "error", "message": self._state.operation_hold or "возврат домой не подтверждён"}
        released = self.is_connected and self._state.release_park_keep()
        if self.run_start_action is not None:
            return super().on_run_start()
        return {"status": "ok", "released": released}

    @property
    def state(self) -> RobotState:
        """Состояние драйвера (только чтение; внутреннее, не SPI хаба): снимок — ``state.view()``."""
        return self._state

    @property
    def returns_done(self) -> int:
        """Возвраты, исполненные до конца; чтение без замка (как ``snapshot``)."""
        return self._state.returns_done

    @property
    def returns_failed(self) -> int:
        """Возвраты с отказом или неудачей программы; чтение без замка (как ``snapshot``)."""
        return self._state.returns_failed

    def _activity_alive(self) -> bool:
        """Жив поток поводка или исполнителя: путь connect и повторная синхронизация не идут (п.9).

        Живость — флаги (``run.active`` снимает поток поводка, ``program_active`` — исполнитель), не объекты потоков.
        """
        return self._state.activity_alive()

    def request_disconnect(self) -> None:
        """«Отключить» нажато (C-29): прервать идущий ``connect`` и закрыть окно отказов до конца ``disconnect``.

        Зовёт плагин напрямую (контракт ``DeviceDriver``, ``Services/device_hub/spi.py``; у прочих драйверов —
        умолчание базы, ничего) из потока команды под ``_workers_lock`` до постановки ``disconnect`` в очередь.
        Исключение плагин ловит и сообщает в health после выхода из замка; ``disconnect`` ставится всегда. Ввода-вывода
        нет, не ждёт, ``_param_lock`` не берёт. За ним всегда идёт ``disconnect()``: он снимает счётчик «идёт
        отключение». Без ``disconnect`` (вне плагина) ``connect`` остаётся отменённым (``"cancelled"``).

        Module contract: lite — член ``DeviceDriver`` (``request_disconnect``, ``disconnect_pending``; SPI хаба);
        контракт — R1–R10 и C1–C13 (``test_robot_v2_state_acceptance.py``, ``test_c29_probe.py``).
        """
        self.desired_connected = False
        self._state.disconnect_request(link_up=self._transport_up)

    @property
    def disconnect_pending(self) -> bool:
        """«Отключить» нажато, ``disconnect()`` ещё не кончился (чтение для плагина и менеджера)."""
        return self._state.disconnect_pending()

    def connect(self) -> bool:
        """Ручное подключение: ``_connect_locked`` под ``_param_lock`` (ждёт идущий ``param_set`` — его ввод-вывод
        ограничен; тик замок берёт не блокируя и не ждёт)."""
        with self._param_lock:
            return self._connect_locked()

    def _connect_locked(self, still_desired: Callable[[], bool] | None = None) -> bool:
        """Транспорт -> probe -> sync_params -> действия при подключении (DESIGN п.3); под ``_param_lock``.

        Не идёт, пока жив поток поводка или исполнителя, и пока тик держит задание (T3.7 R9): иначе ``probe`` +
        ``sync_params`` посреди хода дали бы NAK ``E_BUSY`` на ``PARAM_SET`` и ``_ready = False``.

        ``still_desired`` — только путь тика (R2-S1, C-38). «Новое» подключение (R2-S1) — на входе ``is_connected`` был
        False или связь транспорта пришлось поднимать заново. От действий при подключении до готовности держится
        ``_servo_lock``: ручной ``connect`` ждёт идущую операцию ``servo``, тик не ждёт (``_connect_postponed``).
        """
        self._connect_postponed = False
        servo_held = False
        was_connected = self.is_connected  # до любых действий с транспортом и до connect_begin (тот снимает готовность)
        new = not was_connected
        if still_desired is not None:
            self._state.connect_intent(still_desired)
        decision, was_ready = self._state.connect_begin()
        if decision == "shutdown":
            return False  # защёлка request_stop(): после остановки плагина драйвер не подключается (К1)
        if decision == "cancelled":
            return False  # C-29: «Отключить» нажато, disconnect не кончился — connect не идёт
        if decision == "busy":
            return self.is_connected
        try:
            try:
                if self._transport is not None and self._transport.is_connected and not was_ready:
                    # сокет после сбоя мог остаться «подключённым» (см. _link_lost); клиент SDK не выбрасывается:
                    # СТОП в окне до открытия ниже уходит неявным connect pymodbus (R2-S1d, ADR-DH-016)
                    self._drop_link()
                if self._transport is None:
                    from Services.device_hub.transports import build_transport

                    self._transport = build_transport(self.entry, lambda _id: None)
                    self._transport = ExchangeLogTransport(self._transport, self._exchange_log)
                if self._client is None:
                    self._client = (self._client_factory or RobotClientV2)(self._transport, self._cfg)
                client = self._client
                if not self._transport.is_connected:
                    new = True  # обрыв мог прийти и после проверки на входе: связь поднимается заново
                    if not self._transport.connect():
                        raise ConnectionError("транспорт не подключился")
                self._closed_by_disconnect = False  # транспорт снова подключён: STOP пишется и при обрыве (Д6)
                if not self._state.connect_link_up():
                    return False  # остановка пришла до подъёма связи: пробы и записей нет
                client.probe()
                if not self._sync_on_connect(client):
                    # Стоп посреди подключения: драйвер не готов, метка не доверена. Иначе посреди подключения
                    # появилась активность: синхронизации нет, всё как было
                    if not self._state.connect_restore(not new):  # новое без синхронизации — не готов
                        return False
                    return self.is_connected
                # Сеанс — ДО замка серво: ручной connect, ждавший замок, не пишет по соединению, поднятому без него
                session = self._session_now()
                # «ВКЛ», начатое на прошлом подключении, не ложится между чтением TLM и готовностью
                if not self._servo_lock.acquire(blocking=still_desired is None):  # None — ручной connect
                    self._connect_postponed = True
                    return False
                servo_held = True
                with self._admitted_as(session):  # SERVO / DO — только по соединению этой пробы
                    servo_off_deferred = self._run_on_connect(client, new)
                if servo_off_deferred is None:
                    return False
            except _StoreIOError:  # диск хранилища: полный текст уже в логе, в last_error — константа без пути
                self._record_err()
                self._last_quality = "bad"
                self._publish_error(TEXT_STORE_ERROR)
                return False
            except Exception as exc:
                if self._sync_cancelled():  # «Отключить» / стоп посреди подключения — не ошибка обмена
                    logger.warning(
                        f"робот {self.entry.id!r}: подключение прервано остановкой: {type(exc).__name__}: {exc}"
                    )
                    self._last_quality = "bad"
                    return False
                self._record_err()
                self._last_quality = "bad"
                logger.warning(f"робот {self.entry.id!r}: подключение не удалось: {type(exc).__name__}: {exc}")
                self._publish_error(f"подключение к роботу не удалось: {type(exc).__name__}: {exc}")
                return False
            period = client.heartbeat_period_s
            if period is not None and self._hub_poll_s > period:
                self._publish_error(TEXT_WDG_INTERVAL)
            if new:
                self._state.connect_new(latch=self._servo_on is False, servo_off_pending=servo_off_deferred)
            if not self._state.connect_finish():
                return False  # остановка пришла до готовности: подключение не делает драйвер готовым
            jobs, returns = self._state.connect_dropped()
            if jobs or returns:
                text = TEXT_CONNECT_DROPPED.format(jobs=jobs, returns=returns)
                logger.warning(f"робот {self.entry.id!r}: {text}")
                self._publish_error(text)
            self._last_quality = "good"
            return True
        finally:
            if servo_held:
                self._servo_lock.release()
            self._state.connect_end()

    def _run_on_connect(self, client: RobotClientV2, new: bool) -> bool | None:
        """SERVO и DO_SET — instant: без wait_done, подтверждение — чтением TLM с дедлайном (Л2).

        -> None — остановка пришла посреди действий: SERVO и DO после стопа не шлются (T5.3g). Иначе bool: «серво
        ВЫКЛ» отложено (R2-S1, Д3: робот занят, а ``on_connect.servo: false``). При ``servo: false`` на повторном
        подключении SERVO не пишется (Д4).

        Д5: действия идемпотентны — «обеспечить состояние». Сначала читается TLM; команда шлётся, только если
        состояние не равно цели. Так переподключение во время jog прошивки, который ещё дожидается срока поводка,
        не получает NAK ``E_BUSY`` на SERVO (``busy: deny``).

        2.15a (ревью, П2): SERVO 0 с ACK — ``servo_off_written`` (``"off"`` сразу, без такта). SERVO 1 из
        ``on_connect.servo: true`` значение серво не ставит: его берёт следующий такт по TLM.
        """
        servo_on = self._servo_on
        if servo_on is False and not new:
            servo_on = None  # R2-S1 (Д4): повторное «Подключить» привод не трогает
        elif servo_on is not None and self._state.park_view().parked:
            # T5.3e (В-4), R2-S1: под защёлкой серво не включается и при реконнекте — до «серво ON» оператора.
            # Контроллер после перезапуска поднимается с серво ON: «обеспечить состояние» здесь — серво OFF
            servo_on = False
        deferred = False
        if servo_on is not None:
            want = 1 if servo_on else 0
            tlm = self._read_tlm()
            if _w(tlm, "TLM_SERVO") != want:
                if self._servo_on is False and _w(tlm, "TLM_ACTIVITY") not in (_ACTIVITY_IDLE, _ACTIVITY_FAULT):
                    deferred = True  # занятый робот ответил бы E_BUSY: выключит тик, когда освободится
                else:
                    if self._sync_cancelled():
                        return None
                    client.servo(servo_on)
                    if not servo_on:
                        self._state.servo_off_written()  # П2: запись с ACK; SERVO 1 значение не ставит
                    if not self._await_tlm(lambda tlm: _w(tlm, "TLM_SERVO") == want, "TLM_SERVO"):
                        return None
        for ch, on in self._do_on_connect.items():
            bit = 1 << (ch - 1)
            if bool(_w(self._read_tlm(), "TLM_DO_MASK") & bit) != on:
                if self._sync_cancelled():
                    return None
                client.do_set(ch, on)
                if not self._await_tlm(lambda tlm, b=bit, o=on: bool(_w(tlm, "TLM_DO_MASK") & b) == o, f"DO{ch}"):
                    return None
        return deferred

    def _await_tlm(self, pred: Callable[[list[int]], bool], what: str) -> bool:
        """Ждать подтверждения чтением TLM до дедлайна. False — остановка / «Отключить» пришли: ожидание снято."""
        deadline = self._clock() + _ON_CONNECT_DEADLINE_S
        while True:
            if self._sync_cancelled():
                return False
            if pred(self._read_tlm()):
                return True
            if self._clock() >= deadline:
                raise TimeoutError(f"робот не подтвердил {what} за {_ON_CONNECT_DEADLINE_S} с")
            self._sleep(_ON_CONNECT_POLL_S)

    def disconnect(self) -> None:
        """Стоп (задание HARD, jog SOFT, программа SOFT, простой подключённый робот SOFT), ожидание потоков, закрытие.

        Потоки ждёт ``IHandle.close``, затем закрывается транспорт.

        Защёлку ``_shutdown`` не ставит: после обычного отключения ручной ``connect()`` снова работает (К1).
        После ``request_stop()`` (фаза 4 остановки плагина) стоп не пишется и эхо не читается (проверено в фазе 1).
        """
        try:
            self._park.abort(TEXT_DISCONNECTING)  # T5.3e: идущий park -> failed «идёт отключение»
            shutdown = self._state.disconnect_begin()  # не выключение — новое поколение защёлки
            if not shutdown:  # после request_stop стоп не пишется: эхо проверено в фазе 1 (H7)
                self._request_stop(program_level=STOP_LEVEL["SOFT"])
                # голый disconnect без «Отключить»: park_begin мог пройти до _stopping из _request_stop
                self._park.abort(TEXT_DISCONNECTING)
            run, prog = self._state.threads_to_close()
            if run is not None and run.handle is not None:
                self._close_thread(run.handle, _LEASE_JOIN_S)
            if prog is not None:
                self._close_thread(prog, _PROGRAM_JOIN_S)
            self._ready = False
            if self._transport is not None:
                try:
                    self._transport.disconnect()
                except Exception as exc:
                    self._release_failed = True
                    self._record_err()  # сбой закрытия фиксируется, не глушится молча (как v1)
                    logger.warning(
                        f"робот {self.entry.id!r}: транспорт при отключении не закрыт: {type(exc).__name__}: {exc}"
                    )
            self._closed_by_disconnect = True  # после попытки стопа и закрытия: повторный стоп молчит (Д6)
            self._last_quality = "bad"
        finally:
            # C-29 (В1, В6): конец отключения — счётчик -1, очереди заданий и возвратов сняты, число — в журнал и статус
            jobs, returns = self._state.disconnect_end()
            if jobs or returns:
                text = TEXT_QUEUE_DROPPED.format(jobs=jobs, returns=returns)
                logger.warning(f"робот {self.entry.id!r}: {text}")
                self._publish_error(text)

    def _close_thread(self, handle: IHandle, budget_s: float) -> None:
        """Дождаться выхода потока через его запись. Выживший виден: ``tx_err`` +1, ``last_error``; не бросает.

        ``IHandle.close`` отцепляет запись от владельца, поэтому выживший не попадёт в отчёт ``scope.close()``;
        в health он доходит через reporter корня плагина (отчёт самого ``close``).
        """
        try:
            report = handle.close(budget_s)
        except Exception as exc:
            self._release_failed = True
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: запись потока не закрыта: {type(exc).__name__}: {exc}")
            return
        if report.survivors:
            self._release_failed = True
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: поток драйвера не вышел за срок: {', '.join(report.survivors)}")
            self._publish_error(TEXT_THREAD_SURVIVED)

    def _spawn_failed(self, thread_name: str, exc: Exception) -> dict:
        """Ответ на исключение ``spawn``: область закрыта / имя занято / прочее; тексты постоянные (К5)."""
        if isinstance(exc, ScopeClosedError):
            return {"status": "error", "message": TEXT_SCOPE_CLOSED}
        if isinstance(exc, ValueError):
            logger.error(f"робот {self.entry.id!r}: имя потока {thread_name!r} занято")
            return {"status": "error", "message": TEXT_SPAWN_NAME_BUSY}
        logger.error(f"робот {self.entry.id!r}: поток {thread_name!r} не запущен: {type(exc).__name__}: {exc}")
        return {"status": "error", "message": TEXT_SPAWN_FAILED}

    def _ensure_connected(self) -> bool:
        """Переподключение с порогом и лимитом попыток, как v1 (НР-1: только при ``desired_connected``)."""
        if self.is_connected:
            return True
        if not self.desired_connected:
            return False
        if self._activity_alive():
            return False
        # Замок — действие: идёт param_set / param_apply -> тихий выход до порога, счётчика и транспорта (следующий тик)
        if not self._param_lock.acquire(blocking=False):
            return False
        try:
            if self.is_connected:  # ручной connect() успел между проверкой выше и захватом замка
                return True
            if not self.desired_connected:  # «Отключить» пришло между проверкой выше и захватом замка (T5.3h)
                return False
            if self._servo_lock.locked():  # идёт «servo» оператора: следующий тик, без порога и счётчика
                return False
            if not self._reconnect_due():
                return False
            self._record_reconnect()
            connected = self._connect_locked(lambda: self.desired_connected)  # C-38
            if not self.desired_connected:
                # «Отключить» пришло во время подключения: сокет не оставляем. Если обычный disconnect решил «связь
                # поднята» — транспорт закрывает его хвост, после решения о SOFT (T5.3h)
                if not self._state.disconnect_owns_close():
                    self._close_after_disconnect()
                return False
            if connected:
                self.reset_reconnect()
                return True
            if not self._connect_postponed:
                self._note_reconnect_failed()
            return False
        finally:
            self._param_lock.release()

    # ------------------------------------------------------------------ #
    # Тик
    # ------------------------------------------------------------------ #

    def _read_tlm(self) -> list[int]:
        return [int(v) for v in self._transport.read_registers(_TLM_BASE, _TLM_COUNT)]

    def tick(self, stop_event: Any = None) -> dict | None:
        """Пульс -> телеметрия -> сверка метки -> ошибки -> шаг park -> snapshot (DESIGN п.4, T5.3e)."""
        self._park.guard(self.is_connected)  # T5.3e: до выходов по связи, пульсу и TLM
        if not self._ensure_connected():
            return self.snapshot(quality="bad")
        client = self._client
        err_before = self._stats["tx_err"]
        data: dict[str, Any] = {}
        try:
            client.kick_heartbeat()  # каждый тик: сторож робота взводится только изменением HB_PC
        except Exception as exc:
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: пульс HB_PC не записан: {type(exc).__name__}: {exc}")
            self._link_lost()
            return self.snapshot(quality="bad")
        tlm: list[int] | None = None
        generation = self._state.conn_generation()  # поколение, чей TLM читается (R2-S1)
        try:
            t0 = self._clock()
            mark = self._state.servo_mark()  # 2.15a: TLM, прочитанный до своей записи серво, её значение не затрёт
            tlm = self._read_tlm()
            self._record_ok((self._clock() - t0) * 1000)
        except Exception as exc:
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: телеметрия не прочитана: {type(exc).__name__}: {exc}")
            self._link_lost()
            return self.snapshot(quality="bad")
        if tlm is not None:
            telemetry, free, encoder = _parse_tlm(tlm)
            self._state.servo_tlm_put(mark, telemetry["servo"])
            data = {"telemetry": telemetry, "free": free, "encoder": encoder}
            if _w(tlm, "TLM_CFG_EPOCH") != self._epoch:
                self._resync_maybe(client)
            if not self._deferred_servo_off(client, tlm, generation):
                return self.snapshot(quality="bad")
        try:
            for ev in client.poll_errors():
                own = self._state.is_own_stop(ev.errno == ERR["E_ABORTED"], ev.seq)
                if own:
                    continue  # свой стоп jog — ожидаемый обрыв (Д1)
                text = ev.text if ev.missed <= 0 else f"{ev.text} (пропущено {ev.missed})"
                self._publish_error(text)
        except Exception as exc:
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: ошибки робота не прочитаны: {type(exc).__name__}: {exc}")
        if tlm is not None:
            self._park.step(data["telemetry"], data["free"])  # T5.3e: до _dispatch
            self._dispatch(client, data["free"], stop_event)
        quality = "bad" if self._stats["tx_err"] > err_before else "good"
        return self.snapshot(data, quality=quality)

    def _deferred_servo_off(self, client: RobotClientV2, tlm: list[int], generation: int) -> bool:
        """R2-S1 (Д3): отложенное «серво ВЫКЛ» робота, занятого при подключении. False — связь потеряна.

        Замок серво берётся не блокируя (идёт ``servo`` оператора — следующий тик; тик не перестаёт писать пульс), под
        ним отметка читается заново: «ВКЛ» оператора мог её снять. NAK и таймаут оставляют отметку. Неудачу видит
        оператор: ``last_error`` один раз на отметку.
        """
        if self._state.servo_off_pending() is None:
            return True
        if not self._servo_lock.acquire(blocking=False):
            return True
        try:
            if self._state.servo_off_pending() != generation or self._sync_cancelled():
                return True
            if _w(tlm, "TLM_ACTIVITY") not in (_ACTIVITY_IDLE, _ACTIVITY_FAULT):
                return True
            if _w(tlm, "TLM_SERVO"):
                try:
                    client.servo(False)
                except RobotNak as exc:
                    if exc.errno != ERR["E_BUSY"]:
                        self._record_err()
                        logger.warning(f"робот {self.entry.id!r}: отложенное «серво ВЫКЛ» отклонено: {exc}")
                    self._report_deferred_failure(generation)
                    return True
                except RobotTimeout as exc:
                    self._record_err()
                    logger.warning(f"робот {self.entry.id!r}: отложенное «серво ВЫКЛ» без ответа: {exc}")
                    self._report_deferred_failure(generation)
                    return True
                except Exception as exc:
                    self._record_err()
                    logger.warning(
                        f"робот {self.entry.id!r}: отложенное «серво ВЫКЛ» не записано: {type(exc).__name__}: {exc}"
                    )
                    self._report_deferred_failure(generation)
                    self._link_lost()
                    return False
                self._state.servo_off_written()  # 2.15a: запись с ACK — «off» уже в этом такте
            self._state.servo_off_done(generation)
            return True
        finally:
            self._servo_lock.release()

    def _report_deferred_failure(self, generation: int) -> None:
        """Отложенное «ВЫКЛ» не прошло: сообщить один раз на отметку (отметка — одна на поколение)."""
        if self._servo_off_reported != generation:
            self._servo_off_reported = generation
            self._publish_warning(TEXT_DEFERRED_OFF_FAILED)

    # --- задания и возвраты (T3.7) ---

    def _link_lost(self) -> None:
        """Ошибка ввода-вывода в тике: связь считается оборванной, следующий тик переподключается.

        ``ModbusDevice`` помечает связь оборванной только на ``ModbusDriverError``; сырой ``OSError`` сокета
        (WinError 10053 после рестарта контроллера) оставляет ``is_connected == True`` навсегда — без этого сброса
        драйвер писал бы в мёртвый сокет каждый тик и не переподключался. Сокет закрывается, только пока нет живого
        потока поводка или исполнителя: их запись сама упадёт на том же сокете, тик закроет его после их выхода.

        R2-S1d (ADR-DH-016): транспорт, который уже не подключён (``ModbusDevice`` сам снял связь на ошибке обмена),
        не трогается; подключённый снимается ``_drop_link`` — клиент SDK остаётся, ждущий СТОП уходит неявным
        connect pymodbus. Клиента SDK обнуляет только намеренное отключение.
        """
        self._ready = False
        transport = self._transport
        if self._activity_alive() or transport is None or not transport.is_connected:
            return
        try:
            self._drop_link()
        except Exception as exc:
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: сокет после обрыва не закрыт: {type(exc).__name__}: {exc}")

    def _drop_link(self) -> None:
        """Снять связь после сбоя, не обнуляя клиента SDK: ``drop_link`` транспорта; без него — ``disconnect()``.

        Дублёры транспорта без ``drop_link`` закрываются как раньше. Исключение — наружу.
        """
        transport = self._transport
        drop = getattr(transport, "drop_link", None)
        if drop is None:
            transport.disconnect()
        else:
            drop()

    def _park_servo_off(self) -> bool:
        """Шаг ``servo`` park: выключение -> False без записи; иначе SERVO 0 -> True.

        Без ``_jog_tx_lock``: под ним стоп выключения ждал бы ACK серво (до ``res_timeout_s``). Остаток — одна запись
        SERVO 0 после начала выключения роботу, который дома и стоит (безопасная сторона, T5.3e D6).
        """
        if self._state.is_shutdown():
            return False
        with self._admitted_as(self._park_session):  # сеанс допуска park, не текущий
            self._client.servo(False)
            self._state.servo_off_written()  # 2.15a: запись с ACK; упавшая бросает раньше
        return True

    def _close_after_disconnect(self) -> None:
        """``disconnect()`` отработал, пока тик открывал транспорт: закрыть его и снять готовность. Не бросает."""
        self._ready = False
        transport = self._transport
        if transport is None:
            return
        try:
            transport.disconnect()
        except Exception as exc:
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: сокет после отключения не закрыт: {type(exc).__name__}: {exc}")
        self._closed_by_disconnect = True  # это хвост disconnect(): закрыто намеренно

    def _publish_error(self, text: str) -> None:
        self._pub(f"devices.state.{self.entry.id}.last_error", text)

    def _publish_warning(self, text: str) -> None:
        """Лог и ``last_error``; сбой публикации не бросается — не отменяет и не подменяет запись роботу."""
        logger.warning(f"робот {self.entry.id!r}: {text}")
        try:
            self._publish_error(text)
        except Exception as exc:
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: last_error не опубликован: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ #
    # Операции
    # ------------------------------------------------------------------ #

    def handoff_released(self) -> bool:
        return not self._release_failed and super().handoff_released()

    def handoff_idle_locked(self) -> bool:
        return self._state.queues_idle_locked()

    def recovery_session(self):
        if self.is_connected:
            return self._state.conn_generation(), self._session_now()
        return None

    def stationary(self) -> bool:
        tlm = self._read_tlm()
        return (
            len(tlm) == _TLM_COUNT
            and _w(tlm, "TLM_MOVING") == 0
            and _w(tlm, "TLM_ACTIVITY") == 0
            and _w(tlm, "TLM_CFG_EPOCH") == self._epoch
        )

    def close_operations(self, reason: str) -> None:
        self._state.revoke_queued_operations(reason)

    def call(self, op: str, args: dict) -> dict:
        handler = self._OPS.get(op)
        if handler is None:
            return {"status": "error", "message": f"Неизвестная операция робота: {op!r}"}
        keyed = op in self.ASYNC_OPS and ("job_id" in args or "run_token" in args)
        if keyed:
            with self.operations.lock:
                admitted = self.operations.accepting() and self.operations.token == args.get("run_token")
            if (
                not admitted
                or not args.get("job_id")
                or getattr(self._client, "supports_revocation", False) is not True
            ):
                return dict(
                    status="error",
                    stage="refused",
                    job_id=args.get("job_id"),
                    reason_code="operation.not_admitted",
                    message="Нет действующего допуска для задания",
                )
        try:
            # Д4: допуск — вызов операции; сеанс берётся здесь, до проверки связи и до первого обмена обработчика
            session = self._session_now()
            if op == "jog_hold":
                # Стоп предыдущего jog может ещё держать замок перехода.
                return handler(self, args, session=session)
            with self._admitted_as(session):
                result = handler(self, args)
                if keyed and "stage" not in result:
                    result.update(stage="refused", job_id=args["job_id"], reason_code="device.refused")
                return result
        except Exception as exc:
            self._record_err()
            if keyed:
                self.close_operations("device.exception")
                return dict(
                    status="error",
                    stage="unknown",
                    job_id=args["job_id"],
                    reason_code="device.exception",
                    message=str(exc),
                )
            return {"status": "error", "message": str(exc)}

    # --- сеанс допуска (R2-S1a) ---

    def _session_now(self) -> int | None:
        """Сеанс транспорта сейчас; None — транспорта или счётчика нет."""
        return getattr(self._transport, "session", None)

    def _admission(self) -> int | None:
        """Сеанс допуска этого потока — чтобы унести его в другой поток или в очередь."""
        # Транспорт без счётчика — клиента не спрашиваем (Д7): дублёры клиента отвечают на любое имя
        read = getattr(self._client, "admission", None) if self._session_now() is not None else None
        return None if read is None else read()

    def _admitted_as(
        self, session: int | None, *, revoked: threading.Event | None = None
    ) -> AbstractContextManager[None]:
        """Записи движения клиента в блоке — только по сеансу ``session``; клиент-дублёр без метода — как раньше."""
        if revoked is not None:
            return self._client.admitted(session, revoked=revoked)
        enter = getattr(self._client, "admitted", None) if session is not None else None
        return nullcontext() if enter is None else enter(session)

    def park_current_seq(self) -> int:
        """Номер последнего park этого робота (идущего или закрытого) — для присоединения (T5.3e.5a).

        Pre: нет; связь не нужна. Зовут, когда ``call("park", ...)`` отказал текстом «идёт основная остановка
        робота» (``texts.TEXT_PARKING``): park уже идёт, его ``seq`` в ответе отказа нет.
        Post: целое ``>= 0`` (0 — park ещё не принимался); то же значение, что ``seq`` в
        ``devices.state.<id>.park``. Не бросает, ничего не меняет.
        """
        return self._state.park_view().seq

    def park_wait(self, seq: int, timeout_s: float) -> dict | None:
        """Ждать терминал park ``seq`` этого робота не дольше ``timeout_s`` с реального времени (T5.3e.5a).

        Pre: ``seq`` — из ответа ``call("park", ...)`` (``{"accepted": True, "seq": k, ...}``) или из
        ``park_current_seq()``. ``timeout_s`` < 0 трактуется как 0 (проверка без ожидания). Зовут из потока
        исполнителя команды, не из тика драйвера. Тик, ``call`` и шаги park не меняются.
        Post: ``None`` — терминала ``seq`` нет к сроку. Иначе — копия значения терминала (то, что публикуется
        в ``devices.state.<id>.park``)::

            {"seq": int, "state": "done" | "failed", "step": str,
             "home": "moved" | "already" | None, "servo": False | None,
             "dropped": {"jobs": int, "returns": int},
             "reason": str | None, "elapsed_s": float | None}

        Терминал, поставленный до вызова, возвращается сразу (хранятся 8 последних). Время — реальное:
        ``FakeClock`` драйвера ожидание не двигает. Не бросает.
        """
        return self._park.wait_terminal(seq, timeout_s)

    def safe_stop(self, deadline: float) -> dict | None:
        """Безопасная остановка до срока (F1s): park и ожидание итога до ``deadline``; не бросает.

        Логика и коды ответа — ``park.safe_stop_via_park``; время реальное, ``FakeClock`` ожидание не двигает.
        """
        return safe_stop_via_park(self.call, self.park_current_seq, self.park_wait, deadline)

    # --- задания ---

    # --- jog ---

    def _spawn_fn(self) -> Callable[..., IHandle]:
        """``spawn`` драйвера; None — ``RuntimeError`` (драйвер сам потоков не создаёт, T5.3 круг 2)."""
        if self._spawn is None:
            raise RuntimeError(TEXT_NO_SPAWN)
        return self._spawn

    # --- программы ---

    # ------------------------------------------------------------------ #
    # Операции движения и параметров (T5.3d, часть d1)
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    # Snapshot
    # ------------------------------------------------------------------ #

    def snapshot(self, data: dict | None = None, quality: str | None = None) -> dict:
        """Snapshot со счётчиками заданий и возвратов (T3.7 п.11, по образцу v1); ключей ``mode`` / ``draw_*`` нет."""
        base: dict[str, Any] = {
            "queue_len": self._state.job_queue_len(),
            "jobs_sent": self.jobs_sent,
            "jobs_done": self.jobs_done,
            "jobs_failed": self.jobs_failed,
            "returns_done": self.returns_done,
            "returns_failed": self.returns_failed,
            "return_queued": self._state.return_queue_len(),
            "pick_lead_mm": self._pick_lead_mm,
        }
        if data:
            base.update(data)
        return super().snapshot(base, quality)
