"""Мониторинг состояний процессов. Реестр: get_all_process_data() -> ProcessData.

Расширено:
- Приём heartbeat-сообщений от дочерних процессов
- Определение статуса UNRESPONSIVE при отсутствии heartbeat
- Авто-рестарт crashed / unresponsive процессов по RestartPolicy
"""

from __future__ import annotations

import math
import queue
import random
import threading
import time
from collections.abc import Callable
from multiprocessing import Event
from typing import Any

from ...config_module.feature_flags import is_enabled
from ...process_module.health.schema import (
    HealthField,
    HealthStatus,
    health_path,
    known_reason,
    readiness_reasons_are_valid,
)
from ...worker_module import ThreadConfig, ThreadPriority
from ..core.alert_rules import (
    DEFAULT_RULES,
    AlertRule,
    counter_growth,
    counter_rules,
    rules_for_event,
    should_fire,
)
from ..core.restart_policy import RestartPolicy
from ..core.stop_budget import EXIT_SURVIVORS

#: Причина пере-инициации рестарта watchdog'ом H3 (рестарт тихо не подтвердился).
#: Каскад NEW-6b на этой причине НЕ повторяется — см. _try_auto_restart.
_REASON_RESTART_NOT_CONFIRMED = "restart-not-confirmed"

#: Шаг лесенки induced-рестартов каскада (NEW-6b): i-й член группы стартует на
#: i*шаг позже — сохраняет топо-порядок и не отдаёт message_processor PM под burst.
_CASCADE_STAGGER_SEC = 0.05

_CUSTOM_EXCLUDE_KEYS = frozenset(
    {
        "stop_event",
        "pause_event",
        "error_manager",
        "system_ready_event",
        "consumers_ready_event",
        # Ф3.2: per-process ready-event — mp.Event не пиклится через Queue,
        # broadcast состояния обязан его исключать (как прочие сырые события).
        "ready_event",
    }
)


def _state_snapshot_from_process_data(process_data: Any) -> dict[str, Any] | None:
    if not process_data:
        return None
    status = getattr(process_data, "status", None)
    status_str = (
        status.value
        if status is not None and hasattr(status, "value")
        else (str(status) if status is not None else "unknown")
    )
    meta = getattr(process_data, "metadata", None) or {}
    cust = getattr(process_data, "custom", None) or {}
    safe_custom = {
        k: v for k, v in (dict(cust) if isinstance(cust, dict) else {}).items() if k not in _CUSTOM_EXCLUDE_KEYS
    }
    return {
        "status": status_str,
        "metadata": dict(meta) if isinstance(meta, dict) else {},
        "custom": safe_custom,
    }


#: Код заменяющей причины негодного листа готовности (словарь F3, ``process_module/health/codes.py``).
_CODE_LEAF_INVALID = "readiness.leaf_invalid"
#: Не больше стольких имён срезанных ключей в тексте WARNING; имя длиннее ``_DROPPED_NAME_MAX_LEN`` обрезается.
_DROPPED_NAMES_MAX = 8
_DROPPED_NAME_MAX_LEN = 40


class DroppedKeys:
    """Учёт ключей причин листа готовности, срезанных монитором (F4, Л2): счётчик и серия WARNING по процессу.

    ``emit`` — приёмник текста WARNING; монитор подаёт добавление в потокобезопасную очередь, а не запись в журнал:
    :meth:`note` зовётся под ``_readiness_lock``, а замок листов не держит ввод-вывод. Сам класс замка не имеет —
    вызовы :meth:`note` сериализует зовущий (монитор — тем же замком). ``count`` читается без замка (целое).
    """

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        #: Срезано ключей за жизнь экземпляра: ``+len(keys)`` на каждый :meth:`note`.
        self.count = 0
        self._series: dict[str, tuple[str, ...]] = {}  # по одному набору имён на процесс, без пар

    def note(self, process: str, keys: tuple[str, ...]) -> None:
        """Учесть срез одного листа процесса: ``keys`` — имена срезанных ключей всех причин листа (повторы считаются).

        ``emit`` вызывается один раз, когда набор имён непуст и отличается от набора прошлого листа ЭТОГО процесса;
        ``keys == ()`` (чистый лист) серию процесса закрывает. Значений ключей здесь нет — только имена.
        """
        self.count += len(keys)
        if not keys:
            self._series.pop(process, None)
            return
        names = tuple(sorted(set(keys)))
        if self._series.get(process) == names:
            return
        shown = ", ".join(repr(name[:_DROPPED_NAME_MAX_LEN]) for name in names[:_DROPPED_NAMES_MAX])
        more = len(names) - _DROPPED_NAMES_MAX
        tail = f" и ещё {more}" if more > 0 else ""
        process_name = str.__str__(process) if isinstance(process, str) else str(process)
        message = (
            f"Monitor: процесс {process_name[:_DROPPED_NAME_MAX_LEN]!r}: "
            f"срезаны ключи причин листа готовности: {shown}{tail}"
        )
        self._series[process] = names  # серия открыта только после того, как текст сформирован
        self._emit(message)


def normalize_leaf(name: str, raw: dict, drops: DroppedKeys | None = None) -> dict:
    """Лист готовности процесса ``name`` с границы heartbeat: годный — копия, негодный — заменяющий лист.

    Форма (контракт ``readiness()``): ``at`` — конечное число (не ``bool``); ``reasons`` — список причин, каждая годна
    по ``readiness_reasons_are_valid`` (``node`` / ``severity`` / ``reason`` / ``source`` — ``str``, ``severity`` из
    шкалы, текст и число причин ограничены; те же правила и константы у отправителя-ребёнка); ``ready`` и ``paused`` —
    ``bool``, если присутствуют. Негодна одна причина — негоден весь лист: контракт нарушен, остальным причинам такого
    листа верить нельзя (отправитель сам обрезает и приводит поля, так что годный лист этого правила не касается).
    Негодная форма даёт лист ``ready: false`` с одной причиной ``failure`` / ``report`` «лист готовности негоден:
    <процесс>» (``code: readiness.leaf_invalid``) и ``at`` = сейчас (значений входа в причине нет): процесс
    ``not_ready``, но оценка остальных процессов не падает на чужом мусоре (fix-B3, F1). ``paused`` у заменяющего листа
    ложен: остановку мусорный лист подтвердить не может.

    F4: у годного листа каждая причина проходит ``known_reason`` — остаются четыре обязательных ключа и годные
    ``code`` / ``subject``; лишние и негодные необязательные срезаются (защита от чужого или будущего отправителя,
    12 §3.5 п.3: лист не отвергается). Срез учитывает ``drops`` (``None`` — срез без учёта); заменяющий лист серию
    не трогает. Чистая по ``raw``: ничего не пишет, ``raw`` не меняет; журнал — дело зовущего (``drops.emit``).
    """
    at = raw.get("at")
    reasons = raw.get("reasons", [])
    valid = (
        type(at) in (int, float)
        and math.isfinite(at)
        and readiness_reasons_are_valid(reasons)
        and type(raw.get("ready", False)) is bool
        and type(raw.get("consumers_ready", False)) is bool
        and type(raw.get("paused", False)) is bool
    )
    if valid:
        try:
            leaf = dict(raw)
            cut: list[str] = []
            if "reasons" in raw:
                known: list[dict] = []
                for reason in reasons:
                    kept, dropped = known_reason(reason)
                    known.append(kept)
                    cut.extend(dropped)
                leaf["reasons"] = known
            if drops is not None:
                drops.note(name, tuple(cut))
            return leaf
        except Exception:  # noqa: BLE001 — враждебный ключ причины (бросающий ``__eq__``) = негодный лист, не падение приёма
            pass
    reason = {
        "node": name,
        "severity": "failure",
        "reason": f"лист готовности негоден: {name}",
        "source": "report",
        "code": _CODE_LEAF_INVALID,
    }
    return {"ready": False, "reasons": [reason], "paused": False, "at": time.time()}


