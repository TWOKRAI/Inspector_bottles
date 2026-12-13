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
from Services.device_hub.operation_gate import OperationGate

from .registers import RobotIoRegisters

# Интервал поллинга deque в job_forwarder, сек.
_FORWARDER_POLL_S = 0.02
# Пауза перед повтором задания, на которое hub ответил executor_busy, сек.
_BUSY_RETRY_PAUSE_S = 0.2
# Таймаут IPC-запроса к hub, сек.
_HUB_REQUEST_TIMEOUT = 1.0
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
        # Только порядок публикаций state: снимок регистров и merge. Берётся без _deque_lock и не под ним.
        self._publish_lock = threading.Lock()
        # Под _deque_lock: приём закрыт (shutdown) и подпись задания, взятого форвардером и ещё не учтённого.
        self._closed = False
        # Под _deque_lock: пауза прогона (приём закрыт до resume) и её эпоха. Эпоха растёт на каждый переход в паузу
        # и не откатывается: pause -> resume внутри одного запроса к хабу снимает флаг, но не эпоху.
        self._paused = False
        self._pause_epoch = 0
        self._gate = OperationGate()
        self._owner_path = f"processes.{ctx.process_name}.state.word_layout.owner"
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
        ctx.log_info("RobotIoPlugin v2: started (job_forwarder запущен)")

    def shutdown(self, ctx: PluginContext) -> None:
        """* -> STOPPED: закрыть приём и громко отменить ждущие задания; воркер останавливает worker_manager.

        Хаб не зовётся и форвардер не ждётся. Задание в отправке только называется инцидентом: его считает
        форвардер, если ``request`` вернётся. Health и state — вне ``_deque_lock``.
        """
        with self._deque_lock:
            self._closed = True
            self._gate.close()
            pending = list(self._deque)
            self._deque.clear()
            self._reg.jobs_dropped += len(pending)
            self._reg.queue_len = 0
            # Подпись забирается: повторный shutdown то же задание второй раз не называет.
            in_flight, self._in_flight = self._in_flight, None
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
            self._gate.close()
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
            # Возврат: список поз → команды robot_return_job (каждая отдельным заданием).
            ret_jobs = item.get(self._reg.return_jobs_source)
            if isinstance(ret_jobs, list):
                for rj in ret_jobs:
                    rd = self._build_return_data(rj)
                    if rd is not None:
                        self._enqueue(rd)
                    elif isinstance(rj, dict) and ("job_id" in rj or "run_token" in rj):
                        self._invalid_pose(rj)
        return items

    def _invalid_pose(self, job: dict) -> None:
        # Ошибка производителя не снимает пометку другого задания, уже ушедшего в хаб.
        with self._deque_lock:
            self._reg.jobs_dropped += 1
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
            if closed or paused:
                self._reg.jobs_dropped += 1
            else:
                evicted = self._deque[0] if len(self._deque) >= self._deque.maxlen else None
                self._deque.append(data)
                if evicted is not None:
                    self._reg.jobs_dropped += 1
                self._reg.queue_len = len(self._deque)
        if closed:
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

    def _count_dropped(self, *, preempted: bool = False) -> None:
        """Учесть потерю взятого форвардером задания и снять пометку «в отправке» одной секцией.

        ``preempted`` — потеря по отказу ``preempted``: ``jobs_preempted`` лишь часть ``jobs_dropped``, второго
        счётчика потерь нет.
        """
        with self._deque_lock:
            self._reg.jobs_dropped += 1
            if preempted:
                self._reg.jobs_preempted += 1
            self._in_flight = None

    def _count_forwarded(self) -> None:
        """То же для отправленного: ``shutdown`` видит либо пометку, либо счёт, но не оба и не ни одного."""
        with self._deque_lock:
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
        optional = ("z_mm",) if returning else ("pick_z_mm", "place_z_mm", "place_rz_deg")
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
        return {k: job[k] for k in ("job_id", "run_token", "char", "slot", "track_id") if k in job}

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

    def _observe_owner(self, job: dict | None = None) -> bool:
        with self._deque_lock:
            epoch = self._pause_epoch
            paused = self._paused
            if self._closed or (job is None and not paused):
                return False
        # Чтение снимка и возможный IPC всегда вне замка очереди.
        try:
            value = self._ctx.state_proxy.get(self._owner_path, None)
        except Exception:
            value = None
        with self._deque_lock:
            if self._closed or epoch != self._pause_epoch or paused != self._paused:
                return False
            enabled = self._gate.observe(value, time.time(), paused=paused)
            if job is None or not enabled:
                return False
            prefix, _, number = str(job.get("job_id", "")).rpartition("-")
            return (
                prefix == self._gate.owner
                and number.isascii()
                and number.isdecimal()
                and not number.startswith("0")
                and job.get("run_token") == self._gate.token
            )

    def _forwarder_loop(self, stop_event: Any, pause_event: Any) -> None:
        """Фоновый цикл: забираем из deque -> robot_enqueue_job через DeviceHubClient."""
        while not stop_event.is_set():
            if self._paused:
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
            self._count_dropped()
            self._report_dropped(job, "нет клиента хаба", "robot_io.forward.no_client")
            return

        # Команда: укладка (robot_enqueue_job, дефолт) или возврат (robot_return_job).
        job = dict(job)
        label = self._job_label(job)
        command = job.pop("_command", "robot_enqueue_job")
        job.pop("_label", None)
        keyed = "job_id" in job or "run_token" in job or bool(self._gate.owner)
        # Счёт повторов этого задания: локальный, следующее задание начинает с нуля.
        retries = 0
        while True:
            if self._pause_hit(epoch):
                self._count_dropped()
                self._report_dropped_as(label, _PAUSE_REASON, "robot_io.forward.paused_drop")
                return
            if keyed and not self._observe_owner(job):
                self._count_dropped()
                self._report_dropped_as(label, "нет действующего допуска", "robot_io.forward.stale")
                return
            try:
                result = client.request(
                    command,
                    dict(job),
                    timeout=_HUB_REQUEST_TIMEOUT,
                )
            except Exception as exc:
                self._count_dropped()
                self._reg.hub_errors += 1
                self._reg.last_error = str(exc)
                self._note_job_dropped(label, str(exc))
                # Один разъём на точку (ADR-PM-030 Р-9/Р-10): голос только через health,
                # throttle=0.0 — на каждое отброшенное задание, с подписью.
                self._ctx.health.report_error(exc, context="robot_io.forward", throttle=0.0, job=label)
                self._last_was_error = True
                self._publish_state()
                return

            if result.get("status") == "ok" and (
                not keyed or (result.get("stage") == "queued" and result.get("job_id") == job.get("job_id"))
            ):
                self._count_forwarded()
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
                self._count_dropped()
                # Ожидание кончается либо остановом, либо паузой прогона; останов главнее.
                if self._stopping(stop_event):
                    self._report_dropped_as(label, "останов во время повторов", "robot_io.forward.retry_stopped")
                else:
                    self._report_dropped_as(label, _PAUSE_REASON, "robot_io.forward.paused_drop")
                return

            if code == "preempted":
                # Задание вытеснено остановкой хаба; повтор бьётся в закрытый приём. Потеря громкая, но не hub_errors.
                self._count_dropped(preempted=True)
                self._note_job_dropped(label, "preempted")
                self._ctx.health.report_error(
                    ResourceUnavailable(f"hub отказ ({label}): preempted"),
                    context="robot_io.forward.preempted",
                    throttle=0.0,
                    device_id=self._reg.device_id,
                    hub_message="preempted",
                    job=label,
                )
                self._publish_state()
                return

            self._count_dropped()
            self._reg.hub_errors += 1
            error_msg = result.get("message", "неизвестная ошибка hub")
            self._reg.last_error = error_msg
            self._note_job_dropped(label, error_msg)
            # Отказ ВОЗВРАТОМ статуса (не исключением): hub ответил, но не "ok".
            # Своё имя класса и свой context — не схлопнуться в один ключ окна
            # с веткой транспортного исключения выше.
            self._ctx.health.report_error(
                ResourceUnavailable(f"hub отказ ({label}): {error_msg}"),
                context="robot_io.forward.refused",
                throttle=0.0,
                device_id=self._reg.device_id,
                hub_message=error_msg,
                job=label,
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

        Публикуют два потока: ``process()`` (вытеснение) и forwarder. Снимок регистров и ``merge`` идут под
        ``_publish_lock``, иначе старый снимок лёг бы поверх нового. Лог о сбое — уже без замка.
        """
        proxy = getattr(self._ctx, "state_proxy", None)
        if proxy is None:
            return
        warning = None
        with self._publish_lock:
            try:
                proxy.merge(
                    f"processes.{self._ctx.process_name}.state.robot_io",
                    {
                        "forward_ok": self._reg.forward_ok,
                        "jobs_forwarded": self._reg.jobs_forwarded,
                        "jobs_dropped": self._reg.jobs_dropped,
                        "jobs_preempted": self._reg.jobs_preempted,
                        "hub_busy_retries": self._reg.hub_busy_retries,
                        "hub_errors": self._reg.hub_errors,
                        "last_error": self._reg.last_error,
                        "last_dropped_job": self._reg.last_dropped_job,
                    },
                )
                self._publish_failed = False
            except Exception as exc:  # noqa: BLE001 - state не должен ронять форвардер
                # Один разъём (log_warning), раз на переход: повторные сбои подряд молчат,
                # успешная публикация снимает флаг. health.report_error не зовём — кормит breaker.
                if not self._publish_failed:
                    self._publish_failed = True
                    warning = f"RobotIoPlugin: сбой публикации state robot_io: {type(exc).__name__}: {exc}"
        if warning is not None:
            self._ctx.log_warning(warning)
