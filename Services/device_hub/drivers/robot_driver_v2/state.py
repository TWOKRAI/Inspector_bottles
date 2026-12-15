"""``robot_driver_v2.state`` (T5.3f f2).

Purpose:
    Состояние драйвера робота Delta v2: ``RobotState`` (поля и переходы под одним листовым замком),
    ``RobotStateView`` / ``JogView`` (замороженные срезы), ``_JogRun`` (прогон поводка jog). Внутреннее,
    не SPI хаба.

Stability: lite
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NamedTuple

from Services.device_hub.drivers.base import Operation, OperationWriter

from multiprocess_framework.modules.base_manager.interfaces import IHandle

from Services.device_hub.drivers.robot_driver_v2.texts import (
    TEXT_PARKING,
    TEXT_STOPPING,
    TEXT_SYNCING,
    _BUSY_JOB,
    _BUSY_JOG,
    _BUSY_PROGRAM,
    _DISCONNECTING,
    _HOLD_WINDOW_S,
    _NOT_CONNECTED,
    _PARKED,
    _PARKING,
)
from Services.robot_comm.core.protocol_v2 import STOP_LEVEL

__all__ = ["JogView", "ParkBegin", "ParkView", "RobotState", "RobotStateView", "_Job", "_JogRun", "_Place"]


type _Place = tuple[float, float, float, float]


class _Job(NamedTuple):
    x: float
    y: float
    z: float
    e_capture: int
    place: _Place | None
    session: int | None = None
    operation: Operation | None = None


class _Return(NamedTuple):
    x: float
    y: float
    z: float
    session: int | None = None
    operation: Operation | None = None


@dataclass
class _JogRun:
    """Один запуск JOG_CONT этого драйвера. Замки полей: ``active``, ``released``, ``stop_requested`` — под замком
    ``RobotState`` (только его переходы); ``handle`` пишет ``jog_hold`` под ``_jog_tx_lock`` (без замка состояния,
    читатели берут снимок); ``stop_sent`` — переходом ``stop_written`` сразу после записи стопа.

    ``active`` — поток поводка ещё не вышел; ``handle`` — запись потока в области (None, пока ``spawn`` не вернулся);
    ``released`` — поводок больше не пишется, поток выходит без своего стопа (стоп шлёт тот, кто поставил флаг:
    ``jog_release`` или стоп процесса);
    ``stop_requested`` — release, истёкшее окно или стоп процесса: стоп этого jog нужен;
    ``stop_sent`` — запись ``STOP_REQ`` для этого jog прошла (ставится сразу после записи, до эха и независимо от
    него). Обычно под ``_jog_tx_lock``; стоп процесса, не взявший замок за остаток срока, пишет без него (В1).
    """

    seq: int
    wake: threading.Event = field(default_factory=threading.Event)
    handle: IHandle | None = None
    active: bool = True
    released: bool = False
    stop_requested: bool = False
    stop_sent: bool = False


@dataclass(frozen=True)
class JogView:
    """Снимок ``_JogRun`` в ``RobotStateView``: ``has_handle`` — запись потока поводка уже есть."""

    seq: int
    active: bool
    released: bool
    stop_requested: bool
    stop_sent: bool
    has_handle: bool


@dataclass(frozen=True)
class RobotStateView:
    """Замороженный снимок ``RobotState``, снят под его замком (``view()``). Внутреннее, не SPI хаба.

    ``has_prog_handle`` — вместо записи потока исполнителя; очереди и ``own_stops`` — кортежи.
    """

    program_active: bool
    has_prog_handle: bool
    job_active: bool
    jog: JogView | None
    jog_starting: bool
    jog_stopping: bool
    last_hold: float
    syncing: bool
    stopping: bool
    shutdown: bool
    stop_level: int
    latch_level: int
    latch_failed: bool
    latch_value: int | None
    latch_attempts: int
    echo_checked: int | None
    stop_unconfirmed: bool
    stop_unconfirmed_text: str | None
    own_stops: tuple[int, ...]
    job_queue: tuple[_Job, ...]
    return_queue: tuple[tuple[float, float, float], ...]
    returns_done: int
    returns_failed: int


@dataclass(frozen=True)
class ParkBegin:
    """Итог ``park_begin`` (T5.3e): отказ или допуск (``seq``, держащийся jog ``run`` для стопа, SOFT программе)."""

    refusal: dict | None
    seq: int = 0
    run: _JogRun | None = None
    prog_soft: bool = False


@dataclass(frozen=True)
class ParkView:
    """Срез полей основной остановки для ``ParkMachine`` (T5.3e); в ``view()`` их нет (23 поля не меняются)."""

    parking: bool
    parked: bool
    seq: int
    cancel: str | None
    shutdown: bool
    disconnecting: bool
    job_active: bool
    program_active: bool
    program_kind: str | None
    jog_busy: bool
    home_outcome: str | None


class RobotState:
    """Состояние драйвера робота v2 (T5.3f f1, T5.3g, C-29, T5.3e, R2-S1, 2.15a, 2.15c): 42 поля и 4 поля текущего
    ``_JogRun`` под замком ``_lock``; в ``view()`` — 23 из 28 (без ``_ready``, ``_connecting``, ``_connect_linked``,
    ``_stop_linked``, ``_disconnect_requests``; поля park, R2-S1 и серво 2.15a в ``view()`` тоже не входят).
    Серво (2.15a) читается без замка ``servo_view()``.

    Защёлка «движение только после „серво ВКЛ“ оператора» (R2-S1) — поле ``_parked``: ставят её успешное новое
    подключение при ``on_connect.servo: false``, «серво ВЫКЛ» оператора (до записи) и park с итогом ``done``;
    снимает успешное «серво ВКЛ» своего поколения подключения (``servo_on_done``), а защёлку park, оставившего серво
    (2.15c, ``_parked_keep``), — ещё и START при TLM_SERVO = 1 (``release_park_keep``).

    Внутреннее, не SPI хаба: переходы зовёт только ``RobotDriverV2``; снаружи — ``view()``.

    Каждый переход — одна секция замка состояния на месте прежней секции замка флагов драйвера (правило 1:1):
    порядок проверок прежний, ввода-вывода под замком нет, замок листовой (под ним другие замки не берутся).
    Переход возвращает решение — драйвер действует вне замка. Под замком — только то, что было под ним раньше:
    ``run.wake.set()``, ``ev.is_set()``, часы ``clock``, ``time.monotonic()`` и ``budget()``
    (``next_stop_attempt``, только попытка 2), ``connected()`` (``process_stop_plan``, ``admit_launch``,
    ``disconnect_soft_plan``) — вызываемые, зовутся в той же ветке, что и раньше. Отступление от «правила 1:1»
    (T5.3h): до T5.3h ``is_connected`` в решении о SOFT обычного ``disconnect`` звался вне замка состояния, теперь
    ``disconnect_soft_plan`` зовёт ``connected()`` под ним, как ``process_stop_plan``.

    Готовность (``_ready``) и вехи ``connect`` (``_connecting``, ``_connect_linked``, ``_stop_linked``, T5.3g) —
    поля состояния: ``connect``, ``request_stop`` и обычный ``disconnect`` линеаризуются переходами
    (``_stop_linked`` — снимок «связь была поднята» и для обычного ``disconnect``, T5.3h).
    Геттер ``ready`` замок не берёт:
    ``is_connected`` зовётся под замком (``process_stop_plan``, ``admit_launch``), а замок — ``Lock``, не ``RLock``.

    Вне состояния: ``_values`` / ``_epoch`` (владелец ``_param_lock``), ``run.handle`` (под ``_jog_tx_lock``),
    счётчики ``jobs_*``.
    """

    def __init__(
        self, *, clock: Callable[[], float], queue_maxlen: int, operations: OperationWriter | None = None
    ) -> None:
        self._operations = operations
        self._lock = operations.lock if operations is not None else threading.Lock()
        self._clock = clock
        self._program_active = False  # исполнитель занят от захвата до конца _program_loop (бывшие _busy, _prog_alive)
        self._prog_handle: IHandle | None = None  # запись потока исполнителя в области
        self._job_active = False  # тик держит задание от захвата до исхода wait_done (R7)
        self._jog: _JogRun | None = None
        self._jog_starting = False  # jog_hold между проверкой флагов и записью jog (Д4)
        self._jog_stopping = False  # jog_release от снятия поводка до возврата стопа: тик не берёт задание (T3.7)
        self._last_hold = 0.0  # время последнего jog_hold активного jog
        self._syncing = False  # идёт синхронизация параметров (d2)
        # Остановка (T5.3a К1): _stopping снимает connect(); _shutdown не снимается никогда
        self._stopping = False
        self._shutdown = False
        self._stop_level = 0  # сильнейший уровень стопа программы с последнего connect()
        # Защёлка стопа (T5.3 круг 2): сбрасывается при захвате нового действия и в connect()
        self._latch_level = 0  # сильнейший записанный уровень STOP_REQ в этом поколении
        self._latch_failed = False  # последняя запись STOP_REQ упала
        self._latch_value: int | None = None  # значение последней удачной записи (проверка эха в фазе 4)
        self._latch_attempts = 0  # попытки записи стопа процесса в этом поколении (не больше двух)
        self._echo_checked: int | None = None  # значение, эхо которого уже проверено
        # R2-S1d: «стоп не подтверждён» о НЕ прошедшей записи стопа процесса уже объявлен в этом выключении
        self._unwritten_reported = False
        # стоп не подтверждён роботом (health через плагин); сброс — удачный connect() (R2-S1d) и connect_reset()
        self._stop_unconfirmed = False
        # Готовность и вехи connect (T5.3g): последний connect() прошёл целиком; connect идёт; связь поднята;
        # снимок «связь была поднята» на первом request_stop этого выключения
        self._ready = False
        self._connecting = False
        self._connect_linked = False
        self._stop_linked = False
        # C-29 (В1): «Отключить» нажато, disconnect() не кончился; не в view()
        self._disconnect_requests = 0
        self._stop_unconfirmed_text: str | None = None  # текст для health; ставится вместе с флагом
        self._own_stops: deque[int] = deque(maxlen=8)  # seq своих JOG_CONT, остановленных драйвером (Д1)
        # Задания CVT_JOB и возвраты (T3.7 DESIGN п.1): очереди — паритет v1, дренаж — тик, по одному действию
        self._job_queue: deque[_Job] = deque(maxlen=queue_maxlen)  # (x, y, z, e_signed, place)
        self._return_queue: deque[tuple[float, float, float]] = deque(maxlen=queue_maxlen)
        self._returns_done = 0
        self._returns_failed = 0
        # Основная остановка (T5.3e, park): идёт; дошла до done — движение запрещено до «серво ON» (В-4, реконнект
        # его не снимает); номер park; причина отмены стопом оператора; вид идущей программы; исход хода домой
        self._parking = False
        self._parked = False
        # 2.15c: защёлку поставил park, оставивший серво (``servo_off_on_stop: false``) — её снимает и START
        # (``release_park_keep``); пишется раньше ``_parked``, читается ``servo_view`` после него
        self._parked_keep = False
        self._park_seq = 0
        self._park_cancel: str | None = None
        self._program_kind: str | None = None
        self._park_home_outcome: str | None = None
        self._park_failed = False  # последний принятый терминал, сохраняется до подтверждённого успеха
        # R2-S1: поколение подключения (растёт на каждом успешном НОВОМ подключении) и отложенное «серво ВЫКЛ»
        # робота, занятого в момент подключения (Д3)
        self._conn_generation = 0
        self._servo_off_pending = False
        # R2-S1: что несёт идущий connect (он один — под _param_lock драйвера): проверка «ещё желаемо» тика, решение
        # нового подключения (защёлка, отложенное «ВЫКЛ») и число снятого им
        self._connect_check: Callable[[], bool] | None = None
        self._connect_plan: tuple[bool, bool] | None = None
        self._connect_dropped = (0, 0)
        # 2.15a: серво по последнему TLM (None — нового подключения TLM ещё не читал) и метка записи серво: TLM,
        # прочитанный до своей записи «ВКЛ» / «ВЫКЛ» или до нового подключения, значение после неё не затирает
        self._servo_tlm: bool | None = None
        self._servo_mark = 0

    # --- без замка: чтения, которые и раньше шли без него ---

    @property
    def returns_done(self) -> int:
        return self._returns_done

    @property
    def returns_failed(self) -> int:
        return self._returns_failed

    def job_queue_len(self) -> int:
        return len(self._job_queue)

    def return_queue_len(self) -> int:
        return len(self._return_queue)

    # --- помощники; зовутся только под self._lock ---

    def _latch_reset_locked(self) -> None:
        """Новое поколение (захват действия, ``connect``) — прежние стопы его не покрывают."""
        self._latch_level = 0
        self._latch_failed = False
        self._latch_attempts = 0
        self._latch_value = None  # H6: эхо проверяется только для записи этого поколения

    def _holding_locked(self) -> bool:
        """Свой jog жив и его стоп не запрошен."""
        run = self._jog
        return run is not None and run.active and not run.stop_requested

    # --- снимок ---

    def view(self) -> RobotStateView:
        """Замороженный снимок 23 полей (без ``_ready`` и вех ``connect``), снят одной секцией."""
        with self._lock:
            run = self._jog
            jog = None
            if run is not None:
                jog = JogView(
                    seq=run.seq,
                    active=run.active,
                    released=run.released,
                    stop_requested=run.stop_requested,
                    stop_sent=run.stop_sent,
                    has_handle=run.handle is not None,
                )
            return RobotStateView(
                program_active=self._program_active,
                has_prog_handle=self._prog_handle is not None,
                job_active=self._job_active,
                jog=jog,
                jog_starting=self._jog_starting,
                jog_stopping=self._jog_stopping,
                last_hold=self._last_hold,
                syncing=self._syncing,
                stopping=self._stopping,
                shutdown=self._shutdown,
                stop_level=self._stop_level,
                latch_level=self._latch_level,
                latch_failed=self._latch_failed,
                latch_value=self._latch_value,
                latch_attempts=self._latch_attempts,
                echo_checked=self._echo_checked,
                stop_unconfirmed=self._stop_unconfirmed,
                stop_unconfirmed_text=self._stop_unconfirmed_text,
                own_stops=tuple(self._own_stops),
                job_queue=tuple(self._job_queue),
                return_queue=tuple(self._return_queue),
                returns_done=self._returns_done,
                returns_failed=self._returns_failed,
            )

    # --- соединение ---

    def activity_alive(self) -> bool:
        """Жив поток поводка (``run.active``) или исполнитель (``program_active``)."""
        with self._lock:
            return self._activity_alive_locked()

    def _activity_alive_locked(self) -> bool:
        run = self._jog
        return (run is not None and run.active) or self._program_active

    def connect_check(self) -> tuple[bool, bool]:
        """``connect``: (выключение, задание тика)."""
        with self._lock:
            shutdown = self._shutdown
            job_active = self._job_active
            return shutdown, job_active

    def connect_reset(self) -> None:
        """``connect``: снять останов, уровень 0, сброс защёлки, снять «стоп не подтверждён» (текст остаётся)."""
        with self._lock:
            self._connect_reset_locked()
            self._stop_unconfirmed = False  # явный сброс; путь connect снимает флаг только в удачном connect_finish

    def _connect_reset_locked(self) -> None:
        # R2-S1d: «стоп не подтверждён» здесь не снимается — он переживает неудачный connect (connect_finish)
        self._stopping = False  # ручное «Подключить» после обычного disconnect снова разрешает jog и программы
        self._stop_level = 0
        self._latch_reset_locked()

    # --- готовность и вехи connect (T5.3g): connect и request_stop линеаризуются секциями замка состояния ---

    @property
    def ready(self) -> bool:
        """Последний ``connect()`` прошёл целиком. Без замка: ``is_connected`` зовётся под замком состояния."""
        return self._ready

    def set_ready(self, value: bool) -> None:
        with self._lock:
            self._ready = value
            if not value:
                # Отозвать и уже захваченный возврат до выхода из секции потери связи.
                self._close_locked("connection.lost")

    def connect_intent(self, still_desired: Callable[[], bool]) -> None:
        """Путь тика (R2-S1, C-38): «подключение всё ещё желаемо» для ближайшего ``connect_begin``.

        Ручной ``connect()`` не зовёт. Обе стороны — под ``_param_lock`` драйвера, чужой ``connect`` не вклинится.
        """
        with self._lock:
            self._connect_check = still_desired

    def connect_begin(self) -> tuple[str, bool]:
        """``connect``: вход. -> (``"shutdown"`` | ``"cancelled"`` | ``"busy"`` | ``"go"``, была ли готовность).

        ``"go"``: сброс останова (как ``connect_reset``), готовность снята, ``connect`` идёт; связь поднята сразу,
        если робот был готов (транспорт уже подключён). ``"shutdown"`` готовность не трогает. ``"cancelled"`` (C-29):
        «Отключить» нажато, ``disconnect`` не кончился — ``connect`` не идёт, состояние не трогается; проверка стоит
        до ``"busy"``.

        Проверка ``connect_intent`` (R2-S1, C-38) читается здесь же, под замком состояния; False — ``"cancelled"`` до
        сброса останова («Отключить» могло отработать целиком, и счётчик уже 0).
        """
        with self._lock:
            still_desired, self._connect_check = self._connect_check, None
            self._connect_plan = None
            self._connect_dropped = (0, 0)
            if self._shutdown:
                return "shutdown", False
            if self._disconnect_requests or (still_desired is not None and not still_desired()):
                return "cancelled", False
            if self._job_active or self._activity_alive_locked() or self._parking:
                return "busy", False  # T5.3e: посреди park connect не синхронизирует и не снимает _stopping
            self._connect_reset_locked()
            was_ready = self._ready
            self._ready = False
            self._connecting = True
            self._connect_linked = was_ready
            return "go", was_ready

    def connect_link_up(self) -> bool:
        """``connect``: транспорт подключён. False — остановка уже пришла: связь не поднимается, ``connect`` False."""
        with self._lock:
            if self._stopping or self._shutdown:
                return False
            self._connect_linked = True
            return True

    def connect_restore(self, was_ready: bool) -> bool:
        """``connect``: синхронизации не было, готовность как была. False — остановка пришла: готовность не вернуть."""
        with self._lock:
            if self._stopping or self._shutdown:
                return False
            self._ready = was_ready
            return True

    def connect_new(self, *, latch: bool, servo_off_pending: bool) -> None:
        """Подключение новое (R2-S1): решение, которое ``connect_finish`` применит той же секцией, что и готовность."""
        with self._lock:
            self._close_locked("connection.changed")
            self._connect_plan = (latch, servo_off_pending)

    def connect_finish(self) -> bool:
        """``connect``: всё прошло -> готов, «стоп не подтверждён» снят (R2-S1d). False — остановка пришла: не готов.

        Новое подключение (``connect_new``): той же секцией растёт поколение, заново решается отложенное «серво ВЫКЛ»
        и при ``latch`` ставится защёлка со снятием очередей (число — ``connect_dropped``).

        2.15a: серво нового подключения забывается (до первого TLM — ``"off"``) ДО ``_ready = True``: ``servo_view``
        и ``is_connected`` читают без замка, иначе читатель увидел бы готовность со старым ``_servo_tlm = True`` и ещё
        не поставленной защёлкой — ложное ``"ready"``. Повторное «Подключить» без нового подключения серво не трогает.
        """
        with self._lock:
            if self._stopping or self._shutdown:
                return False
            if self._connect_plan is not None:
                self._servo_tlm = None
                self._servo_mark += 1  # TLM, прочитанный до этого подключения, значение не ставит
            self._ready = True
            self._stop_unconfirmed = False
            if self._connect_plan is not None:
                latch, self._servo_off_pending = self._connect_plan
                self._connect_plan = None
                self._conn_generation += 1
                if latch:
                    self._connect_dropped = self._latch_motion_locked()
            return True

    def connect_dropped(self) -> tuple[int, int]:
        """(Снято заданий, снято возвратов) идущим ``connect``."""
        with self._lock:
            return self._connect_dropped

    def connect_end(self) -> None:
        """``connect``: выход (любой исход)."""
        with self._lock:
            self._connecting = False
            self._connect_linked = False

    def is_shutdown(self) -> bool:
        with self._lock:
            return self._shutdown

    def disconnect_request(self, link_up: Callable[[], bool]) -> None:
        """«Отключить» нажато (C-29, В1): точка линеаризации против ``connect`` — счётчик +1, останов, снимок.

        Зовёт ``request_disconnect`` из потока команды плагина. При выключении процесса — ничего (``_shutdown``
        отвечает раньше счётчика). Идущий ``connect``: снимок ``_stop_linked`` («связь поднята») монотонен, как в
        ``disconnect_stop_plan``, и берётся ДО ``_stopping = True``; вне ``connect`` ``_stopping`` не ставится
        (простому роботу отказывает счётчик). ``link_up`` — транспорт подключён сейчас; замков не берёт,
        ввода-вывода нет.
        """
        with self._lock:
            if self._shutdown:
                return
            self._close_locked("device.disconnect")
            self._disconnect_requests += 1
            if self._connecting:
                self._stop_linked = (self._stopping and self._stop_linked) or (self._connect_linked and link_up())
                self._stopping = True  # только посреди connect: простой робот jog / заданию отказывает счётчик

    def disconnect_end(self) -> tuple[int, int]:
        """Конец ``disconnect`` (``finally``): счётчик -1 (не ниже 0), очереди заданий и возвратов снять (C-29, В6).

        -> (снято заданий, снято возвратов). Голый ``disconnect`` без «Отключить» (счётчик 0) очереди не трогает.
        """
        with self._lock:
            if self._disconnect_requests <= 0:
                return 0, 0
            self._disconnect_requests -= 1
            jobs, returns = len(self._job_queue), len(self._return_queue)
            self._job_queue.clear()
            self._return_queue.clear()
            return jobs, returns

    def disconnect_pending(self) -> bool:
        """«Отключить» нажато, ``disconnect`` ещё не кончился."""
        with self._lock:
            return self._disconnect_requests > 0

    def disconnect_refusal(self) -> dict | None:
        """Отказ ``TEXT_DISCONNECTING`` в окне «Отключить» -> конец ``disconnect``; иначе None."""
        with self._lock:
            if self._disconnect_requests > 0:
                return dict(_DISCONNECTING)
            return self._park_refusal_locked()  # T5.3e: enqueue_job, return_job, jog_step

    def disconnect_begin(self) -> bool:
        """``disconnect``: выключение; не выключение — новое поколение защёлки. Отложенное «серво ВЫКЛ» снимается."""
        with self._lock:
            self._close_locked("device.disconnect")
            self._servo_off_pending = False
            shutdown = self._shutdown
            if not shutdown:
                # Одно выключение — один стоп: отключение робота открывает новое поколение защёлки, прежние стопы
                # (оператор, отпускание jog) его не покрывают
                self._latch_reset_locked()
            return shutdown

    def threads_to_close(self) -> tuple[_JogRun | None, IHandle | None]:
        """``disconnect``: (jog, запись потока исполнителя)."""
        with self._lock:
            return self._jog, self._prog_handle

    # --- стоп процесса и защёлка (ADR-DH-009: меняются только секции) ---

    def request_stop_begin(self) -> None:
        """``request_stop``: защёлка выключения; первый вызов открывает новое поколение защёлки."""
        with self._lock:
            self._close_locked("device.shutdown")
            if not self._shutdown:
                # Первый запрос выключения открывает новое поколение защёлки: стопы до него (оператор, отпускание
                # jog) стоп выключения не покрывают; повторные вызовы в этом выключении поколение не сбрасывают
                self._latch_reset_locked()
                self._unwritten_reported = False  # поколение выключения: «запись не прошла» ещё не объявлено
                # Точка линеаризации connect и request_stop (T5.3g): была ли связь поднята к первому стопу.
                # Снимок монотонен в одном выключении (T5.3h): снимок обычного disconnect не обнуляется
                self._stop_linked = (self._stopping and self._stop_linked) or (
                    self._connecting and self._connect_linked
                )
            self._shutdown = True

    def stop_unconfirmed(self) -> bool:
        with self._lock:
            return self._stop_unconfirmed

    def stop_unconfirmed_text(self) -> str | None:
        with self._lock:
            return self._stop_unconfirmed_text

    def process_stop_plan(
        self, connected: Callable[[], bool], link_up: Callable[[], bool] | None = None
    ) -> tuple[int, _JogRun | None, bool]:
        """``_process_stop``: пометки останова и jog, уровень записи (0 — записи нет). -> (уровень, jog, стоп jog).

        ``link_up`` — транспорт подключён сейчас (без ``_ready``): простой робот посреди ``connect``, чья связь была
        поднята к первому ``request_stop`` (``_stop_linked``), получает SOFT (решение владельца 2026-10-20).
        """
        with self._lock:
            self._stopping = True
            self._stop_level = max(self._stop_level, STOP_LEVEL["HARD"])
            run = self._jog
            stop_jog = run is not None and not run.stop_sent and (run.active or run.stop_requested)
            if run is not None and stop_jog:
                run.released = True  # поток поводка выходит без своего стопа: стоп пишет этот путь
                run.stop_requested = True
                run.wake.set()
            jog_in_flight = self._jog_starting  # JOG_CONT в полёте (замок не взят): стоп нужен и ему
            hard = self._program_active or self._job_active
            if hard:
                level = STOP_LEVEL["HARD"]
            elif stop_jog or jog_in_flight:
                level = STOP_LEVEL["SOFT"]
            elif connected() or (self._stop_linked and link_up is not None and link_up()):
                level = STOP_LEVEL["SOFT"]  # решение владельца 2026-10-19: выключаемый робот получает стоп и в покое
            else:
                level = 0  # простой и не подключён: писать некуда
            # Jog без записанного стопа (stop_sent False) или JOG_CONT в полёте пишется всегда, мимо защёлки (H-A)
            latch_applies = not (stop_jog or jog_in_flight)
            attempts = self._latch_attempts
            if attempts == 0:
                if level and latch_applies and self._latch_level >= level and not self._latch_failed:
                    level = 0  # такой стоп уже записан в этом поколении
            elif not (attempts == 1 and self._latch_failed):
                level = 0  # стоп процесса уже записан или повтор уже был: в поколении не больше двух попыток
            return level, run, stop_jog

    def next_stop_attempt(self, deadline: float, budget: Callable[[], float]) -> int | None:
        """Номер следующей попытки записи стопа процесса или None (больше двух или повтор не успевает до срока)."""
        with self._lock:
            attempt = self._latch_attempts + 1
            # Повтор — только после упавшей записи и только если запись успеет до срока (таймаут транспорта
            # с его повторами): поздний повтор не доставит стоп раньше срока, а поток стопа пережил бы его
            if attempt > 2 or (attempt == 2 and time.monotonic() + budget() > deadline):
                return None
            self._latch_attempts = attempt
            return attempt

    def note_own_stop(self, seq: int) -> None:
        """seq jog — в множество своих стопов ДО записи (Д1)."""
        with self._lock:
            if seq not in self._own_stops:
                self._own_stops.append(seq)

    def stop_write_failed(self) -> None:
        with self._lock:
            self._latch_failed = True

    def stop_written(self, value: int, run: _JogRun | None) -> None:
        """Запись ``STOP_REQ`` прошла: защёлка и ``stop_sent`` jog (флаг отражает запись, не эхо)."""
        with self._lock:
            self._latch_level = max(self._latch_level, value & 3)
            self._latch_failed = False
            self._latch_value = value
            if run is not None:
                run.stop_sent = True

    def echo_check_plan(self) -> tuple[bool, int | None]:
        """``_check_stop_echo``: (проверять ли эхо, значение записи); проверяемое значение помечается."""
        with self._lock:
            value = self._latch_value
            attempted = self._latch_attempts > 0
            if value is not None and value == self._echo_checked:
                return False, value
            if value is None:
                # R2-S1d (ревью, находка 1): запись не прошла — «не подтверждён» один раз на выключение. Не по
                # _stop_unconfirmed: его мог поставить упавший СТОП оператора, и он переживает неудачный connect
                if not attempted or self._unwritten_reported:
                    return False, value
                self._unwritten_reported = True
            self._echo_checked = value
            return True, value

    def mark_unconfirmed(self, text: str) -> None:
        with self._lock:
            self._stop_unconfirmed = True
            self._stop_unconfirmed_text = text

    def latch_covers(self, level: int) -> bool:
        """Такой уровень уже записан в этом поколении и последняя запись не упала."""
        with self._lock:
            return self._latch_level >= level and not self._latch_failed

    def disconnect_soft_plan(self, connected: Callable[[], bool], link_up: Callable[[], bool]) -> bool:
        """``_request_stop``: писать ли SOFT простому роботу (нет задания, jog и программы) обычного ``disconnect``.

        ``link_up`` — транспорт подключён сейчас (без ``_ready``): простой робот посреди ``connect``, чья связь была
        поднята к стоп-секции обычного ``disconnect`` (``_stop_linked``), получает SOFT (решение владельца
        2026-10-21; до подъёма связи записи нет, правило 2026-10-19). Защёлка — как ``latch_covers``: такой уровень
        уже записан в этом поколении и последняя запись не упала — записи нет.
        """
        with self._lock:
            linked = connected() or (self._stop_linked and link_up())
            covered = self._latch_level >= STOP_LEVEL["SOFT"] and not self._latch_failed
            return linked and not covered

    def disconnect_owns_close(self) -> bool:
        """Транспорт закрывает хвост обычного ``disconnect``, а не тик: ``disconnect`` решил «связь поднята».

        Признак свежий: ``_stopping`` без ``_shutdown`` ставят стоп-секция обычного ``disconnect`` и
        ``disconnect_request`` (C-29); обе пишут ``_stop_linked`` в той же секции; ``connect_begin`` снимает
        ``_stopping``. При ``_shutdown`` тик закрывает
        сокет сам (остаток ADR-DH-011).
        """
        with self._lock:
            return self._stopping and not self._shutdown and self._stop_linked

    def disconnect_stop_plan(
        self, program_level: int, link_up: Callable[[], bool] | None = None
    ) -> tuple[_JogRun | None, bool, bool, bool]:
        """``_request_stop`` (под ``_jog_tx_lock``): останов, пометка jog. -> (jog, стоп jog, программа, задание).

        Точка линеаризации ``connect`` и обычного ``disconnect`` (T5.3h): снимок ``_stop_linked`` — «связь была
        поднята» — считается ДО ``_stopping = True`` (иначе читает свой же флаг) и только вне выключения процесса
        (снимок ``request_stop`` не переписывается). Монотонен: уже взятый снимок не обнуляется. ``link_up`` —
        транспорт подключён сейчас; зовётся под замком состояния и ``_jog_tx_lock``, замков не берёт.
        """
        with self._lock:
            if not self._shutdown:
                self._stop_linked = (self._stopping and self._stop_linked) or (
                    self._connecting and self._connect_linked and link_up is not None and link_up()
                )
            self._stopping = True
            self._stop_level = max(self._stop_level, program_level)
            run = self._jog
            stop_jog = run is not None and not run.stop_sent
            if stop_jog:
                run.released = True
                run.stop_requested = True
                run.wake.set()
            prog_alive = self._program_active
            job_active = self._job_active
            return run, stop_jog, prog_alive, job_active

    def is_own_stop(self, aborted: bool, seq: int) -> bool:
        """Ошибка робота — обрыв своего jog (Д1)."""
        with self._lock:
            return aborted and seq in self._own_stops

    # --- задания и возвраты (тик) ---

    @staticmethod
    def _identity(item: object) -> Operation | None:
        return item.operation if isinstance(item, (_Job, _Return)) else None

    def _cancel_locked(self, item: object, reason: str) -> None:
        operation = self._identity(item)
        if operation is not None:
            self._operations.transition(operation, "cancelled", reason)

    def _close_locked(self, reason: str) -> None:
        if self._operations is None:
            return
        self._operations.close(reason)
        # Не трогаем независимые команды ручного режима. Снятая тиком запись
        # остаётся активной до решения исполнителя (запись могла состояться).
        for queue in (self._job_queue, self._return_queue):
            for _ in range(len(queue)):
                item = queue.popleft()
                if self._identity(item) is None:
                    queue.append(item)
                else:
                    self._cancel_locked(item, reason)

    def revoke_queued_operations(self, reason: str) -> None:
        with self._lock:
            self._close_locked(reason)

    def _insert_locked(self, queue, item, *, first: bool = False) -> None:
        if len(queue) == queue.maxlen:
            self._cancel_locked(queue[-1 if first else 0], "queue.evicted")
        if first:
            queue.appendleft(item)
        else:
            queue.append(item)

    def enqueue_operation(self, op: str, args: dict, item: _Job | _Return) -> dict:
        with self._lock:
            if (
                self._operations is None
                or self._parked
                or self._parking
                or self._disconnect_requests
                or self._shutdown
                or self._stopping
                or self._connecting
                or self._syncing
                or not self._ready
            ):
                return dict(
                    status="error",
                    stage="refused",
                    job_id=args.get("job_id"),
                    reason_code="device.not_ready",
                    message="Устройство не готово к постановке задания",
                )
            admission, reply = self._operations.admit(op, args)
            if admission is not None:
                queue = self._job_queue if isinstance(item, _Job) else self._return_queue
                self._insert_locked(queue, item._replace(operation=admission))
                reply.update(queue_len=len(queue), position=len(queue))
                if isinstance(item, _Return):
                    reply["return_queue_len"] = len(queue)
            return reply

    def outcome(self, item: Operation | None, stage: str, reason: str = "", **extra) -> None:
        if item is not None:
            with self._lock:
                self._operations.transition(item, stage, reason, **extra)

    def _retry_locked(self, queue, item) -> bool:
        operation = self._identity(item)
        if self._parked or (operation is not None and operation.revoked.is_set()):
            self._cancel_locked(item, "retry.closed")
            return False
        self._insert_locked(queue, item, first=True)
        return True

    def queues_idle_locked(self) -> bool:
        """Под замком очереди. Незавершённый вызов тика отдельно контролирует WorkerManager."""
        return not (
            self._job_queue
            or self._return_queue
            or self._job_active
            or self._activity_alive_locked()
            or self._jog_starting
            or self._jog_stopping
            or self._parking
            or self._connecting
            or self._syncing
            or self._disconnect_requests
        )

    def take_next_action(self) -> tuple[tuple[float, float, float] | None, _Job | None]:
        """Одно действие за тик: (возврат, None) / (None, задание: ``job_active``, сброс защёлки) / (None, None)."""
        with self._lock:
            run = self._jog
            if (
                self._stopping
                or self._connecting  # R2-S1: защёлка нового подключения ещё не легла — тик не берёт старую очередь
                or self._syncing  # тик прошёл _ensure_connected до начала синхронизации другим потоком
                or self._program_active
                or self._jog_starting
                or self._jog_stopping
                or (run is not None and run.active)
                or self._job_active
                or self._disconnect_requests  # C-29 (В5): ни возвратов, ни заданий до конца отключения
                or self._parking  # T5.3e: ни возвратов, ни заданий во время park и после него
                or self._parked
            ):
                return None, None
            if self._operations is not None and not self._operations.accepting():
                self._close_locked(self._operations.closed_reason or "lease.expired")
            if self._return_queue:
                return self._return_queue.popleft(), None
            if self._job_queue:
                job = self._job_queue.popleft()
                self._job_active = True
                self._latch_reset_locked()
                return None, job
            return None, None

    def requeue_job(self, job: _Job) -> bool:
        """Задание обратно в начало очереди. False (R2-S1) — стоит защёлка: задание отброшено."""
        with self._lock:
            return self._retry_locked(self._job_queue, job)

    def job_finished(self) -> None:
        with self._lock:
            self._job_active = False

    def requeue_return(self, item: tuple[float, float, float]) -> bool:
        """Возврат обратно в начало очереди. False (R2-S1) — стоит защёлка: возврат отброшен."""
        with self._lock:
            return self._retry_locked(self._return_queue, item)

    def return_failed(self) -> None:
        with self._lock:
            self._returns_failed += 1

    def enqueue_job(self, job: _Job) -> int | None:
        """Длина очереди после добавления; None (R2-S1) — защёлка легла после ранней проверки операции."""
        with self._lock:
            if self._parked or (
                self._operations and (not self._operations.current or self._operations.ledger.draining)
            ):
                return None
            self._insert_locked(self._job_queue, job)  # maxlen: старейшее вытесняется (паритет v1)
            return len(self._job_queue)

    def enqueue_return(self, item: tuple[float, float, float]) -> int | None:
        """Длина очереди после добавления; None (R2-S1) — стоит защёлка."""
        with self._lock:
            if self._parked or (
                self._operations and (not self._operations.current or self._operations.ledger.draining)
            ):
                return None
            self._insert_locked(self._return_queue, item)
            return len(self._return_queue)

    # --- синхронизация параметров ---

    def begin_sync(self) -> bool:
        """«Активности нет» + ``syncing`` одной секцией (T5.3d2 DESIGN 2); занято — False, флаг не ставится.

        Активность — программа, jog (в том числе стартующий и останавливающийся), задание тика; остановка — после
        стопа параметры роботу не пишутся. Снимает флаг вызывающий (``end_sync``) в ``finally``.
        """
        with self._lock:
            run = self._jog
            if (
                self._stopping
                or self._shutdown
                or self._parking  # T5.3e: P_HOME_* не меняется посреди park
                or self._program_active
                or self._jog_starting
                or self._jog_stopping
                or (run is not None and run.active)
                or self._job_active
            ):
                return False
            self._syncing = True
            return True

    def end_sync(self) -> None:
        with self._lock:
            self._syncing = False

    def sync_cancelled(self) -> bool:
        """Остановка или «Отключить» (C-29, счётчик > 0) — параметры не пишутся: ни ``connect``, ни повторная
        синхронизация тика на готовом роботе не шлют ``PARAM_SET`` до входа в ``disconnect``."""
        with self._lock:
            return self._stopping or self._shutdown or self._disconnect_requests > 0

    # --- jog ---

    def jog_hold_check(self) -> dict | str | None:
        """``jog_hold`` до ``_jog_tx_lock``: отказ / ``"hold"`` (продление: ``last_hold``) / None (дальше)."""
        with self._lock:
            if self._stopping:
                return {"status": "error", "message": TEXT_STOPPING}
            if self._disconnect_requests:
                return dict(_DISCONNECTING)  # и продление «hold»: поводок активного jog истекает (О10)
            park = self._park_refusal_locked()  # T5.3e: ранний отказ; гарантию даёт jog_hold_admit
            if park is not None:
                return park
            if self._program_active:
                return dict(_BUSY_PROGRAM)
            if self._job_active:
                return dict(_BUSY_JOB)
            if self._holding_locked():
                self._last_hold = self._clock()
                return "hold"
            if self._syncing:
                return {"status": "error", "message": TEXT_SYNCING}
            return None

    def jog_hold_admit(self) -> tuple[dict | str | None, _JogRun | None]:
        """``jog_hold`` под ``_jog_tx_lock``: те же проверки; допуск — ``jog_starting`` и прежний jog."""
        with self._lock:
            if self._stopping:
                return {"status": "error", "message": TEXT_STOPPING}, None
            if self._disconnect_requests:
                return dict(_DISCONNECTING), None
            park = self._park_refusal_locked()  # T5.3e: park_begin мог прийти после jog_hold_check
            if park is not None:
                return park, None
            if self._program_active:
                return dict(_BUSY_PROGRAM), None
            if self._job_active:
                return dict(_BUSY_JOB), None
            if self._holding_locked():
                self._last_hold = self._clock()
                return "hold", None
            if self._syncing:
                return {"status": "error", "message": TEXT_SYNCING}, None
            prev = self._jog
            # Д4: от проверки программы до записи jog start_program видит переход как jog (_BUSY_JOG)
            self._jog_starting = True
            return None, prev

    def jog_started(self, run: _JogRun) -> bool:
        """JOG_CONT подтверждён: jog, ``last_hold``, новое поколение защёлки (H-A). -> останов уже идёт (H-B).

        T5.3e: True и при ``_parking`` — park пришёл, пока JOG_CONT был в полёте (держащегося jog ещё не было,
        пометок release нет): ``jog.py`` ведёт его путём H-B (свой SOFT, поводок не запускается).
        """
        with self._lock:
            self._jog = run
            self._last_hold = self._clock()
            # H-A: запись движения — новое поколение защёлки ПОСЛЕ неё (стоп prev выше её не покрывает)
            self._latch_reset_locked()
            stopping = self._stopping or self._parking
            return stopping

    def jog_aborted_by_stop(self, run: _JogRun) -> None:
        """H-B: стоп процесса лёг, пока JOG_CONT был в полёте, — поводок не запускается."""
        with self._lock:
            run.released = True
            run.stop_requested = True
            run.active = False

    def jog_spawn_failed(self, run: _JogRun, prev: _JogRun | None) -> None:
        with self._lock:
            run.active = False
            self._jog = prev

    def jog_start_done(self) -> None:
        with self._lock:
            self._jog_starting = False

    def jog_release_begin(self) -> _JogRun | None:
        """``jog_release``: свой держащийся jog -> пометки и ``jog_stopping``; нет -> None."""
        with self._lock:
            run = self._jog
            if run is None or not run.active or run.stop_requested:
                return None
            run.released = True
            run.stop_requested = True
            run.wake.set()
            # T3.7 (ревью р.1): поток поводка выходит (active = False) раньше записи стопа — до её возврата тик
            # не берёт задание, иначе SOFT этого jog оборвал бы CVT_JOB (E_ABORTED)
            self._jog_stopping = True
            return run

    def jog_release_done(self) -> None:
        with self._lock:
            self._jog_stopping = False

    def lease_check(self, run: _JogRun, ev: threading.Event) -> tuple[str, str | None, bool | None]:
        """Шаг поводка: ``("released", None, None)`` / ``("stop", причина, после начала остановки)`` /
        ``("lease", None, None)``. Окно истекло или область закрывается -> ``stop_requested``."""
        with self._lock:
            if run.released:
                return "released", None, None  # стоп шлёт release
            stop = ev.is_set() or self._clock() - self._last_hold > _HOLD_WINDOW_S
            if stop:
                run.stop_requested = True
                # причина для лога (D-L1): приоритет ``ev`` — порядок прежнего ``or``
                reason = "область закрывается" if ev.is_set() else "окно удержания истекло"
                late = self._stopping
                return "stop", reason, late
            return "lease", None, None

    def lease_exit(self, run: _JogRun) -> None:
        with self._lock:
            run.active = False

    # --- программы ---

    def admit_launch(
        self, connected: Callable[[], bool], *, kind: str = "program", park_seq: int | None = None
    ) -> dict | None:
        """Захват исполнителя: отказ или None (``program_active``, ``program_kind``, сброс защёлки).

        T5.3e: ``kind == "park"`` (ход домой) допускается только своему живому park: ``_parking``, тот же
        ``park_seq``, нет отмены стопом оператора, не выключение; иначе — ``_PARKING``. Прочим видам park отказывает.
        """
        with self._lock:
            if self._stopping:
                return {"status": "error", "message": TEXT_STOPPING}
            if self._disconnect_requests:
                return dict(_DISCONNECTING)  # C-29 (В5): программа, возврат, смена инструмента
            if kind == "park":
                own = self._parking and self._park_seq == park_seq and self._park_cancel is None
                if self.operation_hold:
                    return {"status": "error", "message": self.operation_hold}
                if not own or self._shutdown:
                    return dict(_PARKING)
                if self._parked:
                    return dict(_PARKED)  # R2-S1 (Д6): под защёлкой ход домой не запускается — park кончится failed
            else:
                park = self._park_refusal_locked()
                if park is not None:
                    return park
            if self._program_active:
                return dict(_BUSY_PROGRAM)
            if self._job_active:
                return dict(_BUSY_JOB)
            run = self._jog
            if self._jog_starting or self._jog_stopping or (run is not None and run.active):
                return dict(_BUSY_JOG)  # окно T3.7: поводок вышел, стоп jog_release ещё не вернулся
            if self._syncing:
                return {"status": "error", "message": TEXT_SYNCING}
            if not connected():
                return dict(_NOT_CONNECTED)
            self._program_active = True
            self._program_kind = kind
            self._latch_reset_locked()
            return None

    def launch_failed(self) -> None:
        with self._lock:
            self._program_active = False

    def program_started(self, handle: IHandle) -> None:
        with self._lock:
            self._prog_handle = handle

    def stop_resend_level(self, already_resent: bool, kind: str = "program") -> int:
        """Микроокно К1: уровень повтора стопа в ``on_progress`` (0 — повтора нет).

        T5.3e: SOFT ``_op_park`` мог лечь до g0 прогона программы пользователя — тот же один повтор SOFT.
        """
        with self._lock:
            if self._stopping:
                return self._stop_level if not already_resent else 0
            if kind == "program" and self._parking and not already_resent:
                return STOP_LEVEL["SOFT"]
            return 0

    def is_stopping(self) -> bool:
        with self._lock:
            return self._stopping

    def program_finished(self, kind: str, done: bool, outcome: str | None = None) -> None:
        """Исполнитель вышел: снять ``program_active``; возврат — счётчик исхода; ход домой — исход для park."""
        with self._lock:
            self._program_active = False
            self._program_kind = None
            if kind == "park":
                self._park_home_outcome = outcome  # "done" | "aborted" | "failed" | "link" — в той же секции (T5.3e)
            if kind == "return":
                if done:
                    self._returns_done += 1
                else:
                    self._returns_failed += 1

    # --- операции движения и параметров ---

    def motion_refusal(self, syncing: bool = False) -> dict | None:
        """Отказ занятости: останов, программа, задание, jog (и синхронизация при ``syncing``)."""
        with self._lock:
            return self._motion_refusal_locked(syncing)

    def _motion_refusal_locked(self, syncing: bool) -> dict | None:
        if self._stopping:
            return {"status": "error", "message": TEXT_STOPPING}
        if self._parking:
            return dict(_PARKING)  # T5.3e: после park (_parked) servo и DO разрешены — «серво ON» снимает запрет
        if self._program_active:
            return dict(_BUSY_PROGRAM)
        if self._job_active:
            return dict(_BUSY_JOB)
        run = self._jog
        if self._jog_starting or self._jog_stopping or (run is not None and run.active):
            return dict(_BUSY_JOG)
        if syncing and self._syncing:
            return {"status": "error", "message": TEXT_SYNCING}
        return None

    def program_abort_begin(self) -> bool:
        """Отзыв захваченного возврата предшествует SOFT, даже до входа в run_chunks."""
        with self._lock:
            if self._program_active and self._program_kind == "return":
                self._close_locked("program.abort")
            return self._program_active

    def param_refusal(self) -> str | None:
        """``param_set`` / ``param_apply`` после ``_param_lock``: текст отказа (останов, синхронизация) или None."""
        with self._lock:
            stopping, parking, syncing = self._stopping, self._parking, self._syncing
        if stopping:
            return TEXT_STOPPING
        if parking:
            return TEXT_PARKING  # T5.3e: P_HOME_* не меняется посреди park
        if syncing:
            return TEXT_SYNCING
        return None

    # --- основная остановка (T5.3e, park): переходы ParkMachine и команды park ---

    def _park_refusal_locked(self) -> dict | None:
        """Отказ движения во время park (``_PARKING``) и после него до «серво ON» (``_PARKED``)."""
        if self._parking:
            return dict(_PARKING)
        if self._parked:
            return dict(_PARKED)
        return None

    def park_begin(self) -> ParkBegin:
        """``robot_park``: допуск одной секцией. Отказы: останов, «Отключить», park идёт, синхронизация.

        Допуск: ``_parking``, новый ``seq``, отмена и исход хода домой сняты (``_parked`` не трогается). Держащийся
        jog получает пометки release в той же секции (как ``jog_release_begin``) и уходит вызывающему для стопа;
        ``prog_soft`` — идёт программа пользователя (В-1: ей SOFT; возврат и смена инструмента доезжают сами).
        """
        with self._lock:
            if self._shutdown or self._stopping:
                return ParkBegin({"status": "error", "message": TEXT_STOPPING})
            if self._disconnect_requests:
                return ParkBegin(dict(_DISCONNECTING))
            if self._parking:
                return ParkBegin(dict(_PARKING))
            if self._syncing:
                return ParkBegin({"status": "error", "message": TEXT_SYNCING})
            if self._park_failed and self.operation_hold:
                return ParkBegin({"status": "error", "message": self.operation_hold, "code": "operation.unresolved"})
            self._parking = True
            self._park_seq += 1
            self._park_cancel = None
            self._park_home_outcome = None
            run: _JogRun | None = None
            if self._holding_locked():
                run = self._jog
                assert run is not None
                run.released = True  # поток поводка выходит по "released": стоп пишет park (lease_check)
                run.stop_requested = True
                run.wake.set()
                self._jog_stopping = True  # до возврата стопа тик не берёт задание (как jog_release_begin)
            prog_soft = self._program_active and self._program_kind == "program"
            return ParkBegin(None, self._park_seq, run, prog_soft)

    def park_end(self, seq: int, ok: bool, keep: bool = False) -> tuple[bool, int, int]:
        """Терминал park сравнением по ``seq``: не свой / уже закрыт -> ``(False, 0, 0)``.

        Свой: ``_parking`` снят, при ``ok`` — ``_parked`` и ``_parked_keep`` (2.15c: park оставил серво; при
        ``failed`` оба не трогаются); очереди заданий и возвратов сняты (В-5) -> ``(True, заданий, возвратов)``.
        R215 Д2 — строгая защёлка не ослабевает: ``_parked_keep = keep and (not _parked or _parked_keep)``. Park поверх
        защёлки подключения или «ВЫКЛ» оператора (``_parked`` и не ``_parked_keep``) оставляет её строгой — START её
        не снимает, снимает только «серво ВКЛ». Без защёлки или поверх мягкой — вид ``keep``, как раньше.
        ``_parked_keep`` пишется раньше ``_parked``: читатель без замка, увидевший новую защёлку, видит и её вид.
        """
        with self._lock:
            if not self._parking or self._park_seq != seq:
                return False, 0, 0
            self._park_failed = not ok
            self._parking = False
            if ok:
                if self._operations is not None and self._operations.current:
                    self._operations.ledger.recovery_pending = False
                # R215 Д2: условие читает старое ``_parked`` — присваивание ДО ``_parked = True``.
                self._parked_keep = keep and (not self._parked or self._parked_keep)
                self._parked = True
            jobs, returns = len(self._job_queue), len(self._return_queue)
            self._close_locked("device.park")
            self._job_queue.clear()
            self._return_queue.clear()
            return True, jobs, returns

    def park_cancel(self, reason: str) -> None:
        """Стоп оператора во время park: запомнить первую причину; терминал ставит тик (``ParkMachine``)."""
        with self._lock:
            if self._parking and self._park_cancel is None:
                self._park_cancel = reason

    @property
    def operation_hold(self) -> str | None:
        """Закрытие допуска после неизвестного итога запрещает ход домой до сверки."""
        if self._operations is not None and self._operations.unresolved_reason:
            return f"до возврата домой нужна сверка ({self._operations.unresolved_reason})"
        return None

    @property
    def park_failed(self) -> bool:
        """Последний завершённый park не подтвердил возврат. Чтение одного поля без замка."""
        return self._park_failed

    def park_view(self) -> ParkView:
        """Срез полей park и занятости одной секцией (для ``ParkMachine``, ``_run_on_connect``)."""
        with self._lock:
            run = self._jog
            return ParkView(
                parking=self._parking,
                parked=self._parked,
                seq=self._park_seq,
                # При общей остановке сохранить release и SOFT, запретить автоматический ход домой.
                cancel=self._park_cancel or (self.operation_hold if self._parking else None),
                shutdown=self._shutdown,
                disconnecting=self._disconnect_requests > 0,
                job_active=self._job_active,
                program_active=self._program_active,
                program_kind=self._program_kind,
                jog_busy=self._jog_starting or self._jog_stopping or (run is not None and run.active),
                home_outcome=self._park_home_outcome,
            )

    # --- защёлка движения и отложенное «серво ВЫКЛ» (R2-S1) ---

    def _latch_motion_locked(self) -> tuple[int, int]:
        """Защёлка и снятие очередей. -> (снято заданий, снято возвратов).

        2.15c: защёлка подключения и «ВЫКЛ» оператора START не снимает — ``_parked_keep = False`` (раньше ``_parked``).
        """
        self._parked_keep = False
        self._parked = True
        jobs, returns = len(self._job_queue), len(self._return_queue)
        self._close_locked("motion.latched")
        self._job_queue.clear()
        self._return_queue.clear()
        return jobs, returns

    def conn_generation(self) -> int:
        """Номер последнего успешного нового подключения."""
        with self._lock:
            return self._conn_generation

    def servo_off_admit(self, connected: Callable[[], bool]) -> tuple[dict | None, int, int]:
        """«Серво ВЫКЛ» оператора ДО записи: занятость, связь и защёлка одной секцией (тик не берёт задание между).

        -> (отказ или None, снято заданий, снято возвратов). При отказе защёлка и очереди не трогаются.
        """
        with self._lock:
            refusal = self._motion_refusal_locked(False)
            if refusal is None and not connected():
                refusal = dict(_NOT_CONNECTED)
            if refusal is not None:
                return refusal, 0, 0
            return (None, *self._latch_motion_locked())

    def servo_off_pending(self) -> int | None:
        """Поколение подключения, чьё «серво ВЫКЛ» отложено; None — отложенного нет."""
        with self._lock:
            return self._conn_generation if self._servo_off_pending else None

    def servo_off_done(self, generation: int) -> None:
        """Отложенное выполнено (или серво уже выключено). Ответ прошлого поколения новую отметку не снимает."""
        with self._lock:
            if generation == self._conn_generation:
                self._servo_off_pending = False

    def servo_on_done(self, generation: int | None = None) -> bool:
        """``robot_servo {on: true}`` записан: защёлка (В-4, R2-S1) и отложенное «ВЫКЛ» сняты.

        ``generation`` — поколение, взятое до команды: после нового подключения команда не снимает ничего (False).

        2.15a: серво ``True`` и новая метка — ДО снятия защёлки (несущий порядок для ``servo_view``, который читает
        серво первым): в момент ``_parked = False`` серво уже ``True``, читатель без замка между записями видит
        ``"locked"``, а не ``"off"`` с последующим ложным ``"ready"``. 2.15c: ``_parked_keep`` снимается ПОСЛЕ
        ``_parked`` (как в ``release_park_keep``).
        """
        with self._lock:
            if generation is not None and generation != self._conn_generation:
                return False
            self._servo_tlm = True
            self._servo_mark += 1
            self._parked = False
            self._parked_keep = False
            self._servo_off_pending = False
            return True

    def release_park_keep(self) -> bool:
        """START (2.15c, ``on_run_start``): снять защёлку park, оставившего серво. Одна секция, без ввода-вывода.

        Pre: нет (зовут из ``resume`` хаба под замком сверки оркестратора).
        Post: ``_ready and _parked and _parked_keep and _servo_tlm is True`` -> оба флага ``False``, ``True``; иначе
        ничего не меняется, ``False`` (связи нет, защёлка подключения или «ВЫКЛ» оператора, серво не 1 по последнему
        TLM, защёлки нет). C19 (ревью ветки): без ``_ready`` TLM — старый, с прошлой связи; START без связи не снимает.
        ``_parked`` снимается раньше ``_parked_keep``: читатель без замка между записями видит ``"ready"``.
        """
        with self._lock:
            if not (self._ready and self._parked and self._parked_keep and self._servo_tlm is True):
                return False
            self._parked = False
            self._parked_keep = False
            return True

    # --- состояние серво (2.15a): последний TLM и своя запись с ACK ---

    def servo_mark(self) -> int:
        """Метка записи серво; тик берёт её ДО чтения TLM и отдаёт в ``servo_tlm_put``."""
        with self._lock:
            return self._servo_mark

    def servo_tlm_put(self, mark: int, on: bool) -> None:
        """TLM_SERVO из тика. Метка сменилась (своя запись или новое подключение после чтения) — значение не пишется."""
        with self._lock:
            if mark == self._servo_mark:
                self._servo_tlm = on

    def servo_off_written(self) -> None:
        """SERVO 0 записан с ACK: серво выключено сразу, без тика. Упавшая запись этот переход не зовёт."""
        with self._lock:
            self._servo_tlm = False
            self._servo_mark += 1

    def servo_view(self) -> str:
        """``"locked"`` | ``"off"`` | ``"ready"`` — БЕЗ замка (зовёт поток снимка готовности, замки там запрещены).

        Два атрибута читаются по одному (каждое чтение атомарно под GIL): СНАЧАЛА серво, ПОТОМ защёлка (ревью 2.15a,
        П1). ``_parked`` переходит True -> False только в ``servo_on_done``, и та же секция раньше пишет
        ``_servo_tlm = True``: прочитанное ``_parked = False`` после прочитанного ``_servo_tlm = True`` означает, что
        пара «серво 1, защёлки нет» была в какой-то момент между чтениями — любой ``"ready"`` соответствует реальному
        моменту. Обратный порядок чтения дал бы ложное ``"ready"`` («ВЫКЛ» оператора и такт между чтениями).
        ``connect_finish`` сбрасывает серво раньше готовности. Разрыв на одном снимке — только между ``"locked"`` и
        ``"off"``.

        2.15c: защёлка park, оставившего серво (``_parked_keep``), — ``"ready"`` при серво 1. ``_parked_keep`` читается
        ПОСЛЕ ``_parked``: ``park_end`` пишет его раньше ``_parked``, увиденная новая защёлка несёт свой вид. Снятие
        (``release_park_keep``, ``servo_on_done``) пишет ``_parked = False`` раньше ``_parked_keep = False``: пара
        «защёлка старая, вид новый» дала бы ложное ``"locked"`` на START — перед ``"locked"`` защёлка читается ещё раз;
        снята — ``"ready"`` (в момент снятия серво было 1: оба снимающих перехода это держат).
        """
        servo = self._servo_tlm
        parked = self._parked
        keep = self._parked_keep
        if servo is not True:
            return "off"
        if not parked or keep:
            return "ready"
        return "locked" if self._parked else "ready"

    def park_keep_view(self) -> bool:
        """Мягкая защёлка park стоит: ``_parked and _parked_keep`` — БЕЗ замка (R215 Д6, поток снимка готовности).

        Порядок чтения несущий: СНАЧАЛА ``_parked``, ПОТОМ ``_parked_keep``. ``park_end`` пишет ``_parked_keep``
        раньше ``_parked``: увиденная новая защёлка несёт свой вид. Снятие (``release_park_keep``,
        ``servo_on_done``) пишет ``_parked = False`` раньше ``_parked_keep = False``; ``_latch_motion_locked`` пишет
        ``_parked_keep = False`` раньше ``_parked = True``. Обратный порядок чтения отдал бы старый вид при новой
        защёлке: «ВЫКЛ» оператора между чтениями — ``True`` («START снимет»), хотя защёлка уже строгая (C11). Снятие
        между чтениями даёт ``False`` при любом порядке (тесты рисков (5) в ``test_park_keep_servo_hazards.py``).
        """
        parked = self._parked
        return parked and self._parked_keep
