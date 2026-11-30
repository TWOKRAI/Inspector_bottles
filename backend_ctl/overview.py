# -*- coding: utf-8 -*-
"""overview.py — system_overview: «один вызов = вся картина» (B.3).

Первая команда любой сессии: компактная сводка по процессам + секция
``anomalies`` — ПОДСКАЗКИ (hints), не вердикты. Аналог ``kubectl get all``+``top``,
Grafana health, Erlang observer.

Fan-out на стороне driver'а СУЩЕСТВУЮЩИМИ ручками — ноль новых IPC-команд:
``introspect.status`` / ``introspect.router_stats`` / ``introspect.queues`` /
``introspect.memory`` / ``introspect.observability`` по каждому процессу из state-топологии
(``state.get_subtree``), плюс ЛОКАЛЬНЫЕ источники без IPC: telemetry read-model
(fps, supervisor-события) и счётчики самого driver'а (late_replies,
event_errors, вытеснения из колец B.1).

Best-effort: не ответившая ручка — честная пометка в сводке и hint
``introspect_failed``, остальные секции работают. Каждая аномалия —
``{"kind", "process"?, "detail"}``; детект порогов сознательно грубый
(подсказать, куда смотреть), тонкая диагностика — целевыми инструментами.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from backend_ctl.journal_ops import overview_hints as journal_overview_hints

# Тот же приём, что в protocol.py: перечень значений — у публикатора, своя копия
# расходится молча. HealthStatus — контракт health/schema.py, по которому heartbeat
# и публикует ветку ``processes.<p>.health``.
from multiprocess_framework.modules.process_module.health.schema import HealthStatus

#: Глубина очереди, с которой подсвечивается backpressure-hint. Снимок — не тренд:
#: «очередь растёт» без истории не доказать, но глубокая очередь — повод смотреть.
QUEUE_DEPTH_HINT: int = 50

#: Доля целевого темпа, ниже которой воркер помечается ``hz_degraded``. Снимок, не
#: тренд: грубый порог-подсказка (философия модуля — «подсказать, куда смотреть»),
#: тонкий разбор темпа — целевым ``telemetry_history``.
HZ_DEGRADED_FRACTION: float = 0.5


def _is_positive(value: Any) -> bool:
    """Счётчик строго больше нуля. ``None`` («показания нет») порогом НЕ считается.

    Отдельный хелпер, а не ``value > 0``: после строгого края счётчик может быть
    ``None``, и сравнение роняло бы всю сводку — первую команду сессии.
    """
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _num(value: Any) -> Optional[float]:
    """Число из сырого статуса воркера или ``None`` (bool/строка/отсутствие — не число)."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _process_hz(workers: Optional[Dict[str, Any]]) -> tuple[Optional[float], List[Dict[str, Any]]]:
    """Темп процесса и подсказки о деградации из СЫРЫХ статусов воркеров.

    ``system_overview`` схлопывает воркеров до строк-статусов (компактность), теряя
    главный перф-сигнал ``effective_hz`` — тот же, что тянет soak-проба отдельным
    обходом. Возвращаем его прямо в сводку.

    Ведущий темп процесса — максимум ``effective_hz`` по воркерам (как soak-проба):
    один медленный воркер не занижает картину. Отдельно — список воркеров, чей
    ``effective_hz`` строго ниже :data:`HZ_DEGRADED_FRACTION` своего целевого темпа
    (``1000/target_interval_ms``): каждый — подсказка ``hz_degraded``. Воркер без
    объявленного target порогом не судится (не с чем сравнивать).

    Returns:
        ``(ведущий effective_hz | None, [{worker, effective_hz, target_hz}])``.
    """
    if not isinstance(workers, dict):
        return None, []
    rates: List[float] = []
    degraded: List[Dict[str, Any]] = []
    for name, w in workers.items():
        if not isinstance(w, dict):
            continue
        hz = _num(w.get("effective_hz"))
        if hz is not None:
            rates.append(hz)
        target_ms = _num(w.get("target_interval_ms"))
        if hz is not None and target_ms is not None and target_ms > 0:
            target_hz = 1000.0 / target_ms
            if hz < HZ_DEGRADED_FRACTION * target_hz:
                degraded.append({"worker": name, "effective_hz": round(hz, 2), "target_hz": round(target_hz, 2)})
    leading = round(max(rates), 2) if rates else None
    return leading, degraded


