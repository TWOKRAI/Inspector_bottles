"""RobotIoPlugin v2 — тонкий job-форвардер в процесс devices.

Соединением с роботом владеет DeviceHubPlugin (always-on процесс devices).
Этот плагин:
1. Извлекает job-координаты из item[job_source] в process() (НЕ блокирующий).
2. Кладёт координаты в локальную forward-deque (maxlen из конфига).
3. Worker ``job_forwarder`` (LOOP) забирает из deque и шлёт
   ``robot_enqueue_job`` в hub через DeviceHubClient (IPC request). На ``executor_busy`` (очередь hub занята)
   воркер держит задание в руках и повторяет его с паузой, не больше ``hub_busy_retry_limit`` раз подряд.
4. Пауза прогона (``run_event.clear()`` -> ``pause(ctx)``) сбрасывает очередь и останавливает повтор: ждавшие задания
   несут устаревшие координаты ленты и после паузы роботу не уходят (учёт громкий, причина «пауза прогона»).

Команды плагина УДАЛЕНЫ — GUI теперь ходит напрямую в процесс devices.

Refs: plans/device-hub.md Фаза 3, Р10
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Any

from multiprocess_framework.modules.error_module.interfaces import ResourceUnavailable
from multiprocess_framework.modules.process_module.plugins import (
    ExecutionMode,
    PluginContext,
    Port,
    ProcessModulePlugin,
    ThreadConfig,
    register_plugin,
)

from Plugins.hub.device_hub.client import DeviceHubClient
from Services.device_hub.operation_gate import OperationGate, ordered_key_number

from .registers import RobotIoRegisters
from .transfer import TransferWindow

# Интервал поллинга deque в job_forwarder, сек.
_FORWARDER_POLL_S = 0.02
# Пауза перед повтором задания, на которое hub ответил executor_busy, сек.
_BUSY_RETRY_PAUSE_S = 0.2
# Таймаут IPC-запроса к hub, сек.
_HUB_REQUEST_TIMEOUT = 1.0
# Общий бюджет чтения владельца и исполнителя за один такт отправителя.
_TRANSFER_PERIOD_S = 0.12
_TRANSFER_READ_S = 0.06
# До истечения подтверждения оставить полный такт чтения и 40 мс на задержку планировщика.
_TRANSFER_RESERVE_S = _TRANSFER_PERIOD_S + 0.04
# Сколько подписей отменённых при останове заданий называется поимённо.
_CANCELLED_NAMED = 5
# Причина потери задания при паузе прогона: дословно в last_dropped_job и в тексте записи health.
_PAUSE_REASON = "пауза прогона"


@register_plugin(
    "robot_io",
    category="io",
    description="Тонкий job-форвардер: координаты из pipeline -> devices (robot_enqueue_job)",
)
class RobotIoPlugin(ProcessModulePlugin):
    """Тонкий job-форвардер: pipeline -> devices через DeviceHubClient."""

    name = "robot_io"
    category = "io"
    thread_safe = False

    # Манифест (Ф4 Task 4.4, пилот): job_forwarder — воркер, создаваемый в
    # start() через ctx.worker_manager.create_worker(...) — без него плагин
    # принимает job в deque, но никогда их не форвардит (тихий deadlock).
    VERSION = "2.0.0"  # v2 — тонкий форвардер (см. модульный docstring)
    REQUIRES: tuple[str, ...] = ("manager:worker_manager",)

    inputs = [
        Port(name="return_intent", dtype="dict", optional=True, description="Фронт возврата с исходными позами"),
        Port(name="robot_job", dtype="dict", optional=True, description="Задание {x_mm, y_mm} в forward-deque"),
        Port(
            name="robot_return_jobs",
            dtype="list[dict]",
            optional=True,
            description="Список поз возврата {x_mm,y_mm,z_mm} → robot_return_job",
        ),
    ]
    outputs = []  # side-effect к железу, кадры pass-through

    # Команды УДАЛЕНЫ — GUI ходит в процесс devices напрямую
    commands: dict[str, str] = {}
    register_class = RobotIoRegisters

    @classmethod
    def config_class(cls) -> type | None:
        """Явный config_class -> register_schema() резолвит register_bindings."""
        from .config import RobotIoPluginConfig

        return RobotIoPluginConfig

    # ------------------------------------------------------------------ #
    # LIFECYCLE
    # ------------------------------------------------------------------ #

    def configure(self, ctx: PluginContext) -> None:
        """IDLE -> READY: создать register, инициализировать состояние."""
        self._ctx = ctx
        self._reg: RobotIoRegisters = self._init_register(ctx)
        self._deque: deque[dict[str, Any]] = deque(maxlen=self._reg.forward_deque_maxlen)
        self._deque_lock = threading.Lock()
        # Очерёдность писателей. Ни merge, ни ожидание предыдущего писателя не держат замки.
        self._publish_lock = threading.Lock()
        self._publish_idle = threading.Event()
        self._publish_idle.set()
        self._publisher = None
        self._publish_again = False
        # Под _deque_lock: приём закрыт (shutdown) и подпись задания, взятого форвардером и ещё не учтённого.
        self._closed = False
        self._stop_pending: list[dict] = []
        self._stop_in_flight: str | None = None
        # Под _deque_lock: пауза прогона (приём закрыт до resume) и её эпоха. Эпоха растёт на каждый переход в паузу
        # и не откатывается: pause -> resume внутри одного запроса к хабу снимает флаг, но не эпоху.
        self._paused = False
        self._pause_epoch = 0
        self._gate = OperationGate()
        self._route = ctx.config.get("operation_route", {})
        self._owner_path = self._route.get("owner", f"processes.{ctx.process_name}.state.word_layout.owner")
        self._transfer = TransferWindow(self._reg.device_id, self._gate)
        self._return_intent = None
        self._return_high = 0
        self._transfer_wake = threading.Event()
        self._in_flight: str | None = None
        self._client: DeviceHubClient | None = None
        # Флаг once-per-transition: True = последний запрос был ошибкой
        self._last_was_error = False
        # Отдельный once-флаг для предупреждения «job без pick» (не мешать hub-ошибкам).
        self._warned_no_pick = False
        # Once-флаг для сбоя публикации state: строка раз на переход «публикуется -> сбой».
        self._publish_failed = False
        ctx.log_info(f"RobotIoPlugin v2: configured (device_id={self._reg.device_id})")

    def _make_client(self, ctx: PluginContext) -> DeviceHubClient:
        return DeviceHubClient(ctx, target_process=self._reg.target_process, origin="line")

    def start(self, ctx: PluginContext) -> None:
        """READY -> RUNNING: создать DeviceHubClient, запустить job_forwarder."""
        self._client = self._make_client(ctx)
        with self._deque_lock:
            self._closed = False
        cfg = ThreadConfig(execution_mode=ExecutionMode.LOOP)
        ctx.worker_manager.create_worker("job_forwarder", self._forwarder_loop, cfg, auto_start=True)
        if self._route:
            ctx.worker_manager.create_worker(
                "transfer_results",
                self._transfer_loop,
                ThreadConfig(execution_mode=ExecutionMode.LOOP),
                auto_start=True,
            )
        ctx.log_info("RobotIoPlugin v2: started (job_forwarder запущен)")

    def request_stop(self, ctx: PluginContext) -> None:
        """Закрыть вход до остановки воркеров. Публикация остаётся у одного писателя."""
        with self._deque_lock:
            if self._closed:
                return
            self._closed = True
            self._return_intent = None
            self._transfer.interrupt_migration()
            self._gate.close()
            self._stop_pending = list(self._deque)
            for job in self._stop_pending:
                self._transfer.finish(job, "cancelled", "transfer.shutdown")
            for job in list(self._transfer.active.values()):
                self._transfer.finish(job, "unknown", "transfer.in_flight")
            self._transfer_wake.set()
            self._deque.clear()
            self._reg.jobs_dropped += len(self._stop_pending)
            self._reg.queue_len = 0
            self._stop_in_flight, self._in_flight = self._in_flight, None

    def shutdown(self, ctx: PluginContext) -> None:
        """Отчёт вне замка и ровно один раз, включая повторное закрытие."""
        self.request_stop(ctx)
        with self._deque_lock:
            pending, self._stop_pending = self._stop_pending, []
            in_flight, self._stop_in_flight = self._stop_in_flight, None
        self._client = None
        if pending:
            self._report_cancelled(pending)
        if in_flight is not None:
            unknown = f"RobotIoPlugin: останов во время отправки задания ({in_flight}): исход неизвестен"
            self._ctx.health.report_error(
                ResourceUnavailable(unknown),
                context="robot_io.forward.in_flight_at_stop",
                throttle=0.0,
            )
        ctx.log_info(
            f"RobotIoPlugin v2: shutdown "
            f"(forwarded={self._reg.jobs_forwarded}, dropped={self._reg.jobs_dropped}, "
            f"remaining_in_deque={len(pending)})"
        )

    def pause(self, ctx: PluginContext) -> None:
        """Пауза прогона: сбросить очередь, закрыть приём до ``resume`` и остановить повтор.

        Зовётся на любое снятие ``run_event`` (шаг «Стоп», fault, потеря готовности, apply рецепта). Ждавшие задания
        несут устаревшие координаты ленты, поэтому после паузы роботу не уходит ни одно из них. Учитывается только
        очередь, снятая из ``_deque``: задание в руках форвардера учтёт сам форвардер (эпоха), отправленное в хаб —
        по ответу.
        Быстрый: не ждёт форвардера и не зовёт хаб. Повторный вызов при стоящем флаге ничего не учитывает второй раз.
        После взвода флага наружу не бросает: сбой учёта идёт в ``ctx.log_error`` (иначе ``_paused`` залип бы навсегда).
        """
        super().pause(ctx)
        with self._deque_lock:
            pending = list(self._deque)
            self._deque.clear()
            if not self._paused:
                self._pause_epoch += 1
            self._paused = True
            self._return_intent = None
            self._transfer.interrupt_migration()
            self._gate.close()
            for job in pending:
                self._transfer.finish(job, "cancelled", "transfer.paused")
            self._transfer_wake.set()
            self._reg.jobs_dropped += len(pending)
            self._reg.queue_len = 0
        # Отчёты и state — вне _deque_lock.
        try:
            if pending:
                self._report_cancelled(
                    pending,
                    head=f"{_PAUSE_REASON}, сброшено заданий",
                    reason=_PAUSE_REASON,
                    context="robot_io.forward.paused",
                )
        except Exception as exc:  # noqa: BLE001 - pause не должен бросать после взвода флага
            ctx.log_error(f"RobotIoPlugin: сбой учёта заданий при паузе прогона: {type(exc).__name__}: {exc}")

    def resume(self, ctx: PluginContext) -> None:
        """Снять паузу: новые задания принимаются снова. Сброшенное не возвращается, эпоха не откатывается."""
        super().resume(ctx)
        with self._deque_lock:
            self._paused = False
            self._transfer_wake.set()

    def begin_migration(self, request: dict) -> bool:
        """Локальный вызов стенда. Уже взятые задания и их сроки остаются у форвардера."""
        with self._deque_lock:
            if self._closed or self._paused or self._route.get("subject") != self._reg.device_id:
                return False
            started = self._transfer.begin_migration(request, time.time())
            if started:
                # Для отправленного запроса DONE мог опередить ответ хаба. Здесь только очередь.
                for job in self._deque:
                    if job.get("run_token") == self._gate.token and not self._check_reservation(job):
                        return False
        if started:
            self._transfer_wake.set()
        return started

    def _check_reservation(self, job: dict) -> bool:
        """Под _deque_lock для уже принятого задания текущего запуска, в том числе перед повтором."""
        if self._transfer.permits(job):
            return True
        # Номер уже учтён отправителем. Продолжение с этим счётчиком может отсечь настоящий резерв.
        self._transfer.interrupt_migration()
        self._transfer_wake.set()
        return False

    def _advance_migration(self, change_id: str, phase: str) -> bool:
        with self._deque_lock:
            if self._closed or self._paused:
                return False
            busy = bool(self._deque) or self._in_flight is not None
            changed = self._transfer.advance_migration(change_id, phase, time.time(), busy=busy)
        if changed:
            self._transfer_wake.set()
        return changed

    def pause_migration(self, change_id: str) -> bool:
        return self._advance_migration(change_id, "paused")

    def resume_migration(self, change_id: str) -> bool:
        return self._advance_migration(change_id, "rearming")

    def commit_migration(self, change_id: str) -> bool:
        return self._advance_migration(change_id, "committed")

    def _report_cancelled(
        self,
        pending: list[dict],
        *,
        head: str = "отменено при останове заданий",
        reason: str = "отменено при останове",
        context: str = "robot_io.forward.cancelled",
    ) -> None:
        """Одна запись на всю отменённую очередь (старейшее первым) и одна публикация state.

        Дефолты — тексты останова (закреплены тестами); пауза прогона подставляет свои.
        """
        labels = [self._job_label(job) for job in pending]
        text = f"RobotIoPlugin: {head}: {len(labels)}: {'; '.join(labels[:_CANCELLED_NAMED])}"
        if len(labels) > _CANCELLED_NAMED:
            text += f" и ещё {len(labels) - _CANCELLED_NAMED}"
        self._note_job_dropped(labels[-1], reason)
        self._ctx.health.report_error(ResourceUnavailable(text), context=context, throttle=0.0)
        self._publish_state()

    # ------------------------------------------------------------------ #
    # PROCESS — приём заданий из pipeline (pass-through, НЕ блокируется)
    # ------------------------------------------------------------------ #

    def process(self, items: list[dict]) -> list[dict]:
        """Извлечь job из item[job_source] -> forward-deque; кадр — дальше.

        Два формата job:
          - полный (word_layout + калибровка): ``pick_x_mm/pick_y_mm`` (забор с ленты),
            опц. ``e_capture`` (энкодер кадра), ``place_x_mm/place_y_mm/place_z_mm/place_rz_deg``
            (укладка + доворот). Без pick — НЕ шлём (робот не поедет брать в неверную точку);
          - legacy: ``x_mm/y_mm`` (забор), без позы укладки.
        """
        for item in items:
            # Укладка: одна поза pick+place.
            job = item.get(self._reg.job_source)
            if isinstance(job, dict):
                job_data = self._build_job_data(job)
                if job_data is not None:
                    # Подпись для оператора при отказе; форвардер вынимает её до запроса к хабу.
                    char, slot = job.get("char"), job.get("slot")
                    if char is not None and slot is not None:
                        job_data["_label"] = f"буква '{char}', ячейка {slot}"
                    self._enqueue(job_data)
                elif "job_id" in job or "run_token" in job:
                    self._invalid_pose(job)
            if "return_intent" in item:
                with self._deque_lock:
                    self._accept_intent(item["return_intent"])
            ret_jobs = item.get(self._reg.return_jobs_source)
            if isinstance(ret_jobs, list) and ret_jobs:
                batch = [self._build_return_data(rj) for rj in ret_jobs]
                if None in batch:
                    for job in ret_jobs:
                        if isinstance(job, dict) and ("job_id" in job or "run_token" in job):
                            self._invalid_pose(job, returning=True)
                elif len(batch) == 1 and "job_id" not in batch[0]:
                    self._enqueue(batch[0])
                else:
                    with self._deque_lock:
                        rejected = self._enqueue_returns(batch)
                    self._report_batch(rejected)
        return items

    def _report_batch(self, rejected):
        for job in rejected or ():
            self._report_dropped(job, "партия возврата отклонена", "robot_io.forward.batch")

    def _enqueue_returns(self, jobs):
        """Под _deque_lock. До изменения очереди проверяем все ключи и вместимость."""
        admitted = []
        slots = [j["slot"] for j in jobs if "slot" in j]
        keyed = any("job_id" in j for j in jobs)
        for job in jobs:
            if self._transfer.begin(job, returning=True):
                admitted.append(job)
        if (
            self._paused
            or self._closed
            or (keyed and len(set(slots)) != len(jobs))
            or len(admitted) != len(jobs)
            or len(self._deque) + len(jobs) > self._deque.maxlen
        ):
            for job in admitted:
                self._transfer.finish(job, "dropped", "transfer.batch_rejected")
            self._reg.jobs_dropped += len(jobs)
            return jobs
        self._deque.extend(jobs)
        self._reg.queue_len = len(self._deque)

    def _accept_intent(self, intent):
        gate = self._gate
        now = time.time()
        if (
            self._closed
            or self._paused
            or not self._transfer.valid(now)
            or not isinstance(intent, dict)
            or type(intent.get("intent_id")) is not int
            or intent["intent_id"] <= self._return_high
            or type(intent.get("generation")) is not int
            or intent["generation"] <= 0
            or type(intent.get("until")) not in (int, float)
            or not now < intent["until"] < math.inf
            or intent.get("owner") != gate.owner
            or intent.get("arm") != gate.arm
            or intent.get("run_token") != gate.token
        ):
            return
        self._return_high = intent["intent_id"]
        candidates = intent.get("candidates")
        if not isinstance(candidates, list) or not 0 < len(candidates) <= 64:
            return
        poses = []
        last_slot, last_number = -1, 0
        for candidate in candidates:
            if not isinstance(candidate, dict):
                return
            pose = dict(candidate)
            old = pose.pop("placement", None)
            number = ordered_key_number(pose.get("job_id"), gate.owner)
            if old != "" and not ordered_key_number(old, gate.owner):
                return
            data = self._build_return_data(dict(pose, run_token=gate.token))
            if not data or not number or number <= last_number or data["slot"] <= last_slot:
                return
            last_slot, last_number = data["slot"], number
            poses.append((old, data))
        self._return_intent = dict(intent, candidates=poses, epoch=self._pause_epoch)

    def _consume_return(self, level, execution, now):
        """Снимок без исходного фронта не является заданием. Замок очереди уже взят."""
        intent, transfer = self._return_intent, self._transfer
        if not intent:
            return
        if self._paused or self._closed or self._pause_epoch != intent["epoch"] or now >= intent["until"]:
            self._return_intent = None
            return
        batch = level.get("return_batch")
        if not isinstance(batch, dict) or not transfer.valid(now) or level.get("ready_for_jobs") is not True:
            return
        if any(
            type(batch.get(k)) is not type(intent[k]) or batch[k] != intent[k]
            for k in ("owner", "arm", "run_token", "generation", "intent_id", "until")
        ):
            return
        if (
            level.get("rev") != self._gate.rev
            or any(level.get(k) != intent[k] for k in ("owner", "arm", "run_token"))
            or execution.get("epoch") != transfer.execution.epoch
            or batch.get("execution_epoch") != transfer.execution.epoch
            or batch.get("transfer_epoch") != transfer.window.epoch
            or batch.get("execution_last") != transfer.execution.last
        ):
            return
        expected = []
        for key, data in intent["candidates"]:
            if key:
                result = transfer.placement_result(key)
                if result is None:
                    return
                if not result:
                    continue
            expected.append(data)
        if batch.get("jobs") != [{k: d[k] for k in ("slot", "char", "job_id")} for d in expected] or any(
            type(j["slot"]) is not int for j in batch["jobs"]
        ):
            return
        self._return_intent = None
        return self._enqueue_returns(expected)

    def _invalid_pose(self, job: dict, *, returning=False) -> None:
        # Ошибка производителя не снимает пометку другого задания, уже ушедшего в хаб.
        with self._deque_lock:
            self._reg.jobs_dropped += 1
            if self._transfer.begin(job, returning=returning):
                self._transfer.finish(job, "dropped", "transfer.invalid")
        self._report_dropped(job, "некорректная поза или ключ", "robot_io.forward.invalid")

    def _enqueue(self, data: dict) -> None:
        """Атомарно вставить задание и взять вытесненное; после останова и на паузе прогона — не класть.

        Голос и state — вне замка.
        """
        evicted = None
        # Проверка _closed/_paused, вставка и счёт — одна секция: иначе задание легло бы в уже отменённую очередь.
        with self._deque_lock:
            closed = self._closed
            paused = self._paused and not closed
            migrating = not self._transfer.permits(data)
            duplicate = not self._transfer.begin(data, returning=data.get("_command") == "robot_return_job")
            if duplicate:
                self._reg.jobs_dropped += 1
            elif closed or paused:
                self._transfer.finish(data, "cancelled", "transfer.shutdown" if closed else "transfer.paused")
                self._reg.jobs_dropped += 1
            else:
                evicted = self._deque[0] if len(self._deque) >= self._deque.maxlen else None
                self._deque.append(data)
                if evicted is not None:
                    self._transfer.finish(evicted, "dropped", "transfer.evicted")
                    self._reg.jobs_dropped += 1
                self._reg.queue_len = len(self._deque)
        if migrating:
            self._report_dropped(data, "нет резерва для передачи во время смены настроек", "robot_io.forward.migration")
        elif duplicate:
            self._report_dropped(data, "повтор активного ключа", "robot_io.forward.duplicate")
        elif closed:
            self._report_dropped(data, "после останова", "robot_io.forward.after_stop")
        elif paused:
            self._report_dropped(data, _PAUSE_REASON, "robot_io.forward.paused_drop")
        elif evicted is not None:
            self._report_dropped(evicted, "вытеснено из очереди", "robot_io.forward.evicted")

    @staticmethod
    def _job_label(job: dict) -> str:
        label = job.get("_label") or job.get("_command") or "robot_enqueue_job"
        key = job.get("job_id")
        if isinstance(key, str) and key.isprintable():
            label += f", job={key[:128]}"
        return label

    def _count_dropped(self, job=None, stage="dropped", reason="transfer.dropped", *, preempted: bool = False) -> None:
        """Учесть потерю взятого форвардером задания и снять пометку «в отправке» одной секцией.

        ``preempted`` — потеря по отказу ``preempted``: ``jobs_preempted`` лишь часть ``jobs_dropped``, второго
        счётчика потерь нет.
        """
        with self._deque_lock:
            if job is not None:
                self._transfer.finish(job, stage, reason)
            self._reg.jobs_dropped += 1
            if preempted:
                self._reg.jobs_preempted += 1
            self._in_flight = None

    def _count_forwarded(self, job) -> None:
        """То же для отправленного: ``shutdown`` видит либо пометку, либо счёт, но не оба и не ни одного."""
        with self._deque_lock:
            self._transfer.finish(job, "queued")
            self._reg.jobs_forwarded += 1
            self._in_flight = None

    def _report_dropped(self, job: dict, reason: str, context: str) -> None:
        """Одна health-запись на потерю; дополнительный ``log_warning`` не нужен."""
        self._report_dropped_as(self._job_label(job), reason, context)

    def _report_dropped_as(self, label: str, reason: str, context: str) -> None:
        """То же по готовой подписи: у взятого форвардером задания ``_command``/``_label`` из ``job`` уже вынуты."""
        self._note_job_dropped(label, reason)
        self._ctx.health.report_error(
            ResourceUnavailable(f"RobotIoPlugin: задание потеряно ({label}): {reason}"),
            context=context,
            throttle=0.0,
            job=label,
        )
        self._publish_state()

    @staticmethod
    def _job_fields(job: dict, *, returning: bool = False) -> dict | None:
        if "job_id" not in job and "run_token" not in job:
            return {}
        required = ("x_mm", "y_mm") if returning else ("pick_x_mm", "pick_y_mm", "place_x_mm", "place_y_mm")
        optional = ("z_mm",) if returning else ("pick_z_mm", "place_z_mm", "place_rz_deg", "raw_angle_deg")
        identity = ("job_id", "run_token", "char", "slot", "track_id")
        allowed = {*identity, *required, *optional}
        if not returning:
            allowed.add("e_capture")
        if job.keys() - allowed or (job.get("track_id") is not None and type(job["track_id"]) not in (int, str)):
            return None
        for key in (*required, *optional):
            if key not in job and key in optional:
                continue
            value = job.get(key)
            if type(value) not in (int, float) or not -1e308 <= value <= 1e308 or not math.isfinite(value):
                return None
        if job.get("e_capture") is not None and type(job["e_capture"]) is not int:
            return None
        if (
            type(job.get("slot")) is not int
            or job["slot"] < 0
            or any(type(job.get(k)) is not str or not job[k].strip() for k in ("job_id", "run_token", "char"))
        ):
            return None
        return {k: job[k] for k in identity if k in job}

    def _build_return_data(self, rj: dict) -> dict | None:
        """Поза возврата {x_mm,y_mm,z_mm} → payload robot_return_job. None при кривых данных."""
        if not isinstance(rj, dict) or "x_mm" not in rj or "y_mm" not in rj:
            return None
        fields = self._job_fields(rj, returning=True)
        if fields is None:
            return None
        return {
            **fields,
            "_command": "robot_return_job",
            "device_id": self._reg.device_id,
            "x_mm": float(rj["x_mm"]),
            "y_mm": float(rj["y_mm"]),
            "z_mm": float(rj.get("z_mm", 0.0)),
        }

    def _build_job_data(self, job: dict) -> dict | None:
        """Собрать payload robot_enqueue_job из job. None → задание не шлём."""
        fields = self._job_fields(job)
        if fields is None:
            return None
        # Полный формат: забор из pick_*; укладка из place_* + доворот.
        if "pick_x_mm" in job and "pick_y_mm" in job:
            data = {
                **fields,
                "device_id": self._reg.device_id,
                "x_mm": float(job["pick_x_mm"]),
                "y_mm": float(job["pick_y_mm"]),
            }
            # Глубина забора (Z присоски на ленте); 0 = дефолт прошивки Z_PICK.
            if "pick_z_mm" in job:
                data["z_mm"] = float(job["pick_z_mm"])
            if job.get("e_capture") is not None:
                data["e_capture"] = int(job["e_capture"])
            if "place_x_mm" in job and "place_y_mm" in job:
                data["place_x"] = float(job["place_x_mm"])
                data["place_y"] = float(job["place_y_mm"])
                data["place_z"] = float(job.get("place_z_mm", 0.0))
                data["place_rz"] = float(job.get("place_rz_deg", 0.0))
            self._warned_no_pick = False
            return data
        # Legacy: только забор x_mm/y_mm (без укладки/доворота).
        if "x_mm" in job and "y_mm" in job:
            self._warned_no_pick = False
            return {
                "device_id": self._reg.device_id,
                "x_mm": float(job["x_mm"]),
                "y_mm": float(job["y_mm"]),
            }
        # Нет координаты забора (нет калибровки) — задание не шлём.
        self._note_missing_pick()
        return None

    def _note_missing_pick(self) -> None:
        """Лог раз на переход: job без pick (обычно нет калибровки → нет pick_xy)."""
        if not self._warned_no_pick:
            self._ctx.log_error(
                "RobotIoPlugin: job без координаты забора (pick) — пропуск "
                "(нет калибровки? pixel_to_robot не дал pick_xy)"
            )
            self._warned_no_pick = True

    # ------------------------------------------------------------------ #
    # FORWARDER (worker) — IPC-мост в процесс devices
    # ------------------------------------------------------------------ #

    def _read_transfer_levels(self, proxy, deadline, epoch):
        """При потере одного ответа дочитать только этот путь до конца текущего такта."""
        execution_path = self._route["execution"]
        level = proxy.get(self._owner_path, None, refresh=True, timeout=_TRANSFER_READ_S)
        execution = proxy.get(execution_path, None, refresh=True, timeout=_TRANSFER_READ_S)
        if (level is None) == (execution is None):
            return level, execution

        # Ожидание следующего такта может пережить исходное разрешение. Повтор
        # только для действующего допуска, без замка очереди на время IPC.
        with self._deque_lock:
            now = time.time()
            if self._closed or self._paused or epoch != self._pause_epoch or not self._transfer.valid(now):
                return level, execution
            # Полученный отзыв обязателен и при потере второго ответа. Не ждать повтора при отзыве.
            self._transfer.observe(level, execution, now, paused=False)
            if not self._transfer.valid(now):
                return level, execution
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return level, execution
        path = self._owner_path if level is None else execution_path
        retry = proxy.get(path, None, refresh=True, timeout=min(remaining, _TRANSFER_READ_S))
        with self._deque_lock:
            if not self._transfer.valid(time.time()):
                return level, execution
        return (retry, execution) if level is None else (level, retry)

    def _transfer_loop(self, stop_event, pause_event):
        """Пульс не зависит от очереди заданий и ожидания ответа устройства."""
        proxy = self._ctx.state_proxy
        failure = None
        try:
            while not stop_event.is_set():
                self._transfer_wake.clear()
                next_tick = time.monotonic() + _TRANSFER_PERIOD_S
                with self._deque_lock:
                    epoch, paused = self._pause_epoch, self._paused
                level, execution = self._read_transfer_levels(proxy, next_tick, epoch)
                rejected = None
                with self._deque_lock:
                    closed = self._closed
                    if not closed:
                        if epoch != self._pause_epoch or paused != self._paused:
                            continue
                        self._transfer.observe(level, execution, time.time(), paused)
                        if level and execution and self._return_intent and self._transfer.valid(time.time()):
                            rejected = self._consume_return(level[0], execution[0], time.time())
                    now = time.time()
                    snapshot = self._transfer.snapshot(now)
                    if (
                        snapshot
                        and paused
                        and not closed
                        and level
                        and not self._gate.blocked
                        and not self._deque
                        and not self._in_flight
                        and not self._transfer.active
                        and not self._return_intent
                        and self._gate.rev == level[0].get("rev")
                        and self._gate.owner == level[0].get("owner")
                        and not self._gate.arm
                        and not self._gate.token
                    ):
                        request = level[0].get("clearance")
                        if level[0].get("recovery_binding"):
                            snapshot[0]["recovery_binding"] = level[0]["recovery_binding"]
                        if isinstance(request, dict) and request.get("transfer_epoch") == self._transfer.window.epoch:
                            snapshot[0]["clearance_probe"] = request.get("probe")
                    if level is not None and execution is not None and self._transfer.valid(now):
                        # Часы источников нужны только для длительности до ближайшего срока.
                        # При застывшей публикации исключаем непрерывный опрос.
                        delay = self._transfer.remaining(now) - _TRANSFER_RESERVE_S
                        next_tick = min(next_tick, time.monotonic() + max(_FORWARDER_POLL_S, delay))
                if snapshot and not closed:
                    proxy.set(self._route["transfer"], snapshot)
                self._report_batch(rejected)
                if closed:
                    break
                self._transfer_wake.wait(max(0.0, next_tick - time.monotonic()))
        except Exception as exc:
            failure = exc
        finally:
            with self._deque_lock:
                self._gate.close()
                final = self._transfer.snapshot(time.time())
            if final:
                try:
                    proxy.set(self._route["transfer"], final)
                except Exception as exc:
                    # При потере канала последняя публикация не должна скрыть первичный сбой.
                    if failure is None:
                        failure = exc
        if failure is not None:
            self._ctx.health.report_error(failure, context="robot_io.transfer", device_id=self._route["subject"])

    def _observe_owner(self, job: dict | None = None) -> bool:
        with self._deque_lock:
            epoch = self._pause_epoch
            paused = self._paused
            if self._closed or (job is None and not paused):
                return False
        # Чтение снимка и возможный IPC всегда вне замка очереди.
        try:
            value = None if self._route else self._ctx.state_proxy.get(self._owner_path, None)
        except Exception:
            value = None
        with self._deque_lock:
            if self._closed or epoch != self._pause_epoch or paused != self._paused:
                return False
            enabled = (
                self._transfer.valid(time.time())
                if self._route
                else self._gate.observe(value, time.time(), paused=paused)
            )
            if job is None or not enabled or job.get("run_token") != self._gate.token:
                return False
            if self._route and not self._check_reservation(job):
                return False
            return ordered_key_number(job.get("job_id"), self._gate.owner) is not None and (
                not self._route or self._route["subject"] == job.get("device_id")
            )

    def _forwarder_loop(self, stop_event: Any, pause_event: Any) -> None:
        """Фоновый цикл: забираем из deque -> robot_enqueue_job через DeviceHubClient."""
        while not stop_event.is_set():
            if self._paused and not self._route:
                self._observe_owner()
            if pause_event.is_set():
                time.sleep(0.1)
                continue

            epoch = 0
            with self._deque_lock:
                if not self._deque:
                    job = None
                else:
                    job = self._deque.popleft()
                    # Эпоха паузы запоминается вместе с заданием: pause -> resume до ответа хаба её сдвигает.
                    epoch = self._pause_epoch
                    self._reg.queue_len = len(self._deque)
                    self._in_flight = self._job_label(job)
            if job is None:
                time.sleep(_FORWARDER_POLL_S)
                continue

            try:
                self._forward_job(job, stop_event, pause_event, epoch)
            finally:
                # Страховка на непредвиденное исключение до учёта: пометка не переживает задание.
                with self._deque_lock:
                    self._in_flight = None

    def _forward_job(self, job: dict, stop_event: Any, pause_event: Any, epoch: int) -> None:
        """Отправить одно взятое из очереди задание и учесть исход.

        На ``executor_busy`` задание остаётся в руках воркера и уходит повторно (тем же клиентом, той же командой и
        теми же аргументами) через ``_BUSY_RETRY_PAUSE_S``, не больше ``hub_busy_retry_limit`` раз подряд. В очередь
        оно не возвращается: ``appendleft`` в полную очередь молча выбросил бы самое новое задание. Каждый исход
        задания считается один раз и публикуется один раз; повторы в ``jobs_dropped``/``hub_errors`` и в health не идут.

        ``epoch`` — эпоха паузы на момент взятия задания. Пауза прогона (флаг или смена эпохи) перед запросом и между
        повторами снимает задание: оно учитывается потерянным, роботу не уходит. Запрос, уже ушедший в хаб, не
        отзывается.
        """
        # Клиент читается один раз на задание: shutdown обнуляет атрибут из другого потока.
        client = self._client
        if client is None:
            self._count_dropped(job, "dropped", "transfer.no_client")
            self._report_dropped(job, "нет клиента хаба", "robot_io.forward.no_client")
            return

        # Команда: укладка (robot_enqueue_job, дефолт) или возврат (robot_return_job).
        job = dict(job)
        label = self._job_label(job)
        command = job.pop("_command", "robot_enqueue_job")
        job.pop("_label", None)
        keyed = bool(self._route) or "job_id" in job or "run_token" in job or bool(self._gate.owner)
        # Счёт повторов этого задания: локальный, следующее задание начинает с нуля.
        retries = 0
        while True:
            if self._pause_hit(epoch):
                self._count_dropped(job, "cancelled", "transfer.paused")
                self._report_dropped_as(label, _PAUSE_REASON, "robot_io.forward.paused_drop")
                return
            if keyed and not self._observe_owner(job):
                self._count_dropped(job, "dropped", "transfer.stale")
                self._report_dropped_as(label, "нет действующего допуска", "robot_io.forward.stale")
                return
            try:
                result = client.request(
                    command,
                    dict(job),
                    timeout=_HUB_REQUEST_TIMEOUT,
                )
            except Exception as exc:
                self._count_dropped(job, "unknown", "transfer.exception")
                self._reg.hub_errors += 1
                self._reg.last_error = str(exc)
                self._note_job_dropped(label, str(exc))
                # Один разъём на точку (ADR-PM-030 Р-9/Р-10): голос только через health,
                # throttle=0.0 — на каждое отброшенное задание, с подписью.
                self._ctx.health.report_error(
                    exc,
                    context="robot_io.forward",
                    throttle=0.0,
                    job=label,
                    job_id=job.get("job_id", ""),
                    device_id=self._reg.device_id,
                    stage="unknown",
                    reason_code="transfer.exception",
                )
                self._last_was_error = True
                self._publish_state()
                return

            if result.get("status") == "ok" and (
                not keyed or (result.get("stage") == "queued" and result.get("job_id") == job.get("job_id"))
            ):
                self._count_forwarded(job)
                self._reg.forward_ok = True
                # once-per-transition: при восстановлении — лог
                if self._last_was_error:
                    self._ctx.log_info("RobotIoPlugin: hub восстановлен")
                    self._last_was_error = False
                self._publish_state()
                return

            code = result.get("error")
            # Лимит читается живьём на каждом решении о повторе. Срок запроса (ключа error нет), system_stopping и
            # прочие отказы не повторяются: после срока задание могло дойти до очереди хаба и исполниться дважды.
            if code == "executor_busy" and retries < self._reg.hub_busy_retry_limit:
                if self._wait_to_retry(stop_event, pause_event, epoch):
                    retries += 1
                    self._reg.hub_busy_retries += 1
                    continue
                self._count_dropped(job, "cancelled", "transfer.retry_stopped")
                # Ожидание кончается либо остановом, либо паузой прогона; останов главнее.
                if self._stopping(stop_event):
                    self._report_dropped_as(label, "останов во время повторов", "robot_io.forward.retry_stopped")
                else:
                    self._report_dropped_as(label, _PAUSE_REASON, "robot_io.forward.paused_drop")
                return

            if code == "preempted":
                # Задание вытеснено остановкой хаба; повтор бьётся в закрытый приём. Потеря громкая, но не hub_errors.
                self._count_dropped(job, "cancelled", "preempted", preempted=True)
                self._note_job_dropped(label, "preempted")
                self._ctx.health.report_error(
                    ResourceUnavailable(f"hub отказ ({label}): preempted"),
                    context="robot_io.forward.preempted",
                    throttle=0.0,
                    device_id=self._reg.device_id,
                    hub_message="preempted",
                    job=label,
                    job_id=job.get("job_id", ""),
                    stage="cancelled",
                    reason_code="preempted",
                )
                self._publish_state()
                return

            if code in ("executor_busy", "key_missing", "system_stopping"):
                stage, reason = "refused", code
            elif (
                result.get("stage") in ("refused", "unknown")
                and result.get("job_id") == job.get("job_id")
                and isinstance(result.get("reason_code"), str)
                and result["reason_code"]
            ):
                stage, reason = result["stage"], result["reason_code"]
            else:
                stage = "unknown"
                reason = (
                    "transfer.timeout" if result.get("transport_error") == "timeout" else "transfer.no_confirmation"
                )
            self._count_dropped(job, stage, reason)
            self._reg.hub_errors += 1
            error_msg = result.get("message") or reason
            self._reg.last_error = error_msg
            self._note_job_dropped(label, error_msg)
            # Отказ ВОЗВРАТОМ статуса (не исключением): hub ответил, но не "ok".
            # Своё имя класса и свой context — не схлопнуться в один ключ окна
            # с веткой транспортного исключения выше.
            uncertain = keyed and stage == "unknown"
            summary = "исход неизвестен" if uncertain else "отказ"
            self._ctx.health.report_error(
                ResourceUnavailable(f"hub {summary} ({label}): {error_msg}"),
                context="robot_io.forward.unknown" if uncertain else "robot_io.forward.refused",
                throttle=0.0,
                device_id=self._reg.device_id,
                hub_message=error_msg,
                job=label,
                job_id=job.get("job_id", ""),
                stage=stage,
                reason_code=reason,
            )
            self._last_was_error = True
            self._publish_state()
            return

    def _stopping(self, stop_event: Any) -> bool:
        """Останов виден по двум разным сигналам: ``shutdown`` ставит ``_closed`` (``stop_event`` не трогает)."""
        with self._deque_lock:
            closed = self._closed
        return closed or stop_event.is_set()

    def _pause_hit(self, epoch: int) -> bool:
        """Пауза прогона стоит или была с момента взятия задания (эпоха сдвинулась, пусть флаг уже снят)."""
        with self._deque_lock:
            return self._paused or epoch != self._pause_epoch

    def _wait_to_retry(self, stop_event: Any, pause_event: Any, epoch: int) -> bool:
        """Выждать паузу перед повтором. ``True`` — слать повтор; ``False`` — останов или пауза прогона, не слать.

        Ожидание — срезами ``stop_event.wait`` (не ``time.sleep``) по монотонному дедлайну: останов слышен за срез.
        Пока пауза воркера (``pause_event``) взведена, запросов нет, а дедлайн не растёт: после снятия повтор идёт
        сразу.
        Пауза прогона (``pause(ctx)``) слышна за срез и повтор отменяет: различает причины вызывающий (``_stopping``).
        """
        deadline = time.monotonic() + _BUSY_RETRY_PAUSE_S
        while not self._stopping(stop_event):
            if self._pause_hit(epoch):
                return False
            if pause_event.is_set():
                stop_event.wait(_FORWARDER_POLL_S)
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                return True
            stop_event.wait(min(left, _FORWARDER_POLL_S))
        return False

    def _note_job_dropped(self, label: str, reason: str) -> None:
        """Запомнить отброшенное задание в регистрах (без логирования)."""
        self._reg.last_dropped_job = f"{label}: {reason}"
        self._reg.forward_ok = False

    def _publish_state(self) -> None:
        """Выложить статус форвардера в state процесса; сбой state форвардер не останавливает.

        Публикуют два потока. Следующий писатель берёт свежий снимок, когда предыдущий закончил.
        Синхронный повторный вход из самого merge запрашивает обновление у текущего писателя.
        """
        proxy = getattr(self._ctx, "state_proxy", None)
        if proxy is None:
            return
        current = threading.get_ident()
        while True:
            with self._publish_lock:
                if self._publisher == current:
                    self._publish_again = True
                    return
                if self._publisher is None:
                    failed = self._publish_failed
                    self._publisher = current
                    self._publish_idle.clear()
                    break
            self._publish_idle.wait()
        warning = None
        try:
            previous = None
            while True:
                with self._deque_lock:
                    snapshot = {
                        "forward_ok": self._reg.forward_ok,
                        "jobs_forwarded": self._reg.jobs_forwarded,
                        "jobs_dropped": self._reg.jobs_dropped,
                        "jobs_preempted": self._reg.jobs_preempted,
                        "hub_busy_retries": self._reg.hub_busy_retries,
                        "hub_errors": self._reg.hub_errors,
                        "last_error": self._reg.last_error,
                        "last_dropped_job": self._reg.last_dropped_job,
                    }
                if snapshot == previous:
                    break
                proxy.merge(f"processes.{self._ctx.process_name}.state.robot_io", snapshot)
                failed = False
                if not self._publish_again:
                    break
                self._publish_again = False
                previous = snapshot
        except Exception as exc:  # noqa: BLE001 - state не должен ронять форвардер
            if not failed:
                warning = f"RobotIoPlugin: сбой публикации state robot_io: {type(exc).__name__}: {exc}"
            failed = True
        finally:
            with self._publish_lock:
                self._publish_failed = failed
                self._publish_again = False
                self._publisher = None
                self._publish_idle.set()
        if warning:
            self._ctx.log_warning(warning)
