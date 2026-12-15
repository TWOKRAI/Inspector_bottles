"""WordLayoutPlugin — планировщик раскладки слова для робота-сортировщика.

Конвейер: диск едет по ленте → ml_inference распознаёт букву+угол → этот плагин
жадно кладёт диск в первый незаполненный слот целевого слова и выдаёт роботу
задание ``{x_mm, y_mm, angle_deg}`` (куда положить и на сколько довернуть). Реальный
доворот в прошивке робота — follow-up; пока угол едет в задании, укладка по (x,y)
работает через robot_io уже сейчас.

Вход: ``predictions`` (от ml_inference) + опц. ``word`` (слово) + опц. ``trigger``.
Выход: ``robot_job`` (dict) — вяжется к ``robot_io.job_source``; кадр пробрасывается.
"""

from __future__ import annotations

import math
import os
import threading
import time
from uuid import uuid4

from multiprocess_framework.modules.message_module import build_system_command_message

from multiprocess_framework.modules.process_module.plugins import (
    ExecutionMode,
    ThreadConfig,
    PluginContext,
    Port,
    ProcessModulePlugin,
    register_plugin,
)

from . import geometry
from .assembler import Slot, WordAssembler
from .registers import WordLayoutRegisters
from .outcomes import JOB_CODES, JobProgress

# Период публикации прогресса в state, сек.
_PUBLISH_PERIOD_S = 1.0
_RESULT_READ_S = 0.08
_MIN_RESULT_POLL_S = 0.02
_RESULT_RESERVE_S = 2 * _RESULT_READ_S


def _permits_release(plan, key, revision, subject, owner, address) -> bool:
    """Подтвердить разрешение именно для этого владельца и живого поколения."""
    if not isinstance(plan, dict) or plan.get("release_authorized") is not True:
        return False
    expected = dict(phase="release", decision="commit", change_id=key, revision=revision)
    if any(plan.get(field) != value for field, value in expected.items()):
        return False
    try:
        pid = plan["generations"][address]["pid"]
        deadline = plan["deadline"]
        return (
            plan["owners"][subject] == owner
            and plan["routes"][subject] == address
            and type(pid) is int
            and pid == os.getpid()
            and type(deadline) in (int, float)
            and math.isfinite(deadline)
            and time.monotonic() < deadline
        )
    except (KeyError, TypeError, OverflowError):
        return False


def _fmt1(v: float) -> str:
    """Число с одним знаком для строки журнала; ``+ 0.0`` снимает ``-0.0`` (угол ±0,04° → ``0.0``)."""
    return f"{round(float(v), 1) + 0.0:.1f}"


def _norm(w: str) -> str:
    """Слово в виде, по которому строятся ячейки: верхний регистр, пробелы схлопнуты."""
    return " ".join(w.upper().split())