def _health_signals(node: Any, proc: str) -> tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Карточка и подсказки плоскости health из узла state-поддерева процесса.

    Ф1 Task 1.5 (M8-хвост): отказ, доехавший до плоскости ошибок, обязан быть
    назван сводкой. Источник — ветка ``health`` УЖЕ полученного state-поддерева
    (самопубликация heartbeat; контракт — ``process_module/health/schema.py``),
    новых ручек и round-trip'ов нет. Ветки может не быть (старый бэкенд, health
    ещё не публиковался), узел процесса может оказаться не-dict — тогда
    ``(None, [])``: отсутствие показания не выдаётся ни за «здоров», ни за
    аномалию, а сводка — первая команда сессии — не падает.

    Статус и счётчик — НЕЗАВИСИМЫЕ сигналы (живой замер стенда Б 2026-09-01:
    ``errors=1`` при ``status=ok`` — ``report_error`` растит счётчик, статус
    меняет breaker на пороге), поэтому подсказки у них раздельные. ``errors``
    флагается ПОЖИЗНЕННО, как ``observability_loss``: инцидент плоскости ошибок
    не перестаёт быть фактом от того, что случился давно; свежесть видна по
    ``ts``/``updated_at`` в detail.
    """
    health = node.get("health") if isinstance(node, dict) else None
    if not isinstance(health, dict):
        return None, []
    card = {"status": health.get("status"), "errors": health.get("errors")}
    hints: List[Dict[str, Any]] = []
    status_raw = health.get("status")
    status = status_raw.strip() if isinstance(status_raw, str) else ""
    last = health.get("last_error") if isinstance(health.get("last_error"), dict) else {}
    if status and status != HealthStatus.OK.value:
        reason = health.get("degraded_reason") or last.get("message") or "причина не названа"
        hints.append({"kind": f"health_{status}", "process": proc, "detail": str(reason)})
    if _is_positive(health.get("errors")):
        last_text = (
            f"последняя: {last.get('type')}: {last.get('message')} (context={last.get('context')}, ts={last.get('ts')})"
            if last
            else f"last_error пуст (updated_at={health.get('updated_at')})"
        )
        hints.append({"kind": "health_errors", "process": proc, "detail": f"errors={health['errors']}, {last_text}"})
    return card, hints


def system_overview(drv: Any, *, timeout: Optional[float] = None) -> Dict[str, Any]:
    """Компактная сводка системы + аномалии (см. докстроку модуля).

    Returns:
        ``{"success": True, "processes": {name: {ok, status, workers, router,
        queues, memory_ok, hz, observability_losses, missing?, health?}},
        "telemetry": {"fps": {path: value}},
        "driver": {late_replies, event_errors, events_evicted}, "anomalies": [...], "anomaly_count": N}``. Пустая
        топология (бэкенд не прогрет) → ``processes == {}`` + hint.

        Счётчики в ``router`` могут быть ``None`` — «показания нет» (строгий край
        ``protocol.py``), это НЕ ноль. Ключ ``missing`` появляется только при
        расхождении формы ответа и дублируется аномалией ``counter_missing``.
    """
    anomalies: List[Dict[str, Any]] = []
    processes: Dict[str, Dict[str, Any]] = {}

    # Ф1 Task 1.5: поддерево целиком, а не только имена — в нём уже лежит ветка
    # ``health`` каждого процесса (самопубликация heartbeat, контракт
    # ``process_module/health/schema.py``). Ноль новых IPC-команд и ноль новых
    # round-trip: тот же самый вызов, из которого раньше брали одни ключи.
    topology = drv._state_topology(timeout=timeout)
    procs = sorted(topology)
    if not procs:
        anomalies.append(
            {"kind": "empty_topology", "detail": "state-топология пуста — бэкенд не прогрет или нет соединения"}
        )

    # Fan-out параллельно по процессам: request() конкурентно-безопасен by design
    # (pending-слоты по request_id, один reader), а 4 серийных round-trip'а × N
    # процессов превращали бы «один вызов = вся картина» в серийный обход.
    def _collect(proc: str) -> Any:
        """Секция одного процесса; ЛЮБОЙ сбой возвращается значением, не исключением.

        Контракт модуля — best-effort: «не ответившая ручка — честная пометка, остальные
        секции работают». Но исключение внутри пула (не error-dict, а именно raise:
        разрыв соединения, кривой ответ) пробивалось наружу через ``pool.map`` и роняло
        ВЕСЬ overview — первая команда сессии падала целиком из-за одного больного
        процесса. Возвращаем исключение как значение и разбираем ниже.
        """
        try:
            return (
                drv.worker_status(proc, timeout=timeout),
                drv.router_stats(proc, timeout=timeout),
                drv.queues(proc, timeout=timeout),
                drv.introspect_memory(proc, timeout=timeout),
                drv.observability_counters(proc, timeout=timeout),
            )
        except Exception as exc:  # noqa: BLE001 — сбой одного процесса не должен рушить сводку
            return exc

    collected: Dict[str, tuple] = {}
    if procs:
        with ThreadPoolExecutor(max_workers=min(8, len(procs)), thread_name_prefix="bctl-overview") as pool:
            collected = dict(zip(procs, pool.map(_collect, procs)))

    for proc in procs:
        section = collected[proc]
        # Major 1 ревью 1.5: health зависит только от topology и читается ДО судьбы
        # секции — упавший fan-out не глушит показание, которое уже в руках.
        health_card, health_hints = _health_signals(topology.get(proc), proc)
        anomalies.extend(health_hints)
        if isinstance(section, BaseException):
            processes[proc] = {
                "ok": False,
                "error": f"{type(section).__name__}: {section}",
                "process": proc,
            }
            if health_card is not None:
                processes[proc]["health"] = health_card
            anomalies.append(
                {
                    "kind": "introspect_failed",
                    "process": proc,
                    "detail": f"сбор секции упал: {type(section).__name__}: {section}",
                }
            )
            continue
        ws, rs, qd, mem, obs = section
        # Воркеры — до статус-строки: сводка компактна, детали — get_status.
        workers = {name: (w.get("status") if isinstance(w, dict) else w) for name, w in (ws.workers or {}).items()}
        # Главный перф-сигнал воркеров (effective_hz) сводка теряла, схлопывая их до
        # статус-строк — за ним приходилось идти в introspect.status отдельно. Ведём
        # ведущий темп процесса прямо в карточке; отставание от target — подсказка.
        # Внимание: «ведущий» здесь — МАКСИМУМ effective_hz по воркерам, а ``state.fps`` процесса
        # с Task 0.8 — пара САМОЙ МЕДЛЕННОЙ стадии (ADR-PM-063): два числа разного смысла.
        leading_hz, hz_degraded = _process_hz(ws.workers)
        failed_handles = [
            name
            for name, ok in (("status", ws.ok), ("router_stats", rs.ok), ("queues", qd.ok), ("memory", mem.ok))
            if not ok
        ]
        # Ключи, по которым ручка данных не дала. Пусто при здоровой форме — карточка
        # тогда байт-в-байт прежняя, лишнего шума в типовой сводке нет.
        missing_by_source = {
            source: names
            for source, names in (
                ("router", rs.missing),
                ("queues", qd.missing),
                ("status", ws.missing),
                ("memory", mem.missing),
            )
            if names
        }
        processes[proc] = {
            "ok": not failed_handles,
            "status": ws.status,
            "workers": workers,
            "router": {
                "sent_ok": rs.sent_ok,
                "received": rs.received,
                "middleware_dropped": rs.middleware_dropped,
                "errors": rs.errors,
            },
            "queues": qd.sizes,
            "memory_ok": mem.ok,
            "hz": leading_hz,
            # 2.V2. Пустой словарь = тишина: ни один класс потери наблюдаемости не
            # шевельнулся. ``None`` = спросить не удалось, и это НЕ тишина.
            "observability_losses": obs.nonzero if obs.ok else None,
        }
        if missing_by_source:
            processes[proc]["missing"] = missing_by_source
        if health_card is not None:
            processes[proc]["health"] = health_card

        if failed_handles:
            anomalies.append(
                {
                    "kind": "introspect_failed",
                    "process": proc,
                    "detail": f"не ответили ручки: {', '.join(failed_handles)}",
                }
            )
        # Отсутствующий счётчик — аномалия сам по себе, а не тихий пропуск: раньше
        # ответ без секции ``router_stats`` давал «0 и тишину», и агент читал это как
        # доказанное «трафика не было». Ручка, ответившая не тем, отличается от
        # не ответившей — поэтому причина названа в detail.
        for source, keys in (("router_stats", rs.missing), ("queues", qd.missing)):
            if not keys:
                continue
            answered = rs.ok if source == "router_stats" else qd.ok
            cause = "ручка ответила, форма разошлась" if answered else "ручка не ответила"
            anomalies.append(
                {
                    "kind": "counter_missing",
                    "process": proc,
                    "detail": f"{source}: нет показаний по {', '.join(keys)} ({cause})",
                }
            )
        # 2.V2 — тишина в покое как живой инвариант. Ненулевой класс потери
        # наблюдаемости обязан быть виден ПЕРВОЙ командой сессии, а не только
        # тесту: резидуал P3 (свежий ErrorManager давал два
        # unresolved_channel_records в полном покое) прожил незамеченным всю Ф0
        # именно потому, что спросить об этом снаружи было нечем.
        #
        # Флагается ПОЖИЗНЕННОЕ значение, а не прирост, — сознательно иначе, чем
        # у кумулятивных счётчиков driver'а ниже. Там прирост отделяет «свежую
        # беду» от «шрама»; здесь шрам не бывает приемлемым: потеря записи
        # наблюдаемости не залечивается тем, что она случилась давно. Свежесть
        # видна по самому числу при повторной сводке.
        for plane, hits in (obs.nonzero or {}).items():
            detail = ", ".join(f"{key}={value}" for key, value in sorted(hits.items()))
            anomalies.append(
                {"kind": "observability_loss", "process": proc, "detail": f"плоскость {plane!r}: {detail}"}
            )
        # Потери и отказ счётчиков журнала — из того же ответа introspect.observability.
        anomalies.extend(journal_overview_hints(proc, obs.raw))
        # Ф1.1 (C3) — исключение, вышедшее из потока. СВОЙ kind, а не
        # ``observability_loss``: там речь о записях, которых нет, здесь — о
        # записи, которая ЕСТЬ и говорит про упавший поток. Слить их в одну
        # подсказку значило бы предложить оператору чинить журнал вместо
        # процесса. Читается из СЫРОЙ секции (``planes``), а не из ``nonzero``:
        # ``nonzero`` — про классы потери, и добавить имя туда значило бы
        # объявить отказ процесса потерей наблюдаемости.
        error_plane = (obs.planes or {}).get("error") if obs.ok else None
        if isinstance(error_plane, dict) and _is_positive(error_plane.get("thread_exceptions")):
            anomalies.append(
                {
                    "kind": "thread_exceptions",
                    "process": proc,
                    "detail": f"thread_exceptions={error_plane['thread_exceptions']}",
                }
            )
        if not obs.ok:
            anomalies.append(
                {
                    "kind": "observability_unavailable",
                    "process": proc,
                    "detail": "introspect.observability не ответила — потери плоскостей НЕ проверены",
                }
            )
        elif obs.missing:
            anomalies.append(
                {
                    "kind": "counter_missing",
                    "process": proc,
                    "detail": f"observability: нет показаний по {', '.join(obs.missing)} "
                    "(ручка ответила, форма разошлась)",
                }
            )
        if _is_positive(rs.middleware_dropped):
            anomalies.append(
                {"kind": "router_dropped", "process": proc, "detail": f"middleware_dropped={rs.middleware_dropped}"}
            )
        if _is_positive(rs.errors):
            anomalies.append({"kind": "router_errors", "process": proc, "detail": f"errors={rs.errors}"})
        # Т.2: асимметрия ревью — потери хвоста наблюдаемости (obs_transport ниже)
        # были видны, а две потери на очередях ПОЛУЧАТЕЛЯ — нет, хотя обе уже
        # разбирались ``RouterStats.from_response`` (protocol.py:203, :216).
        # ``queue_data_evicted`` — вытеснение из data-очереди (drop_oldest, приём
        # кадров): компромисс задержки против буферизации, тот же счётчик, что
        # ``_bound_lag`` в data_receiver.py:120 называет по имени в живом инциденте
        # 2026-08-12 (1646 вытесненных кадров у `seg`). Ожидаемый класс потерь —
        # DATA-плоскость, поэтому kind отдельный от ``observability_loss``.
        if _is_positive(rs.queue_data_evicted):
            anomalies.append(
                {
                    "kind": "queue_data_loss",
                    "process": proc,
                    "detail": f"queue_data_evicted={rs.queue_data_evicted}",
                }
            )
        # ``queue_never_drop_loss_total`` — очередь CONTROL-плоскости с гарантией
        # «не дропаем» (never-drop QoS-класс); ненулевое значение значит, что
        # гарантия НЕ УДЕРЖАЛАСЬ — строго хуже вытеснения data-очереди выше, где
        # потеря входит в контракт. Эмитент — RouterManager.get_shm_stats()
        # (router_manager.py:1819, ``queue_registry.never_drop_loss_total``, Ф4
        # Task 4.3; сам счётчик растит ``_report_never_drop_loss``,
        # shared_resources_module/queues/core/manager.py:538). Счётчик отдавала и
        # ``introspect.router_stats``, и ``RouterStats`` его разбирал — но сводка,
        # с которой начинается любая сессия, о нём не говорила ни слова, то есть
        # увидеть потерю можно было только зная, что о ней надо спросить.
        # kind отдельный и от ``router_dropped``/``router_errors`` (те —
        # middleware/обработка сообщений, не очередь получателя) и от
        # ``queue_data_loss`` выше — иначе оператор не отличил бы допустимую
        # потерю data-плоскости от сорванной гарантии control-плоскости.
        if _is_positive(rs.queue_never_drop_loss_total):
            anomalies.append(
                {
                    "kind": "control_plane_loss",
                    "process": proc,
                    "detail": f"queue_never_drop_loss_total={rs.queue_never_drop_loss_total}",
                }
            )
        # Ф7.х: транспортные потери хвоста наблюдаемости. По замыслу Ф7.3 они
        # молчат в логах и НЕ растят общий errors (иначе петля Б-6) — значит
        # аномалия отсюда и есть единственное место, где оператор их увидит
        # без ручного чтения router_stats (находка Н-3 ревью корзины).
        obs_transport = {
            "queue_observability_evicted": rs.queue_observability_evicted,
            "queue_observability_send_failed": rs.queue_observability_send_failed,
            "observability_delivery_failed": rs.observability_delivery_failed,
        }
        obs_transport_hits = {k: v for k, v in obs_transport.items() if _is_positive(v)}
        if obs_transport_hits:
            detail = ", ".join(f"{k}={v}" for k, v in sorted(obs_transport_hits.items()))
            anomalies.append({"kind": "observability_loss", "process": proc, "detail": f"транспорт хвоста: {detail}"})
        if ws.ok and ws.status not in (None, "running"):
            anomalies.append({"kind": "process_not_running", "process": proc, "detail": f"status={ws.status!r}"})
        for hit in hz_degraded:
            anomalies.append(
                {
                    "kind": "hz_degraded",
                    "process": proc,
                    "detail": f"воркер {hit['worker']!r}: {hit['effective_hz']} Гц < {HZ_DEGRADED_FRACTION:.0%} "
                    f"от target {hit['target_hz']} Гц",
                }
            )
        for qname, depth in (qd.sizes or {}).items():
            if isinstance(depth, int) and depth >= QUEUE_DEPTH_HINT:
                anomalies.append(
                    {"kind": "queue_depth", "process": proc, "detail": f"очередь {qname!r} глубиной {depth}"}
                )

    # Локальные источники (0 IPC): ОДИН снимок read-model (двойной full-copy под
    # общим с reader-потоком локом был бы лишним) + фильтрация по суффиксам локально.
    snapshot = drv.telemetry_snapshot()
    fps: Dict[str, Any] = {}
    for path, rec in snapshot.get("metrics", {}).items():
        if drv._telemetry_matches_metric(path, "fps"):
            fps[path] = rec.get("value")
            proc = rec.get("process")
            running = proc in processes and processes[proc].get("status") == "running"
            if running and rec.get("value") == 0:
                anomalies.append({"kind": "fps_zero_while_running", "process": proc, "detail": path})
        elif drv._telemetry_matches_metric(path, "supervisor.event") and rec.get("value") == "recovered":
            anomalies.append({"kind": "recent_recovery", "process": rec.get("process"), "detail": f"{path}=recovered"})

    # Ф2 Task 2.8: находка стенда Ф1.5 — холодная агентская сессия видела
    # ``telemetry.fps == {}`` МОЛЧА. Причина законная (наполняет ``watch_like_gui``/
    # ``state_subscribe``, см. докстринг ``telemetry_snapshot``), но сама сводка о
    # предусловии молчала, и обещание «один вызов = вся картина» держало для
    # людей-операторов и ломалось ровно для агентов, которые не знают, что
    # подписаться нужно СНАЧАЛА. Сигнал «подписки нет» берём из уже полученного
    # ``snapshot["ingest_active"]`` — второй round-trip не нужен, overview и так
    # делает ровно один ``telemetry_snapshot()`` (комментарий выше). Активная
    # подписка при пустом снимке — законное «дельт ещё не было» (в т.ч. если
    # паттерн подписки не покрывает ``processes.**`` — та же оговорка, что в
    # докстринге ``telemetry_snapshot`` про ``ingest_active``), и здесь НАМЕРЕННО
    # молчим: ложный hint хуже тишины (прямое требование задачи 2.8).
    if snapshot.get("count", 0) == 0 and not snapshot.get("ingest_active"):
        anomalies.append(
            {
                "kind": "telemetry_readmodel_empty",
                # Н-6 (добор ревью Ф2): «наполнит» без оговорки — обещание, а у
                # пустоты есть ТРЕТЬЯ штатная причина, которую ingest_active не
                # различает (закрытый publisher-gate в источнике, см. докстринг
                # ``driver.telemetry_snapshot``) — после неё watch_like_gui не
                # поможет, а второй подсказки уже не будет (условие anomaly
                # больше не выполняется под активной подпиской). Вторая дорога
                # названа здесь заранее, а не после повторной немоты.
                "detail": (
                    "state-подписки нет — watch_like_gui наполнит; если после "
                    "него снимок всё ещё пуст — introspect.telemetry, поле gate_active"
                ),
            }
        )

    events_stats = drv.events_stats()
    events_evicted = {plane: st["evicted"] for plane, st in events_stats.get("planes", {}).items() if st.get("evicted")}

    # Счётчики driver'а КУМУЛЯТИВНЫ: одна давняя ошибка светилась аномалией в КАЖДОЙ
    # последующей сводке, и «свежая беда» была неотличима от «шрама» (Task 5.3).
    # Флагаем только прирост с прошлого overview; lifetime-значения остаются в ответе
    # плоскими ключами (на них опираются потребители), дельты — рядом в ``deltas``.
    totals = {
        "late_replies": drv.late_replies,
        "event_errors": drv.event_errors,
    }
    seen = getattr(drv, "_overview_counters_seen", None) or {}
    deltas = {key: value - seen.get(key, 0) for key, value in totals.items()}
    try:
        drv._overview_counters_seen = dict(totals)  # noqa: SLF001 — память сводки на этом driver'е
    except Exception:  # noqa: BLE001 — fake-driver без сеттера не должен ронять сводку
        pass

    driver_section = {
        **totals,
        "deltas": deltas,
        "events_evicted": events_evicted,
    }
    if deltas["late_replies"] > 0:
        anomalies.append(
            {
                "kind": "late_replies",
                "detail": f"late_replies +{deltas['late_replies']} (всего {totals['late_replies']})",
            }
        )
    if deltas["event_errors"] > 0:
        anomalies.append(
            {
                "kind": "event_callback_errors",
                "detail": f"event_errors +{deltas['event_errors']} (всего {totals['event_errors']})",
            }
        )
    for plane, evicted in events_evicted.items():
        anomalies.append(
            {"kind": "events_evicted", "detail": f"плоскость {plane!r}: вытеснено {evicted} (читатели отстают)"}
        )

    return {
        "success": True,
        "processes": processes,
        "telemetry": {"fps": fps},
        "driver": driver_section,
        "anomalies": anomalies,
        "anomaly_count": len(anomalies),
    }


__all__ = ["system_overview", "QUEUE_DEPTH_HINT", "HZ_DEGRADED_FRACTION"]