class ProcessMonitor:
    """Монитор процессов: отслеживание состояний, heartbeat, авто-рестарт.

    Args:
        process_manager_process: Ссылка на ProcessManagerProcess (оркестратор)
        poll_interval: Интервал опроса состояний (секунды)
        heartbeat_timeout: Таймаут heartbeat — если процесс не присылал
            heartbeat дольше этого времени, он считается UNRESPONSIVE
        restart_policy: Политика авто-рестарта (None = default RestartPolicy)
    """

    def __init__(
        self,
        process_manager_process,
        poll_interval: float = 0.5,
        heartbeat_timeout: float = 15.0,
        restart_policy: RestartPolicy | None = None,
    ):
        self.process = process_manager_process
        self.poll_interval = poll_interval
        self.heartbeat_timeout = heartbeat_timeout
        self.restart_policy = restart_policy or RestartPolicy()
        self.previous_states: dict[str, dict[str, Any]] = {}
        self._survivors_reported: set[tuple[str, int | None]] = set()
        # _monitoring — реальный run/pause gate цикла (loop его проверяет). stop()
        # ставит False → цикл паузится (НЕ убивает воркер), start() → True + resume.
        self._monitoring = False
        # Воркер state_monitor создаётся РОВНО один раз (первый start); повторные
        # start() (resume после паузы на replace_blueprint) лишь снимают паузу —
        # иначе плодились бы дубли воркера.
        self._worker_created = False

        # Heartbeat: время последнего heartbeat от каждого процесса
        self._last_heartbeat: dict[str, float] = {}

        # Task 1.3 system-run-state: последний снимок готовности каждого процесса — поле ``readiness``
        # heartbeat-сообщения (``{ready, reasons, paused, at}``, Task 1.2). Пишет message_processor
        # (``_on_heartbeat_received``), читает PM на такте монитора и в ``system.run.start`` через
        # ``readiness_snapshot()``. Лист в слое НЕ мутируется — каждый heartbeat кладёт новый dict; замок
        # листовой (держится только на копию/запись, никогда не на ожидание).
        self._readiness: dict[str, dict] = {}
        self._readiness_lock = threading.Lock()
        # F4 (Л2): ключи причин листа, срезанные ``normalize_leaf``. ``leaf_drops.note`` зовётся под ``_readiness_lock``
        # и только кладёт текст WARNING в очередь; в журнал её сливает ``_flush_leaf_warnings`` ПОСЛЕ выхода из замка.
        self._leaf_warnings: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.leaf_drops = DroppedKeys(self._leaf_warnings.put)

        # Task 1.7c: воплощение процесса. ``{имя: pid воплощения на момент РЕШЕНИЯ о рестарте}`` — процесс
        # «перезапускается» с решения супервизора (``_try_auto_restart`` / ``_cascade_restart``) или ручного
        # ``process.restart`` до первого heartbeat НОВОГО воплощения (``pid`` heartbeat == pid реестра, != pid решения).
        # Пока имя здесь, лист готовности НЕ принимается: heartbeat старого воплощения (оживший процесс, поздний
        # heartbeat после исполнения рестарта) не делает лист «свежим» и не даёт ``recovered``. Источник правды —
        # здесь; PM читает копию вместе с листами (``readiness_view``). Под ``_readiness_lock``: листы и пометка —
        # один снимок.
        self._restarting: dict[str, int | None] = {}

        # Статус воркеров: последние данные из heartbeat per process
        # Ключ — имя процесса, значение — dict[worker_name, worker_status_dict]
        self._workers_status: dict[str, dict] = {}

        # Время первого появления процесса в статусе "running" — для uptime.
        # Сбрасывается при остановке/удалении процесса.
        self._first_seen: dict[str, float] = {}

        # Авто-рестарт: история меток рестарта per process (time.monotonic()).
        # Раньше был пожизненный int-счётчик; теперь список меток, чтобы окно
        # стабильности window_sec могло протухать старые попытки (защита от
        # вечной flap-петли). count = число меток В ОКНЕ (см. _try_auto_restart).
        self._restart_history: dict[str, list[float]] = {}

        # Ф3.6: время (time.monotonic()), с которого процесс непрерывно "running".
        # Стабильная работа дольше window_sec → авто-reset истории рестартов
        # (_maybe_reset_on_stable). Монотонное время — окно не должно зависеть
        # от системных часов. Сбрасывается когда процесс уходит из "running".
        self._running_since: dict[str, float] = {}

        # Отложенные рестарты: {name: monotonic-время, когда пора}. Диспатчатся
        # из цикла (после backoff) IPC-командой в PM — НЕ исполняются на потоке
        # монитора (Task 3.1: гонка с apply_topology исключена).
        self._pending_restarts: dict[str, float] = {}

        # Ф4-добор (авто-рестарт-всех + громкая наблюдаемость): имена, которым
        # запланирован авто-рестарт и которые ещё не вернулись к жизни. Возврат
        # heartbeat (self._last_heartbeat снова не None после сброса при рестарте)
        # → событие "recovered". Снимается при give-up и forget_process.
        self._pending_recovery: set[str] = set()

        # H3 (Ф4-добор): дедлайн (monotonic) восстановления для каждого имени в
        # _pending_recovery. Если рестарт тихо провалился (path A: restart_process
        # вернул False и снял процесс с реестра; path B: send рестарта не ушёл) —
        # heartbeat не вернётся, _pending_recovery не снимется. Watchdog по
        # истечении дедлайна пере-инициирует _try_auto_restart (ретрай в окне
        # политики → в итоге громкий give-up). Закрывает тихую дыру живучести.
        self._recovery_deadline: dict[str, float] = {}

        # H4 (Ф4-добор): имена, по которым супервизор ОКОНЧАТЕЛЬНО сдался (give-up).
        # Гейт против restart-шторма health-рестарта: монитор сам пишет
        # health.status=failed на give-up, а H4 читает health.status — без этого
        # гейта дал бы бесконечную петлю. Снимается только при health.status=ok
        # (истинное выздоровление) или forget_process.
        self._given_up: set[str] = set()
        # NEW-6b: имена, чей рестарт запланирован КАСКАДОМ (induced), а не своим отказом.
        # Пока имя здесь, его heartbeat не считается 'recovered' (он и не падал) —
        # иначе снялся бы watchdog H3 у рестарта, который всё равно будет исполнен.
        # Снимается при диспатче (рестарт пошёл) и в forget_process (switch).
        self._induced_restarts: set[str] = set()
        # NEW-7 alerting: правила + антидребезг + база счётчиков.
        # {(rule, process): monotonic} последнего срабатывания; {(rule, process): int} базы.
        self._alert_rules: tuple[AlertRule, ...] = DEFAULT_RULES
        self._alert_last_fired: dict[tuple[str, str], float] = {}
        self._counter_baseline: dict[tuple[str, str], int] = {}

        # Замок текущей итерации цикла: stop(wait=True) дожидается его
        # освобождения — после возврата stop() ни одна проверка/рестарт
        # монитора не в полёте (синхронная пауза перед hot-swap).
        self._iteration_lock = threading.Lock()

        # Периодический полный broadcast: счётчик и интервал итераций
        self._full_broadcast_counter: int = 0
        self._full_broadcast_interval: int = 20  # каждые 20 итераций (~10с при poll_interval=0.5)

    def start(self):
        if self._monitoring:
            self.process._log_warning("Monitor already running")
            return

        # Resume после паузы (replace_blueprint глушит монитор на время горячей
        # замены процессов): перезапускаем heartbeat-таймер для уже известных
        # процессов. Иначе простой паузы (секунды на spawn/stop) засчитается как
        # пропущенные heartbeat → ложный UNRESPONSIVE → при disabled-policy
        # shutdown всей системы (крах GUI по SIGTERM), при enabled — авто-рестарт.
        if self._last_heartbeat:
            resume_ts = time.time()
            for name in self._last_heartbeat:
                self._last_heartbeat[name] = resume_ts

        self._monitoring = True

        # Воркер цикла создаём один раз; повторный start() — это resume (снятие
        # паузы через _monitoring), а не новый воркер.
        if not self._worker_created:
            self.process._log_info("Starting process state monitor")
            self._register_heartbeat_handler()
            self.process.worker_manager.create_worker(
                "state_monitor",
                self._monitoring_loop,
                ThreadConfig(priority=ThreadPriority.NORMAL),
                auto_start=True,
            )
            self._worker_created = True
        else:
            self.process._log_info("Resuming process state monitor")

    def stop(self, wait: bool = True, timeout: float = 10.0):
        """Пауза цикла (НЕ убийство воркера).

        ``_monitoring=False`` → цикл встаёт на idle и НЕ выполняет
        ``_check_heartbeats`` — на время hot-swap это исключает ложный
        UNRESPONSIVE по застывшим heartbeat.

        Task 3.1: пауза СИНХРОННАЯ — ``wait=True`` дожидается завершения
        текущей итерации (``_iteration_lock``). Раньше stop() был только
        флагом: итерация в полёте (включая авто-рестарт) продолжалась
        ПАРАЛЛЕЛЬНО с apply_topology и могла воскресить процесс старой
        топологии посреди замены.

        Args:
            wait: дождаться завершения текущей итерации цикла.
            timeout: максимум ожидания итерации (секунды).
        """
        if not self._monitoring:
            return
        self.process._log_info("Pausing process state monitor")
        self._monitoring = False
        if not wait:
            return
        acquired = self._iteration_lock.acquire(timeout=timeout)
        if acquired:
            self._iteration_lock.release()
        else:
            self.process._log_warning(f"Monitor: текущая итерация не завершилась за {timeout}с — пауза НЕ синхронна")

    # ----------------------------------------------------------------
    # Heartbeat: приём сообщений
    # ----------------------------------------------------------------

    def _register_heartbeat_handler(self) -> None:
        """Зарегистрировать обработчик heartbeat в роутере ProcessManager-а.

        Сообщения с command='heartbeat' будут обработаны _on_heartbeat_received
        через стандартный event_dispatcher (вызывается из SystemThreads._message_processing_loop).
        """
        if not self.process.router_manager:
            self.process._log_warning("RouterManager недоступен — heartbeat handler не зарегистрирован")
            return
        self.process.router_manager.register_message_handler(
            "heartbeat",
            self._on_heartbeat_received,
            expects_full_message=True,
        )
        self.process._log_debug("Heartbeat handler зарегистрирован в роутере")

    def _on_heartbeat_received(self, msg: dict) -> None:
        """Callback: вызывается при получении heartbeat-сообщения от дочернего процесса.

        Помимо обновления таймера heartbeat, обрабатывает поле status:
        - "paused"  → процесс сообщает о паузе; обновляем previous_states и
                      рассылаем status_changed чтобы GUI отобразил жёлтый цвет
        - "running" → процесс вернулся из паузы; аналогично обновляем статус
        """
        sender = msg.get("sender")
        ts = msg.get("timestamp")
        if not sender:
            return

        # fix-B (M3): забор воплощения — ОДИН раз на входе. Heartbeat чужого воплощения (поздний heartbeat старого
        # pid) не трогает ни ``_last_heartbeat``, ни статус, ни лист, ни пометку «перезапускается».
        # Task 1.3: снимок готовности процесса. Свежесть судится по ``readiness["at"]`` (время расчёта
        # снимка наблюдателем), а не по ``_last_heartbeat``: живой heartbeat при мёртвом потоке-наблюдателе
        # не должен выглядеть «готов». Поля нет (старый ребёнок / процесс без наблюдателя) — прежний лист
        # не трогаем: он состарится по ``at`` и PM увидит «нет отчёта о готовности».
        readiness = msg.get("readiness")
        if readiness is not None and not isinstance(readiness, dict):
            readiness = {}  # поле есть, но не dict — негодный лист (``normalize_leaf``), а не «поля нет»
        stamp = ts if isinstance(ts, (int, float)) else time.time()
        admitted = self._admit_heartbeat(sender, msg.get("pid"), readiness, stamp)
        self._flush_leaf_warnings()  # сразу после выхода из замка листов, до остального разбора (F4, Л2)
        if not admitted:
            return

        # Сохраняем данные о воркерах процесса (для legacy full-status broadcast).
        # Телеметрию (per-worker + агрегат fps/latency) в дерево здесь НЕ публикуем:
        # каждый процесс делает это сам (self-publish — ProcessHeartbeat.
        # _publish_telemetry_to_tree). Heartbeat ProcessManager-у нужен только для
        # liveness/timeout и переходов paused/running. См.
        # plans/telemetry-self-publish-redesign.md (Task 2).
        workers = msg.get("workers_status")
        if workers and isinstance(workers, dict):
            self._workers_status[sender] = workers

        # Обрабатываем статус из heartbeat (paused / running)
        reported_status = msg.get("status")
        if reported_status in ("paused", "running"):
            prev = self.previous_states.get(sender)
            prev_status = (prev or {}).get("status", "unknown")
            # Обновляем только если статус реально изменился
            if prev_status != reported_status:
                snap = {"status": reported_status, "metadata": {}, "custom": {}}
                self._handle_state_change(sender, prev, snap)
                self.previous_states[sender] = snap.copy()
                self.process._log_debug(f"Heartbeat от '{sender}': статус обновлён {prev_status} → {reported_status}")

    def _admit_heartbeat(self, sender: str, pid: Any, readiness: dict | None, stamp: float) -> bool:
        """Единственная проверка воплощения на входе heartbeat: ``True`` — сообщение текущего воплощения.

        Чужое (``False``) — вызывающий не трогает ни время heartbeat, ни статус:
          * ``pid`` целый, pid реестра известен и не равен ему;
          * процесс «перезапускается» (``_restarting``), а ``pid`` не новое воплощение. Новое — ``pid`` целый, равен
            pid реестра и отличен от pid на момент решения; такой heartbeat снимает пометку. Heartbeat БЕЗ ``pid``
            (старый контракт) в перезапуске пометку не снимает — и принятым не считается (воплощение неизвестно).
        Вне перезапуска heartbeat без ``pid`` принимается как раньше.

        Допуск, снятие пометки, приём листа и запись времени ``_last_heartbeat[sender] = stamp`` — под одним листовым
        замком; ``mark_restarting`` берёт тот же замок и сам сбрасывает время. Пара «допуск + время» атомарна
        относительно пары «пометка + сброс»: принятое ДО решения время решение сотрёт, принятое после — не пройдёт
        допуск. Pid реестра читается ДО замка (реестр свой замок).
        """
        registry_pid = self._registry_pid(sender)
        pid_is_int = type(pid) is int
        with self._readiness_lock:
            if sender in self._restarting:
                if not (pid_is_int and pid == registry_pid and pid != self._restarting[sender]):
                    return False
                del self._restarting[sender]
            elif pid_is_int and registry_pid is not None and pid != registry_pid:
                return False
            elif registry_pid is not None and not pid_is_int and readiness is not None and "inspection" in readiness:
                return False  # live inspection requires the identity of the reporting process
            if readiness is not None:
                leaf = normalize_leaf(sender, readiness, self.leaf_drops)
                previous = self._readiness.get(sender, {})
                # Readiness pushes and normal heartbeats can overtake each other.
                # An older capture acknowledgement cannot undo a newer revocation.
                guarded = {"inspection", "consumers_ready"}
                if not (guarded.intersection(leaf) or guarded.intersection(previous)) or leaf["at"] >= previous.get(
                    "at", 0
                ):
                    self._readiness[sender] = leaf
            self._last_heartbeat[sender] = stamp
        return True

    def _flush_leaf_warnings(self) -> None:
        """Записать в журнал накопленные WARNING о срезанных ключах листов; зовётся ВНЕ ``_readiness_lock``."""
        while True:
            try:
                text = self._leaf_warnings.get_nowait()
            except queue.Empty:
                return
            self.process._log_warning(text)

    def _registry_pid(self, process_name: str) -> int | None:
        """pid процесса в реестре PM (``None`` — нет записи / не стартован / сбой опроса)."""
        registry = getattr(self.process, "_process_registry", None)
        try:
            proc = registry.get_process_by_name(process_name) if registry is not None else None
            pid = getattr(proc, "pid", None)
        except Exception:  # noqa: BLE001 — сбой опроса реестра: pid неизвестен, пометка не снимется по догадке
            return None
        return pid if type(pid) is int else None

    def mark_restarting(self, process_name: str) -> None:
        """Процесс «перезапускается»: решение о рестарте принято (или идёт ручной ``process.restart``).

        Запоминает pid воплощения ДО рестарта и снимает его лист (одним замком): новое воплощение не наследует отчёт
        прежнего, а лист прежнего поздно приходящий heartbeat не вернёт. Повторное решение перезаписывает pid
        текущим pid реестра (прежний рестарт уже исполнен — убить предстоит и его воплощение).
        """
        pid = self._registry_pid(process_name)
        with self._readiness_lock:
            self._restarting[process_name] = pid
            self._readiness.pop(process_name, None)
            self._last_heartbeat.pop(process_name, None)  # база heartbeat — с той же пометкой (N1: атомарно с допуском)

    def unmark_restarting(self, process_name: str) -> None:
        """Снять пометку «перезапускается» при ПРОВАЛЕ замены воплощения (fix-B3, F4).

        У пометки два владельца исхода: успех снимает первый heartbeat нового pid (``_admit_heartbeat``), провал
        ``restart_process`` — этот метод. Время heartbeat не трогает (``mark_restarting`` уже сбросил базу; живой
        процесс вернёт её следующим heartbeat).
        """
        with self._readiness_lock:
            self._restarting.pop(process_name, None)

    def _is_replaced_incarnation(self, proc: Any) -> bool:
        """Мёртвый ``proc`` — то самое воплощение, которое супервизор решил заменить (его pid в ``_restarting``)."""
        pid = proc.pid
        if type(pid) is not int:
            return False
        with self._readiness_lock:
            return self._restarting.get(proc.name) == pid

    def readiness_view(self) -> tuple[dict[str, dict], frozenset[str]]:
        """Один снимок под одним замком: ``(листы, имена «перезапускается»)`` (Task 1.7c)."""
        with self._readiness_lock:
            return dict(self._readiness), frozenset(self._restarting)

    def readiness_snapshot(self) -> dict[str, dict]:
        """Копия карты ``{процесс: лист readiness}`` под листовым замком (Task 1.3).

        Копия внешнего dict достаточна: лист каждого процесса заменяется целиком, не мутируется.
        Оценку (``run_state.evaluate``) вызывающий делает уже ВНЕ замка.
        """
        with self._readiness_lock:
            return dict(self._readiness)

    def _forget_readiness(self, process_name: str) -> None:
        """Снять лист готовности: новое воплощение процесса не наследует отчёт прежнего."""
        with self._readiness_lock:
            self._readiness.pop(process_name, None)

    def _publish_state(self, path: str, value: Any) -> None:
        """Опубликовать значение в общий StateStore (если доступен).

        Идёт локально через StateStoreManager ProcessManager (без IPC):
        handle_state_set → store.set → DeltaDispatcher → подписчики (GUI).
        store.set отдаёт дельту только при реальном изменении — спама нет.
        """
        ssm = getattr(self.process, "_state_store_manager", None)
        if ssm is None:
            return
        try:
            ssm.handle_state_set({"data": {"path": path, "value": value, "source": "ProcessMonitor"}})
        except Exception as exc:  # nosec B110 — телеметрия не критична
            self.process._log_debug(f"_publish_state('{path}') failed: {exc}")

    def _emit_supervisor_event(
        self,
        process_name: str,
        event: str,
        *,
        reason: str = "",
        attempt: str | None = None,
        level: str = "warning",
    ) -> None:
        """Ф4-добор: громкое supervisor-событие о жизни процесса.

        Владелец (2026-07-08): авто-рестарт ВСЕХ процессов безопасен ТОЛЬКО если
        каждое падение/рестарт/восстановление/give-up ГРОМКО видно — иначе баг
        прячется за авто-рестартом. Публикует ``processes.<name>.supervisor.*`` в
        StateStore (GUI/подписчики видят поток «упал → рестартится k/N →
        восстановился / сдался») + громкий лог. В Ф5 те же события заберёт
        ObservabilityHub-панель (пока — прямой state-путь).

        ``event`` ∈ {crashed, unresponsive, restarting, recovered, gave_up}.
        **Дедуп crash-loop:** окно give-up (max_retries за window_sec) ограничивает
        всплеск падений ≤N событиями ``restarting`` + одним ``gave_up`` со счётчиком,
        а не потоком из десятков строк.
        """
        base = f"processes.{process_name}.supervisor"
        self._publish_state(f"{base}.event", event)
        self._publish_state(f"{base}.reason", reason)
        if attempt is not None:
            self._publish_state(f"{base}.attempt", attempt)
        self._publish_state(f"{base}.at", time.time())

        parts = [f"[supervisor] {process_name}: {event}"]
        if attempt:
            parts.append(f"(попытка {attempt})")
        if reason:
            parts.append(f"— {reason}")
        msg = " ".join(parts)
        log = getattr(self.process, f"_log_{level}", None) or self.process._log_warning
        log(msg)

        # NEW-7: событийные правила алертинга поверх того же потока событий.
        self._maybe_alert_on_event(process_name, event, reason)

    # ── NEW-7: alerting ──────────────────────────────────────────────────────

    def _maybe_alert_on_event(self, process_name: str, event: str, reason: str) -> None:
        """Поднять алерты по событийным правилам (``gave_up``/``unresponsive``/…).

        Тихо ничего не делает при выключенном ``FW_SUPERVISOR_ALERTS``. Антидребезг —
        per (правило, процесс), см. ``AlertRule.cooldown_sec``.
        """
        if not is_enabled("FW_SUPERVISOR_ALERTS"):
            return
        for rule in rules_for_event(self._alert_rules, event):
            self._fire_alert(rule, process_name, reason or event)

    def _check_counter_alerts(self) -> None:
        """Счётчиковые правила: прирост счётчика в StateStore → алерт (NEW-7).

        Первая проверка только ЗАПОМИНАЕТ базу (алерта нет — иначе счётчик,
        накопленный до старта монитора, дал бы ложную тревогу). Сброс счётчика
        (рестарт процесса) приростом не считается — база просто опускается.

        Путь берётся ПЕРВЫЙ резолвящийся из ``rule.counter_paths`` (имя поля —
        конвенция публикующей стороны: capture-плагин пишет ``drops``). Кандидат
        может нести подстановочный сегмент ``*`` — его разрешает
        :meth:`_read_state_counter` (сумма по писателям, см. её докстроку).

        Известная семантика: база продвигается на каждом замере, поэтому прирост,
        пришедшийся на окно ``cooldown``, НЕ аккумулируется — после окна алерт
        сообщит величину последнего интервала, а не суммарную. Это осознанно:
        цель — «дропы растут прямо сейчас», а не точный учёт потерь (для него есть
        сами счётчики в дереве).
        """
        if not is_enabled("FW_SUPERVISOR_ALERTS"):
            return
        rules = counter_rules(self._alert_rules)
        if not rules:
            return
        for proc in self.process._process_registry.os_processes:
            name = proc.name
            for rule in rules:
                current = None
                for path in rule.paths_for(name):
                    current = self._read_state_counter(path)
                    if current is not None:
                        break
                if current is None:
                    continue
                key = (rule.name, name)
                baseline = self._counter_baseline.get(key)
                growth = counter_growth(baseline, current)
                self._counter_baseline[key] = current
                if baseline is None:
                    continue  # первый замер — только база
                if growth >= rule.min_growth:
                    self._fire_alert(rule, name, f"счётчик вырос на {growth} (сейчас {current})")

    def _read_state_counter(self, path: str) -> int | None:
        """Прочитать счётчик правила: точный путь ИЛИ путь с одним ``*``-сегментом.

        Форма без ``*`` — прежнее поведение (:meth:`_read_state_int`), бит-в-бит.

        Форма с ``*`` (``processes.cam.state.plugins.*.drops``) читает поддерево на
        месте подстановки, берёт КАЖДОГО ребёнка и собирает одноимённые листья.
        **Агрегация — СУММА по писателям, и это решение, а не деталь.** Правило
        «дропы растут» обязано видеть рост у ЛЮБОГО писателя; «первый
        резолвящийся» потерял бы рост второго целиком (писатель A стоит на 5,
        писатель B растёт 0→50 — при выборе первого прирост равен нулю, алерта
        нет). Сумма монотонна по каждому слагаемому: рост любого писателя growth
        поднимает. Цена названа: величина в тексте алерта — суммарная по
        процессу, а не по конкретному плагину; кто именно сыпет, видно в дереве.

        Возвращается ``None``, если поддерева нет, оно пусто, или ни одного
        ЦЕЛОГО листа с нужным именем в нём не нашлось. ``None``, а не ``0``:
        ноль — это измеренное «дропов нет», и он заслонил бы плоских кандидатов
        (``state.drops``), идущих следом в ``counter_paths``.

        Нечисловой лист (``None``, строка, float, bool) в сумму не входит и её
        не отменяет — сосед-писатель с корректным целым остаётся виден. Потолок
        назван: писатель, публикующий ``drops`` дробным, для этого правила
        невидим (контракт счётчика — целое, тот же фильтр, что у
        :func:`counter_growth`).

        Уход писателя (стоп плагина) уменьшает сумму — это СБРОС, и
        :func:`counter_growth` отдаёт на нём ``0``: исчезновение источника не
        должно выглядеть всплеском потерь.

        **Симметричная цена, и она НЕ бесплатна: ПРИХОД писателя даёт ЛОЖНЫЙ
        алерт.** Уход прощён `counter_growth`'ом, приход — нет: новый писатель с
        ненулевым первым значением поднимает сумму скачком, и правило прочтёт это
        как рост. Воспроизведено (ревью Task 1.4, находка 2): база снята при одном
        писателе с ``drops=0``, приезжает второй с ``drops=500`` → алерт «счётчик
        вырос на 500». С ``CapturePlugin`` сегодня недостижимо — он стартует с
        нуля, — но ``RingBuffer.drops_count``
        (``shared_resources_module/buffers/ring_buffer.py``) величина
        КУМУЛЯТИВНАЯ, и такой писатель приедет с ненулевым первым значением.

        Названный потолок, а не недосмотр: лечится базой ПЕР-ПИСАТЕЛЯ (помнить
        предыдущее значение каждого листа и складывать приросты, а не значения),
        и это отдельная задача — она меняет форму ``_counter_baseline``, то есть
        контракт, общий с плоскими кандидатами. Пока цена такая: один ложный
        warning на приход кумулятивного писателя, дальше правило работает верно.
        Сторож — ``TestNewWriterArrival`` в ``test_counter_wildcard_hazards.py``:
        он ПРИШПИЛИВАЕТ сегодняшнее поведение, чтобы починка была видна как смена
        ожидания, а не как случайность.
        """
        if "*" not in path:
            return self._read_state_int(path)
        return self._read_state_int_sum(path)

    def _read_state_int_sum(self, path: str) -> int | None:
        """Сумма целых листьев по одному подстановочному сегменту (см. вызывающего)."""
        segments = path.split(".")
        if segments.count("*") != 1:
            # Двух подстановок механизм не разрешает — молча вернуть None было бы
            # тем самым «правило мертво и не жалуется». Пусть отказ будет громким
            # в логе, а не в дереве: монитор не имеет права падать из-за правила.
            self.process._log_warning(
                f"alert-правило: путь '{path}' содержит не один подстановочный сегмент — не разрешён"
            )
            return None
        idx = segments.index("*")
        if idx == 0:
            # Ведущая ``*`` не даёт префикса, поддерево читать неоткуда — отказ
            # ТОТ ЖЕ громкий. Умирал молча (ревью Task 1.4, находка 5): механизм
            # затевался ровно против «правило мертво и не жалуется», и оставить
            # здесь тихий None значило бы завести ту же дыру внутри её лекарства.
            self.process._log_warning(
                f"alert-правило: путь '{path}' начинается с подстановки — префикса для чтения нет"
            )
            return None
        prefix = ".".join(segments[:idx])
        tail = segments[idx + 1 :]
        subtree = self._read_state_raw(prefix)
        if not isinstance(subtree, dict):
            return None
        total: int | None = None
        for child in subtree.values():
            leaf: Any = child
            for seg in tail:
                if not isinstance(leaf, dict):
                    leaf = None
                    break
                leaf = leaf.get(seg)
            if isinstance(leaf, int) and not isinstance(leaf, bool):
                total = leaf if total is None else total + leaf
        return total

    def _read_state_raw(self, path: str) -> Any:
        """Сырое значение узла локального StateStore (или ``None``): скаляр или поддерево."""
        if not path:
            return None
        ssm = getattr(self.process, "_state_store_manager", None)
        if ssm is None:
            return None
        try:
            resp = ssm.handle_state_get({"data": {"path": path}})
            if resp.get("status") != "ok":
                return None
            return resp.get("value")
        except Exception:  # nosec B110 — чтение счётчика не критично для монитора
            return None

    def _read_state_int(self, path: str) -> int | None:
        """Прочитать целочисленное значение из локального StateStore (или ``None``)."""
        value = self._read_state_raw(path)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _clear_alerts_subtree(self, process_name: str) -> None:
        """Удалить ``system.alerts.<process>`` из StateStore (NEW-7).

        Алерт — не вечная истина: имя, ушедшее из топологии (switch/hot-apply), не
        должно оставлять в дереве critical навсегда. Резидуал (зафиксирован в
        ADR-PMM-021): снятия алерта по ``recovered``/TTL пока нет — только по
        удалению процесса; давность видна по полю ``at``.
        """
        ssm = getattr(self.process, "_state_store_manager", None)
        handler = getattr(ssm, "handle_state_delete", None) if ssm is not None else None
        if handler is None:
            return
        try:
            handler({"data": {"path": f"system.alerts.{process_name}"}})
        except Exception:  # nosec B110 — чистка алертов best-effort, сбой не критичен
            pass

    def _fire_alert(self, rule: AlertRule, process_name: str, reason: str) -> None:
        """Опубликовать алерт (с антидребезгом) в ``system.alerts.*`` + громкий лог.

        Дерево алертов — отдельная ветка ``system.alerts.<process>.<rule>``: это
        supervisor-owned плоскость (как ``processes.<name>.supervisor.*``), она не
        конкурирует с health-поддеревом процесса, которое он публикует своим снапшотом.
        """
        key = (rule.name, process_name)
        now_m = time.monotonic()
        if not should_fire(self._alert_last_fired.get(key), now_m, rule.cooldown_sec):
            return
        self._alert_last_fired[key] = now_m

        base = f"system.alerts.{process_name}.{rule.name}"
        self._publish_state(f"{base}.severity", rule.severity)
        self._publish_state(f"{base}.reason", reason)
        self._publish_state(f"{base}.at", time.time())

        msg = f"[alert:{rule.severity}] {process_name}: {rule.name} — {reason}"
        log = self.process._log_error if rule.severity == "critical" else self.process._log_warning
        log(msg)

    def _publish_uptime(self, all_states: dict[str, dict[str, Any]]) -> None:
        """Опубликовать uptime каждого running-процесса в StateStore.

        first_seen фиксируется при первом появлении статуса "running" и живёт,
        пока процесс не остановится/исчезнет → uptime = now - first_seen.
        """
        now = time.time()
        for pname, snap in all_states.items():
            status = snap.get("status", "unknown")
            if status == "running":
                self._first_seen.setdefault(pname, now)
                uptime = now - self._first_seen[pname]
                self._publish_state(f"processes.{pname}.state.uptime", round(uptime, 1))
            else:
                # Процесс не работает — сбрасываем точку отсчёта.
                self._first_seen.pop(pname, None)

    def _publish_health(self, all_states: dict[str, dict[str, Any]]) -> None:
        """Опубликовать сводное здоровье системы в StateStore (system.health.*).

        Источник для health-меток внизу вкладки «Процессы»:
        - ``system.health.active``  = число процессов в статусе "running".
        - ``system.health.avg_fps`` = среднее ``processes.{p}.state.fps`` по
          running-процессам. fps больше не агрегируется здесь из heartbeat —
          его публикует сам процесс (self-publish), а монитор лишь ЧИТАЕТ
          опубликованное из локального дерева. Нет ни одного fps — НЕ публикуем
          (карточка остаётся «—», не «0»). См. plans/telemetry-self-publish-redesign.md.
        - ``system.health.broken_wires`` = число оборванных wire-проводов (Ф3.5).
          Источник истины — ``ProcessManager._active_wires`` (заполняется
          ``wire.setup``; путь B — GUI ``connect_wire``). Провод broken, если его
          статус помечен ``"broken"`` (окно рестарта/switch) ИЛИ source/target не
          в числе running. При ЖИВОЙ топологии без проводов → 0 (не «константа»,
          а честный ноль). Публикация per-wire статусов — ``_publish_wires``.
        """
        running = [pname for pname, snap in all_states.items() if snap.get("status") == "running"]
        self._publish_state("system.health.active", len(running))

        # avg_fps: читаем self-опубликованный fps каждого running-процесса из
        # локального дерева (guard деления на ноль — не публикуем без данных).
        fps_values: list[float] = []
        ssm = getattr(self.process, "_state_store_manager", None)
        if ssm is not None:
            for pname in running:
                try:
                    resp = ssm.handle_state_get({"data": {"path": f"processes.{pname}.state.fps"}})
                    value = resp.get("value") if resp.get("status") == "ok" else None
                    if isinstance(value, (int, float)) and value > 0:
                        fps_values.append(float(value))
                except Exception:  # nosec B110 — телеметрия не критична
                    pass
        if fps_values:
            self._publish_state("system.health.avg_fps", round(sum(fps_values) / len(fps_values), 2))

        # broken_wires (Ф3.5): реальный счёт из PM._active_wires + per-wire статусы.
        broken_wires = self._publish_wires()
        self._publish_state("system.health.broken_wires", broken_wires)

    def _endpoint_alive(self, name: str) -> bool:
        """OS-liveness endpoint'а провода через ProcessRegistry (не status-снимок).

        Намеренно НЕ полагаемся на статус процесса из state-дерева: после
        graceful stop / restart монитор может не промотировать «stopped»→«running»
        (whitelist промоушена), из-за чего живой (is_alive) процесс ложно
        выглядел бы мёртвым endpoint'ом. Истина — ``proc.is_alive()`` (pid жив).
        """
        reg = getattr(self.process, "_process_registry", None)
        getp = getattr(reg, "get_process_by_name", None) if reg is not None else None
        if not callable(getp):
            return False
        try:
            proc = getp(name)
        except Exception:  # nosec B110 — liveness-проба не критична
            return False
        is_alive = getattr(proc, "is_alive", None)
        return bool(proc is not None and callable(is_alive) and is_alive())

    def _publish_wires(self) -> int:
        """Опубликовать per-wire статусы (``system.wires.<key>.status``) + счёт broken.

        Источник — ``ProcessManager._active_wires`` (wire_key → метаданные,
        заполняется ``wire.setup``). Провод считается ``broken``, если его
        сохранённый статус ``"broken"`` (окно рестарта/switch, honest-marking PM)
        ИЛИ хотя бы один endpoint (source/target) не ``is_alive`` (OS-liveness).
        Иначе ``pending`` (не активирован) либо ``active``.

        Guard'ы: ``_active_wires`` отсутствует / не dict (mock-PM, здоровая
        топология без проводов) → 0 без публикаций. Это сохраняет прежнее
        поведение «0 при живой топологии» — но теперь это ЧЕСТНЫЙ ноль, а не
        безусловная константа.

        Returns:
            Число оборванных проводов (для ``system.health.broken_wires``).
        """
        wires = getattr(self.process, "_active_wires", None)
        if not isinstance(wires, dict) or not wires:
            return 0
        broken = 0
        for wire_key, info in wires.items():
            if not isinstance(info, dict):
                continue
            src = info.get("source_process", "")
            tgt = info.get("target_process", "")
            endpoints_alive = self._endpoint_alive(src) and self._endpoint_alive(tgt)
            if info.get("status") == "broken" or not endpoints_alive:
                status = "broken"
                broken += 1
            elif info.get("status") == "pending":
                status = "pending"
            else:
                status = "active"
            self._publish_state(f"system.wires.{wire_key}.status", status)
        return broken

    # ----------------------------------------------------------------
    # Мониторинг: основной цикл
    # ----------------------------------------------------------------

    def _monitoring_loop(self, stop_event: Event, pause_event: Event):
        self.process._log_info("Process monitor loop started")
        while not stop_event.is_set():
            # _monitoring — пауза от stop() (hot-swap): цикл встаёт на idle,
            # НЕ выполняет _check_heartbeats → нет ложного UNRESPONSIVE во время
            # горячей замены. pause_event — пауза от worker_manager.
            if not self._monitoring or pause_event.is_set():
                time.sleep(0.1)
                continue
            # Итерация под замком: stop(wait=True) дожидается его освобождения —
            # синхронная пауза (Task 3.1). Хвостовой sleep — ВНЕ замка, чтобы
            # stop() не ждал poll_interval впустую.
            with self._iteration_lock:
                if self._monitoring and not pause_event.is_set():
                    self._run_iteration()
            time.sleep(self.poll_interval)
        self.process._log_info("Process monitor loop stopped")

    def _tick_run_readiness(self) -> None:
        """Task 1.3: оценка готовности системы на такте монитора — ``PM._run_readiness_tick()``.

        Отдельный try: сбой оценки не должен глушить остальную итерацию, а сбой итерации — оценку.
        Вызывается ДО проверки ``shared_resources`` — оценка от state-plane не зависит (cto К2).
        """
        tick = getattr(self.process, "_run_readiness_tick", None)
        if tick is None:
            return
        try:
            tick()
        except Exception as e:  # noqa: BLE001 — потеря тика не роняет монитор; ошибка громкая
            self.process._log_error(f"Error in run readiness tick: {e}")

    def _run_iteration(self) -> None:
        """Одна итерация мониторинга (вызывается под ``_iteration_lock``)."""
        self._tick_run_readiness()
        try:
            if not self.process.shared_resources:
                return
            reg = self.process.shared_resources.process_state_registry
            if not reg:
                return
            all_processes = reg.get_all_process_data()
            all_states: dict[str, dict[str, Any]] = {}
            for name, pd in all_processes.items():
                snap = _state_snapshot_from_process_data(pd)
                if snap is not None:
                    all_states[name] = snap
            for pname, cur in all_states.items():
                prev = self.previous_states.get(pname)
                if prev != cur:
                    self._handle_state_change(pname, prev, cur)
                    self.previous_states[pname] = cur.copy()
            cur_names = set(all_states.keys())
            # A-11 (защитный снапшот): previous_states пишется из message_processor
            # (_on_heartbeat_received) параллельно этой (state_monitor) итерации.
            # dict(...) — атомарная C-level копия под GIL, а не байткодовый
            # for-loop — не подвержена RuntimeError "dictionary changed size
            # during iteration" даже без снапшота (см. get_stats ниже, где та же
            # защита УЖЕ обязательна), но снапшот делает безопасность явной и не
            # зависит от деталей реализации set()/dict().
            previous_snapshot = dict(self.previous_states)
            for pname in set(previous_snapshot.keys()) - cur_names:
                self.process._log_info(f"Process removed: {pname}")
                self.previous_states.pop(pname, None)
                self._first_seen.pop(pname, None)

            # Live-uptime процессов → StateStore (троттлится middleware до ~1 Гц).
            self._publish_uptime(all_states)

            # Сводное здоровье системы → StateStore (system.health.*).
            self._publish_health(all_states)

            # Проверка OS-liveness + heartbeat timeout + планирование рестартов
            self._check_heartbeats()

            # Отложенные рестарты, чей backoff истёк → IPC-команда в PM
            self._dispatch_due_restarts()

            # H3: тихо-провалившиеся рестарты (не вернулись к жизни в дедлайн) →
            # пере-инициировать (ретрай в окне политики / громкий give-up).
            self._check_recovery_timeouts()

            # NEW-7: счётчиковые алерты (рост дропов) — событийные поднимаются
            # прямо в _emit_supervisor_event.
            self._check_counter_alerts()

            # Периодический полный broadcast для новых подписчиков (GUI)
            self._full_broadcast_counter += 1
            if self._full_broadcast_counter >= self._full_broadcast_interval:
                self._full_broadcast_counter = 0
                self.broadcast_full_status()
        except Exception as e:
            self.process._log_error(f"Error in monitoring loop: {e}")

    # ----------------------------------------------------------------
    # Проверка liveness: OS + heartbeat timeout
    # ----------------------------------------------------------------

    def _check_heartbeats(self) -> None:
        """Liveness-проверка процессов.

        1. OS-уровень: неживой процесс без актуального state -> stopped/crashed
        2. Heartbeat-уровень: живой процесс без heartbeat дольше timeout -> UNRESPONSIVE
        3. Авто-рестарт crashed / unresponsive процессов по RestartPolicy
        """
        if not hasattr(self.process, "_process_registry"):
            return

        now = time.time()

        for proc in self.process._process_registry.os_processes:
            if not proc.is_alive():
                self._handle_dead_process(proc)
                self._running_since.pop(proc.name, None)  # мёртвый — сбросить точку отсчёта стабильности
                continue

            # Процесс жив: повысить до "running" из любого pre-running статуса.
            # ВАЖНО: включаем "initializing"/"ready" — реестр спавна ставит процессам
            # "initializing" и сам не двигает дальше; без этого процесс навечно застревал
            # на "initializing" (heartbeat-переход не срабатывал) → GUI не видел "running".
            # НЕ перезаписываем "paused" — он управляется через heartbeat.status.
            prev = self.previous_states.get(proc.name)
            prev_status = (prev or {}).get("status", "unknown")
            if prev_status in ("created", "unknown", "", "initializing", "ready"):
                snap = {"status": "running", "metadata": {}, "custom": {}}
                self._handle_state_change(proc.name, prev, snap)
                self.previous_states[proc.name] = snap.copy()
                # Синхронизировать реестр: иначе следующий проход loop'а перечитает
                # старый "initializing" из registry и статус будет флапать.
                if self.process.shared_resources:
                    try:
                        psr = self.process.shared_resources.process_state_registry
                        if psr is not None and hasattr(psr, "update_state"):
                            psr.update_state(proc.name, status="running")
                    except Exception:  # nosec B110 — best-effort синхронизация реестра
                        pass

            # Ф4-добор: авто-восстановление. Процесс, которому запланирован рестарт,
            # снова жив И прислал heartbeat → «восстановился». Heartbeat как критерий
            # (а не статус-переход) — потому что промоушен выше срабатывает уже на живом
            # объекте процесса, а heartbeat — однозначный сигнал, что воплощение поднялось.
            # R2 (ADR-PMM-015): критерий «heartbeat ПОСЛЕ планирования». _last_heartbeat
            # обнуляется уже при постановке рестарта в план (_try_auto_restart), а не
            # только в _dispatch_due_restarts — иначе для ЖИВОГО-но-сломанного процесса
            # (unresponsive / health-failed H4) с backoff_sec>0 устаревший (до-план)
            # heartbeat в окне до диспатча давал ложное 'recovered' и снимал watchdog
            # H3. Здесь не-None => heartbeat пришёл после сброса. После fix-B (M3) такой
            # heartbeat — только НОВОГО воплощения: heartbeat прежнего pid при пометке
            # «перезапускается» не принимается (``_admit_heartbeat``), время пишется и
            # сбрасывается под одним замком (N1), поэтому само-исцеление того же pid до
            # диспатча ``recovered`` не даёт.
            # NEW-6b: у INDUCED-члена каскада heartbeat до диспатча — НЕ recovery.
            # Он жив и heartbeat'ит штатно (в отличие от триггера он ничем не болел),
            # его тик приходит раньше диспатча (интервал heartbeat < backoff) → это
            # давало бы ложное 'recovered', снимало watchdog H3, а рестарт всё равно
            # выполнялся → член пересоздавался БЕЗ watchdog, и тихий провал его рестарта
            # снова стал бы невидим (рецидив R2/ADR-PMM-015 для нового класса участников).
            # Рестарт не отменяется ни при каком heartbeat до диспатча; ``recovered`` —
            # только после первого heartbeat нового воплощения.
            if (
                proc.name in self._pending_recovery
                and proc.name not in self._induced_restarts
                and self._last_heartbeat.get(proc.name) is not None
            ):
                self._pending_recovery.discard(proc.name)
                self._recovery_deadline.pop(proc.name, None)  # H3: восстановился — снять watchdog
                self._emit_supervisor_event(
                    proc.name, "recovered", reason="снова жив и шлёт heartbeat после рестарта", level="info"
                )

            # Проверяем heartbeat
            self._check_heartbeat_timeout(proc.name, now)

            # H4: тихо-мёртвый процесс (liveness ОК, но health.status=failed) →
            # рестарт (за флагом FW_HEALTH_RESTART). Liveness-рестарт выше не ловит
            # процесс, который жив и heartbeat'ит, но сам объявил фатальный отказ.
            self._maybe_health_restart(proc.name)

            # Ф3.6: стабильная работа дольше window_sec → сброс истории рестартов
            self._maybe_reset_on_stable(proc.name)

    def _maybe_reset_on_stable(self, process_name: str) -> None:
        """Сбросить историю рестартов, если процесс стабильно "running" > window_sec.

        Точка отсчёта — ``_running_since[name]`` (time.monotonic()). Пока процесс
        держит "running" дольше окна политики — flap-петли нет, счётчик можно
        обнулить (иначе редкие рестарты за всё время накопились бы к give-up).

        window_sec=0 (пожизненный счётчик) → авто-reset ВЫКЛючен: оператор
        осознанно выбрал вечный счётчик. Сброс только при наличии истории —
        чтобы не шуметь логами на каждом здоровом процессе.
        """
        cur_status = (self.previous_states.get(process_name) or {}).get("status", "unknown")
        if cur_status != "running":
            self._running_since.pop(process_name, None)
            return

        policy = self._resolve_policy(process_name)
        if policy.window_sec <= 0:
            return  # пожизненный счётчик — авто-reset не применяется

        now_m = time.monotonic()
        since = self._running_since.get(process_name)
        if since is None:
            self._running_since[process_name] = now_m
            return
        if now_m - since >= policy.window_sec and self._restart_history.get(process_name):
            self.reset_restart_count(process_name)
            self.process._log_info(
                f"Process '{process_name}' стабилен > {policy.window_sec}с — счётчик рестартов сброшен"
            )

    def _read_health_status(self, process_name: str) -> str | None:
        """Прочитать ``processes.<name>.health.status`` из локального StateStore."""
        ssm = getattr(self.process, "_state_store_manager", None)
        if ssm is None:
            return None
        try:
            resp = ssm.handle_state_get({"data": {"path": health_path(process_name, HealthField.STATUS)}})
            return resp.get("value") if resp.get("status") == "ok" else None
        except Exception:  # nosec B110 — чтение health не критично для монитора
            return None

    def _maybe_health_restart(self, process_name: str) -> None:
        """H4: рестарт ЖИВОГО процесса, который сам выставил ``health.status=failed``.

        За флагом ``FW_HEALTH_RESTART`` (default off) — liveness-рестарт (crash/
        unresponsive) от него не зависит. Ловит «тихо-мёртвый» процесс: heartbeat
        идёт, но плагин/breaker объявил фатальный отказ (liveness ОК → crash/
        unresponsive-пути молчат).

        Гейты против restart-шторма (важно — монитор САМ пишет health.status=failed
        на give-up, поэтому без гейтов была бы бесконечная петля):
          - только ``failed`` (``degraded`` восстанавливается сама через breaker.poll);
          - ``_given_up`` (супервизор уже сдался; снимается при ``ok``/forget);
          - уже в ``_pending_restarts``/``_pending_recovery`` (рестарт в работе);
          - политика ``enabled`` + ``restart_on_health_failed``.
        """
        if not is_enabled("FW_HEALTH_RESTART"):
            return
        status = self._read_health_status(process_name)
        if status == HealthStatus.OK.value:
            self._given_up.discard(process_name)  # истинное выздоровление → снять гейт
            return
        if status != HealthStatus.FAILED.value:
            return  # None/degraded — H4 не трогает
        if process_name in self._given_up:
            return  # уже сдались (в т.ч. give-up самого монитора) — не штормить
        if process_name in self._pending_restarts or process_name in self._pending_recovery:
            return  # рестарт уже в работе
        policy = self._resolve_policy(process_name)
        if not (policy.enabled and getattr(policy, "restart_on_health_failed", True)):
            return
        self.process._log_warning(f"Process '{process_name}' жив, но health.status=failed — health-based рестарт (H4)")
        self._try_auto_restart(process_name, reason="health-failed")

    def _report_survivors_once(self, proc) -> None:
        """Событие ``survivors`` — один раз на смерть (ключ ``(имя, pid)``: рестарт даёт новый pid)."""
        key = (proc.name, getattr(proc, "pid", None))
        if key in self._survivors_reported:
            return
        self._survivors_reported.add(key)
        self._emit_supervisor_event(proc.name, "survivors", reason=f"exitcode={EXIT_SURVIVORS}", level="warning")

    def _handle_dead_process(self, proc) -> None:
        """Обработка мёртвого OS-процесса: обновить статус, запустить авто-рестарт."""
        exitcode = proc.exitcode
        prev = self.previous_states.get(proc.name)
        prev_status = (prev or {}).get("status", "unknown")

        # Task 1.2a: событие ``survivors`` не зависит от гонки опроса — ребёнок пишет
        # ``STOPPED`` в PSR записью ``final_status`` ДО смерти, ранний выход ниже его бы съел.
        if exitcode == EXIT_SURVIVORS:
            self._report_survivors_once(proc)

        # Task 1.8b: смерть воплощения, которое супервизор сам заменяет (его pid запомнил ``mark_restarting``), —
        # исход собственного решения о рестарте, а не новое падение: ни события ``crashed``, ни статуса в PSR, ни
        # второй попытки. Смерть ДРУГОГО pid (новое воплощение до первого heartbeat) проходит ниже как честное падение.
        if self._is_replaced_incarnation(proc):
            return

        # Не обрабатываем повторно уже зафиксированные терминальные статусы
        if prev_status in ("stopped", "error", "crashed", "failed"):
            return

        # Процесс зарегистрирован но не стартован: pid=None, exitcode=None
        # Это не crash — процесс просто ещё не запускался (created, ждёт start)
        if proc.pid is None and exitcode is None:
            if prev_status not in ("created",):
                snap = {"status": "created", "exitcode": None, "metadata": {}, "custom": {}}
                self._handle_state_change(proc.name, prev, snap)
                self.previous_states[proc.name] = snap.copy()
            return

        # Task 1.2a (ADR-PMM-036): код EXIT_SURVIVORS (76) — ребёнок сам закрыл корень,
        # но в отчёте остались выжившие записи. Это штатный останов, не падение:
        # статус ``stopped``, громкое событие ``survivors``, авто-рестарта нет.
        survivors_exit = exitcode == EXIT_SURVIVORS
        new_status = "stopped" if exitcode == 0 or survivors_exit else "crashed"

        if new_status == "crashed":
            # Ф4-добор: громкое supervisor-событие «упал» (видно даже когда
            # авто-рестарт затем отключён per-process — баг не прячется).
            self._emit_supervisor_event(proc.name, "crashed", reason=f"exitcode={exitcode}", level="warning")

        snap = {
            "status": new_status,
            "exitcode": exitcode,
            "metadata": {},
            "custom": {},
        }
        self._handle_state_change(proc.name, prev, snap)
        self.previous_states[proc.name] = snap.copy()

        # Обновить статус в shared_resources
        if self.process.shared_resources:
            try:
                psr = self.process.shared_resources.process_state_registry
                if psr is not None and hasattr(psr, "update_state"):
                    psr.update_state(proc.name, status=new_status)
            except Exception:  # nosec B110 — best-effort обновление статуса в SR, сбой некритичен
                pass

        # Ф7 G.7 (0.3): по confirmed-death (OS-процесс мёртв) — реклейм зависших
        # SHM-займов мёртвого читателя на всех владельцах. Отправитель для owner-
        # handler'а G.5.e (_handle_shm_reclaim). Без этого «реальный kill-9» Фазы 3
        # не восстанавливает free-list: мёртвый reader держит слоты до исчерпания.
        self._broadcast_shm_reclaim(proc.name)

        # Авто-рестарт при crash или логирование (политика — per-process/глобальная)
        if new_status == "crashed":
            policy = self._resolve_policy(proc.name)
            if policy.enabled and policy.restart_on_crash:
                self._try_auto_restart(proc.name, reason="crashed")
            else:
                # Не останавливаем систему при crash одного процесса —
                # динамически созданные процессы могут падать без последствий.
                # Система останавливается только по явной команде system.shutdown.
                self.process._log_error(
                    f"Process '{proc.name}' crashed (exitcode={proc.exitcode}), "
                    f"авто-рестарт отключён — процесс оставлен в состоянии crashed"
                )

    def _broadcast_shm_reclaim(self, dead_reader: str) -> None:
        """Ф7 G.7 (0.3): разослать ``shm_reclaim`` всем процессам по confirmed-death.

        Owner-handler у процесса-владельца пула есть (G.5.e ``_handle_shm_reclaim`` →
        ``reclaim_reader``); отправителя не было. По подтверждённой смерти OS-процесса
        (``is_alive() == False``) владельцы освобождают зависшие займы мёртвого
        читателя — иначе при fan-out мёртвый reader держит слоты до исчерпания
        free-list. У процесса без пула handler — no-op (``reclaim_reader`` guard'ит
        ``self._pool is None``).

        Гейт ``FW_SHM_LOAN_PROTOCOL``: при off ни одного владельца с пулом нет →
        рассылка была бы пустым no-op-шумом. Off = прежнее поведение бит-в-бит
        (правило флип-лесенки). ``queue_type="system"`` ОБЯЗАТЕЛЕН — иначе
        ``type="shm_reclaim"`` уйдёт в data-очередь и будет принят как кадр
        (тот же урок, что у ``shm_release``). Рассылка не роняет монитор.
        """
        if not is_enabled("FW_SHM_LOAN_PROTOCOL"):
            return
        comm = getattr(self.process, "communication", None)
        if comm is None:
            return
        msg = {
            "type": "shm_reclaim",
            "sender": self.process.name,
            "queue_type": "system",
            "data": {"dead_reader": dead_reader},
        }
        try:
            sent = comm.broadcast(msg, exclude_self=True)
            self.process._log_info(
                f"[supervisor] shm_reclaim разослан по confirmed-death '{dead_reader}' ({sent} процессов)"
            )
        except Exception as exc:  # noqa: BLE001 — рассылка reclaim не должна ронять монитор
            self.process._log_error(f"_broadcast_shm_reclaim('{dead_reader}') упал: {exc}")

    def _check_heartbeat_timeout(self, process_name: str, now: float) -> None:
        """Проверить heartbeat timeout для живого процесса.

        Процесс со статусом "paused" НЕ считается UNRESPONSIVE:
        heartbeat_sender продолжает работать (SYSTEM воркер, не паузится),
        поэтому таймер обновляется — но явная проверка исключает ложные срабатывания
        в случае задержек IPC.
        """
        prev_status = (self.previous_states.get(process_name) or {}).get("status", "unknown")

        # Не проверяем heartbeat для процессов, которые ещё не running/ready/paused
        # "paused" — non-terminal статус, heartbeat продолжает идти (SYSTEM воркер не паузится)
        if prev_status not in ("running", "ready", "paused"):
            return

        last_hb = self._last_heartbeat.get(process_name)

        # Если heartbeat ещё ни разу не приходил — даём grace period от начала мониторинга
        if last_hb is None:
            return

        elapsed = now - last_hb
        if elapsed <= self.heartbeat_timeout:
            return

        # Heartbeat timeout — процесс UNRESPONSIVE
        # Не обрабатываем повторно если уже UNRESPONSIVE / failed
        if prev_status in ("unresponsive", "failed"):
            return

        # Ф4-добор: громкое supervisor-событие «не отвечает» (та же категория «упал»).
        self._emit_supervisor_event(
            process_name,
            "unresponsive",
            reason=f"heartbeat timeout {elapsed:.1f}с > {self.heartbeat_timeout}с",
            level="warning",
        )

        snap = {
            "status": "unresponsive",
            "metadata": {},
            "custom": {"heartbeat_elapsed": round(elapsed, 2)},
        }
        prev = self.previous_states.get(process_name)
        self._handle_state_change(process_name, prev, snap)
        self.previous_states[process_name] = snap.copy()

        # Обновить статус в shared_resources
        if self.process.shared_resources:
            try:
                psr = self.process.shared_resources.process_state_registry
                if psr is not None and hasattr(psr, "update_state"):
                    psr.update_state(process_name, status="unresponsive")
            except Exception:  # nosec B110 — best-effort обновление статуса в SR, сбой некритичен
                pass

        # Авто-рестарт при unresponsive. При ВЫКЛЮЧЕННОЙ политике НЕ роняем всю
        # систему из-за одного unresponsive — это консистентно с обработкой crashed
        # (см. _check_process_alive: «Не останавливаем систему при crash одного
        # процесса»). Иначе транзиентный/ложный unresponsive (например сразу после
        # горячей замены, пока новый процесс не прислал первый heartbeat) каскадом
        # инициировал shutdown и ронял protected GUI (SIGTERM). Процесс остаётся
        # помеченным unresponsive (статус выставлен выше); восстановится по heartbeat.
        policy = self._resolve_policy(process_name)
        if policy.enabled and policy.restart_on_unresponsive:
            self._try_auto_restart(process_name, reason="unresponsive")
        elif not policy.enabled:
            self.process._log_error(
                f"Process '{process_name}' unresponsive, авто-рестарт отключён — "
                f"оставлен в состоянии unresponsive (система не останавливается)"
            )

    # ----------------------------------------------------------------
    # Авто-рестарт
    # ----------------------------------------------------------------

    def resolve_policy(self, process_name: str) -> tuple[RestartPolicy, bool]:
        """Решённая политика процесса и признак «per-process dict годен»: ``(политика, valid)``.

        Единственный разбор ``restart_policy`` для супервизора и PM (fix-B, M2): PM читает поля готовой схемы, своего
        разбора сырого dict у него нет. Per-process политика из рецепта перекрывает глобальную ``self.restart_policy``;
        пустой/отсутствующий dict -> глобальная, ``valid=True``. Негодный dict (схема его отвергла) -> глобальная,
        ``valid=False``. Не пишет в журнал (PM зовёт на каждой оценке готовности) — предупреждает ``_resolve_policy``.
        """
        configs = getattr(self.process, "_process_configs", None)
        if isinstance(configs, dict):
            cfg = configs.get(process_name)
            if isinstance(cfg, dict):
                rp = cfg.get("restart_policy")
                if isinstance(rp, dict) and rp:
                    try:
                        return RestartPolicy(**rp), True
                    except Exception:  # nosec B110 — кривой per-process конфиг → глобальная политика, valid=False
                        return self.restart_policy, False
        return self.restart_policy, True

    def _resolve_policy(self, process_name: str) -> RestartPolicy:
        """Резолвить RestartPolicy процесса: per-process из рецепта или глобальная.

        PM хранит per-process конфиг в ``_process_configs[name]``; рецепт кладёт
        ``restart_policy`` (dict) на верхний уровень proc_dict — рядом с
        ``protected`` (см. ProcessLaunchConfig.build). Непустой dict → per-process
        политика перекрывает глобальную ``self.restart_policy``. Пустой/отсутствует
        → глобальная (дефолт ``enabled=False`` — прод без рецепт-флага не меняется).

        Ссылка на ``_process_configs`` берётся живьём (как ``_active_wires`` в Ф3.5):
        монитор читает актуальный конфиг PM без своей копии/рассинхрона. Разбор — ``resolve_policy``.
        """
        policy, valid = self.resolve_policy(process_name)
        if not valid:
            self.process._log_warning(
                f"Process '{process_name}': некорректный restart_policy в конфиге — используется глобальная политика"
            )
        return policy

    @staticmethod
    def _topo_order(names: list[str], deps: dict[str, list[str]]) -> list[str]:
        """Упорядочить ``names`` так, чтобы апстрим шёл раньше зависимого (Kahn).

        Рёбра учитываются только ВНУТРИ ``names`` (внешние зависимости игнорируются —
        они не рестартуются этим каскадом). Цикл → остаток возвращается в исходном
        порядке (не роняем каскад).
        """
        pending = {n: {d for d in deps.get(n, ()) if d in names and d != n} for n in names}
        placed: list[str] = []
        placed_set: set[str] = set()
        while pending:
            wave = [n for n in names if n in pending and not (pending[n] - placed_set)]
            if not wave:  # цикл — отдаём остаток как есть
                placed.extend(n for n in names if n in pending)
                break
            for n in wave:
                del pending[n]
            placed.extend(wave)
            placed_set.update(wave)
        return placed

    @staticmethod
    def _resolve_restart_set(
        failed: str,
        strategy: str,
        groups: dict[str, str],
        deps: dict[str, list[str]],
    ) -> list[str]:
        """Кого ЕЩЁ рестартить вместе с ``failed`` (OTP-стратегии, NEW-6b).

        - ``one_for_one`` → ``[]`` (прежнее поведение: только упавший);
        - ``rest_for_one`` → все, кто транзитивно ``depends_on`` упавшего (данные от
          него больше не идут). Если у упавшего задана ``supervision_group`` — только
          члены той же группы;
        - ``one_for_all`` → все ОСТАЛЬНЫЕ члены группы упавшего. Без группы вернёт
          ``[]`` (нечего считать «всеми») — вызывающий деградирует в one_for_one.

        Результат упорядочен топологически (апстрим раньше зависимого) и НЕ содержит
        ``failed``. Чистая функция: ``groups`` (имя→группа) и ``deps`` (имя→depends_on)
        — снимки конфига.
        """
        if strategy == "one_for_one":
            return []
        group = groups.get(failed, "")
        if strategy == "one_for_all":
            if not group:
                return []
            members = [n for n in groups if groups.get(n, "") == group and n != failed]
            return ProcessMonitor._topo_order(members, deps)
        if strategy == "rest_for_one":
            # транзитивные зависимые: обходим обратные рёбра depends_on от failed
            dependents: set[str] = set()
            frontier = {failed}
            while frontier:
                nxt: set[str] = set()
                for name, dl in deps.items():
                    if name in dependents or name == failed:
                        continue
                    if frontier & set(dl or ()):
                        nxt.add(name)
                dependents |= nxt
                frontier = nxt
            if group:  # каскад не выходит за пределы группы упавшего
                dependents = {n for n in dependents if groups.get(n, "") == group}
            return ProcessMonitor._topo_order(sorted(dependents), deps)
        return []

    def _supervision_snapshot(self) -> tuple[dict[str, str], dict[str, list[str]]]:
        """Снимки ``{имя: supervision_group}`` и ``{имя: depends_on}`` из конфигов PM.

        Ссылка на ``_process_configs`` берётся живьём (как ``_resolve_policy``) — без
        своей копии/рассинхрона. Сбой/отсутствие → пустые снимки (каскад не сработает,
        деградация в one_for_one).
        """
        configs = getattr(self.process, "_process_configs", None)
        if not isinstance(configs, dict):
            return {}, {}
        groups: dict[str, str] = {}
        deps: dict[str, list[str]] = {}
        for name, cfg in configs.items():
            if not isinstance(cfg, dict):
                continue
            groups[name] = str(cfg.get("supervision_group") or "")
            raw = cfg.get("depends_on") or []
            deps[name] = [str(d) for d in raw] if isinstance(raw, (list, tuple)) else []
        return groups, deps

    @staticmethod
    def _compute_backoff(policy: RestartPolicy, attempt: int, rand: float | None = None) -> float:
        """Задержка перед рестартом для попытки ``attempt`` (1-based, NEW-6a).

        - ``backoff_mode="fixed"`` → ``backoff_sec`` (прежнее детерминированное поведение);
        - ``backoff_mode="exponential"`` → ``min(backoff_sec * 2**(attempt-1), backoff_max_sec)``;
        - джиттер (``backoff_jitter>0``): множитель в ``[1-j, 1+j]`` размазывает
          одновременный рестарт группы. ``rand`` (в ``[0,1)``) — для детерминизма в
          тестах; ``None`` → ``random.random()``.

        Post: результат ``>= 0``. При ``jitter=0`` и ``mode="fixed"`` == ``backoff_sec``.
        """
        base = float(policy.backoff_sec)
        if policy.backoff_mode == "exponential":
            # clamp показателя: attempt может дорасти до тысяч при window_sec=0 +
            # огромном max_retries → 2**attempt даст OverflowError на потоке монитора.
            grown = base * (2 ** min(max(0, attempt - 1), 63))
            base = min(grown, float(policy.backoff_max_sec))
        jitter = min(max(float(policy.backoff_jitter or 0.0), 0.0), 1.0)
        if jitter > 0.0:
            r = random.random() if rand is None else rand  # nosec B311 — не крипто, размазывание рестартов
            factor = 1.0 + (2.0 * r - 1.0) * jitter  # r=0→1-j, r→1→1+j
            base = base * factor
        return max(0.0, base)  # инвариант Post: результат >= 0 (в т.ч. при backoff_sec<0)

    def _try_auto_restart(self, process_name: str, reason: str) -> None:
        """Попытка авто-рестарта процесса с учётом RestartPolicy.

        Политика резолвится per-process (``_resolve_policy``): рецепт может
        включить авто-рестарт для source/hub, оставив глобальную выключенной.

        Args:
            process_name: Имя процесса для рестарта
            reason: Причина рестарта (crashed / unresponsive)
        """
        policy = self._resolve_policy(process_name)
        if not policy.enabled:
            return

        # Protected-процессы (GUI, ProcessManager) НИКОГДА не авто-рестартим:
        # их жизненным циклом владеет launcher/shutdown, а terminate живого
        # protected (например ложный unresponsive после паузы монитора на
        # replace_blueprint) = крах ядра приложения (GUI получает SIGTERM).
        protected: set[str] = set()
        try:
            protected = self.process._get_protected_names()
        except Exception:  # nosec B110 — best-effort; при сбое не блокируем рестарт обычных процессов
            protected = set()
        if process_name in protected:
            self.process._log_warning(f"Process '{process_name}' protected — авто-рестарт ({reason}) пропущен")
            return

        max_retries = policy.max_retries
        window_sec = policy.window_sec

        # Окно стабильности N/T: считаем только метки рестартов В ОКНЕ.
        # window_sec=0 → пожизненный счётчик (метки не протухают, как раньше).
        # time.monotonic() — важна монотонность окна (не Date.now/time.time).
        now_m = time.monotonic()
        history = self._restart_history.get(process_name, [])
        if window_sec > 0:
            history = [t for t in history if now_m - t <= window_sec]
        count = len(history)

        if count >= max_retries:
            # Исчерпаны попытки в окне — статус FAILED, больше не пытаемся
            self.process._log_error(
                f"Process '{process_name}' превысил лимит рестартов ({count}/{max_retries} за {window_sec}с), "
                f"статус -> FAILED"
            )
            snap = {
                "status": "failed",
                "metadata": {"restart_attempts": count, "last_reason": reason},
                "custom": {},
            }
            prev = self.previous_states.get(process_name)
            self._handle_state_change(process_name, prev, snap)
            self.previous_states[process_name] = snap.copy()

            # Ф3.6: give-up виден и в health-поддереве (контракт health/schema.py).
            # state.status="failed" оставлен для обратной совместимости, но
            # acceptance/вкладка «Процессы»/QoS читают именно health.status.
            # honest broken_wires Ф3.5 живёт под system.wires.* — не конфликтует.
            reason_txt = f"supervisor give-up: {count} рестартов за {window_sec}с ({reason})"
            # Ф4-добор: терминальное событие «сдался» со счётчиком (дедуп crash-loop
            # — одно событие вместо потока падений).
            self._pending_recovery.discard(process_name)
            self._recovery_deadline.pop(process_name, None)  # H3: сдались — watchdog больше не нужен
            self._given_up.add(process_name)  # H4: гейт против health-restart-шторма
            with self._readiness_lock:
                self._restarting.pop(process_name, None)  # fix-B (m3): супервизор сдался — «перезапускается» неправда
            self._emit_supervisor_event(
                process_name,
                "gave_up",
                reason=f"{count} рестартов за {window_sec}с ({reason}) → сдался",
                level="error",
            )
            self._publish_state(health_path(process_name, HealthField.STATUS), HealthStatus.FAILED.value)
            self._publish_state(health_path(process_name, HealthField.DEGRADED_REASON), reason_txt)
            self._publish_state(health_path(process_name, HealthField.UPDATED_AT), time.time())

            if self.process.shared_resources:
                try:
                    psr = self.process.shared_resources.process_state_registry
                    if psr is not None and hasattr(psr, "update_state"):
                        psr.update_state(process_name, status="failed")
                except Exception:  # nosec B110 — best-effort обновление статуса в SR, сбой некритичен
                    pass
            # NEW-6b: эскалация give-up на уровень группы (иначе группа тихо
            # остаётся полумёртвой: упавший FAILED, остальные «ok», но без апстрима).
            self._escalate_group_giveup(process_name, policy, count, window_sec, reason)
            return

        # Запланировать рестарт после backoff (Task 3.1): БЕЗ sleep и БЕЗ
        # прямого restart_process на потоке монитора — исполнение уйдёт
        # IPC-командой в PM (_dispatch_due_restarts), где оно сериализуется
        # с apply_topology на message_processor-потоке (гонка исключена).
        attempt = count + 1
        backoff = self._compute_backoff(policy, attempt)
        if process_name in self._pending_restarts:
            return  # уже запланирован
        # Записываем метку текущей попытки (уже отфильтрованный по окну список +
        # новая метка) — прунит протухшие метки заодно, история не растёт вечно.
        history.append(now_m)
        self._restart_history[process_name] = history
        self._pending_restarts[process_name] = now_m + backoff
        # Ф4-добор: помечаем ожидание восстановления (снимется по возврату heartbeat)
        # + громкое событие «рестартится k/N».
        self._pending_recovery.add(process_name)
        # R2 (ADR-PMM-015): сбрасываем heartbeat-базу ПРЯМО при планировании, а не
        # только в _dispatch_due_restarts. Иначе для ЖИВОГО-но-сломанного процесса
        # (unresponsive / health-failed H4) с backoff_sec>0 устаревший (до-план)
        # heartbeat оставался не-None в окне до диспатча и ложно триггерил
        # 'recovered' (_check_heartbeats), снимая watchdog H3 (_recovery_deadline).
        # Критерий 'recovered' = heartbeat, пришедший ПОСЛЕ планирования: сброс
        # здесь делает базу None, и только новый heartbeat (само-исцеление до
        # диспатча ИЛИ новая инкарнация после рестарта) снова её поднимет.
        self._last_heartbeat.pop(process_name, None)
        self.mark_restarting(process_name)  # Task 1.7c: с момента РЕШЕНИЯ, не исполнения
        # H3: дедлайн восстановления. Успешный рестарт вернёт heartbeat задолго до
        # него (backoff + boot + первый heartbeat). Истёк, а имя ещё в
        # _pending_recovery → рестарт тихо провалился → watchdog пере-инициирует.
        self._recovery_deadline[process_name] = now_m + backoff + self.heartbeat_timeout + 5.0
        self._emit_supervisor_event(
            process_name,
            "restarting",
            reason=f"причина: {reason}, backoff {backoff:.2f}с",
            attempt=f"{attempt}/{max_retries}",
            level="warning",
        )
        # NEW-6b: каскад по стратегии супервизии (one_for_one → ничего не делает).
        # НЕ каскадим на пере-инициации watchdog'ом H3 ("restart-not-confirmed"):
        # там рестарт уже был запланирован (вместе со своим каскадом), а повторный
        # каскад дал бы пинг-понг рестартов между членами группы (O(N²) команд).
        if reason != _REASON_RESTART_NOT_CONFIRMED:
            self._cascade_restart(process_name, policy, backoff, now_m, protected)

    def _escalate_group_giveup(
        self,
        trigger: str,
        policy: RestartPolicy,
        count: int,
        window_sec: float,
        reason: str,
    ) -> None:
        """Эскалация give-up на группу супервизии (NEW-6b).

        Супервизор сдался по ``trigger``. При групповой стратегии это значит, что
        зависимые/сокомандники остаются ЖИВЫМИ, но без апстрима — молча деградировавшими.
        Помечаем их и говорим об этом громко (ERROR).

        **Пишем в supervisor-owned путь** ``processes.<name>.supervisor.note``, а НЕ в
        ``health.degraded_reason``: health член публикует ПОЛНЫМ снапшотом (dirty
        поднимает любой ``report_error``), поэтому чужая метка в его поддереве
        затиралась бы через такт — ровно в сценарии «упал апстрим → член сыплет
        ошибки», для которого эскалация и нужна. Поддерево ``supervisor.*`` принадлежит
        монитору, конфликта владения нет.

        Сознательно НЕ вводим новый вид supervisor-события: словарь
        {crashed, unresponsive, restarting, recovered, gave_up} — контракт для GUI и
        будущего alerting (NEW-7). Статус членов НЕ ставим failed — они живы.
        """
        if policy.strategy == "one_for_one":
            return
        groups, deps = self._supervision_snapshot()
        group = groups.get(trigger, "")
        # one_for_all без группы — «все» не определены. Для rest_for_one группа НЕ
        # обязательна: состав задан графом depends_on (симметрия с _cascade_restart,
        # который в этом случае каскадит по всему графу).
        if not group and policy.strategy != "rest_for_one":
            return
        affected = self._resolve_restart_set(trigger, policy.strategy, groups, deps)
        affected = [n for n in affected if n not in self._given_up]
        if not affected:
            return
        scope = f"группа '{group}'" if group else "зависимые (без группы)"
        txt = (
            f"{scope}: супервизор сдался по '{trigger}' "
            f"({count} рестартов за {window_sec}с, {reason}) — апстрим не восстановлен"
        )
        self.process._log_error(f"Эскалация {txt}; затронуты: {affected}")
        for name in affected:
            self._publish_state(f"processes.{name}.supervisor.note", txt)
            self._publish_state(f"processes.{name}.supervisor.at", time.time())

    def _cascade_restart(
        self,
        trigger: str,
        policy: RestartPolicy,
        backoff: float,
        now_m: float,
        protected: set[str],
    ) -> None:
        """Запланировать induced-рестарты по стратегии (rest_for_one/one_for_all).

        Induced-рестарт НЕ пишет метку в ``_restart_history`` члена: интенсивность
        (max_retries/window) — свойство супервизора и считается по процессу-триггеру
        (семантика OTP). Иначе каскад «сдавался» бы на здоровых членах группы.

        Пропускаются: protected, уже запланированные, уже сдавшиеся (``_given_up`` —
        терминальное состояние), сам триггер.

        Семантика, о которой стоит знать (OTP, задокументировано осознанно):
          - применяется политика ТРИГГЕРА, а не члена: член с собственным
            ``restart_policy.enabled=False`` всё равно будет перезапущен каскадом —
            стратегия принадлежит супервизору, а не ребёнку;
          - ``rest_for_one`` фильтрует по группе ПОСЛЕ транзитивного замыкания: член
            группы, зависящий от триггера только через внегрупповое звено, будет
            перезапущен, а само звено — нет (граница группы не обрывает обход);
          - induced-рестарты разносятся во времени лесенкой (см. ниже): джиттер 6a
            размазывает старт группы, здесь тот же мотив — не отдать message_processor
            PM под burst из N stop/start подряд.
        """
        if policy.strategy == "one_for_one":
            return
        groups, deps = self._supervision_snapshot()
        induced = self._resolve_restart_set(trigger, policy.strategy, groups, deps)
        if not induced and policy.strategy == "one_for_all" and not groups.get(trigger):
            self.process._log_warning(
                f"Process '{trigger}': strategy=one_for_all без supervision_group — "
                f"каскад невозможен, рестартуем только упавший (one_for_one)"
            )
            return
        step = 0
        for name in induced:
            if name in protected or name in self._pending_restarts or name in self._given_up:
                continue
            step += 1
            # Лесенка: каждый следующий член стартует чуть позже — сохраняет
            # топо-порядок при диспатче и не даёт burst'а stop/start на PM-потоке.
            delay = backoff + step * _CASCADE_STAGGER_SEC
            self._pending_restarts[name] = now_m + delay
            self._induced_restarts.add(name)
            self._pending_recovery.add(name)
            self._last_heartbeat.pop(name, None)
            self.mark_restarting(name)  # Task 1.7c
            self._recovery_deadline[name] = now_m + delay + self.heartbeat_timeout + 5.0
            self._emit_supervisor_event(
                name,
                "restarting",
                reason=f"каскад {policy.strategy} от '{trigger}', backoff {delay:.2f}с",
                attempt="induced",
                level="warning",
            )

    def _dispatch_due_restarts(self) -> None:
        """Отправить в PM рестарты, чей backoff истёк (IPC, не прямой вызов).

        Прямая команда ``process.restart`` (``type=command``) в СОБСТВЕННУЮ
        очередь PM → message_processor-поток → CommandManager → исполнитель
        ``pm-lifecycle`` (Task 1.9b, класс L) → PM.restart_process. Тот же
        последовательный исполнитель исполняет topology.apply, поэтому рестарт НЕ может
        бежать параллельно с заменой топологии; на системном стопе исполнитель
        отклоняет очередь (``system_stopping``). Если имя заменено switch'ем до
        диспатча — cleanup уже вызвал forget_process и снял pending.

        ВАЖНО (Ф3.7): ``type`` обязан быть ``"command"`` — kind-router зовёт
        CommandManager только для type=command. Раньше слался ``type="system"``
        с обёрткой ``process.command``, но после регистрации ``process.command``
        как CM-команды (P4.4.1 B2) system-сообщение до CM не доходило → авто-
        рестарт молча не срабатывал (юнит-тест ловил лишь факт отправки, не
        исполнение). Форма envelope повторяет build_command_message (driver-путь,
        доказанно рабочий: routing_epoch/live).
        """
        if not self._pending_restarts:
            return
        now = time.monotonic()
        due = [name for name, ts in self._pending_restarts.items() if ts <= now]
        for name in due:
            self._pending_restarts.pop(name, None)
            # NEW-6b: рестарт пошёл — снимаем induced-пометку. Дальше heartbeat уже
            # НОВОЙ инкарнации честно означает recovered (watchdog H3 продолжает жить
            # до этого момента).
            self._induced_restarts.discard(name)
            # Второй сброс heartbeat-базы — на момент фактического исполнения рестарта
            # (первый — при планировании, R2/ADR-PMM-015). Если процесс само-исцелился
            # в окне backoff и heartbeat поднялся, здесь снова обнуляем: рестарт
            # исполняется, и следующий recovery-сигнал — heartbeat новой инкарнации.
            self._last_heartbeat.pop(name, None)
            self._forget_readiness(name)  # Task 1.3: и отчёт о готовности прежнего воплощения
            try:
                comm = getattr(self.process, "communication", None)
                sent = (
                    bool(
                        comm.send_message(
                            self.process.name,
                            {
                                "type": "command",
                                "command": "process.restart",
                                "data_type": "process.restart",
                                "sender": self.process.name,
                                "targets": [self.process.name],
                                "data": {"process_name": name},
                            },
                        )
                    )
                    if comm is not None
                    else False
                )
            except Exception as exc:
                sent = False
                self.process._log_error(f"Monitor: отправка рестарта '{name}' не удалась: {exc}")
            if sent:
                self.process._log_info(f"Monitor: рестарт '{name}' отправлен PM (вне потока монитора)")
            else:
                self.process._log_error(f"Monitor: рестарт '{name}' НЕ отправлен — процесс остаётся в текущем статусе")

    def _check_recovery_timeouts(self) -> None:
        """H3: пере-инициировать рестарты, тихо не вернувшиеся к жизни.

        Дыра, которую закрывает: рестарт мог провалиться молча —
        (A) ``restart_process`` на стороне PM вернул False (create упал) и снял
        процесс с реестра → монитор его больше не видит; (B) IPC-отправка рестарта
        не ушла. В обоих случаях heartbeat не вернётся, ``_pending_recovery`` не
        снимется и give-up НИКОГДА не наступит — процесс тихо исчезает.

        Watchdog: имя, чей дедлайн восстановления истёк, но всё ещё в
        ``_pending_recovery`` (успешный рестарт снял бы его по первому heartbeat),
        отправляем обратно в ``_try_auto_restart``. Тот либо перепланирует рестарт
        (ещё есть попытки в окне), либо громко сдаётся (лимит исчерпан) —
        восстанавливая ретрай + give-up для обоих тихих путей.
        """
        if not self._recovery_deadline:
            return
        now_m = time.monotonic()
        due = [
            name
            for name, deadline in self._recovery_deadline.items()
            if deadline <= now_m and name in self._pending_recovery
        ]
        for name in due:
            # Снять дедлайн и pending: _try_auto_restart переустановит их, если
            # решит перепланировать (иначе — give-up уже снимет pending).
            self._recovery_deadline.pop(name, None)
            self._pending_recovery.discard(name)
            self.process._log_error(
                f"Monitor: рестарт '{name}' не подтвердился восстановлением к дедлайну "
                f"— повторная попытка (тихий провал рестарта)"
            )
            self._try_auto_restart(name, reason=_REASON_RESTART_NOT_CONFIRMED)

    def reset_restart_count(self, process_name: str) -> None:
        """Сбросить счётчик рестартов для процесса.

        Вызывается когда процесс стабильно работает после рестарта,
        или при ручном вмешательстве оператора. Очищает всю историю меток имени.
        """
        self._restart_history.pop(process_name, None)

    def forget_process(self, process_name: str) -> None:
        """Забыть служебную историю имени при cleanup (hot-swap / удаление).

        Вызывается PM._cleanup_process_resources. Без этого новый процесс
        с тем же именем наследует чужой heartbeat-таймер, счётчик рестартов
        и previous_states: ложный UNRESPONSIVE сразу после switch и
        преждевременный FAILED после нескольких замен. Отложенный рестарт
        заменённого имени также отменяется (Task 3.1).
        """
        self._last_heartbeat.pop(process_name, None)
        self._forget_readiness(process_name)  # Task 1.3
        with self._readiness_lock:
            self._restarting.pop(process_name, None)  # Task 1.7c: имя переиспользуется — пометка прежнего не тянется
        self._restart_history.pop(process_name, None)
        self._workers_status.pop(process_name, None)
        self._first_seen.pop(process_name, None)
        self._running_since.pop(process_name, None)
        self.previous_states.pop(process_name, None)
        self._pending_restarts.pop(process_name, None)
        self._pending_recovery.discard(process_name)  # Ф4-добор: не тащить recovery через switch
        self._recovery_deadline.pop(process_name, None)  # H3: и watchdog-дедлайн
        self._given_up.discard(process_name)  # H4: имя переиспользуется — снять give-up-гейт
        self._induced_restarts.discard(process_name)  # NEW-6b: и каскадную пометку
        # NEW-7: снять алерт-состояние имени. Иначе cooldown СТАРОГО инстанса глушил
        # бы critical нового (имя переиспользуется после switch/hot-swap), а стейл-база
        # счётчика маскировала первый интервал роста.
        for key in [k for k in self._alert_last_fired if k[1] == process_name]:
            self._alert_last_fired.pop(key, None)
        for key in [k for k in self._counter_baseline if k[1] == process_name]:
            self._counter_baseline.pop(key, None)
        self._clear_alerts_subtree(process_name)

    # ----------------------------------------------------------------
    # Полный broadcast статуса (для синхронизации с GUI)
    # ----------------------------------------------------------------

    def broadcast_full_status(self) -> None:
        """Бродкаст текущего статуса всех процессов.

        Используется для синхронизации с подписчиками, которые подключились
        после начала мониторинга (например GUI).
        """
        try:
            if not self.process.router_manager:
                return
            # Собрать текущие статусы из ProcessStatusMonitor
            all_status: dict = {}
            if hasattr(self.process, "_status"):
                all_status = self.process._status.get_all_status()

            # Обогатить конфигом если доступен
            if hasattr(self.process, "_process_configs"):
                for name, data in all_status.items():
                    cfg = self.process._process_configs.get(name, {})
                    if cfg:
                        data["class_path"] = cfg.get("class", "")
                        data["priority"] = cfg.get("priority", "normal")

            # Добавить данные о воркерах в snapshot каждого процесса
            for name, data in all_status.items():
                workers = self._workers_status.get(name)
                if workers:
                    data["workers"] = workers

            msg = {
                "type": "system",
                "sender": self.process.name,
                "processes": all_status,
                "timestamp": time.time(),
            }
            self.process.communication.broadcast(msg, exclude_self=True)
        except Exception as exc:
            self.process._log_debug(f"broadcast_full_status ошибка: {exc}")

    # ----------------------------------------------------------------
    # Обработка изменений состояния
    # ----------------------------------------------------------------

    def _handle_state_change(
        self,
        process_name: str,
        previous_state: dict[str, Any] | None,
        current_state: dict[str, Any],
    ):
        cur_s = current_state.get("status", "unknown")
        prev_s = previous_state.get("status", "unknown") if previous_state else None
        if prev_s != cur_s:
            self.process._log_info(f"Process '{process_name}' status changed: {prev_s} -> {cur_s}")
            self._broadcast_status_change(process_name, prev_s, cur_s, current_state)

    def _broadcast_status_change(
        self,
        process_name: str,
        old_status: str | None,
        new_status: str,
        current_state: dict[str, Any],
    ):
        # Live-статус процесса → StateStore (GUI карточки processes.X.state.status)
        self._publish_state(f"processes.{process_name}.state.status", new_status)
        try:
            if not self.process.router_manager:
                return

            # Обогащаем state данными о воркерах процесса
            enriched_state = dict(current_state)
            workers = self._workers_status.get(process_name)
            if workers:
                enriched_state["workers"] = workers

            msg = {
                "type": "system",
                "sender": self.process.name,
                "process_name": process_name,
                "old_status": old_status,
                "new_status": new_status,
                "state": enriched_state,
                "timestamp": time.time(),
            }
            sent = self.process.communication.broadcast(msg, exclude_self=True)
            if sent > 0:
                self.process._log_debug(f"Broadcasted status change for '{process_name}' to {sent} processes")
            else:
                self.process._log_warning(f"No processes received status change for '{process_name}'")
        except Exception as e:
            self.process._log_error(f"Failed to broadcast status change: {e}")

    # ----------------------------------------------------------------
    # Статистика
    # ----------------------------------------------------------------

    def get_stats(self) -> dict[str, Any]:
        # A-11: этот метод вызывается по IPC-команде ``system.stats`` на потоке
        # message_processor, ПОКА state_monitor-поток параллельно пишет в
        # previous_states (_check_heartbeats/_handle_dead_process и т.д., см.
        # _run_iteration). List comprehension ниже — настоящий байткодовый
        # for-loop по .items(): в отличие от set(dict.keys()) (см. _run_iteration),
        # он ПРОХОДИТ через диспетчер байткода и ловит RuntimeError "dictionary
        # changed size during iteration" при конкурентной вставке из другого
        # потока. dict(...) — атомарная копия под GIL, снимает гонку.
        previous_snapshot = dict(self.previous_states)
        return {
            "monitoring": self._monitoring,
            "tracked_processes": len(previous_snapshot),
            "poll_interval": self.poll_interval,
            "heartbeat_timeout": self.heartbeat_timeout,
            "restart_policy": self.restart_policy.model_dump(),
            "last_heartbeats": {name: round(time.time() - ts, 1) for name, ts in self._last_heartbeat.items()},
            "restart_counts": {name: len(marks) for name, marks in self._restart_history.items()},
            "crashed_processes": [n for n, st in previous_snapshot.items() if st.get("status") == "crashed"],
            "unresponsive_processes": [n for n, st in previous_snapshot.items() if st.get("status") == "unresponsive"],
            "failed_processes": [n for n, st in previous_snapshot.items() if st.get("status") == "failed"],
        }

    def get_supervision_snapshot(self) -> dict[str, dict[str, Any]]:
        """Per-process срез для supervision-ручки (D.1b): статус, последний exitcode,
        число рестартов в окне.

        Истина incarnation/epoch живёт в PM (routing-fence), здесь её нет — PM
        домешивает её в ответ ``supervision.status``. Читает уже собранные
        ``previous_states``/``_restart_history`` (без новых опросов ОС).
        """
        out: dict[str, dict[str, Any]] = {}
        # A-11: тот же снапшот, что и в get_stats — вызывается по IPC-команде
        # ``supervision.status`` на message_processor-потоке, пока state_monitor
        # параллельно пишет в previous_states.
        previous_snapshot = dict(self.previous_states)
        for name, st in previous_snapshot.items():
            out[name] = {
                "status": st.get("status"),
                "last_exit": st.get("exitcode"),
                "restart_count": len(self._restart_history.get(name, [])),
            }
        return out