@register_plugin(
    "word_layout",
    category="processing",
    description="Раскладка слова: буква+угол (ml_inference) → задание роботу {x_mm,y_mm,angle_deg} по слотам",
)
class WordLayoutPlugin(ProcessModulePlugin):
    """predictions → потоковый жадный матчинг → robot_job по слотам слова."""

    name = "word_layout"
    _RESULT_WORKER = "layout_results"
    ipc_cleanup_workers = (_RESULT_WORKER,)
    category = "processing"
    thread_safe = False

    inputs = [
        Port(
            name="predictions",
            dtype="list[dict]",
            shape="N",
            description="Топ-K от ml_inference: label, confidence, angle_deg, angle_valid, below_threshold",
        ),
        Port(
            name="word",
            dtype="any",
            optional=True,
            description="Целевое слово (строка/dict); пишется в «Слово», действует последнее",
        ),
        Port(name="trigger", dtype="any", optional=True, description="Сигнал «взять диск» (если use_trigger)"),
        Port(name="pick_xy", dtype="dict", optional=True, description="{x_mm,y_mm} забор с ленты (от pixel_to_robot)"),
        Port(name="return_trigger", dtype="any", optional=True, description="Сигнал «вернуть всё на ленту» (пульт)"),
    ]
    outputs = [
        Port(name="return_intent", dtype="dict", optional=True, description="Фронт возврата с исходными позами"),
        Port(name="robot_job", dtype="dict", optional=True, description="Поза укладки {pick_*, place_*, e_capture}"),
        Port(
            name="robot_return_jobs",
            dtype="list[dict]",
            optional=True,
            description="Список поз возврата выложенных букв на ленту",
        ),
        Port(name="frame", dtype="image/bgr", shape="(H, W, 3)", optional=True, description="Кадр (pass-through)"),
    ]

    commands: dict[str, str] = {"reset_word": "cmd_reset", "operation_recovery": "cmd_recovery"}
    register_class = WordLayoutRegisters

    @classmethod
    def config_class(cls) -> type | None:
        from .config import WordLayoutPluginConfig

        return WordLayoutPluginConfig

    # ------------------------------------------------------------------ #
    # LIFECYCLE
    # ------------------------------------------------------------------ #

    def configure(self, ctx: PluginContext) -> None:
        self._ctx = ctx
        self._reg: WordLayoutRegisters = self._init_register(ctx)
        self._state_proxy = ctx.state_proxy
        self._lock = threading.Lock()
        self._reading_results = False
        self._progress = JobProgress(
            self._reg.device_id,
            {
                "enqueue_job": (self._reg.placement_queue_timeout_s, self._reg.placement_outcome_timeout_s),
                "return_job": (self._reg.return_queue_timeout_s, self._reg.return_outcome_timeout_s),
            },
        )
        self._release = None
        self._route = ctx.config.get("operation_route", {})
        self._reported_fault = False
        self._dirty = False
        self._publishing = False
        self._wake = threading.Event()
        self._closed = False
        self._unconfirmed: set[str] = set()

        self._assembler: WordAssembler | None = None
        self._requested_sig = None
        self._needs_clearance = False
        self._cold_recovery = ""
        self._recovery_id = ""
        self._recovery_version = None
        self._blocked_trigger = False
        self._sig: tuple | None = None  # подпись (слово+геометрия) — пересборка при смене
        # Одно хранилище слова — регистр target_word. Слово с порта пишется в него же;
        # действует последнее пришедшее (оператор или порт). _own_word — слово, которое
        # плагин принял в последний раз (по нему видно, что регистр изменили снаружи),
        # _word_src — откуда оно пришло (для журнала).
        self._own_word = self._reg.target_word
        self._word_src = "регистр" if self._reg.target_word.strip() else ""
        # Пустое значение регистра, которое откатить не удалось: об отказе пишем один раз на значение.
        self._failed_val: str | None = None
        # Детект «нового диска», два режима. 1) Есть sidecar.track_id (center_crop): новый диск =
        # новый id; _cur_track — id текущего диска, _taken_track — id последнего взятого (после
        # сброса слова не обнуляется: тот же id = то же событие линии), _armed не читается.
        # 2) Нет id: новый диск = сменилась буква ИЛИ была пауза (нет диска). Дедуп по БУКВЕ
        # (не углу — угол дрожит на ±1-2° и плодил бы ложные «новые диски»).
        self._armed = True
        self._settle = 0
        self._cur_label = ""
        self._cur_track: object | None = None
        self._taken_track: object | None = None
        # Триггер-режим: взвод по сигналу trigger.
        self._trig_armed = False
        # Ключ диска, по которому в журнал уже записана строка (пропуск или взятие): один раз на диск.
        # Читается/пишется только журналом, на решения «брать» не влияет.
        self._logged_skip_key: tuple | None = None
        # Возврат: фронт сигнала «вернуть на ленту» (срабатывает раз на нажатие).
        self._return_armed = True
        self._return_id = 0
        self._return_intent = None
        # Once-флаг предупреждения «нет калибровки/pick» (не флудить лог).
        self._warned_no_pick = False
        self._last_publish = time.monotonic()

        ctx.log_info(f"WordLayoutPlugin: configured (word='{self._reg.target_word}')")

    # ------------------------------------------------------------------ #
    # КОМАНДА — сбросить раскладку (начать слово заново)
    # ------------------------------------------------------------------ #

    def start(self, ctx: PluginContext) -> None:
        ctx.worker_manager.create_worker(
            self._RESULT_WORKER,
            self._result_loop,
            ThreadConfig(execution_mode=ExecutionMode.LOOP),
            auto_start=True,
        )

    def _result_loop(self, stop_event, pause_event) -> None:
        """Подписки будят читателя. Через 200 мс читаем оба пути даже при потере дельты."""
        proxy = self._state_proxy
        if self._unconfirmed:
            self._unsubscribe_results(proxy)
            if self._unconfirmed:
                return
        wake = self._wake
        prefix = f"processes.{self._ctx.process_name}.state"
        paths = {
            "execution": self._route.get("execution", f"devices.state.{self._progress.subject}.job_outcomes"),
            "transfer": self._route.get("transfer", f"{prefix}.robot_io.job_outcomes"),
        }
        subscriptions = []
        active = True

        def notify(role, deltas):
            # Дельты могут схлопнуться до следующего снимка. Смену издателя забывать нельзя.
            with self._lock:
                if not active or self._closed or stop_event.is_set():
                    return
                for delta in deltas:
                    self._progress.note_publication(role, delta.new_value)
            wake.set()

        try:
            for role, path in paths.items():
                if self._closed or stop_event.is_set():
                    return
                key = proxy.subscribe(
                    path,
                    lambda ds, role=role: notify(role, ds),
                    exclude_self=role == "execution",
                    sync=True,
                    timeout=0.4,
                )
                subscriptions.append(key)
                if not proxy.is_subscription_confirmed(key):
                    raise RuntimeError(f"не подтверждена подписка {path}")
            self._read_results(stop_event, paths, self._route.get("owner", f"{prefix}.word_layout.owner"))
        except Exception as exc:
            with self._lock:
                self._progress.reader_failed(self._assembler, "window.unavailable")
                self._sync_progress()
            self._report_fault(exc)
        finally:
            with self._lock:
                active = False
                self._progress.blocked = True
                self._unconfirmed.update(subscriptions)
            self._unsubscribe_results(proxy)

    def _read_results(self, stop_event, paths, owner_path) -> None:
        proxy = self._state_proxy
        requested = tuple(paths.values())
        while not stop_event.is_set() and not self._closed:
            self._wake.clear()
            with self._lock:
                self._reading_results = True
                started = time.monotonic()
                next_tick = started + 0.2
            try:
                snapshot = proxy.get_many(requested, timeout=_RESULT_READ_S)
                if stop_event.is_set():
                    return
                self._receive_windows({role: snapshot[path] for role, path in paths.items() if path in snapshot})
            finally:
                with self._lock:
                    self._reading_results = False
                    self._expire_pending()
                    if not self._closed and not stop_event.is_set():
                        self._refresh_request()
                        self._refresh_clearance()
            self._observe_release()
            with self._lock:
                if self._closed or stop_event.is_set():
                    return
                pending = len(self._progress.pending)
                now = time.time()
                level = self._progress.level(now, self._assembler)
                if (remaining := self._progress.feedback_remaining(now)) > 0:
                    # Даже полный ответ может повторять прежнюю ревизию. Оставить
                    # время на потерю ответа и ещё один цикл до исходного срока.
                    earliest = started + _MIN_RESULT_POLL_S
                    due = time.monotonic() + remaining - _RESULT_RESERVE_S
                    next_tick = min(next_tick, max(earliest, due))
                if pending != len(self._progress.pending):
                    self._sync_progress()
            proxy.set(owner_path, level)
            self._publish_state()
            self._wake.wait(max(0.0, next_tick - time.monotonic()))

    def _observe_release(self):
        """После местного подтверждения все владельцы читают одно решение, без повторной выдачи."""
        with self._lock:
            pending = self._progress.migration
            if not pending or pending.phase != "committed" or not pending.revision or self._closed:
                return
            key, subject, owner = pending.change_id, self._progress.subject, self._progress.owner
        ctx = self._ctx
        msg = build_system_command_message({"cmd": "device_change.get", "change_id": key}, sender=ctx.process_name)
        try:
            reply = ctx.router_manager.request(msg, timeout=0.08)
        except (OSError, EOFError, RuntimeError):
            # Потеря связи сохраняет запрет выдачи. Пульс и наблюдение исходов продолжаются.
            return
        plan = reply.get("result") if isinstance(reply, dict) and reply.get("success") is True else None
        if ctx.run_requested and _permits_release(plan, key, pending.revision, subject, owner, ctx.process_name):
            self.commit_migration(key)

    def _unsubscribe_results(self, proxy) -> None:
        # Повторяется только снятие того же id, в пределах общего срока закрытия.
        deadline = time.monotonic() + 0.6
        cleanup_error = None
        while self._unconfirmed and time.monotonic() < deadline:
            for key in tuple(self._unconfirmed):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    if proxy.unsubscribe(key, timeout=min(0.12, remaining)):
                        self._unconfirmed.remove(key)
                except Exception as exc:
                    cleanup_error = exc
            if self._unconfirmed:
                time.sleep(0.02)
        if self._unconfirmed:
            self._ctx.health.report_error(
                cleanup_error or TimeoutError("Не подтверждено снятие подписок"),
                context="word_layout.unsubscribe",
                device_id=self._progress.subject,
                pending=len(self._unconfirmed),
            )

    def readiness(self, ctx: PluginContext) -> list[dict]:
        with self._lock:
            p = self._progress
            if p.fault:
                reason = p.fault_detail or p.fault
                if p.condition_code in JOB_CODES:
                    reason = f"{JOB_CODES[p.condition_code]} ({p.fault})"
                    if p.fault_detail:
                        reason += f" — {p.fault_detail}"
                return [
                    dict(
                        severity="failure",
                        subject=p.subject,
                        code=p.condition_code,
                        reason=f"Раскладка остановлена: {reason} {p.fault_job}".strip(),
                    )
                ]
            if self._route and p.paused and not p.can_start(time.time()):
                return [
                    dict(
                        severity="failure",
                        subject=p.subject,
                        code="operation.waiting",
                        reason=f"{p.subject}: ожидание подтверждения паузы",
                    )
                ]
        return []

    def pause(self, ctx: PluginContext) -> None:
        super().pause(ctx)
        with self._lock:
            self._progress.pause()
            self._cancel_intent()
            self._release = None
        self._wake.set()

    def resume(self, ctx: PluginContext) -> None:
        super().resume(ctx)
        with self._lock:
            if self._progress.clearance:
                self._progress.block("operation.interrupted")
            self._invalidate_clearance()
            self._progress.resume(time.time())
        self._wake.set()

    def _expire_pending(self) -> bool:
        """Под общим замком. До конца чтения не обгонять финал из текущего такта."""
        now = time.monotonic()
        if self._reading_results:
            return any(now >= p.deadline for p in self._progress.pending.values())
        if self._progress.expire(self._assembler, now):
            self._sync_progress()
        return False

    def begin_migration(self, change_id: str) -> dict | None:
        """Локальный вызов стенда, без внешнего обработчика команды."""
        with self._lock:
            if self._closed or self._return_intent or self._route.get("subject") != self._progress.subject:
                return None
            if self._expire_pending():
                return None
            request = self._progress.begin_migration(change_id, time.time())
        self._wake.set()
        return request

    def migration_status(self, change_id: str) -> dict:
        with self._lock:
            self._expire_pending()
            return self._progress.migration_status(change_id, time.time())

    def _advance_migration(self, change_id: str, phase: str, *, revision: str = "") -> bool:
        with self._lock:
            pending = self._progress.migration
            changed = not self._closed and self._progress.advance_migration(
                change_id, phase, time.time(), revision=revision
            )
            if changed and phase == "committed" and pending and pending.revision:
                self._release = (change_id, pending.revision, self._progress.arm)
        if changed:
            self._wake.set()
        return changed

    def pause_migration(self, change_id: str) -> bool:
        return self._advance_migration(change_id, "paused")

    def resume_migration(self, change_id: str) -> bool:
        return self._advance_migration(change_id, "rearming")

    def seal_migration(self, change_id: str, revision: str = "") -> bool:
        """Подтвердить готовность к общему открытию, сохранив запрет выдачи."""
        return self._advance_migration(change_id, "sealed", revision=revision)

    def commit_migration(self, change_id: str) -> bool:
        return self._advance_migration(change_id, "committed")

    def receive_outcomes(self, role: str, value: list | None) -> None:
        self._receive_windows({role: value})
        self._publish_state()

    def _receive_windows(self, windows: dict[str, list | None]) -> None:
        """Применить снимок целиком до решения о возврате, без IPC под замком."""
        with self._lock:
            if self._closed:
                return
            progress = self._progress
            before = len(progress.pending), progress.last_outcome, progress.late_outcome_rev
            # Оба окна текущего такта разбираются до проверки сроков, наступивших за время чтения.
            self._expire_pending()
            # Сначала заметить ввод оператора, затем применить факт по старому ключу.
            self._refresh_request()
            occupied = self._assembler.filled_count if self._assembler else 0
            progress.receive_snapshot(windows, self._assembler, time.time())
            self._advance_return()
            checkpoint = self._return_intent and self._return_intent.pop("checkpoint", None)
            if self._reg.pending_word and self._assembler and self._assembler.filled_count > occupied:
                self._needs_clearance = True
            self._refresh_request()
            self._refresh_clearance()
            if self._assembler is not None and before != (
                len(progress.pending),
                progress.last_outcome,
                progress.late_outcome_rev,
            ):
                self._sync_progress()
        if checkpoint:
            release, batch = checkpoint
            jobs = [dict(key=j["job_id"], op="return_job", result_key="job_id") for j in batch["jobs"]]
            if self._save_reservations(release, jobs):
                with self._lock:
                    intent = self._return_intent
                    if intent and intent["intent_id"] == batch["intent_id"] and not self._closed:
                        self._progress.return_batch = batch

    def _invalidate_clearance(self):
        if self._progress.clearance:
            self._dirty = True
        self._recovery_id = ""
        self._progress.clearance = None
        self._recovery_version = None

    def _refresh_clearance(self):
        p = self._progress
        if (
            self._closed
            or not p.paused
            or p.migration
            or not (p.fault or self._needs_clearance)
            or not p.idle_sources(time.time())
        ):
            self._invalidate_clearance()
            return
        version = (
            self._reg.generation,
            self._reg.request_id,
            p.late_outcome_rev,
            tuple((c.epoch, c.last) for c in p.cursors.values()),
        )
        if self._recovery_version != version:
            self._invalidate_clearance()
            self._recovery_version = version
            p.clearance = dict(owner=p.owner, probe=uuid4().hex, transfer_epoch=p.cursors["transfer"].epoch)
        request = p.clearance
        execution = p.headers["execution"]
        agreed = all(header["probe"] == request["probe"] for header in p.headers.values())
        recovery_id = execution["recovery_id"] if agreed else ""
        if request.get("confirm"):
            if agreed and execution["last_recovery_id"] == request["confirm"]:
                self._apply_clearance(request["confirm"])
            elif execution["probe"] == request["probe"] and recovery_id != request["confirm"]:
                self._invalidate_clearance()
            return
        if self._recovery_id != recovery_id:
            self._recovery_id = recovery_id or ""
            self._dirty = True

    def _apply_clearance(self, recovery_id):
        p = self._progress
        self._invalidate_clearance()
        self._cancel_intent()
        self._needs_clearance = False
        self._reported_fault = False
        p.last_recovery_id = recovery_id
        p.recovery_binding = ""
        p.blocked = False
        p.fault = p.fault_job = p.fault_detail = ""
        p.conflict = []
        p.headers.clear()
        self._sig = None
        self._assembler = None
        self._ensure_assembler(self._own_word, self._word_src)
        self._sync_progress()

    def cmd_recovery(self, data: dict) -> dict:
        """Привязать штатную сверку площадки к прерванной смене PM."""
        with self._lock:
            p = self._progress
            change_id = data.get("change_id")
            step = data.get("step")
            if (
                self._closed
                or not p.paused
                or p.migration
                or p.subject != data.get("subject")
                or not isinstance(change_id, str)
                or not change_id
                or step not in ("prepare", "status")
            ):
                return {"status": "error"}
            if step == "prepare" and self._cold_recovery != change_id:
                self._invalidate_clearance()
                self._cold_recovery = change_id
                p.last_recovery_id = ""
                p.block("operation.interrupted")
                self._sync_progress()
                self._wake.set()
            if self._cold_recovery != change_id:
                return {"status": "error"}
            ready = p.can_start(time.time())
            receipt = p.last_recovery_id if ready else ""
            return {"status": "ok", "owner": p.owner, "recovery_id": receipt}

    def cmd_reset(self, _data: dict) -> dict:
        with self._lock:
            if _data.get("recovery_id") or "cleared" in _data:
                self._refresh_request()
                self._refresh_clearance()
                p = self._progress
                if (
                    not self._recovery_id
                    or not p.clearance
                    or not p.paused
                    or p.clearance.get("confirm")
                    or _data.get("cleared") is not True
                    or _data.get("owner") != p.owner
                    or _data.get("recovery_id") != self._recovery_id
                    or type(_data.get("generation")) is not int
                    or _data["generation"] != self._reg.generation
                    or type(_data.get("request_id")) is not int
                    or _data["request_id"] != self._reg.request_id
                ):
                    return {"status": "error", "message": "Нет актуального подтверждения остановки и очистки"}
                p.clearance["confirm"] = self._recovery_id
                self._recovery_id = ""
                self._dirty = True
                self._wake.set()
                return {"status": "pending", "recovery_id": p.clearance["confirm"]}
            if (
                self._progress.migration
                or self._progress.blocked
                or self._needs_clearance
                or (self._assembler is not None and self._assembler.busy)
            ):
                return {"status": "error", "message": "есть незакрытые задания"}
            result = self._reset()
        self._publish_state()
        return result

    def _reset(self) -> dict:
        """Сбросить заполнение слотов (начать раскладку заново)."""
        if self._assembler is not None:
            self._assembler.reset()
            self._reg.slots_filled = 0
            self._reg.done = False
            self._reg.next_letter = self._assembler.next_letter
        self._armed = True
        self._settle = 0
        self._cur_label = ""
        self._sync_progress()
        self._ctx.log_info("WordLayoutPlugin: раскладка сброшена")
        return {"status": "ok"}

    # ------------------------------------------------------------------ #
    # PROCESS
    # ------------------------------------------------------------------ #

    def process(self, items: list[dict]) -> list[dict]:
        out: list[dict] = []
        with self._lock:
            waiting = self._expire_pending()
            release = self._release
            before = set(self._progress.pending) if release else set()
            for item in items:
                if waiting:
                    self._note_skip_guarded(item, "ожидание исхода задания")
                    out.append(item)
                else:
                    out.append(self._handle_item(item))
            if release:
                jobs = [
                    dict(key=k, op=p.op, result_key="job_id")
                    for k, p in self._progress.pending.items()
                    if k not in before
                ]
            now = time.monotonic()
            if now - self._last_publish >= _PUBLISH_PERIOD_S:
                self._dirty = True
                self._last_publish = now
        if release and jobs and not self._save_reservations(release, jobs):
            out = []
        self._publish_state()
        return out

    def _save_reservations(self, release, jobs):
        """Весь пакет остаётся у владельца до ответа PM. Во время IPC пульс продолжает идти."""
        key, revision, arm = release
        ctx, progress = self._ctx, self._progress
        request = dict(
            cmd="device_change.operation",
            step="reserve",
            change_id=key,
            revision=revision,
            owner=progress.owner,
            arm=arm,
            subject=progress.subject,
            items=jobs,
        )
        try:
            msg = build_system_command_message(request, sender=ctx.process_name)
            reply = ctx.router_manager.request(msg, timeout=0.4)
            result = reply.get("result") if reply.get("success") is True else None
        except Exception:  # no-health: блокировка маршрута публикуется через JobProgress
            result = None
        with self._lock:
            if (
                self._release == release
                and progress.arm == arm
                and ctx.run_requested
                and not self._closed
                and progress.can_forward(time.time(), {job["key"] for job in jobs})
                and isinstance(result, dict)
                and result.get("status") in ("ok", "closed")
            ):
                if result["status"] == "closed":
                    self._release = None
                return True
            progress.block("operation.checkpoint", jobs[0]["key"])
            self._sync_progress()
            return False

    def _handle_item(self, item: dict) -> dict:
        word = self._resolve_word(item)
        if self._progress.fault:
            self._refresh_request()
            self._note_skip_guarded(item, f"требуется сверка ({self._progress.fault})")
            return item
        if self._progress.migration:
            # Не заменять геометрию даже в промежутке между последним DONE и новым допуском.
            return item
        if not word.strip():
            self._note_skip_guarded(item, "слово не задано")
            return item
        returning = self._reg.return_trigger_source
        edge = bool(
            returning and self._return_armed and item.get(returning) is not None and item.get(returning) is not False
        )
        if not self._ensure_assembler(word, self._word_src, return_edge=edge):
            if (
                self._assembler
                and self._progress.ready(time.time())
                and not any(s.returning for s in self._assembler.slots)
            ):
                result = self._maybe_return(item)
                if result is not None:
                    return result
            self._skip_while_waiting(item)
            return item
        assert self._assembler is not None

        # ВОЗВРАТ: сигнал с пульта → вернуть ВСЕ выложенные буквы на ленту, затем сброс.
        # Проверяем ДО done-выхода — возврат возможен и после готового слова.
        if not self._progress.ready(time.time()) or any(s.returning for s in self._assembler.slots):
            return item
        if self._return_intent:
            self._skip_while_waiting(item)
            return item
        ret = self._maybe_return(item)
        if ret is not None:
            return ret

        if self._assembler.done:
            self._reg.done = True
            self._note_skip_guarded(item, "слово готово")
            return item

        # Триггер-режим: сигнал на порту взводит однократный взвод.
        if self._reg.use_trigger and self._reg.trigger_source:
            trig = item.get(self._reg.trigger_source)
            if trig is None or trig is False:
                self._blocked_trigger = False
            elif not self._blocked_trigger:
                self._trig_armed = True

        pred = self._top_pred(item)
        tid = self._disk_id(item)
        if not self._should_take(pred, tid):
            if pred is None:
                self._note_unconfident(item, tid)
            return item
        assert pred is not None

        # Координата ЗАБОРА с ленты (из калибровки pixel_to_robot). Без неё робот не
        # сможет взять диск → при require_pick слот не съедаем (раскладка не desync'ится).
        pick = self._resolve_pick(item)
        if pick is None and self._reg.require_pick:
            self._note_no_pick()
            self._log_disk(pred, "пропуск: нет координаты забора")
            return item

        self._reg.last_label = pred["label"]
        self._reg.last_angle_deg = round(float(pred["angle_deg"]), 2)
        key = self._progress.allocate()
        job = self._assembler.offer(
            pred["label"],
            pred["angle_deg"],
            pred["angle_valid"],
            job_id=key,
            zero_deg=float(self._reg.angle_zero_deg),
            sign=-1.0 if self._reg.angle_invert else 1.0,
        )
        if job is None:
            # Буква не нужна/дубль — диск пропускаем (взвод снят, ждём следующий).
            cells = self._assembler.slots_of(pred["label"])
            if cells:
                self._log_disk(pred, f"пропуск: ячейки '{self._label_of(pred)}' заняты ({', '.join(map(str, cells))})")
            else:
                self._log_disk(pred, f"пропуск: нет в слове '{self._reg.word_norm}'")
            self._sync_progress()
            return item

        # Команда роботу: ЗАБОР (pick с ленты, трекинг по энкодеру) + УКЛАДКА (place в слот
        # слова) + доворот r (angle_zero − угол модели). z — высота укладки (register).
        self._progress.reserve(key, "enqueue_job")
        pose = {
            "job_id": key,
            "run_token": self._progress.token,
            "place_x_mm": job["x_mm"],
            "place_y_mm": job["y_mm"],
            "place_z_mm": float(self._reg.place_z_mm),
            "place_rz_deg": job["angle_deg"],
            "char": job["char"],
            "slot": job["slot"],
            "raw_angle_deg": job["raw_angle_deg"],
        }
        if tid is not None:
            pose["track_id"] = tid
        if pick is not None:
            pose["pick_x_mm"] = pick[0]
            pose["pick_y_mm"] = pick[1]
            pose["pick_z_mm"] = float(self._reg.pick_z_mm)
            e_cap = item.get(self._reg.encoder_source)
            if e_cap is not None:
                pose["e_capture"] = e_cap
        self._reg.jobs_emitted += 1
        self._reg.slots_filled = self._assembler.filled_count
        self._reg.last_correction_deg = round(float(job["angle_deg"]), 2)
        self._reg.next_letter = self._assembler.next_letter
        self._reg.done = self._assembler.done
        self._sync_progress()
        pick_txt = f"взять({_fmt1(pick[0])},{_fmt1(pick[1])}) → " if pick else ""
        # Строка P3 относится к назначению ячеек. На табло попадают только подтверждённые слоты.
        assigned = sum(s.state != "." for s in self._assembler.slots)
        self._log_disk(
            pred,
            f"ячейка {job['slot']}: {pick_txt}положить "
            f"x{_fmt1(pose['place_x_mm'])} y{_fmt1(pose['place_y_mm'])} z{_fmt1(pose['place_z_mm'])} "
            f"r{_fmt1(pose['place_rz_deg'])}° [{assigned}/{self._reg.slots_total}] job={key}",
        )
        self._logged_skip_key = self._disk_key(pred, tid)
        return {**item, self._reg.job_key: pose}

    # ------------------------------------------------------------------ #
    # Внутреннее
    # ------------------------------------------------------------------ #

    @staticmethod
    def _label_of(pred: dict) -> str:
        """Буква диска для журнала: как в ячейках слова (верхний регистр, без пробелов по краям)."""
        return pred["label"].strip().upper()

    @staticmethod
    def _disk_key(pred: dict, tid: object | None) -> tuple:
        """Ключ диска для «одна строка на диск»: track_id, а без него — буква."""
        return ("tid", tid) if tid is not None else ("label", pred["label"])

    def _log_disk(self, pred: dict, decision: str) -> None:
        """Строка журнала диска: буква, угол сети (как есть), решение."""
        self._ctx.log_info(f"WordLayoutPlugin: диск '{self._label_of(pred)}' {_fmt1(pred['angle_deg'])}° → {decision}")

    def _note_skip_guarded(self, item: dict, reason: str) -> None:
        """``_note_skip_once`` под защитой: ошибка журнала не должна ронять решение плагина."""
        try:
            self._note_skip_once(item, reason)
        except Exception as exc:  # noqa: BLE001 — журнал вторичен; значение входа в сообщение не кладём
            self._ctx.log_error(f"WordLayoutPlugin: строка пропуска '{reason}' не записана: {type(exc).__name__}")

    def _note_skip_once(self, item: dict, reason: str) -> None:
        """Строка пропуска на выходах «слово не задано» / «слово готово» — один раз на диск.

        Только читает ``_top_pred``/``_disk_id`` и пишет своё ``_logged_skip_key``: состояние
        ``_should_take`` не трогается, диск остаётся невзятым (слово задали — он берётся как обычно).
        Триггер-режим: ключа нет, строка на каждый item с сигналом.
        """
        pred = self._top_pred(item)
        if self._reg.use_trigger and self._reg.trigger_source:
            trig = item.get(self._reg.trigger_source)
            if pred is not None and trig is not None and trig is not False:
                self._log_disk(pred, f"пропуск: {reason}")
            return
        if pred is None:
            # Пауза без track_id: следующий диск — новый, даже с той же буквой. Ключ track_id на паузе
            # не трогаем: моргнувшая уверенность или контрольный item — тот же диск, второй строки нет.
            if self._logged_skip_key is not None and self._logged_skip_key[0] == "label":
                self._logged_skip_key = None
            return
        key = self._disk_key(pred, self._disk_id(item))
        if key == self._logged_skip_key:
            return
        self._logged_skip_key = key
        self._log_disk(pred, f"пропуск: {reason}")

    def _note_unconfident(self, item: dict, tid: object | None) -> None:
        """Строка журнала для диска без уверенного предсказания (C-86а) — один раз на ``track_id``.

        Зовётся после ``_should_take`` и пишет только своё ``_logged_skip_key``: решение
        (нет задания, item без изменений) и состояние ``_should_take`` не трогаются.
        Строки нет: триггер-режим (там нет ключа диска), кадр без ``track_id`` (пауза, не диск),
        диск уже взят/пропущен (``_taken_track``) или по нему строка уже была.
        Ошибка построения строки не должна менять решение — как в ``_note_skip_guarded``.
        """
        try:
            if self._reg.use_trigger or tid is None or tid == self._taken_track:
                return
            key = ("tid", tid)
            if key == self._logged_skip_key:
                return
            self._logged_skip_key = key

            preds = item.get(self._reg.predictions_source)
            top = preds[0] if isinstance(preds, list) and preds else None
            if not isinstance(top, dict) or not top.get("label"):
                self._log_disk({"label": "?", "angle_deg": 0.0}, "пропуск: нет предсказания")
                return
            conf = float(top.get("confidence", 1.0))
            min_conf = float(self._reg.min_confidence)
            # Порог в скобках: свой (min_confidence), если уверенность ниже него; иначе диск
            # отклонил только флаг below_threshold — порог ml_inference здесь неизвестен.
            threshold = f"{min_conf:.2f}" if not (conf >= min_conf) else "порог ml_inference"
            pred = {"label": str(top["label"]), "angle_deg": float(top.get("angle_deg", 0.0))}
            self._log_disk(
                pred,
                f"пропуск: уверенность ниже порога ({self._label_of(pred)} {conf:.2f} < {threshold})",
            )
        except Exception as exc:  # noqa: BLE001 — журнал вторичен; значения входа в сообщение не кладём
            self._ctx.log_error(f"WordLayoutPlugin: строка пропуска 'ниже порога' не записана: {type(exc).__name__}")

    def _write_word(self, w: str, log: bool = True) -> bool:
        """Записать слово в регистр «Слово» (единственное хранилище). False — регистр отказал."""
        ok, err = self._reg.update_field("target_word", w)
        if not ok and log:
            self._ctx.log_error(f"WordLayoutPlugin: слово '{_norm(w)}' не записано в регистр: {err}")
        return ok

    def _resolve_word(self, item: dict) -> str:
        """Слово: регистр «Слово» и входной порт равноправны — действует последнее пришедшее.

        Сначала смотрим регистр: изменился снаружи (оператор, set_config) — это новое слово.
        Пустую запись в регистр не принимаем: возвращаем прежнее слово обратно в регистр.
        Затем порт: слово с порта пишется в регистр (одно хранилище), порт после регистра —
        на одном item побеждает порт. Слово приходит ОДНИМ item, распознавание — другими.
        """
        val = self._reg.target_word
        if val != self._own_word:
            if val.strip():
                self._own_word = val
                self._word_src = "регистр"
                self._failed_val = None
            elif self._own_word.strip():
                # Отказ регистра: повторяем запись на каждом item, но в журнал — один раз на значение.
                if self._write_word(self._own_word, log=val != self._failed_val):
                    self._failed_val = None
                    self._ctx.log_info(
                        f"WordLayoutPlugin: пустое слово в регистре не принято — действует '{_norm(self._own_word)}'"
                    )
                else:
                    self._failed_val = val
        src = self._reg.word_source
        if src:
            w = item.get(src)
            if isinstance(w, dict):
                w = w.get("word") or w.get("value") or ""
            if isinstance(w, str) and w.strip() and self._write_word(w):
                self._own_word = w
                self._word_src = f"порт {src}"
        return self._own_word

    def _resolve_pick(self, item: dict) -> tuple[float, float] | None:
        """Координата забора с ленты (мм робота) из item[pick_source] = {x_mm, y_mm}."""
        p = item.get(self._reg.pick_source)
        if isinstance(p, dict) and "x_mm" in p and "y_mm" in p:
            if any(type(v) not in (int, float) or not -1e308 <= v <= 1e308 for v in (p["x_mm"], p["y_mm"])):
                return None
            self._warned_no_pick = False
            return float(p["x_mm"]), float(p["y_mm"])
        return None

    def _note_no_pick(self) -> None:
        """Лог раз на переход: нет координаты забора (обычно не загружена калибровка)."""
        if not self._warned_no_pick:
            self._ctx.log_info(
                "WordLayoutPlugin: нет pick_xy (калибровка?) — диск не беру, слот не занимаю "
                "(require_pick=True). Прогони визард / поставь require_pick=False для демо без робота"
            )
            self._warned_no_pick = True

    # ------------------------------------------------------------------ #
    # ВОЗВРАТ на ленту
    # ------------------------------------------------------------------ #

    def _maybe_return(self, item: dict) -> dict | None:
        """Сигнал «вернуть на ленту» → задания возврата всех заполненных слотов + сброс.

        Срабатывает на ФРОНТЕ сигнала (раз на нажатие): сигнал приходит одним item
        (кнопка пульта/телефона, ключ = имя исходного порта), держим взвод между сигналами.
        Возвращаем то, что РЕАЛЬНО выложено (заполненные слоты) — даже если слово не готово.
        После выдачи — сброс раскладки (можно вводить новое слово; робот доедет очередь сам).
        """
        src = self._reg.return_trigger_source
        if not src:
            return None
        fired = item.get(src)
        if fired is None or fired is False:
            self._return_armed = True  # сигнала нет → взвестись на следующий
            return None
        if not self._return_armed:
            return None  # тот же сигнал ещё держится — не повторяем
        self._return_armed = False

        if self._assembler.busy:
            if not self._return_intent and not any(s.returning for s in self._assembler.slots):
                return self._defer_return(item)
            return item
        jobs = self._build_return_jobs()
        if not jobs:
            self._ctx.log_info("WordLayoutPlugin: сигнал возврата, но возвращать нечего (нет выложенных)")
            return None

        self._ctx.log_info(f"WordLayoutPlugin: возврат {len(jobs)} букв на ленту")
        for job in jobs:
            key = self._progress.allocate()
            job.update(job_id=key, run_token=self._progress.token)
            self._assembler.begin_return(job["slot"], key)
            self._progress.reserve(key, "return_job")
        self._reg.done = False
        self._reg.next_letter = self._assembler.next_letter
        # Раскладка взводится заново для нового слова.
        self._armed = True
        self._settle = 0
        self._cur_label = ""
        self._sync_progress()
        return {**item, self._reg.return_jobs_key: jobs}

    def _defer_return(self, item: dict) -> dict:
        p = self._progress
        # Ответ об отсутствии позиций действует только до следующего фронта.
        p.return_batch = None
        self._return_id += 1
        candidates = [
            dict(
                slot=i,
                char=s.char,
                x_mm=s.x_mm,
                y_mm=s.y_mm,
                z_mm=self._sig[-1],
                job_id=p.allocate(),
                placement=s.job_id,
            )
            for i, s in enumerate(self._assembler.slots)
            if s.state in ("#", "r")
        ]
        # От фронта до последнего возможного DONE по профилю укладки.
        until = time.time() + self._reg.placement_queue_timeout_s + self._reg.placement_outcome_timeout_s
        intent = dict(
            owner=p.owner,
            arm=p.arm,
            run_token=p.token,
            generation=self._reg.generation,
            intent_id=self._return_id,
            until=until,
            candidates=candidates,
        )
        self._return_intent = intent
        self._wait_for(self._reg.pending_word, "return")
        return {**item, "return_intent": dict(intent, candidates=[dict(c) for c in candidates])}

    def _cancel_intent(self) -> None:
        self._return_intent = None
        self._progress.return_batch = None
        if self._reg.pending_action == "return":
            self._wait_for("", "")

    def _advance_return(self) -> None:
        intent, p = self._return_intent, self._progress
        if not intent:
            return
        if self._closed or p.blocked or p.paused or time.time() >= intent["until"]:
            self._cancel_intent()
            return
        if p.pending:
            return
        if p.return_batch is not None:
            self._cancel_intent()
            return
        if not p.ready(time.time()):
            return
        jobs = []
        for c in intent["candidates"]:
            if self._assembler.slots[c["slot"]].filled:
                self._assembler.begin_return(c["slot"], c["job_id"])
                p.reserve(c["job_id"], "return_job")
                jobs.append({k: c[k] for k in ("slot", "char", "job_id")})
        batch = {k: v for k, v in intent.items() if k != "candidates"}
        batch.update(
            jobs=jobs,
            execution_epoch=p.cursors["execution"].epoch,
            execution_last=p.cursors["execution"].last,
            transfer_epoch=p.cursors["transfer"].epoch,
        )
        if not jobs:
            self._cancel_intent()
            p.return_batch = batch
        elif self._release:
            intent["checkpoint"] = (self._release, batch)
        else:
            p.return_batch = batch
        self._sync_progress()

    def _build_return_jobs(self) -> list[dict]:
        """Позы возврата для всех заполненных слотов: координата слота + Z (откуда забрать)."""
        jobs: list[dict] = []
        for idx, s in enumerate(self._assembler.slots):
            if s.filled:
                jobs.append(
                    {
                        "x_mm": s.x_mm,
                        "y_mm": s.y_mm,
                        "z_mm": self._sig[-1],
                        "slot": idx,
                        "char": s.char,
                    }
                )
        return jobs

    def _build_assembler(self, word: str) -> tuple[WordAssembler, list[geometry.Point]]:
        """Собрать матчер по текущему режиму раскладки (шаг от первого / между first-last)."""
        cells = geometry.parse_word(word, int(self._reg.word_gap_slots))
        first = (self._reg.first_x, self._reg.first_y)
        if self._reg.use_pitch:
            pitch = float(self._reg.pitch_mm) or 2.0 * float(self._reg.disk_radius_mm)
            positions = geometry.pitch_positions(first, self._reg.line_angle_deg, pitch, cells)
        else:
            positions = geometry.slot_positions(first, (self._reg.last_x, self._reg.last_y), cells)
        letters = [c for c in cells if c is not None]
        slots = [Slot(ch, x, y) for ch, (x, y) in zip(letters, positions)]
        return WordAssembler(slots), positions

    def _skip_while_waiting(self, item: dict) -> None:
        pred, tid = self._top_pred(item), self._disk_id(item)
        if tid is not None:
            self._taken_track = tid
        elif pred is not None:
            self._cur_label = pred["label"]
            self._armed = False
        self._trig_armed = False
        if self._reg.use_trigger:
            self._blocked_trigger = bool(item.get(self._reg.trigger_source))
        count = len(self._progress.pending)
        reason = f"смена слова ждёт завершения заданий ({count})" if count else "требуется освободить площадку"
        self._note_skip_guarded(item, reason)

    def _refresh_request(self) -> None:
        changed = self._reg.target_word != self._own_word
        if (self._assembler is not None or changed) and not self._progress.migration and not self._closed:
            word = self._resolve_word({})
            if word.strip():
                self._ensure_assembler(word, self._word_src)

    def _ensure_assembler(self, word: str, src: str = "", *, return_edge: bool = False) -> bool:
        """Пересобрать матчер при смене слова или геометрии линии. ``src`` — источник слова (журнал)."""
        sig = (
            _norm(word),
            self._reg.use_pitch,
            self._reg.first_x,
            self._reg.first_y,
            self._reg.line_angle_deg,
            self._reg.pitch_mm,
            self._reg.last_x,
            self._reg.last_y,
            self._reg.disk_radius_mm,
            self._reg.word_gap_slots,
            float(self._reg.place_z_mm),
        )
        if self._requested_sig != sig:
            self._requested_sig = sig
            self._reg.request_id += 1
            self._dirty = True
        if self._return_intent and not self._progress.blocked:
            return self._wait_for(sig[0] if sig != self._sig else "", "return")
        if sig == self._sig and not self._needs_clearance and not self._progress.blocked:
            if self._reg.pending_action:
                self._wait_for("", "")
            return True
        if self._assembler is not None:
            if self._progress.blocked:
                return self._wait_for(sig[0], "recovery")
            occupied = self._assembler.filled_count
            # При правке геометрии и при запросе возврата сохраняем исходные позы.
            if not occupied:
                self._needs_clearance = False
            elif return_edge or sig[1:] != self._sig[1:] or any(s.returning for s in self._assembler.slots):
                self._needs_clearance = True
            if self._assembler.busy:
                return self._wait_for(sig[0], "jobs")
            if self._needs_clearance:
                return self._wait_for(sig[0], "clearance")
        assembler, positions = self._build_assembler(word)
        # Старые значения — ДО пересборки: нужны для строки журнала о смене слова.
        old_sig = self._sig
        old_norm = self._reg.word_norm
        old_filled = self._assembler.filled_count if self._assembler else 0
        old_total = self._reg.slots_total
        self._sig = sig
        self._assembler = assembler
        self._reg.generation += 1
        self._wait_for("", "")
        self._reg.word_norm = "".join(s.char for s in self._assembler.slots)
        self._reg.slots_total = self._assembler.total
        self._reg.slots_filled = 0
        self._reg.next_letter = self._assembler.next_letter
        self._reg.done = False
        self._reg.spacing_warn = geometry.min_spacing(positions) < 2.0 * float(self._reg.disk_radius_mm)
        self._sync_progress()
        # Смена слова не является новым диском.
        self._settle = 0
        # Первая сборка, смена слова (с источником) и смена геометрии — в журнал.
        if old_sig is None:
            self._ctx.log_info(f"WordLayoutPlugin: слово '{self._reg.word_norm}' (источник: {src})")
        elif sig[0] != old_sig[0]:
            self._ctx.log_info(
                f"WordLayoutPlugin: смена слова '{old_norm}' → '{self._reg.word_norm}' "
                f"(источник: {src}) — ячейки с нуля (было заполнено {old_filled}/{old_total})"
            )
        else:
            self._ctx.log_info(
                f"WordLayoutPlugin: геометрия ячеек изменена — ячейки с нуля (было заполнено {old_filled}/{old_total})"
            )
        if self._reg.spacing_warn:
            self._ctx.log_info(
                f"WordLayoutPlugin: ВНИМАНИЕ — слоты теснее диаметра диска "
                f"({2.0 * self._reg.disk_radius_mm:.0f} мм), диски могут наложиться"
            )
        return True

    def _wait_for(self, word: str, action: str) -> bool:
        if (word, action) != (self._reg.pending_word, self._reg.pending_action):
            self._reg.pending_word, self._reg.pending_action = word, action
            self._dirty = True
        return False

    def _top_pred(self, item: dict) -> dict | None:
        """Топ-1 уверенное предсказание (label/angle_deg/angle_valid) или None."""
        preds = item.get(self._reg.predictions_source)
        if not isinstance(preds, list) or not preds:
            return None
        top = preds[0]
        if not isinstance(top, dict) or not top.get("label"):
            return None
        if top.get("below_threshold"):  # ml_inference: ниже СВОЕГО порога — робот диск не берёт
            return None
        # not (>=), а не `<`: NaN-уверенность не должна проходить как «уверенная»
        if not (float(top.get("confidence", 1.0)) >= float(self._reg.min_confidence)):
            return None
        return {
            "label": str(top["label"]),
            "angle_deg": float(top.get("angle_deg", 0.0)),
            "angle_valid": bool(top.get("angle_valid", False)),
        }

    def _disk_id(self, item: dict) -> object | None:
        """Идентичность диска: ``sidecar.track_id`` (ставит center_crop) или None."""
        sidecar = item.get("sidecar")
        if isinstance(sidecar, dict):
            return sidecar.get("track_id")
        return None

    def _should_take(self, pred: dict | None, tid: object | None) -> bool:
        """Брать ли этот диск сейчас. Триггер-режим — по сигналу; авто — новый диск.

        Авто, два режима. С ``tid`` (sidecar.track_id): новый диск = новый id, дедуп по id —
        два одинаковых диска подряд берутся оба. Без ``tid``: «новый диск» = сменилась буква
        ИЛИ перед ним была пауза (нет диска). Дедуп по букве защищает от повтора одного диска
        во многих кадрах (непрерывный тракт); смена буквы взводит сразу (триггерный тракт даёт
        ~1 кадр на диск, без пауз между разными буквами). settle_frames>1 — подавить разовый
        misread (ОСТОРОЖНО: в тракте «1 кадр на диск» ставь 1, иначе диск не возьмётся).
        В id-режиме ``_armed`` не читается; пауза без id ``_taken_track`` не трогает.
        """
        if self._reg.use_trigger:
            if self._trig_armed and pred is not None:
                self._trig_armed = False
                return True
            return False

        # id-режим: сравнение `is not None`, а не по истинности — id 0 допустим.
        if tid is not None:
            if tid != self._cur_track:  # новый диск
                self._cur_track = tid
                self._settle = 0
                self._cur_label = ""
            if tid == self._taken_track:  # этот диск уже взят (задание выдано или пропуск)
                return False
            if pred is None:
                self._settle = 0
                self._cur_label = ""
                return False
            if pred["label"] != self._cur_label:  # смена буквы внутри диска — без перевзвода
                self._cur_label = pred["label"]
                self._settle = 1
            else:
                self._settle += 1
            if self._settle >= max(1, int(self._reg.settle_frames)):
                self._taken_track = tid
                self._settle = 0
                return True
            return False

        # Пауза (нет диска/слабый) → взвестись, ждать следующий диск.
        if pred is None:
            self._armed = True
            self._settle = 0
            self._cur_label = ""
            return False
        # Сменилась буква → новый диск: взвестись и начать счёт стабильности заново.
        if pred["label"] != self._cur_label:
            self._cur_label = pred["label"]
            self._settle = 1
            self._armed = True
        else:
            self._settle += 1
        if not self._armed:
            return False
        if self._settle >= max(1, int(self._reg.settle_frames)):
            # Берём диск один раз; до прихода другой буквы/паузы повторно не берём.
            self._armed = False
            self._settle = 0
            return True
        return False

    def _mask(self) -> str:
        """Маска собранного слова: буква заполненной ячейки, ``·`` (U+00B7) — пустая."""
        if self._assembler is None:
            return ""
        return "".join(s.char if s.filled else "·" for s in self._assembler.slots)

    def _sync_progress(self) -> None:
        """Обновить маску и сразу опубликовать прогресс (на решении, а не раз в секунду).

        Ставит ``_last_publish``, чтобы периодический тик ``process()`` не дублировал публикацию.
        """
        if self._assembler is not None:
            self._reg.slots_filled = self._assembler.filled_count
            self._reg.done = self._assembler.done
            self._reg.next_letter = self._assembler.next_letter
            self._reg.cells = "".join(s.state for s in self._assembler.slots)
        self._reg.last_job_outcome = self._progress.last_outcome
        self._reg.in_flight = len(self._progress.pending)
        self._reg.hold_reason = self._progress.fault
        self._reg.recovery_required = bool(self._progress.fault)
        self._reg.assembled = self._mask()
        self._dirty = True
        self._last_publish = time.monotonic()

    def _report_fault(self, cause: Exception | None = None) -> None:
        """Первый инцидент удержания регистрируется даже при потере канала состояния."""
        with self._lock:
            fault = self._progress.fault if not self._reported_fault else ""
            if fault:
                self._reported_fault = True
                key = self._progress.fault_job
                detail = self._progress.fault_detail or fault
                self._sync_progress()
        if fault:
            self._ctx.health.report_error(
                cause or RuntimeError(f"Раскладка остановлена: {detail}, job={key}"),
                context="word_layout.outcomes",
                device_id=self._progress.subject,
                throttle=0.0,
                job_id=key,
                reason_code=fault,
            )
            self._ctx.record_metric("operation.holds", tags={"reason": fault})

    def _publish_state(self) -> None:
        """Опубликовать прогресс раскладки в StateStore (для дашборда/дисплея)."""
        self._report_fault()
        if self._state_proxy is None:
            return
        with self._lock:
            if self._publishing:
                return
            self._publishing = True
        while True:
            with self._lock:
                if not self._dirty:
                    self._publishing = False
                    return
                self._dirty = False
                snapshot = self._snapshot()
            try:
                self._state_proxy.merge(f"processes.{self._ctx.process_name}.state.word_layout", snapshot)
            except Exception:
                with self._lock:
                    self._dirty = True
                    self._publishing = False
                raise

    def _snapshot(self) -> dict:
        return {
            "word": self._reg.word_norm,
            "generation": self._reg.generation,
            "recovery_id": self._recovery_id,
            "last_recovery_id": self._progress.last_recovery_id,
            "request_id": self._reg.request_id,
            "pending_word": self._reg.pending_word,
            "pending_action": self._reg.pending_action,
            "pending_jobs": self._reg.in_flight,
            "in_flight": self._reg.in_flight,
            "hold_reason": self._reg.hold_reason,
            "recovery_required": self._reg.recovery_required,
            "outcome_fault": self._progress.fault,
            "fault_job_id": self._progress.fault_job,
            "slots_state": self._reg.cells,
            "cells": self._reg.cells,
            "last_job_outcome": self._reg.last_job_outcome,
            "late_outcomes": list(self._progress.late_outcomes),
            "conflicting_outcomes": list(self._progress.conflict),
            "slots_total": self._reg.slots_total,
            "slots_filled": self._reg.slots_filled,
            "next_letter": self._reg.next_letter,
            "assembled": self._reg.assembled,
            "last_label": self._reg.last_label,
            "last_angle_deg": self._reg.last_angle_deg,
            "last_correction_deg": self._reg.last_correction_deg,
            "jobs_emitted": self._reg.jobs_emitted,
            "done": self._reg.done,
            "spacing_warn": self._reg.spacing_warn,
        }

    def request_stop(self, ctx: PluginContext) -> None:
        with self._lock:
            self._closed = True
            self._cancel_intent()
            self._progress.blocked = True
        self._wake.set()

    def shutdown(self, ctx: PluginContext) -> None:
        self.request_stop(ctx)
        ctx.log_info(
            f"WordLayoutPlugin: shutdown (выдано {self._reg.jobs_emitted}, "
            f"заполнено {self._reg.slots_filled}/{self._reg.slots_total})"
        )
