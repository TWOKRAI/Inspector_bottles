# -*- coding: utf-8 -*-
"""
Wiring ObservabilityHub в composition root процесса (Ф5.16).

Композиция уровня 1 («рыба») поверх готовых примитивов уровня 0
(ObservabilityHub из channel_routing, ObservabilityDrainAdapter). Владелец
дренажа — ProcessModule (решение владельца 2026-07-09 §6.1, НЕ app_module).

Модель дренажа (§6.1, инвариант 3; **упрощена в 2.2, 2026-07-28**):
  - Один hub на процесс, тег = имя процесса.
  - Пилот — worker_module: его реестр слотов пуст (managers={}), поэтому
    подмена logger/stats на hub безопасна.
  - stats worker'а → hub (bounded-буфер) → drain по такту heartbeat в реальный
    StatsManager через ObservabilityDrainAdapter.
  - **logger-слот worker'а — РЕАЛЬНЫЙ logger_manager, целиком.** Лога в hub-буфере
    больше нет ни на одной severity.
  - error-слот worker'а (track_error) остаётся РЕАЛЬНЫМ error_manager —
    write-through: error/critical пишутся синхронно, минуя буфер, потому что
    auto-restart (Ф3.7) убивает процесс SIGKILL'ом, обходя finally/atexit.

**Почему лог-буфер снят (2.2 — «писателей в пределе один»).** До 2026-07-28 здесь
жил `_LoggerSlotSplitter` — per-severity маршрутизатор поверх слота: `error/critical`
write-through в реальный логгер, ниже — в hub-буфер. Он появился как ЛЕКАРСТВО от двух
воспроизведённых дефектов буферизации лога:

  * **R1 (дубль):** drain клал error-лог в стор как `kind='log'`, а `adapter.apply_log`
    переигрывал его в `logger_manager`, где tap (min ERROR) писал ВТОРУЮ запись
    `kind='error'` — дубль в сторе и в обеих вкладках GUI;
  * **R3 (потеря):** при SIGKILL недренированный буфер пропадал вместе с crash-логом.

Снят сам буфер лога — и оба дефекта исчезают **по построению**, а не по договорённости:
переигрывать нечего (`drained[KIND_LOG]` пуст всегда), терять при SIGKILL нечего
(запись уже у писателя). Расщепитель был вторым местом, где решалась судьба лог-записи,
то есть вторым маршрутизатором рядом с `LoggerCore`; после снятия точка одна.

**Что при этом НЕ потеряно — и почему это проверено, а не заявлено.** Живой хвост
sub-ERROR логов подписчикам (GUI, backend_ctl) раньше шёл пачкой из drain-петли. Ровно
ту же роль уже играет `log.tail.subscribe` — tap прямо на `logger_manager` с уровнем от
подписчика (`log_tail::{subscriber}`, Ф1.5). После снятия буфера записи доезжают до
логгера СРАЗУ, поэтому этот tap видит их живьём и на своём уровне; hub-форвардер несёт
теперь stats и error-хвост. Второй механизм доставки для лога был лишним.

Цена: sub-ERROR лог воркера пишется синхронно в момент эмиссии, а не пачкой по
heartbeat. Отклонённая гейтом запись стоит ~240 нс, вся плоскость на живой нагрузке
(8 процессов × 21 Гц) — 0.03 % ядра, поэтому отсрочка записи ценой второго
маршрутизатора не окупалась.

Хелпер намеренно тонкий и без импорта самого ProcessModule — тестируется в
изоляции (см. tests/test_observability_wiring.py).
"""

from __future__ import annotations

import importlib
import inspect
import re
import threading
import time
from typing import Annotated, Any, Callable, Dict, Iterable, List, Optional, Protocol, Tuple, Union, cast

from pydantic import Field

from ..._fallback import FallbackLogger
from ...channel_routing_module.levels import normalize_level_name
from ...channel_routing_module.observability import (
    KIND_LOG,
    KIND_OBSERVATION,
    KIND_STATS,
    ObservabilityDrainAdapter,
    ObservabilityHub,
    ObservabilityStore,
    RecordForwardChannel,
    StoreTapChannel,
    hub_record_to_display,
)
from ...data_schema_module import SchemaBase, check_field, read_config_key
from ..boundary_safe import _boundary_safe

# Ф2 (задача 2.2): единственный источник дефолтов истории — схема; см.
# DEFAULT_HISTORY_* ниже и resolve_history_store_settings. Импорт верхнего
# уровня безопасен: `observability_config.py` не импортирует `managers/*`
# ни прямо, ни транзитивно (её импорты — data_schema_module,
# observability_declarations, logger_module.configs, statistics_module,
# channel_routing_module.levels, .observation_policy).
from ..configs.observability_config import ObservabilityCommandsConfig, ObservabilityConfig

# Имена store-tap'ов (хэндлы для remove_tap на teardown). Вешаем на ОБА
# менеджера: error_manager (track_error/write-through) и logger_manager
# (logger.error/ctx.log_error) — приложение логирует ошибки и туда, и туда.
STORE_ERROR_TAP = "observability_store::error"
STORE_LOGGER_TAP = "observability_store::logger_error"

# Префикс forward-tap'ов live-хвоста hub→подписчик (Ф5.20b), симметрично store-tap'ам.
# F1: имена tap'ов KEYED по subscriber — несколько подписчиков (GUI + backend_ctl)
# держат независимые форвардеры на ОДНОМ процессе (раньше был единственный слот →
# второй подписчик угонял хвост у первого). Образец — log.tail (``log_tail::{subscriber}``).
FORWARD_TAP_PREFIX = "observability_forward"


def forward_tap_names(subscriber: str) -> Tuple[str, str, str]:
    """Детерминированные имена forward-tap'ов подписчика (F1: per-subscriber).

    Возвращает ``(batch, error, logger)`` — уникальные по подписчику имена каналов,
    чтобы форвардеры разных подписчиков не пересекались в реестре tap'ов менеджера.
    """
    base = f"{FORWARD_TAP_PREFIX}::{subscriber}"
    return f"{base}::batch", f"{base}::error", f"{base}::logger_error"


def wire_process_observability(
    process_name: str,
    worker_manager: Optional[Any],
    logger: Optional[Any],
    stats: Optional[Any],
    error: Optional[Any],
) -> Tuple[Optional[ObservabilityHub], Optional[ObservabilityDrainAdapter]]:
    """Создать hub процесса и инъектировать его в слоты пилота (worker_module).

    Args:
        process_name:   Тег hub'а (== имя процесса).
        worker_manager: Пилотный ObservableMixin (слоты подменяются). None →
                        no-op (процесс без воркеров: нечего пилотировать).
        logger/stats/error: Реальные sink-менеджеры для drain-адаптера.

    Returns:
        (hub, adapter) или (None, None) если worker_manager отсутствует.

    Post:
        - worker.get_manager('logger') is logger  (write-through на ВСЕХ severity);
        - worker.get_manager('stats') is hub  (чистый буфер);
        - worker.get_manager('error') is error  (write-through, НЕ hub);
        - adapter сконфигурирован на реальные logger/stats/error;
        - у stats-менеджера поднят канал hub_stats (2.1): снапшот окна едет в
          stats-слот hub'а, а оттуда дренажом в стор и живые хвосты.
    """
    if worker_manager is None:
        return None, None

    hub = ObservabilityHub(process_name)
    adapter = ObservabilityDrainAdapter(logger=logger, stats=stats, error=error)

    # stats worker'а → hub (буфер, drain по heartbeat).
    # logger-слот → РЕАЛЬНЫЙ logger_manager целиком (2.2): лог-буфера больше нет,
    # поэтому R1 (дубль через переигрывание) и R3 (потеря при SIGKILL) невозможны
    # по построению — переигрывать и терять нечего. См. шапку модуля.
    # Вырожденный случай logger=None: слотом остаётся hub — записи не исчезают
    # молча, а копятся в bounded-канале со счётчиком потерь.
    worker_manager.register_manager("logger", logger if logger is not None else hub)
    worker_manager.register_manager("stats", hub)
    # Write-through путь: error/critical (track_error) → реальный error_manager напрямую.
    if error is not None:
        worker_manager.register_manager("error", error)

    # Задача 2.1: обратная дорога — снапшот окна StatsManager'а в stats-слот
    # hub'а, откуда drain доносит его до стора и живых хвостов. Регистрирует
    # канал САМ менеджер (его ``_setup_channels``), а не мы: канал, поставленный
    # снаружи, не пережил бы ``config.reload`` — базовый ``reconfigure`` чистит
    # реестр каналов и собирает его заново из конфига.
    #
    # ``getattr`` не ради вежливости к отсутствию метода, а ради того, что
    # ``stats`` здесь duck-typed и в тестах бывает дублем: настоящий
    # ``StatsManager`` метод несёт всегда (контракт-тест
    # ``test_hub_stats_channel``), поэтому молчаливого no-op на боевом пути тут
    # нет — есть отсутствие требования к чужим дублям.
    attach = getattr(stats, "attach_observability_hub", None)
    if callable(attach):
        attach(hub)

    return hub, adapter


def drain_process_observability(
    hub: Optional[ObservabilityHub],
    adapter: Optional[ObservabilityDrainAdapter],
    store: Optional[ObservabilityStore] = None,
    forwarders: Union[Callable[[List[dict]], None], Iterable[Callable[[List[dict]], None]], None] = None,
    stats_to_flush: Optional[Any] = None,
) -> None:
    """Слить буфер hub'а (log/stats/observation) в реальные менеджеры, стор и live-хвосты.

    Зовётся по такту heartbeat и финально на graceful-teardown. `drain_all()`
    осушает каналы — вызываем ОДИН раз и разветвляем: adapter → sink-менеджеры,
    store → персистентная история (Ф5.20a), forwarders → live-хвосты hub→подписчики
    (Ф5.20b). F1: ``forwarders`` — итерабл форвардеров (по одному на подписчика,
    фан-аут одной и той же пачки записей каждому) ИЛИ единственный callable
    (back-compat). Буфер дренируется РОВНО один раз независимо от числа подписчиков.

    **После 2.2 у пилота в hub'е нет ЛОГА вообще** — ни одной severity: logger-слот
    write-through в реальный менеджер, поэтому `drained[KIND_LOG]` пуст, а
    `adapter.apply_log` для пилота не срабатывает. Ключ остаётся в контракте: hub —
    примитив уровня 0, и лог в него может положить другой владелец. Ошибки попадают
    в стор и в GUI отдельными tap'ами на error/logger-менеджерах, лог — tap'ом
    `log.tail` на logger_manager, НЕ отсюда.
    Исключения глушим: дренаж телеметрии не должен ронять такт heartbeat
    (урок 2.1 — health self-publish не критичен).
    """
    if hub is None:
        return
    # Задача 2.1, ФИНАЛЬНЫЙ дренаж: закрыть окно агрегации ДО того, как забирать
    # буфер. Порядок останова — `stop_all_workers` → этот дренаж → `shutdown()`
    # менеджеров, а последний снапшот `StatsManager` рождается в его
    # ``shutdown()``, то есть ПОСЛЕ. Без этого шага он ложился бы в hub, из
    # которого уже никто не читает (стор к тому моменту закрыт), и последнее
    # окно смены пропадало бы молча — на каждом процессе, каждый останов.
    # На такте heartbeat параметр не передаётся: там окно закрывает свой таймер,
    # а принудительный сброс сбивал бы темп агрегации.
    if stats_to_flush is not None:
        try:
            stats_to_flush.flush()
        except Exception:  # nosec B110 — сбой сброса не должен сорвать teardown
            pass
    drained = hub.drain_all()
    if adapter is not None:
        adapter.apply_drained(drained)
    # stats из hub'а — общий срез для стора и live-хвоста. KIND_LOG у пилота пуст
    # (logger-слот write-through), но ключ читаем: hub — примитив уровня 0, и лог
    # в него вправе положить другой владелец. Пустой список безвреден.
    #
    # KIND_OBSERVATION (задача 3.2) — записи порта наблюдений (уровни плагинов,
    # kind=observation), эмитированные heartbeat'ом ПОД ТЕМ ЖЕ гейтом, что и лист
    # дерева. Адаптер их не трогает (см. docstring apply_drained) — они едут в
    # стор и живые хвосты той же дорогой, что stats: «хвост и стор видят уровни
    # без второго механизма» (Task 3.1 §5, обещание, которое эта строка выполняет).
    records = drained.get(KIND_LOG, []) + drained.get(KIND_STATS, []) + drained.get(KIND_OBSERVATION, [])
    if store is not None and records:
        try:
            store.append_records(records)
        except Exception:  # nosec B110 — сбой стора не критичен для heartbeat
            pass
    # F1: фан-аут пачки каждому подписчику. Один callable → back-compat (обернём).
    if records and forwarders is not None:
        fwds: Iterable[Callable[[List[dict]], None]] = (forwarders,) if callable(forwarders) else forwarders
        for fwd in fwds:
            try:
                fwd(records)
            except Exception:  # nosec B110 — сбой доставки одному хвосту не рушит остальные
                pass


class ForwarderWithCounters(Protocol):
    """``forwarder`` из :func:`wire_observability_forward` (Task 0.5c, c6).

    Вызываемый для drain-петли плюс атрибут ``counters_snapshot`` — сумма
    счётчиков созданных каналов подписчика; его читает :func:`forwarders_plane_report`.
    """

    def __call__(self, hub_records: List[dict]) -> None: ...

    def counters_snapshot(self) -> dict[str, int]: ...


def wire_observability_forward(
    router: Any,
    subscriber: str,
    sender: str,
    logger_manager: Optional[Any] = None,
    error_manager: Optional[Any] = None,
    min_level: str = "ERROR",
) -> Tuple[ForwarderWithCounters, list]:
    """Собрать live-форвардер hub→подписчик и повесить error-tap'ы (Ф5.20b).

    Симметрично ``wire_observability_store`` (Ф5.20a), но записи не в SQLite, а
    адресным router-пушем ``command="observability.record"`` на подписчика:
      - log/stats — пачкой из drain-петли: возвращаемый ``forwarder(hub_records)``
        нормализует hub-записи в display-вид и пушит одним сообщением;
      - error/critical — по одной у tap'а на logger+error менеджерах (min ERROR),
        те же write-through записи, что ловит store-tap.

    F1: имена tap'ов и канала — per-subscriber (``observability_forward::{subscriber}::…``),
    поэтому форвардеры разных подписчиков (GUI + backend_ctl) сосуществуют на одном
    процессе и не перетирают друг друга (раньше был единственный слот на процесс).

    Ф6.х.5 (корневая причина З-1): порог tap'ов был захардкожен ``"ERROR"`` без
    ручки — аудит-записи (INFO) не проходили никогда, а batch-путь структурно
    пуст (см. ниже), то есть подписка «успешна», а событий ноль. Уровень теперь
    задаёт подписчик — тем же правом, что у ``log.tail.subscribe``.

    **Batch-половина ЖИВА с задачи 2.1.** Раньше здесь стояло «forwarder не
    вызывается ни разу, stats-плоскость хвоста пуста»: слот stats принадлежал
    одному владельцу (``WorkerManager``), а метрик он не шлёт. Теперь второй
    владелец — канал ``hub_stats`` ``StatsManager``'а: он кладёт в слот снапшот
    окна, и подписчик получает записи ``kind="stats"`` пачкой из drain-петли
    (ADR-SM-010 / ADR-CRM-015). Проверено живым хвостом на стенде.

    Args:
        router: живой RouterManager процесса (синхронный ``send``, Task 0.5c).
            None → пуш не уходит, записи считаются в ``send_failed``.
        subscriber: адрес GUI-процесса (``targets=[subscriber]``).
        sender: имя процесса-источника.
        logger_manager/error_manager: менеджеры с ``add_tap`` (error-хвост).
        min_level: порог tap'ов на logger/error менеджерах (дефолт ERROR —
            прежнее поведение; INFO/DEBUG открывает живой хвост).

    Returns:
        (forwarder, taps) — forwarder: Callable для drain-петли; taps: список
        (manager, tap_name) для unwire. У ``forwarder`` есть атрибут
        ``counters_snapshot()`` — сумма счётчиков созданных каналов подписчика
        (Task 0.5c); его читает :func:`forwarders_plane_report`.
    """
    batch_name, error_name, logger_name = forward_tap_names(subscriber)
    batch_channel = RecordForwardChannel(router=router, subscriber=subscriber, sender=sender, name=batch_name)
    # Task 0.5c (c6): СОБСТВЕННЫЙ список созданных каналов — в цикле ниже
    # переменная `channel` перезаписывается, а `taps` хранит (mgr, tap_name).
    created: list[RecordForwardChannel] = [batch_channel]

    def forwarder(hub_records: List[dict]) -> None:
        # process=sender (5.21 (c)): каждая live-запись несёт имя процесса-источника.
        batch_channel.push_batch([hub_record_to_display(r, process=sender) for r in hub_records])

    taps: list[Tuple[Any, str]] = []
    for mgr, tap_name in ((error_manager, error_name), (logger_manager, logger_name)):
        if mgr is None or not hasattr(mgr, "add_tap"):
            continue
        channel = RecordForwardChannel(router=router, subscriber=subscriber, sender=sender, name=tap_name)
        mgr.add_tap(channel, min_level=min_level, name=tap_name)
        created.append(channel)
        taps.append((mgr, tap_name))

    def counters_snapshot() -> dict[str, int]:
        """Сумма ``counters_snapshot()`` созданных каналов подписчика (batch + tap'ы)."""
        total = {"sent": 0, "messages": 0, "dropped": 0, "send_failed": 0}
        for created_channel in created:
            for key, value in created_channel.counters_snapshot().items():
                total[key] = total.get(key, 0) + value
        return total

    # Атрибут на замыкании, а не третий элемент кортежа: арность (forwarder, taps)
    # распаковывают вызывающие и тесты. setattr — без нового `# type: ignore`;
    # тип атрибута объявляет Protocol `ForwarderWithCounters` (ревью этапа 5, замечание 5).
    setattr(forwarder, "counters_snapshot", counters_snapshot)
    return cast(ForwarderWithCounters, forwarder), taps


def unwire_observability_forward(taps: Optional[list]) -> None:
    """Снять forward-tap'ы live-хвоста с их менеджеров (unsubscribe/teardown)."""
    for mgr, tap_name in taps or []:
        if mgr is not None and hasattr(mgr, "remove_tap"):
            try:
                mgr.remove_tap(tap_name)
            except Exception:  # nosec B110 — teardown best-effort
                pass


# ---------------------------------------------------------------------------
# Ф8.5 — плоскость документов: второе правило допуска
# ---------------------------------------------------------------------------

#: Адрес ключа в конфиге — он же то, что печатается в WARNING'е. Константа, а не
#: строка по месту: оператор получает адрес, по которому можно ГРЕПНУТЬ конфиг, и
#: этот адрес обязан совпадать с тем, что читает код.
DOCUMENTS_CONFIG_ADDRESS = "observability.documents"

#: Атрибуты процесса, на которых живёт плоскость. Публикация стока (``document_sink``)
#: — не удобство, а условие того, что клиентов у плоскости может быть двое: аудит
#: (пишет фреймворк) и вердикты (пишет приложение) идут в ОДИН экземпляр, то есть в
#: одно соединение и один файл. Заведи приложение свой стор — writer'ов на файл стало
#: бы вдвое больше, а «один писатель на процесс» перестало бы быть правдой.
DOCUMENT_SINK_ATTR = "document_sink"
_PURGE_DEADLINE_ATTR = "_document_purge_at"
_PURGE_INTERVAL_ATTR = "_document_purge_interval"

#: Период уборки по умолчанию, сек. Час — потому что срок хранения документа
#: измеряется сутками и годами: точность уборки в пределах часа не наблюдаема.
DEFAULT_PURGE_INTERVAL_SEC = 3600.0
#: Верхняя граница периода уборки, сек: неделя. Больше — опечатка, а не политика.
MAX_PURGE_INTERVAL_SEC = 604_800.0


class _PurgeIntervalSchema(SchemaBase):
    """Поле ключа ``purge_interval_sec`` (JIW v4): границы и умолчание объявлены здесь один раз.

    Читатель ``read_field`` судит значение вызовом ``model_validate`` этой схемы: число —
    только ``int``/``float``, строка (и ``"60"``) и ``bool`` не годятся, ``nan``/``inf`` и
    больше недели — опечатка, а не политика. Приватное имя: схема — деталь этого модуля.
    """

    purge_interval_sec: Annotated[float, Field(gt=0, le=MAX_PURGE_INTERVAL_SEC, strict=True, allow_inf_nan=False)] = (
        DEFAULT_PURGE_INTERVAL_SEC
    )


#: 1.5i: поток уборки документов процесса. Ручка ``_Sweeper`` живёт на процессе под этим
#: атрибутом; замок — на «проверить и завести» и «снять ручку» (старт и стоп из разных потоков).
SWEEPER_THREAD_PREFIX = "documents-sweep-"
#: Сколько ``unwire_document_sink`` ждёт выхода цикла уборки, сек. Доля бюджета остановки.
SWEEPER_STOP_TIMEOUT_SEC = 0.5
#: Общий срок плоскости документов в ``unwire_document_sink``, сек: ожидание потока + ``close`` стока
#: (остаток передаётся ``close(timeout=…)``). Прежние 2,0 с ``Journal.close``; контракт даёт 2,5.
DOCUMENT_STOP_BUDGET_SEC = 2.0
_SWEEPER_ATTR = "_document_sweeper"
#: Замок прохода процесса: проход любого потока уборки этого процесса идёт только под ним.
_SWEEP_PASS_LOCK_ATTR = "_document_sweep_pass_lock"  # nosec B105 — имя атрибута, не пароль
_SWEEPER_MIN_WAIT_SEC = 0.05
_SWEEPER_LOCK = threading.Lock()

#: C3 (major-10): документы, которые писали в НЕОБЪЯВЛЕННУЮ плоскость. Симметрия с
#: четвёртым классом потери записей (``records_without_channels``): «приёмника нет
#: вовсе» — отдельный диагноз, и лечится он конфигом, а не базой.
#: Счётчик живёт на ПРОЦЕССЕ, а не на ``PluginContext``: контекстов у процесса
#: столько же, сколько плагинов (плюс клоны ``with_config``), и счётчик на
#: контексте показывал бы каждому свою правду.
_DOCS_WITHOUT_SINK_ATTR = "_documents_without_sink"
#: «Уже сказали» — по одному флагу на КЛАСС отказа, а не один на оба: голос про
#: отсутствие плоскости не имеет права заглушить голос про отказ стока.
_DOCS_WARNED_NO_SINK_ATTR = "_documents_warned_no_sink"
_DOCS_WARNED_REFUSED_ATTR = "_documents_warned_refused"
#: Счёт «без стока» пишут разные потоки (плагины, аудит, команды): «прочитать и увеличить»
#: без замка теряет инкременты. Под замком только счётчик и флаг, голос — после него.
_DOCS_WITHOUT_SINK_LOCK = threading.Lock()
#: 1.5e: плоскость объявлена, но не собрана — ``{"stage", "class", "cause", "code", "ts"}``.
_DOCS_SINK_ERROR_ATTR = "_documents_sink_error"
#: Образцы ``failure_cause``/``failure_code`` исключения фабрики (их ставит сторона стока;
#: импортировать её сюда нельзя). Не по образцу — ``""``: свободный текст в отчёт не идёт.
_FAILURE_CAUSE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_FAILURE_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")

#: Этап 6, задача 1.1: адрес плоскости stats в конфиге — тот же приём, что у
#: ``DOCUMENTS_CONFIG_ADDRESS``: оператор получает то, что можно грепнуть.
STATS_CONFIG_ADDRESS = "statistics"

#: Метрики, которые писали в процесс БЕЗ ``StatsManager``. Симметрия с
#: ``_DOCS_WITHOUT_SINK_ATTR``: «менеджера нет вовсе» — диагноз конфига, не базы.
#: Счётчик на ПРОЦЕССЕ, а не на контексте: контекстов у процесса столько же,
#: сколько плагинов, и счётчик на контексте показывал бы каждому свою правду.
_STATS_WITHOUT_PLANE_ATTR = "_stats_without_plane"
_STATS_WARNED_NO_PLANE_ATTR = "_stats_warned_no_plane"


def note_metric_without_plane(svc: Any, metric: str, source: str) -> None:
    """Учесть метрику, которой некуда ехать, и сказать это ОДИН раз (этап 6, 1.1).

    Форма — дословно ``note_document_without_sink``: первый случай WARNING'ом с
    адресом, дальше молча счётчиком. Довод тот же и проверен на документах:
    метрика пишется на такте, и голос на каждую превратил бы ненастроенную
    плоскость в поток, к которому перестают прислушиваться.

    Возврата у метрик нет (``record_metric -> None``, сигнатура дословна
    ``StatsManager``), поэтому счётчик и голос — ЕДИНСТВЕННЫЙ канал, которым
    ненастроенная плоскость наблюдаема. У документов рядом есть ``False``, и
    там же — соблазн счесть этот путь тихим: здесь тихим он быть не может.
    """
    try:
        setattr(svc, _STATS_WITHOUT_PLANE_ATTR, int(getattr(svc, _STATS_WITHOUT_PLANE_ATTR, 0) or 0) + 1)
    except Exception:  # noqa: BLE001 — иммутабельный дубль в тесте не должен ронять линию
        return
    if getattr(svc, _STATS_WARNED_NO_PLANE_ATTR, False):
        return
    try:
        setattr(svc, _STATS_WARNED_NO_PLANE_ATTR, True)
    except Exception:  # noqa: BLE001
        pass
    _process_warn(
        svc,
        f"[stats] метрика {metric!r} от {source!r} писать некуда: у процесса нет StatsManager "
        f"({STATS_CONFIG_ADDRESS}) — дальше считаем молча, "
        f"счётчик в introspect.observability -> stats.without_plane",
    )


def stats_plane_report(svc: Any) -> Dict[str, Any]:
    """Секция ``stats`` для ``introspect.observability`` (этап 6, 1.1).

    Два числа отвечают на разные вопросы, и слить их нельзя:

    * ``declared`` — менеджер поднят, метрике есть куда ехать;
    * ``without_plane`` — сколько метрик написали, когда менеджера нет. Лечится
      конфигом, а не базой.

    Отказов у самого ``StatsManager`` на этом пути не бывает (запись в окно —
    операция в памяти), поэтому третьего числа, симметричного ``dropped``
    документов, здесь нет — пустая графа «не измерено» врала бы о наличии
    механизма отказа.

    **Ф2 (задача 2.1): ``policy`` — третье число той же плоскости.** Числа
    теперь режутся правилами по пути, и без этой секции «метрики нет в окне»
    было бы неотличимо от «метрику никто не писал»: правила, попадания и
    ``dropped_by_rule`` отвечают на «кто её срезал и сколько раз». Читается
    ЖИВОЙ гейт порта через плоскость (:meth:`StatsManager.numbers_policy_view`),
    а не конфиг. Ключ опускается, когда политики нет вовсе, — «правил не
    приносили» и «правила есть, попаданий ноль» это разные ответы, и пустой
    словарь склеил бы их.
    """
    stats = getattr(svc, "stats_manager", None)
    section: Dict[str, Any] = {
        "declared": callable(getattr(stats, "record_metric", None)),
        "without_plane": int(getattr(svc, _STATS_WITHOUT_PLANE_ATTR, 0) or 0),
    }
    policy_fn = getattr(stats, "numbers_policy_view", None)
    if callable(policy_fn):
        try:
            policy_view = policy_fn()
        except Exception as exc:  # noqa: BLE001 — readback не смеет ронять команду диагностики
            policy_view = {"error": repr(exc)}
        if policy_view is not None:
            section["policy"] = policy_view
    return {"stats": section}


def forwarders_plane_report(svc: Any) -> Dict[str, Any]:
    """Секция ``forwarders`` для ``introspect.observability`` (Task 0.5c, c6).

    ``{<subscriber>: {sent, messages, dropped, send_failed}}`` — сумма счётчиков
    каналов, созданных проводкой :func:`wire_observability_forward` для подписчика
    (атрибут ``counters_snapshot`` на ``forwarder``). Читается живой реестр процесса
    ``_observability_forwarders`` (``{subscriber: (forwarder, taps)}``); ссылка берётся
    один раз — реестр меняется атомарным rebind, — и реестр не правится.

    Запись без ``counters_snapshot`` — ``{"error": "AttributeError"}``; исключение при
    вызове или вырожденная запись реестра — ``{"error": <ИмяКласса>}`` без текста
    (текст может нести входное значение). Команда диагностики не падает от
    диагностируемого. Реестра нет — ``{"forwarders": {}}``: ключ есть всегда.
    ``wired_at`` вердикта CTO 4.3b здесь нет: отложен в Task 3.8.
    """
    registry = getattr(svc, "_observability_forwarders", None)
    section: Dict[str, Any] = {}
    if not isinstance(registry, dict):
        return {"forwarders": section}
    for subscriber, entry in list(registry.items()):
        try:
            forwarder, _taps = entry
            counters = getattr(forwarder, "counters_snapshot", None)
            if not callable(counters):
                section[subscriber] = {"error": "AttributeError"}
                continue
            section[subscriber] = counters()
        except Exception as exc:  # noqa: BLE001 — readback не смеет ронять команду диагностики
            section[subscriber] = {"error": type(exc).__name__}
    return {"forwarders": section}


# ---------------------------------------------------------------------------
# Ф3 (задача 3.2, шаг 0) — секция порта наблюдений
# ---------------------------------------------------------------------------


def _observation_policy_report(svc: Any, publications: Dict[str, Any]) -> tuple:
    """``(действующая политика, провенанс)`` порта — читается ЖИВОЙ гейт (Ф4, 4.1).

    Провенанс строится по путям, которые процесс публикует ПРЯМО СЕЙЧАС
    (``processes.<имя>.state.plugins.<писатель>.<лист>``), а не по перечню
    правил: оператор спрашивает «почему ЭТОТ лист едет так», и ответ обязан быть
    про лист, а не про правило, которое, может, ни с чем и не совпало. Про
    правила, не совпавшие ни с чем, отвечает отдельное поле
    ``rules_matched_nothing`` — единственный голос про опечатку в ПУТИ.
    """
    heartbeat = getattr(svc, "_heartbeat", None)
    policy_fn = getattr(heartbeat, "current_observation_policy", None)
    view = policy_fn() if callable(policy_fn) else None
    if not isinstance(view, dict):
        return {}, {
            "declared": False,
            "reason": (
                "у процесса нет heartbeat'а с политикой порта — спрашивать некого; "
                "пустой граф правил ниже означал бы «правил нет», а это другой факт"
            ),
        }

    policy = getattr(heartbeat, "_observation_policy", None)
    sources: Dict[str, Any] = {}
    if policy is not None and publications:
        from ..heartbeat.telemetry import plugin_metric_path

        process = str(getattr(svc, "name", "") or "")
        paths = [
            plugin_metric_path(process, str(writer), str(leaf))
            for writer, values in publications.items()
            for leaf in values
        ]
        sources = policy.provenance_for(paths)

    provenance = {
        "declared": True,
        "section": "observability.observation",
        "sources": sources,
        "rules_matched_nothing": view.get("rules_matched_nothing", []),
        # Ф0.4 (m6): правила, ещё не дожившие до цикла оценки, и возраст самой
        # политики. Без второй пары пустой `rules_matched_nothing` читается
        # одинаково в двух РАЗНЫХ случаях — «правила здоровы» и «судить рано».
        "rules_pending": view.get("rules_pending", []),
        "evaluated_ticks": view.get("evaluated_ticks", 0),
        "legacy_source": view.get("legacy_source"),
    }
    return view, provenance


def observation_plane_report(svc: Any) -> Dict[str, Any]:
    """Секция ``observation`` для ``introspect.observability`` (Ф3, задача 3.2, шаг 0).

    Тройка ``effective``/``provenance``/``counters`` — та же форма, что у логгера
    (перенесено сюда из Task 3.1 шагом 0: у секции не было владельца, а
    ``counters`` до этой задачи физически не существовали).

    ``writers`` — число писателей порта СЕЙЧАС, строится через
    :func:`~...statistics_module.observation.observation_manager.observation_port`
    и НЕЗАВИСИМО от hub'а: критерий П4 задачи 3.3 обязан выполняться и у процесса
    без ``ObservabilityHub`` (readback не смеет отвечать «писателей нет» только
    потому, что хаб не поднят — это два разных факта). Поле продублировано и на
    верхнем уровне секции, и внутри ``effective``: приёмка 3.3 (критерий П4)
    читает его напрямую с секции, а вложенный ``effective.writers`` держит форму
    тройки, обещанную шагом 0.

    ``counters`` читает СЧЁТЧИКИ КАНАЛА (``written``/``dropped`` у
    ``BoundedChannel.get_info()``), а не длину только что слитой пачки: число
    обязано быть видно и между дренажами, а не только в момент вызова
    ``introspect`` сразу после такта heartbeat.

    ``counters.hub`` — ЕСТЬ ЛИ КУДА ПИСАТЬ (находка ревью 2026-08-25,
    воспроизведение: процесс БЕЗ ``_observability_hub`` и процесс С пустым
    hub'ом отдавали ответ байт-в-байт, оба ``{"records": 0, "dropped": 0}``).
    Ноль без этого признака читается оператором как показание — «механизм есть,
    записей не было», — тогда как это могло значить «писать некуда вовсе». Два
    разных факта одним числом. Форма дословна соседней секции ``history`` в
    ответе ТОЙ ЖЕ команды (``builtin_commands._history_report``): признак +
    ``reason``; две секции одного ответа, трактующие «механизма нет»
    по-разному, — это и был дефект.

    ``provenance`` до Ф4 был пуст осознанно (у порта не было ни одной секции
    конфига) и с задачей 4.1 наполнился: секция ``observability.observation``
    существует, и провенанс отвечает на операторский вопрос «КАКОЕ правило
    решило» — тремя литералами источника (дефолт поддерева / белый список
    легаси-секции / явное правило). Это не косметика: в секции с ДВУМЯ разными
    умолчаниями (названная цена варианта «в») отличить «разрешено дефолтом» от
    «разрешено руками» больше нечем.

    Гейт не поднят (нет heartbeat'а / нет ``telemetry.publish``) → ``declared:
    false`` с причиной: пустой граф правил читался бы как «правил нет», тогда
    как это «спрашивать некого». Два разных факта одним видом — тот самый класс,
    которым уже болел соседний ``counters.hub``.
    """
    from ...statistics_module.observation.observation_manager import observation_port

    port = observation_port(svc)
    publications = port.publications() if port is not None else {}
    writers = len(publications)

    hub = getattr(svc, "_observability_hub", None)
    get_channel = getattr(hub, "get_channel", None) if hub is not None else None
    channel = get_channel(KIND_OBSERVATION) if callable(get_channel) else None
    info = channel.get_info() if channel is not None else None

    policy_view, provenance = _observation_policy_report(svc, publications)

    return {
        "observation": {
            "writers": writers,
            "effective": {"writers": writers, **policy_view},
            "provenance": provenance,
            "counters": {
                "hub": isinstance(info, dict),
                "records": int(info.get("written", 0)) if isinstance(info, dict) else 0,
                "dropped": int(info.get("dropped", 0)) if isinstance(info, dict) else 0,
                **(
                    {}
                    if isinstance(info, dict)
                    else {
                        "reason": (
                            "у процесса нет ObservabilityHub — записывать уровни некуда; "
                            "нули ниже означают «механизма нет», а не «записей не было»"
                        )
                    }
                ),
            },
        }
    }


# ---------------------------------------------------------------------------
# Ф4 (задача 4.1) — широкая запись о единице работы: живой хозяин отбора
# ---------------------------------------------------------------------------

#: Адрес ручек отбора в конфиге — он же то, что печатается в предупреждениях.
#: Константа, а не строка по месту: оператор получает адрес, по которому можно
#: грепнуть конфиг, и этот адрес обязан совпадать с тем, что читает код.
EVENTS_CONFIG_ADDRESS = "observability.events"

#: Ключ под-секции внутри разрешённых слоёв ``observability``.
EVENTS_SECTION_KEY = "events"

#: Атрибут процесса, на котором живёт селектор. Имя объявлено ЗДЕСЬ и читается
#: отсюда и фасадом (``PluginContext.write_event``), и протоколом
#: (``IProcessServices.event_selector``): две рукописные копии имени разъезжаются
#: молча — этим уже был дефект ``document_sink`` (Н-9).
EVENT_SELECTOR_ATTR = "event_selector"

#: Широкие записи, ПРОШЕДШИЕ отбор и не принятые носителем. Счётчик отдельный от
#: ``skipped`` намеренно: «прорежено по просьбе оператора» и «отдали, а не взяли»
#: — разные диагнозы, и лечатся они разным (конфигом против кода вызывающего).
#: Без него ``selected`` означал бы «передано», а читался бы как «записано» —
#: названный на этом проекте класс дефекта.
_EVENTS_REFUSED_ATTR = "_wide_events_refused"
_EVENTS_WARNED_REFUSED_ATTR = "_wide_events_warned_refused"

#: Ключ отказа носителя широкой записи в бухгалтерии ``ObservableMixin``
#: (``_call_manager`` пишет её под ``"<менеджер>.<метод>"``). Носитель — ``log_info``,
#: то есть слот ``logger`` и метод ``info``.
CARRIER_FAILURE_KEY = "logger.info"


def carrier_failures(svc: Any) -> Optional[int]:
    """Сколько раз носитель отказал — по СЧЁТЧИКУ, а не по исключению (Ф4, 4.1).

    **Зачем вообще смотреть счётчик.** ``ObservableMixin._call_manager`` ловит
    исключение менеджера сам, считает его в ``manager_call_failures`` и наружу
    ничего не отдаёт. Поэтому до вызывающего пробиваются НЕ все отказы:
    воспроизведено на реальном ``LoggerManager`` со строками, считанными с диска
    (2026-08-16, ревью 4.1)::

        поле=message  write_event=False refused+1 строк+0   (падает на границе _log_info)
        поле=msg      write_event=False refused+1 строк+0
        поле=scope    write_event=True  refused+0 строк+0   ← запись потеряна МОЛЧА
        поле=level    write_event=True  refused+0 строк+0   ← и учёт этого не видел

    Разница в том, ГДЕ имя сталкивается: ``message``/``msg`` — параметр самого
    ``_log_info``, и ``TypeError`` летит до входа в ``_call_manager``;
    ``scope``/``level`` — параметры ``LoggerCore.log``, и туда исключение уже
    внутри try миксина.

    Returns:
        Число отказов пары ``logger.info`` либо ``None`` — у объекта нет
        бухгалтерии миксина вовсе (дубль в тесте), сверять нечем.

    Note:
        Показание СУММАРНОЕ по паре, а не по нашему вызову: отказ ``logger.info``
        из соседнего потока в окне между двумя снятиями будет приписан широкой
        записи. Это делает ``refused`` верхней оценкой, а не точным числом; цена
        принята сознательно — обратная ошибка (потеря, которую никто не считает)
        уже стоила этой задаче блокера ревью.
    """
    if not callable(getattr(svc, "_call_manager", None)):
        return None
    failures = getattr(svc, "_manager_call_failures", None)
    if not isinstance(failures, dict):
        # Бухгалтерия миксина есть, а словаря ещё нет — отказов не было ни одного.
        # Читать это как «сверять нечем» значило бы пропустить ПЕРВЫЙ отказ.
        return 0
    return int(failures.get(CARRIER_FAILURE_KEY, 0) or 0)


class WideEventSelector:
    """Кому из широких записей достаётся место в плоскости логов (Ф4, 4.1).

    Живёт на процессе один экземпляр, создаётся сшивкой на старте
    (:func:`wire_event_selector`) и переживает пересборку конфига: правка ручек
    меняет ПАРАМЕТРЫ, а не состояние — счёт по родам продолжается (тот же довод,
    что у ``RateSampler.configure``: оператор, дёрнувший конфиг под штормом, не
    должен получить шторм заново).

    **Отбор — по РОДУ единицы, а не по тексту записи.** Дроссель логгера
    (``RateSampler``) ключует пару «уровень + текст», а у широкой записи текст
    свой у каждой единицы — на таком ключе он не задросселировал бы ничего.
    Поэтому здесь свой счёт: ``kind`` — это род («inspection», «verdict»), и
    внутри рода работает лесенка ``first_n`` → каждая ``every_mth``-я.

    **Фронт идёт мимо отбора всегда.** ``decisive=True`` — это решение (вердикт,
    авария), а не такт: прорядить его значило бы потерять ровно тот факт, ради
    которого широкая запись и заводилась. Счёт фронтов при этом ведётся отдельно
    от потока и НЕ сдвигает лесенку потока — иначе серия отбраковок меняла бы
    выборку рядовых единиц, и «каждая 10-я» означало бы разное в разные минуты.

    **Голоса при отсеве нет** (Р4.1-10). Отсев по настройке оператора — не потеря,
    а запрошенное прореживание, и голос на каждом такте был бы штормом ровно там,
    где просили тише. Но число обязано быть видно: его отдаёт
    :func:`event_plane_report` в ``introspect.observability -> events``.

    **Потолок числа родов.** Карта родов растёт от того, что кладёт приложение, и
    род, собранный из данных (``f"unit_{n}"``), превратил бы её в утечку. После
    :data:`KIND_CEILING` разных родов новые считаются одним общим родом
    :data:`OVERFLOW_KIND` — вместе с их лесенкой отбора. Это НЕ отказ и не потеря
    записи: столько разных родов — уже почти наверняка динамическая строка в
    ``kind``, и разбирается это по счётчику ``kinds_saturated`` в readback'е.
    Форма взята у детектора незнакомых групп логгера (``_check_scope_declared``),
    где насыщаемость уже названа обязательной.
    """

    #: Разных родов, после которых заводится общий бакет. 64 — с запасом больше,
    #: чем родов у реального приложения (у документов их сегодня два), и заметно
    #: меньше, чем цена карты, растущей от данных.
    KIND_CEILING = 64
    #: Имя общего бакета. Угловые скобки — чтобы он не совпал с родом приложения.
    OVERFLOW_KIND = "<переполнение>"

    __slots__ = ("_knobs", "_lock", "_kinds", "kinds_saturated")

    def __init__(self, first_n: int = 0, every_mth: int = 0) -> None:
        # Лок, а не «атомарность GIL»: решение об отборе — это чтение счётчика,
        # арифметика и запись обратно, то есть три шага, между которыми поток
        # может смениться. Без лока два потока получили бы один и тот же номер
        # единицы, и `first_n` пропустил бы больше, чем просили, а счётчики
        # readback'а разошлись бы с числом записей в плоскости.
        self._lock = threading.RLock()
        #: род → [seen, selected, skipped, decisive]. Списком, а не dataclass'ом:
        #: путь горячий, а полей четыре и все целые.
        self._kinds: Dict[str, List[int]] = {}
        self.kinds_saturated = 0
        self._knobs: Tuple[int, int] = (0, 0)
        self.configure(first_n, every_mth)

    # -- Конфигурация ---------------------------------------------------

    def configure(self, first_n: Any, every_mth: Any) -> Tuple[int, int]:
        """Применить ручки БЕЗ сброса счёта. Возвращает применённую пару.

        Подмена — ОДНИМ кортежем, а не двумя присваиваниями: читатель на горячем
        пути снимает пару одним чтением и не может застать полусмену («новый
        ``first_n`` со старым ``every_mth``»). Тот же приём, что у мутабельного
        publisher-гейта телеметрии (PC 3.1).

        Отрицательное приводится к нулю, а не отвергается: границы держит схема
        (``ObservabilityEventsConfig``, ``min=0``) на входе в слой, и второй
        предохранитель здесь сделал бы неизвестным, который из них держит.
        """
        knobs = (max(0, int(first_n)), max(0, int(every_mth)))
        self._knobs = knobs
        return knobs

    @property
    def knobs(self) -> Tuple[int, int]:
        """Действующая пара ``(first_n, every_mth)`` — одним чтением."""
        return self._knobs

    # -- Горячий путь ---------------------------------------------------

    def select(self, kind: str, decisive: bool = False) -> bool:
        """Писать ли эту запись. ``decisive`` идёт мимо отбора всегда.

        Args:
            kind: род единицы. Ключ счёта и ключ лесенки.
            decisive: фронт решения — мимо отбора, но со своим счётчиком.

        Returns:
            ``True`` — запись отдаётся плоскости; ``False`` — прорежена.
        """
        name = str(kind)
        first_n, every_mth = self._knobs
        with self._lock:
            slot = self._kinds.get(name)
            if slot is None:
                if len(self._kinds) >= self.KIND_CEILING:
                    self.kinds_saturated += 1
                    name = self.OVERFLOW_KIND
                    slot = self._kinds.get(name)
                if slot is None:
                    slot = [0, 0, 0, 0]
                    self._kinds[name] = slot
            if decisive:
                slot[3] += 1
                return True
            slot[0] += 1
            seen = slot[0]
            if seen <= first_n:
                slot[1] += 1
                return True
            if every_mth > 0 and (seen - first_n) % every_mth == 0:
                slot[1] += 1
                return True
            slot[2] += 1
            return False

    # -- Readback -------------------------------------------------------

    def counters(self) -> Dict[str, Dict[str, int]]:
        """Снимок счётчиков по родам — копия, снятая под локом.

        Копия обязательна: отдай мы сами списки, читатель (команда introspect)
        разглядывал бы их, пока горячий путь их правит, и в одном ответе
        оказались бы числа из разных моментов.
        """
        with self._lock:
            return {
                name: {"selected": slot[1], "skipped": slot[2], "decisive": slot[3]}
                for name, slot in self._kinds.items()
            }


def note_event_refused(svc: Any, kind: str, reason: str) -> None:
    """Учесть широкую запись, которую носитель не принял, и сказать это ОДИН раз.

    Форма — дословно :func:`note_document_refused`, довод тот же и здесь сильнее:
    широкая запись пишется на единицу работы, и строка на каждую превратила бы
    отказавший путь в поток ровно там, где просили одну запись на изделие.
    Причина отказа от единицы к единице не меняется — она в ФОРМЕ вызова
    (прикладное поле названо именем параметра носителя), а не в данных.

    ``reason`` — строка, а не исключение: у половины случаев исключения на руках
    нет вовсе, оно осталось внутри ``_call_manager`` (см. :func:`carrier_failures`).
    Единый параметр вместо двух форм — чтобы у отказа не завелось двух написаний.

    Перечня опасных имён здесь НЕТ намеренно: он жил в двух рукописных копиях
    (тут и в докстринге ``PluginContext.write_event``), они разошлись — в обеих
    стояло `module`, которое на самом деле не отказывает, а тихо портит штамп
    (найдено ревью 4.1). Копия осталась одна, в докстринге фасада; здесь —
    ссылка на неё.

    Счётчик, в отличие от голоса, ведётся всегда: без него ``selected`` в
    readback'е означал бы «передано», а читался бы как «записано».
    """
    try:
        setattr(svc, _EVENTS_REFUSED_ATTR, int(getattr(svc, _EVENTS_REFUSED_ATTR, 0) or 0) + 1)
    except Exception:  # noqa: BLE001 — иммутабельный дубль в тесте не должен ронять линию
        return
    if getattr(svc, _EVENTS_WARNED_REFUSED_ATTR, False):
        return
    try:
        setattr(svc, _EVENTS_WARNED_REFUSED_ATTR, True)
    except Exception:  # noqa: BLE001
        pass
    _process_warn(
        svc,
        f"[events] широкая запись рода {kind!r} НЕ записана: {reason} "
        "— проверь, не названо ли прикладное поле именем параметра носителя "
        "(перечень — в докстринге PluginContext.write_event). Дальше считаем молча, "
        "счётчик в introspect.observability -> events.refused",
    )


def _events_knobs(section: Any, svc: Any, fallback: Tuple[int, int]) -> Tuple[int, int]:
    """Разобрать под-секцию ``observability.events`` схемой. Мусор → ``fallback`` + голос.

    Отказ здесь НЕ роняет пересборку целиком: ручки отбора широких записей едут в
    одной секции с уровнем логирования и каталогом логов, и опечатка в них не
    имеет права стоить оператору применения всего остального. Дорога та же, что у
    отказавшей фабрики документов: громко, с адресом ключа, и дальше живём на том,
    что действовало.
    """
    from ..configs.observability_config import ObservabilityEventsConfig

    if section is None:
        return (0, 0)
    if not isinstance(section, dict):
        _process_warn(
            svc,
            f"[observability] {EVENTS_CONFIG_ADDRESS} не словарь ({type(section).__name__}) "
            f"— отбор широких записей остаётся прежним {fallback}",
        )
        return fallback
    try:
        cfg = ObservabilityEventsConfig.model_validate(section)
    except Exception as exc:  # noqa: BLE001 — см. докстринг
        _process_warn(
            svc,
            f"[observability] {EVENTS_CONFIG_ADDRESS} не принят ({exc!r}) "
            f"— отбор широких записей остаётся прежним {fallback}",
        )
        return fallback
    return (int(cfg.first_n), int(cfg.every_mth))


def wire_event_selector(svc: Any) -> Optional[WideEventSelector]:
    """Ф4 (4.1): создать селектор широких записей и опубликовать его на процессе.

    Зовётся у КАЖДОГО процесса и создаёт селектор ВСЕГДА — в отличие от
    :func:`wire_document_sink`, где пустая фабрика означает «плоскости нет».
    Разница не в стиле: у документов своя плоскость (свой файл, своё соединение),
    а широкая запись едет плоскостью ЛОГОВ, которая есть у всех. Отсутствие
    секции ``events`` означает не «механизма нет», а «поток не пишется, фронты
    пишутся» — то есть ровно дефолт ``first_n=0, every_mth=0``. Создай мы селектор
    только при наличии ключа, у «выключено» стало бы два разных исполнения, и
    счётчики фронтов у первого из них было бы негде вести.

    Возвращает селектор либо ``None`` — если слои не прочитались или объект
    процесса не принимает атрибут (иммутабельный дубль в тесте). ``None``
    наблюдаем: ``introspect.observability -> events.declared`` отвечает ``false``,
    и это отличает «селектора нет» от «селектор есть и всё прорежено».
    """
    from ..configs.observability_layers import process_observability_layers

    try:
        layers = process_observability_layers(svc)
        section = layers.resolve().get(EVENTS_SECTION_KEY)
    except Exception as exc:  # noqa: BLE001 — процесс без конфига живёт без отбора
        _process_warn(svc, f"[observability] секция {EVENTS_CONFIG_ADDRESS} не прочитана: {exc!r}")
        return None

    first_n, every_mth = _events_knobs(section, svc, (0, 0))
    selector = WideEventSelector(first_n, every_mth)
    try:
        setattr(svc, EVENT_SELECTOR_ATTR, selector)
    except Exception:  # noqa: BLE001 — объект без сеттеров: отбора нет, линия жива
        return None
    return selector


def apply_event_selector(selector: Any, section: Any, svc: Any = None) -> Optional[Dict[str, int]]:
    """Пересборка: применить ручки к ЖИВОМУ селектору. Возвращает применённую пару.

    Третья точка дороги ручки (после схемы и сшивки) — та, без которой
    ``config.reload`` менял бы слой и не менял поведение: селектор создаётся один
    раз на старте, и правка, не дошедшая до него, осталась бы видимой в
    провенансе и не действующей.

    Счёт по родам при этом НЕ сбрасывается (см. :meth:`WideEventSelector.configure`).
    ``None`` на входе (селектора нет) — не отказ: пересборка идёт и на процессах,
    где широкие записи никто не пишет.
    """
    configure = getattr(selector, "configure", None)
    if not callable(configure):
        return None
    fallback = getattr(selector, "knobs", (0, 0))
    first_n, every_mth = _events_knobs(section, svc, fallback)
    applied = configure(first_n, every_mth)
    return {"first_n": applied[0], "every_mth": applied[1]}


#: Ф1.4 (M17) — политика окон голоса.
VOICES_CONFIG_ADDRESS = "observability.voices"
VOICES_SECTION_KEY = "voices"


def _voices_knobs(section: Any, svc: Any = None) -> Optional[Dict[str, Any]]:
    """Разобрать секцию ``voices``. ``None`` — секция молчит, политику не трогаем.

    Молчание НЕ материализуется дефолтом: правило Г3 этого проекта — «слой,
    который ничего не сказал, ничего и не решает». Иначе пересборка по правке
    соседнего ключа сбрасывала бы окно, заданное раньше.
    """
    if section is None:
        return None
    from ..configs.observability_config import ObservabilityVoicesConfig

    try:
        cfg = (
            section
            if isinstance(section, ObservabilityVoicesConfig)
            else ObservabilityVoicesConfig.model_validate(section)
        )
    except Exception as exc:  # noqa: BLE001 — негодная секция не роняет процесс
        _process_warn(
            svc,
            f"[observability] {VOICES_CONFIG_ADDRESS} не принят ({exc!r}) — окна голоса остаются прежними",
        )
        return None
    return {
        "window_sec": float(cfg.default_window_sec),
        "escalate_after": int(cfg.escalate_after_repeats),
        # Task 2.7: бывшие литералы MAX_TRACKED_KEYS/_STALE_WINDOWS — теперь
        # такая же ручка, идущая той же дорогой (схема → сшивка → механизм).
        "max_tracked_keys": int(cfg.max_tracked_keys),
        "stale_windows": int(cfg.stale_windows),
    }


def wire_voices_policy(svc: Any) -> Optional[Dict[str, Any]]:
    """Ф1.4: применить политику окон голоса на СТАРТЕ процесса.

    Механизм — процессный (:mod:`...logger_module.core.windowed_voice`), поэтому
    сшивка не создаёт объект и не вешает атрибут на процесс, а задаёт политику,
    которую читают все держатели окон этого интерпретатора. Тем и отличается от
    :func:`wire_event_selector`: селектор — вещь, а это правило.
    """
    from ..configs.observability_layers import process_observability_layers

    try:
        layers = process_observability_layers(svc)
        section = layers.resolve().get(VOICES_SECTION_KEY)
    except Exception as exc:  # noqa: BLE001 — процесс без конфига живёт на дефолтном окне
        _process_warn(svc, f"[observability] секция {VOICES_CONFIG_ADDRESS} не прочитана: {exc!r}")
        return None
    return apply_voices_policy(section, svc)


def apply_voices_policy(section: Any, svc: Any = None) -> Optional[Dict[str, Any]]:
    """Пересборка: применить окна голоса к ЖИВОМУ механизму. Возвращает применённое.

    Третья точка дороги ручки (после схемы и фасада) — та, без которой
    ``config.reload`` менял бы слой и не менял поведение.

    **Возвращает имена полей СХЕМЫ, а не внутренние имена политики** — ровно как
    сосед :func:`apply_event_selector`. Ревью Task 1.4 воспроизвело, чем это
    было: ``default_window_sec`` уезжал наружу как ``window_sec``, и подача
    собственного readback'а обратно сбрасывала окно в дефолт молча
    (``17.25`` → ``5.0``), потому что ``ObservabilityVoicesConfig`` с
    ``extra=ignore`` незнакомое имя просто съедает. Вторая ось выживала лишь
    потому, что её имя случайно совпало. Round-trip «применить свой же ответ»
    обязан быть тождественным: этим ответом пользуются и оператор, и вердикт.
    """
    knobs = _voices_knobs(section, svc)
    if knobs is None:
        return None
    from ...logger_module.core.windowed_voice import set_voices_policy

    applied = set_voices_policy(
        window_sec=knobs["window_sec"],
        escalate_after=knobs["escalate_after"],
        max_tracked_keys=knobs["max_tracked_keys"],
        stale_windows=knobs["stale_windows"],
    )
    return {
        "default_window_sec": float(applied["window_sec"]),
        "escalate_after_repeats": int(applied["escalate_after_repeats"]),
        "max_tracked_keys": int(applied["max_tracked_keys"]),
        "stale_windows": int(applied["stale_windows"]),
    }


def event_plane_report(svc: Any) -> Dict[str, Any]:
    """Секция ``events`` для ``introspect.observability`` (Р4.1-8/Р4.1-10).

    Читает ЖИВОЙ селектор, а не пересчитывает ручки из конфига: расхождение
    «в слое одно, в работе другое» и есть тот дефект, ради которого readback
    заводится — пересчёт из того же источника показывал бы согласие всегда.

    Числа:

    * ``declared`` — селектор поднят. Разделитель «нет механизма» и «есть, но всё
      прорежено»: без него ноль отобранных читался бы как здоровье в обоих
      случаях;
    * ``first_n`` / ``every_mth`` — что действует СЕЙЧАС;
    * ``kinds`` — по родам: ``selected`` (прошло отбор и ОТДАНО носителю),
      ``skipped`` (прорежено настройкой — не потеря, а запрошенное),
      ``decisive`` (фронты, прошедшие мимо отбора);
    * ``refused`` — сколько носитель не принял. Отдельно от ``skipped``, потому
      что диагнозы разные; ненулевое означает, что ``selected`` больше числа
      строк в плоскости **не менее чем** на эту величину. Не «ровно»: показание
      снимается со СУММАРНОГО счётчика пары ``logger.info`` (см.
      :func:`carrier_failures`), поэтому отказ соседа по процессу в окне между
      двумя снятиями будет приписан широкой записи. Замер ревью 4.1: сосед
      ронял ``logger.info``, все 400 широких записей доехали на диск, а
      ``refused`` показал 164 — ошибка в безопасную сторону (ложная тревога
      вместо молчащей потери), и она названа здесь, а не подразумевается;
    * ``kinds_saturated`` — сколько раз новый род не получил своей графы из-за
      потолка. Ненулевое почти всегда означает динамическую строку в ``kind``.
    """
    refused = int(getattr(svc, _EVENTS_REFUSED_ATTR, 0) or 0)
    selector = getattr(svc, EVENT_SELECTOR_ATTR, None)
    counters = getattr(selector, "counters", None)
    if not callable(counters):
        return {
            "events": {
                "declared": False,
                "first_n": 0,
                "every_mth": 0,
                "kinds": {},
                "refused": refused,
                "kinds_saturated": 0,
            }
        }
    first_n, every_mth = getattr(selector, "knobs", (0, 0))
    return {
        "events": {
            "declared": True,
            "first_n": int(first_n),
            "every_mth": int(every_mth),
            "kinds": counters(),
            "refused": refused,
            "kinds_saturated": int(getattr(selector, "kinds_saturated", 0) or 0),
        }
    }


def note_document_without_sink(svc: Any, kind: str, source: str) -> None:
    """Учесть документ, которому некуда ехать, и сказать это ОДИН раз (C3).

    Первый случай — WARNING с адресом: род документа, его источник и ключ
    конфига, по которому плоскость поднимают. Дальше — молча, счётчиком:
    вердикт на каждую деталь превратил бы ненастроенную плоскость в поток
    предупреждений, а к потоку перестают прислушиваться. Число при этом не
    теряется — его отдаёт :func:`document_plane_report`.
    """
    with _DOCS_WITHOUT_SINK_LOCK:
        try:
            setattr(svc, _DOCS_WITHOUT_SINK_ATTR, int(getattr(svc, _DOCS_WITHOUT_SINK_ATTR, 0) or 0) + 1)
        except Exception:  # noqa: BLE001 — иммутабельный дубль в тесте не должен ронять запись
            return
        if getattr(svc, _DOCS_WARNED_NO_SINK_ATTR, False):
            return
        try:
            setattr(svc, _DOCS_WARNED_NO_SINK_ATTR, True)
        except Exception:  # noqa: BLE001
            pass
    error = getattr(svc, _DOCS_SINK_ERROR_ATTR, None)
    if isinstance(error, dict):  # объявлена, но не собралась (1.5e): причина — в самой строке
        parts = " ".join(str(error[key]) for key in ("class", "cause", "code") if error.get(key))
        why = f"плоскость не собрана ({parts}), ключ {DOCUMENTS_CONFIG_ADDRESS}.factory"
    else:
        why = f"плоскость не объявлена ({DOCUMENTS_CONFIG_ADDRESS}.factory)"
    _process_warn(
        svc,
        f"[documents] документ рода {kind!r} от {source!r} писать некуда: {why} — дальше считаем молча, "
        f"счётчик в introspect.observability -> documents.without_sink",
    )


#: 1.5j: записи в журнал процесса, пока он не сшит (``NullJournal`` сервиса журнала зовёт
#: :func:`note_unwired_journal_write`). Счёт ПРОЦЕССА, не svc: журнал процесса один на процесс,
#: а svc у вызывающего нет. Число и флаг строки — под ``_DOCS_WITHOUT_SINK_LOCK``.
_UNWIRED_JOURNAL_NAME_MAX = 64
_unwired_journal_writes = 0
_unwired_journal_warned = False
_unwired_log = FallbackLogger(__name__)


def note_unwired_journal_write(journal: str = "", count: int = 1) -> None:
    """Учесть ``count`` записей в несшитый журнал процесса; первый раз за процесс — строка WARNING (1.5j).

    Pre: нет. ``count <= 0`` (и не ``int``) — ничего; имя — только ``str``, до 64 символов, иначе ``""``.
    Post: счёт процесса вырос на ``count``; он входит в ``documents.without_sink`` любого отчёта
        :func:`document_plane_report`. Флаг «сказано» ставится под замком ДО строки, строка — вне
        замка (обработчик логов вправе писать обратно). Не бросает.
    """
    global _unwired_journal_writes, _unwired_journal_warned
    try:
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            return
        name = journal[:_UNWIRED_JOURNAL_NAME_MAX] if isinstance(journal, str) else ""
        with _DOCS_WITHOUT_SINK_LOCK:
            _unwired_journal_writes += count
            first = not _unwired_journal_warned
            _unwired_journal_warned = True
        if first:
            _unwired_log.warning(
                "[documents] запись в журнал %r некуда: журнал процесса не сшит — дальше считаем молча, "
                "счётчик introspect.observability -> documents.without_sink",
                name,
            )
    except Exception:  # nosec B110 — счёт потери не имеет права ронять пишущего
        pass


def reset_unwired_journal_writes() -> None:
    """Обнулить счёт несшитого журнала процесса и флаг строки (1.5j; для ``reset_current_journal``). Не бросает."""
    global _unwired_journal_writes, _unwired_journal_warned
    with _DOCS_WITHOUT_SINK_LOCK:
        _unwired_journal_writes = 0
        _unwired_journal_warned = False


def _count_without_sink(svc: Any, kind: str, source: str) -> None:
    """``note_document_without_sink`` для аудита и отказов команд; не бросает (1.5e).

    Имя берётся из модуля при каждом вызове. Исключение наружу не выходит: иначе аудит
    пометил бы запись ``document_failed``, а ``CommandManager`` — сбоем наблюдателя.
    """
    try:
        note_document_without_sink(svc, kind, source)
    except Exception as exc:  # noqa: BLE001 — счёт не меняет ни аудит, ни ответ команды
        try:
            process_say(svc, f"[documents] счёт документа без стока не удался ({type(exc).__name__})", "DEBUG")
        except Exception:  # nosec B110 — сказать нечем
            pass


def _failure_attribute(failure: Any, name: str, pattern: "re.Pattern[str]") -> str:
    try:
        value = getattr(failure, name, None)
        return value if isinstance(value, str) and pattern.fullmatch(value) else ""
    except Exception:  # noqa: BLE001 — свойство чужого исключения вправе бросить
        return ""


def _note_unassembled_plane(svc: Any, layers: Any, stage: str, class_name: str, failure: Any = None) -> None:
    """Плоскость объявлена, но не собрана (1.5e): запомнить причину и считать потери.

    Аудит и отказы команд, которые ушли бы в сток, дают +1 ``documents.without_sink``.
    Только эта ветка ставит счётные функции: у собранной и у необъявленной плоскости их нет.
    """
    error = {
        "stage": stage,
        "class": class_name,
        "cause": _failure_attribute(failure, "failure_cause", _FAILURE_CAUSE),
        "code": _failure_attribute(failure, "failure_code", _FAILURE_CODE),
        "ts": time.time(),
    }
    try:
        setattr(svc, _DOCS_SINK_ERROR_ATTR, error)
    except Exception:  # noqa: BLE001 — объект без сеттеров: отчёт останется без причины
        return

    def count_audit(document: Dict[str, Any]) -> None:
        # None, а не False: запись аудита не получает document_failed.
        _count_without_sink(svc, "audit", str(document.get("source") or ""))

    def count_refusal(phase: str, ctx: Dict[str, Any]) -> None:
        if phase == "refused":  # received и finished идут только в режиме full
            _count_without_sink(svc, "command_refused", str(ctx.get("command") or ""))

    layers.audit.sink = count_audit
    layers.audit.source = str(getattr(svc, "name", "") or "")
    subscribe = getattr(getattr(svc, "command_manager", None), "add_observer", None)
    if callable(subscribe):
        try:
            subscribe(_COMMAND_OBSERVER_NAME, count_refusal)
        except Exception as exc:  # noqa: BLE001 — громко, но не фатально
            _process_warn(
                svc,
                f"[observability] {DOCUMENTS_CONFIG_ADDRESS}: add_observer отказал "
                f"({type(exc).__name__}) — отказы команд без плоскости не считаются",
            )


def _drop_unassembled_plane(svc: Any, layers: Any) -> None:
    """Снять счётные функции и причину прошлого отказа сборки (повторная сшивка без ``unwire``).

    Плоскость собрана или не объявлена — ни функции, ни наблюдателя. Нет ``sink_error`` — их
    никто не ставил, делать нечего. Ветки отказа после этого ставят их заново.
    """
    if not isinstance(getattr(svc, _DOCS_SINK_ERROR_ATTR, None), dict):
        return
    unsubscribe = getattr(getattr(svc, "command_manager", None), "remove_observer", None)
    if callable(unsubscribe):
        try:
            unsubscribe(_COMMAND_OBSERVER_NAME)
        except Exception as exc:  # noqa: BLE001 — громко, но не фатально
            _process_warn(
                svc,
                f"[observability] {DOCUMENTS_CONFIG_ADDRESS}: remove_observer отказал "
                f"({type(exc).__name__}) — прошлый счётный наблюдатель остался",
            )
    layers.audit.sink = None
    try:
        setattr(svc, _DOCS_SINK_ERROR_ATTR, None)
    except Exception:  # noqa: BLE001  # nosec B110 — объект без сеттеров причину и не получил бы
        pass


def note_document_refused(svc: Any, kind: str, source: str) -> None:
    """Сказать ОДИН раз, что настроенный сток отказал (C3).

    Своего счётчика здесь нет намеренно: отказы считает сам сток
    (``DocumentStore.dropped``), и второй счётчик того же события разошёлся бы
    с первым. Наружу число отдаёт :func:`document_plane_report`, читая сток.
    """
    if getattr(svc, _DOCS_WARNED_REFUSED_ATTR, False):
        return
    try:
        setattr(svc, _DOCS_WARNED_REFUSED_ATTR, True)
    except Exception:  # noqa: BLE001
        pass
    _process_warn(
        svc,
        f"[documents] документ рода {kind!r} от {source!r} НЕ записан: сток отказал "
        f"— дальше считаем молча, счётчик в introspect.observability -> documents.dropped",
    )


def document_plane_report(svc: Any) -> Dict[str, Any]:
    """Секция ``documents`` для ``introspect.observability`` (C3).

    Три числа, и каждое отвечает на свой вопрос:

    * ``declared`` — плоскость объявлена конфигом и сток поднялся;
    * ``without_sink`` — сколько документов писали, когда плоскости нет. Лечится
      конфигом (``observability.documents``);
    * ``dropped`` — сколько отказал сам сток. Лечится базой. ``None`` — сток не
      ведёт счётчика: «не измерено» обязано отличаться от «ноль потерь», иначе
      слепота читается как здоровье.

    Слить два первых числа в одно нельзя: диагнозы разные, и общий счётчик
    отправил бы искать поломку не туда.

    После успешного применения ``commands.observe=false`` добавляется верхний уровень
    ``commands`` с признаком выключения и защищёнными журналами отказов; при включении,
    отсутствии применения или его отказе отчёт не меняется.
    """
    sink = getattr(svc, DOCUMENT_SINK_ATTR, None)
    dropped = getattr(sink, "dropped", None) if sink is not None else 0
    # 1.5j: + записи в несшитый журнал процесса. Оба счёта читаются под замком записи.
    with _DOCS_WITHOUT_SINK_LOCK:
        without_sink = int(getattr(svc, _DOCS_WITHOUT_SINK_ATTR, 0) or 0) + _unwired_journal_writes
    report: Dict[str, Any] = {
        "documents": {
            "declared": bool(getattr(sink, "append", None)),
            "without_sink": without_sink,
            "dropped": int(dropped) if isinstance(dropped, int) else None,
        }
    }
    error = getattr(svc, _DOCS_SINK_ERROR_ATTR, None)
    if isinstance(error, dict):  # ключ есть только после отказа сборки (1.5e)
        report["documents"]["sink_error"] = dict(error)
    # Счётчики стока — только если он их отдаёт; отказ виден строкой и не рушит отчёт.
    stats = getattr(sink, "stats", None)
    if callable(stats):
        try:
            st = stats()
            if isinstance(st, dict):
                report["documents"]["journal"] = _boundary_safe(st)
            else:
                report["documents"]["journal"] = {"error": f"stats вернул {type(st).__name__}"}
        except Exception as exc:  # noqa: BLE001 — отчёт плоскости обязан доехать целым
            report["documents"]["journal"] = {"error": repr(exc)}
    # 1.5m-fix: класс отказа политики слоёв при последней сборке приёмника; отказа не было — ключа нет.
    overlay_dropped = getattr(svc, _DOCS_OVERLAY_DROPPED_ATTR, None)
    if isinstance(overlay_dropped, str) and overlay_dropped:
        report["documents"]["overlay_dropped"] = overlay_dropped
    # Положение выключателя — у самого менеджера команд: свой маркер расходился бы с фактом (1.5m-fix, п.11).
    if getattr(getattr(svc, "command_manager", None), "observers_enabled", None) is False:
        try:
            from ..configs.observability_layers import process_observability_layers

            layers = process_observability_layers(svc)
            # Имена защищённых журналов — из той же секции, по которой собирается приёмник (1.5m-fix, п.5).
            documents, _failure = effective_documents(layers, documents_overlay_name(svc, layers))
        except Exception:  # noqa: BLE001 — сам факт выключения остаётся доступен
            documents = None
        report["commands"] = {
            "observe": False,
            "protected_journals": _protected_command_journals(documents),
        }
    return report


#: Порядок поиска голоса по уровню. Пятёрка ``log_*`` есть не у каждого объекта,
#: который сюда доезжает (дубли в тестах, процесс до подъёма логгера), поэтому
#: каждый уровень несёт СВОЙ список кандидатов с деградацией вниз: не нашли
#: предупреждение — скажем информационным, но не промолчим. Таблица, а не две
#: копии перебора: голосов стало два (задача 5.1 — вытеснение дампа говорит
#: INFO), и вторая рукописная лесенка разошлась бы с первой.
#: DEBUG добавлен задачей 3.8 и его лесенка НАМЕРЕННО не поднимается до INFO.
#: У остальных уровней запасной ход вверх — страховка от молчания; у DEBUG он был бы
#: обратной силой: на DEBUG уходит именно болтовня (правило задачи 3.2), и процесс без
#: debug-логгера начал бы кричать её на INFO — те самые 96 строк «снято 0» в час на восьми
#: процессах, ради которых уровень и понижали. Нет debug-логгера — строки нет; это
#: сознательное исключение из «молчание недопустимо ни при каком», и оно ограничено
#: диагностической болтовнёй, а не фактами.
_SAY_FALLBACKS: Dict[str, Tuple[str, ...]] = {
    "WARNING": ("_log_warning", "log_warning", "_log_info", "log_info"),
    "INFO": ("_log_info", "log_info", "_log_warning", "log_warning"),
    "DEBUG": ("_log_debug", "log_debug"),
}


def process_say(svc: Any, message: str, level: str = "WARNING") -> None:
    """Сказать вслух на уровне ``level``. Форма повторяет ``make_audit_log``:
    логгер бывает разный, а молчание недопустимо ни при каком."""
    for attr in _SAY_FALLBACKS.get(str(level).upper(), _SAY_FALLBACKS["WARNING"]):
        say = getattr(svc, attr, None)
        if not callable(say):
            continue
        try:
            say(message, module="observability")
        except TypeError:  # логгер без kwarg `module` — сообщение важнее формы
            say(message)
        return


def _process_warn(svc: Any, message: str) -> None:
    """Предупреждение — тонкая обёртка над :func:`process_say`.

    Имя оставлено: его читают три десятка мест в этом модуле, и переименование
    ради одного нового вызывающего было бы шумом в диффе, а не смыслом.
    """
    process_say(svc, message, "WARNING")


def resolve_factory(path: str) -> Callable[..., Any]:
    """``"пакет.модуль:атрибут"`` (или ``"пакет.модуль.атрибут"``) → вызываемый объект.

    Обе формы приняты сознательно. Двоеточие однозначно (``class_loader`` его не знает,
    но ``register_sink_factory`` и точки входа setuptools — знают) и не заставляет
    гадать, где кончается пакет; точка привычна и уже используется для класса процесса.
    Отказ громкий: неизвестный модуль/атрибут — исключение, а не ``None``.
    """
    text = str(path).strip()
    if ":" in text:
        module_name, _, attr = text.partition(":")
    else:
        module_name, _, attr = text.rpartition(".")
    if not module_name or not attr:
        raise ValueError(f"{path!r} — не import-path вида 'модуль:атрибут'")
    obj = getattr(importlib.import_module(module_name), attr)
    if not callable(obj):
        raise TypeError(f"{path!r} — не вызываемый объект ({type(obj).__name__})")
    return obj


#: Имя, под которым наблюдатель команд стока подписан на ``CommandManager``.
_COMMAND_OBSERVER_NAME = "documents"


def _document_observer(manager: Any, observer: Any):
    """Обогатить только отказ для стока документов. Остальные подписчики получают исходный контекст."""

    def observe(phase: str, ctx: dict) -> None:
        if phase == "refused" and ctx.get("refused_by") != "unknown_command":
            # Обработчики регистрируются и после запуска процесса. Второй каталог быстро устарел бы.
            lookup = getattr(manager, "get_command_info", None)
            if callable(lookup):
                try:
                    info = lookup(ctx["command"]) or {}
                    metadata = info.get("metadata") or {}
                    operation = metadata.get("operation")
                    if (
                        not isinstance(operation, dict)
                        and ctx.get("tag") == "device_command"
                        and metadata.get("key_from")
                    ):
                        operation = {"order_by": metadata["key_from"]}
                except Exception as exc:
                    # Недоступность каталога не отменяет сам факт отказа.
                    _command_observe_log.warning(f"[observability] command metadata unavailable ({type(exc).__name__})")
                    operation = None
                if isinstance(operation, dict):
                    ctx = dict(ctx, operation={k: operation.get(k) for k in ("key", "order_by")})
        observer(phase, ctx)

    return observe


_command_observe_log = FallbackLogger(__name__)


def _protected_command_journals(documents: Any) -> list[str]:
    """Защищённые цели действующих маршрутов отказов, без чтения значений внешней секции."""
    if not isinstance(documents, dict) or not isinstance(documents.get("config"), dict):
        return []
    config = documents["config"]
    floor = config.get("protected_floor")
    protected = {name for name in floor if isinstance(name, str)} if isinstance(floor, dict) else set()
    if not protected:
        return []
    targets: list[Any] = []
    commands = config.get("commands")
    if isinstance(commands, dict):
        default = commands.get("default")
        targets.extend((default, commands.get("unknown") or default))
        routes = commands.get("routes")
        if isinstance(routes, dict):
            targets.extend(routes.values())
    floor_routes = config.get("commands_floor")
    if isinstance(floor_routes, dict):
        targets.extend(floor_routes.values())
    return sorted({target for target in targets if isinstance(target, str) and target in protected})


def apply_command_observe_switch(
    command: Any, section: Any, documents: Any = None, warn: Callable[[str], None] | None = None
) -> None:
    """Применить ``commands.observe`` и назвать выключение защищённой записи отказов."""
    say = warn or _command_observe_log.warning
    switch = getattr(command, "set_observers_enabled", None)
    if not callable(switch):
        return
    try:
        enabled = ObservabilityCommandsConfig.model_validate(section or {}).observe
        switch(enabled)
    except Exception as exc:  # noqa: BLE001 — выключатель не стоит процессу старта
        say(f"[observability] commands.observe не применён ({type(exc).__name__})")
        return
    if enabled:
        return
    protected = _protected_command_journals(documents)
    suffix = f"; защищённые журналы отказов: {', '.join(protected)}" if protected else ""
    say(f"[observability] наблюдатели команд выключены (commands.observe=false){suffix}")


def _apply_command_observe_switch(svc: Any, section: Any, documents: Any = None) -> None:
    """Стартовый вызов общего выключателя наблюдателей ``CommandManager``."""
    apply_command_observe_switch(
        getattr(svc, "command_manager", None), section, documents, warn=lambda text: _process_warn(svc, text)
    )


# ---------------------------------------------------------------------------
# 1.5m-fix — политика слоёв секции ``documents`` в точке сборки приёмника
# ---------------------------------------------------------------------------

#: Ключ секции приёмника документов в разрешённых слоях ``observability``.
_DOCUMENTS_KEY = "documents"
#: Атрибут фабрики приёмника: ``resolve_layers(app_section, overlay_section, overlay_name) -> dict``.
#: Фабрика МОЖЕТ его нести; фреймворк спрашивает его только у фабрики слоя L1.
RESOLVE_LAYERS_ATTR = "resolve_layers"
#: Имена слоя выше L1 в строках отказа: оператору нужно знать, какой файл править.
OVERLAY_RECIPE = "recipe"
OVERLAY_COMPANION = "companion"
OVERLAY_RUNTIME = "runtime"
#: Класс отказа политики фабрики L1 при последней сборке приёмника; ``None`` — отказа не было.
_DOCS_OVERLAY_DROPPED_ATTR = "_documents_overlay_dropped"
#: Обрезка полей строки отказа в голосе — как у прежнего голоса спутника.
_REFUSAL_SHOWN_MAX = 128


def documents_overlay_name(svc: Any, layers: Any) -> str:
    """Имя слоя выше L1 для строк отказа секции ``documents`` (1.5m-fix, п.3 и п.6). Не бросает.

    ``"runtime"`` — в L3 есть ключ ``documents``; иначе ``"companion"`` — ``documents`` слоя L2 отличается от
    ``documents`` базы (долька рецепта в конфиге процесса, ``OVERRIDE_CONFIG_KEY``); иначе ``"recipe"``.
    Нарушения и в базе, и в спутнике разом — ``"companion"``. Одна функция для сборки приёмника и для
    ответа перечитки: два правила имени разошлись бы.
    """
    try:
        from ..configs.observability_layers import OVERRIDE_CONFIG_KEY, read_process_config

        with layers.lock:
            session = layers.session
            recipe = layers.recipe
            if isinstance(session, dict) and _DOCUMENTS_KEY in session:
                return OVERLAY_RUNTIME
            recipe_documents = recipe.get(_DOCUMENTS_KEY) if isinstance(recipe, dict) else None
        base = read_process_config(svc, OVERRIDE_CONFIG_KEY)
        base_documents = base.get(_DOCUMENTS_KEY) if isinstance(base, dict) else None
        if recipe_documents != base_documents:
            return OVERLAY_COMPANION
    except Exception:  # noqa: BLE001  # nosec B110 — имя слоя подписывает строки и не срывает сборку
        pass
    return OVERLAY_RECIPE


def effective_documents(layers: Any, overlay_name: str = OVERLAY_RECIPE) -> Tuple[Any, Optional[str]]:
    """Секция ``documents``, по которой собирается приёмник: L1 плюс то, что сказали слои выше (1.5m-fix, п.2).

    Pre: ``layers`` — стек слоёв процесса (``app``, ``recipe``, ``session``, ``resolve()``, ``lock``).
    Post: ``(секция, failure)``. Никогда не бросает и сама в журнал процесса не пишет — говорит вызывающий.

    * Ни в L2, ни в L3 нет ключа ``documents`` → ``(layers.resolve().get("documents"), None)``.
    * Политика берётся ТОЛЬКО у фабрики L1 (``layers.app["documents"]["factory"]``). L1 без секции или
      фабрики, фабрика без ``resolve_layers`` → то же, что ``layers.resolve()``. Фабрика слоя выше не
      спрашивается и не импортируется.
    * Иначе ``overlay`` — ``documents`` L2, поверх — ``documents`` L3 тем же ``layer_merge``; результат —
      ``resolve_layers(секция L1, overlay, overlay_name)``. Вызов получает глубокие копии.
    * Фабрика L1 не импортируется, ``resolve_layers`` бросил или вернул не ``dict`` → fail closed:
      ``(секция L1, "<ИмяКласса>")``. Снимается только ``documents`` слоёв выше; остальные ключи слоёв
      действуют. Текст исключения наружу не идёт: он мог нести значение секции.
    """
    import copy

    from ..configs.observability_layers import layer_merge

    try:
        with layers.lock:
            app = layers.app if isinstance(layers.app, dict) else {}
            upper: Dict[str, Any] = {}
            for layer in (layers.recipe, layers.session):
                if isinstance(layer, dict) and _DOCUMENTS_KEY in layer:
                    upper = layer_merge(upper, {_DOCUMENTS_KEY: copy.deepcopy(layer[_DOCUMENTS_KEY])})
            app_section = copy.deepcopy(app.get(_DOCUMENTS_KEY))
            plain = layers.resolve().get(_DOCUMENTS_KEY)
    except Exception as exc:  # noqa: BLE001 — слои не прочитаны: собирать не из чего
        return None, type(exc).__name__
    if _DOCUMENTS_KEY not in upper:
        return plain, None
    factory_path = app_section.get("factory") if isinstance(app_section, dict) else None
    if not isinstance(factory_path, str) or not factory_path.strip():
        return plain, None
    try:
        resolver = getattr(resolve_factory(factory_path), RESOLVE_LAYERS_ATTR, None)
    except Exception as exc:  # noqa: BLE001 — фабрика L1 не импортируется: слои выше сняты
        return app_section, type(exc).__name__
    if not callable(resolver):
        return plain, None
    try:
        result = resolver(copy.deepcopy(app_section), upper[_DOCUMENTS_KEY], overlay_name)
    except Exception as exc:  # noqa: BLE001 — политика отказала: слои выше сняты, L1 действует
        return app_section, type(exc).__name__
    if not isinstance(result, dict):
        return app_section, TypeError.__name__
    return result, None


def _rejected_rows(section: Any) -> List[Dict[str, Any]]:
    """Строки-``dict`` из ``config.rejected_overrides`` секции (копии); нет или брак — пусто."""
    config = section.get("config") if isinstance(section, dict) else None
    rows = config.get("rejected_overrides") if isinstance(config, dict) else None
    if not isinstance(rows, list):
        return []
    return [dict(row) for row in rows if isinstance(row, dict)]


def _l1_rejected_rows(layers: Any) -> List[Dict[str, Any]]:
    """Строки отказа, которые уже лежат в секции ``documents`` слоя L1 (их озвучил запускатель). Не бросает."""
    try:
        with layers.lock:
            app = layers.app if isinstance(layers.app, dict) else {}
            return _rejected_rows(app.get(_DOCUMENTS_KEY))
    except Exception:  # noqa: BLE001 — нет L1: новыми считаются все строки
        return []


def documents_layer_refusals(svc: Any, layers: Any) -> Tuple[Any, str, List[Dict[str, Any]], Optional[str]]:
    """Действующая секция ``documents`` и голос об отказах слоя выше L1 (1.5m-fix, п.3, п.4, п.6). Не бросает.

    Имя слоя — :func:`documents_overlay_name`, секция — :func:`effective_documents`. Голос и возврат — только
    НОВЫЕ строки этого слоя: с ``layer == имя`` и без полного двойника в ``config.rejected_overrides`` слоя L1
    (строки L1 уже озвучил запускатель; каждый процесс повторял бы их). ``stats()`` приёмника несёт все строки.
    На каждую новую строку — один WARNING (слой, журнал, поле, вид; значения не печатаются). Отказ политики
    фабрики L1 — один WARNING с именем класса, без значений секции и без текста исключения.

    Returns:
        ``(секция, имя слоя, новые строки отказа этого слоя, класс отказа политики или None)``.
    """
    overlay_name = documents_overlay_name(svc, layers)
    section, failure = effective_documents(layers, overlay_name)
    known = _l1_rejected_rows(layers)
    rows = [row for row in _rejected_rows(section) if row.get("layer") == overlay_name and row not in known]
    for row in rows:
        shown = [
            value[:_REFUSAL_SHOWN_MAX] if isinstance(value, str) else type(value).__name__
            for value in (row.get("layer"), row.get("journal"), row.get("field"), row.get("kind"))
        ]
        _process_warn(svc, "журнал: отказ слоя %s — журнал %r, поле %s, вид %s" % tuple(shown))
    if failure is not None:
        _process_warn(
            svc,
            f"[observability] {DOCUMENTS_CONFIG_ADDRESS}: политика слоёв фабрики L1 отказала ({failure}) — "
            f"секция documents слоя {overlay_name} снята, приёмник собирается по слою L1",
        )
    return section, overlay_name, rows, failure


def _remember_overlay_dropped(svc: Any, failure: Optional[str]) -> None:
    """Запомнить исход политики слоёв последней сборки приёмника (``None`` — отказа не было)."""
    try:
        setattr(svc, _DOCS_OVERLAY_DROPPED_ATTR, failure)
    except Exception:  # noqa: BLE001  # nosec B110 — объект без сеттеров: отчёт останется без ключа
        pass


def wire_document_sink(svc: Any) -> Optional[Any]:
    """Ф8.5: собрать сток документов процесса и подключить его к аудиту.

    Возвращает объект стока (для teardown и для второго клиента) либо ``None`` —
    плоскость не объявлена ЛИБО объявлена и не собралась. Разница между этими двумя
    случаями не теряется: во втором в журнал уходит WARNING с адресом ключа и
    причиной. Молчаливый ``None`` был бы неотличим от «не настроено» — тот самый
    класс «проглоченный сбой», ради которого фаза и затевалась.

    **Зовётся у КАЖДОГО процесса, а не только у пилота hub'а** (Р-8.5-А): аудит смен
    наблюдаемости есть везде, потому что команда смены приходит куда угодно. Ключа в
    конфиге нет — выходим на второй строке, поведение прежнее.

    **Почему ключ читается из разрешённых слоёв, а не отдельным полем proc_dict.**
    Секция ``observability`` уже едет к процессу целиком (L1 ``observability_app`` +
    L2 ``observability_override``) обеими дорогами сборки — и boot, и switch. Заведи
    мы свой плоский ключ, его пришлось бы класть в ДВУХ конструкторах ассемблера, и
    забытый второй дал бы ровно «дефект на одном пути из трёх»: после горячей смены
    рецепта плоскость молча исчезала бы. Здесь класть нечего — ключ доезжает тем же
    механизмом, что и уровень логирования, и настраивается рецептом наравне с ним.
    """
    from ..configs.observability_layers import process_observability_layers

    try:
        layers = process_observability_layers(svc)
        resolved = layers.resolve()
    except Exception as exc:  # noqa: BLE001 — процесс без конфига живёт без плоскости
        _process_warn(svc, f"[observability] секция {DOCUMENTS_CONFIG_ADDRESS} не прочитана: {exc!r}")
        return None

    # 1.5m-fix: политика слоёв секции `documents` — в ЭТОЙ точке, единственной, где из слоёв собирается
    # приёмник. В L2 пишут пять мест плюс L3; проверка здесь покрывает их все сразу.
    documents, _overlay_name, _rows, failure = documents_layer_refusals(svc, layers)
    _remember_overlay_dropped(svc, failure)
    section = documents or {}

    # До всех веток и до новой подписки: повторная сшивка не наследует счётные функции отказа.
    _drop_unassembled_plane(svc, layers)

    # До всех ранних выходов: выключатель наблюдателей действует и без плоскости документов.
    _apply_command_observe_switch(svc, resolved.get("commands"), documents)

    if not isinstance(section, dict):
        _process_warn(
            svc,
            f"[observability] {DOCUMENTS_CONFIG_ADDRESS} не словарь "
            f"({type(section).__name__}) — плоскость документов не поднята",
        )
        return None
    factory_path = str(section.get("factory") or "").strip()
    if not factory_path:
        return None

    config = section.get("config")
    try:
        sink = resolve_factory(factory_path)(dict(config) if isinstance(config, dict) else {})
        channels = getattr(svc, "_document_channels", None)
        if channels:
            try:
                sink.bind_document_writers(channels)
            except Exception:
                sink.close()
                raise
    except Exception as exc:  # noqa: BLE001 — отказ фабрики громкий, но не фатальный
        _process_warn(
            svc,
            f"[observability] плоскость документов НЕ поднята: фабрика "
            f"{DOCUMENTS_CONFIG_ADDRESS}.factory={factory_path!r} отказала ({exc!r}). "
            "Аудит остаётся кольцом в памяти и строками журнала; документы не пишутся",
        )
        _note_unassembled_plane(svc, layers, "factory", type(exc).__name__, exc)
        return None

    append = getattr(sink, "append", None)
    if not callable(append):
        # Проверка СТРУКТУРНАЯ, а не isinstance протокола: импортировать протокол
        # значило бы импортировать Services, то есть отменить всю развилку.
        #
        # Адрес ключа тут обязателен ровно так же, как в ветке выше. Найдено
        # независимым tester'ом: правило «называй адрес» было применено к ОДНОЙ из
        # двух точек отказа, и оператор, попавший во вторую, получал сообщение без
        # места, куда идти править. Тот же класс, что «инъекция покрывает не все
        # точки правила», только со стороны исполнения.
        _process_warn(
            svc,
            f"[observability] плоскость документов НЕ поднята: "
            f"{DOCUMENTS_CONFIG_ADDRESS}.factory={factory_path!r} вернула "
            f"{type(sink).__name__} без метода append(dict)",
        )
        _note_unassembled_plane(svc, layers, "shape", "NoAppend")
        return None

    # Сток, который хочет знать имя процесса, получает его ДО подключения аудита,
    # чтобы первая же его запись шла уже привязанной. Отказ привязки не снимает плоскость.
    bind = getattr(sink, "bind_process", None)
    if callable(bind):
        try:
            bind(str(getattr(svc, "name", "") or ""))
        except Exception as exc:  # noqa: BLE001 — громко, но не фатально
            _process_warn(
                svc,
                f"[observability] {DOCUMENTS_CONFIG_ADDRESS}.factory={factory_path!r}: "
                f"bind_process отказал ({exc!r}) — плоскость поднята без привязки к процессу",
            )

    # Сток, который хочет видеть команды, подписывается ПОСЛЕ привязки. Отказ подписки не снимает плоскость.
    observer = getattr(sink, "command_observer", None)
    subscribe = getattr(getattr(svc, "command_manager", None), "add_observer", None)
    if callable(observer) and callable(subscribe):
        try:
            subscribe(_COMMAND_OBSERVER_NAME, _document_observer(svc.command_manager, observer))
        except Exception as exc:  # noqa: BLE001 — громко, но не фатально
            _process_warn(
                svc,
                f"[observability] {DOCUMENTS_CONFIG_ADDRESS}.factory={factory_path!r}: "
                f"add_observer отказал ({type(exc).__name__}) — плоскость поднята без наблюдателя команд",
            )

    layers.audit.sink = append
    # Имя процесса в документе: плоскость одна на систему, и без него восемь
    # писателей неразличимы — «когда включили DEBUG» отвечалось бы без «где».
    layers.audit.source = str(getattr(svc, "name", "") or "")
    try:
        setattr(svc, DOCUMENT_SINK_ATTR, sink)
        setattr(svc, _PURGE_INTERVAL_ATTR, _purge_interval(config))
        # Срок здесь НЕ ставится: первая уборка идёт на первом же такте. Иначе
        # пришлось бы засеять дедлайн показанием часов, которых сшивка не видит —
        # ``sweep_process_documents`` принимает ``now`` параметром, и смешивать его
        # с монотоникой, снятой в другом месте, значит сравнивать разные шкалы.
        # Побочная польза: процесс, поднятый после долгого простоя, подметает сразу,
        # а не через час после старта.
        setattr(svc, _PURGE_DEADLINE_ATTR, None)
    except Exception:  # noqa: BLE001 — объект без сеттеров: аудит пишет, уборки нет
        pass
    return sink


def _sane_interval(raw: Any, *, mode: str = "warn") -> float:
    """Период уборки → конечное число в ``(0, MAX_PURGE_INTERVAL_SEC]``, иначе дефолт и строка WARNING.

    Проверка — ``check_field`` по полю :class:`_PurgeIntervalSchema` (``data_schema_module``): число —
    только ``int``/``float``, строка (и ``"60"``) и ``bool`` не годятся (``True`` дал бы уборку раз в
    секунду), ``nan``/``inf`` и больше недели — опечатка, а не политика. ``purge_periodic`` стока на
    таком числе бросает ``ValueError``, поэтому отсев — до вызова. Причина брака идёт в
    ``_unwired_log.warning`` (читается в момент вызова); ``mode="off"`` — молча, результат тот же.
    Внутренние вызовы по значению, которое сшивка уже проверила, зовут ``mode="off"``.
    """
    return check_field(
        _PurgeIntervalSchema, "purge_interval_sec", raw, scope="documents", mode=mode, warn=_unwired_log.warning
    )


def _purge_interval(config: Any) -> float:
    """Период уборки из словаря фабрики. Мусор и ноль → дефолт, а не «никогда»; брак ключа — строка WARNING.

    Ключа нет или конфиг не словарь — умолчание молча. Режим проверки — ``config_check`` того же словаря.
    """
    return read_config_key(
        _PurgeIntervalSchema, config, "purge_interval_sec", scope="documents", warn=_unwired_log.warning
    )


def sweep_process_documents(svc: Any, now: Optional[float] = None) -> Optional[int]:
    """Р-8.5-В: удалить протухшие документы — не чаще ``purge_interval_sec``.

    Возвращает число удалённых, либо ``None``, если такт пропущен (плоскости нет или
    срок следующей уборки не наступил).

    **Зовёт поток уборки процесса** (1.5i, :func:`start_document_sweeper`), не пульс:
    уборка большой таблицы держит вызов секундами, а такт heartbeat несёт liveness.
    Решение Ф8.5 «свой поток не заводится» отменено. Сток с ``purge_periodic`` получает
    его с периодом (отметка прохода общего хранилища); сток старой формы —
    ``purge_expired()`` без аргументов.

    **Отказ БД такт не роняет** (Р-8.5-Г). Уборка — хозяйство: её отказ не останавливает
    поток уборки и не стоит процессу ничего. Но глушение именное: отказ уходит в журнал
    WARNING'ом.
    """
    store = getattr(svc, DOCUMENT_SINK_ATTR, None)
    purge = getattr(store, "purge_expired", None)
    if not callable(purge):
        return None
    moment = time.monotonic() if now is None else float(now)
    deadline = getattr(svc, _PURGE_DEADLINE_ATTR, None)
    if deadline is not None and moment < float(deadline):
        return None
    # mode="off": значение уже проверено и озвучено сшивкой (wire_document_sink); вторая строка — шум.
    interval = _sane_interval(getattr(svc, _PURGE_INTERVAL_ATTR, None), mode="off")
    # Срок следующей уборки ставится ДО самой уборки: упади она — следующий проход
    # всё равно ждёт период, то есть отказ БД не станет ещё и источником нагрузки на неё же.
    try:
        setattr(svc, _PURGE_DEADLINE_ATTR, moment + interval)
    except Exception:  # noqa: BLE001
        pass
    periodic = getattr(store, "purge_periodic", None)
    try:
        if callable(periodic):
            return int(periodic(interval) or 0)
        return int(purge() or 0)
    except Exception as exc:  # noqa: BLE001 — см. докстринг
        _process_warn(svc, f"[observability] уборка плоскости документов не удалась: {exc!r}")
        return None


class _Sweeper:
    """Ручка потока уборки на процессе: поток, событие остановки, событие выхода из цикла."""

    __slots__ = ("thread", "stop", "done")

    def __init__(self, thread: threading.Thread, stop: threading.Event, done: threading.Event) -> None:
        self.thread = thread
        self.stop = stop
        self.done = done


def _sweeper_say(svc: Any, message: str) -> None:
    """WARNING из потока уборки. Логгер, который сам бросает, поток не убивает: сказать больше некуда."""
    try:
        _process_warn(svc, message)
    except Exception:  # nosec B110 — отказ логгера не стоит потока уборки
        pass


def _take_pass(pass_lock: threading.Lock, stop: threading.Event) -> bool:
    """Взять замок прохода процесса; остановка прерывает ожидание. ``False`` — остановлен, замок не взят."""
    while not pass_lock.acquire(timeout=_SWEEPER_MIN_WAIT_SEC):
        if stop.is_set():
            return False
    if stop.is_set():
        pass_lock.release()
        return False
    return True


def _sweeper_loop(svc: Any, stop: threading.Event, done: threading.Event, pass_lock: threading.Lock) -> None:
    """Цикл потока уборки: проход по сроку ``due`` (монотоника), ожидание — на событии остановки.

    Проход идёт под замком прохода процесса: поток, заведённый при висящем проходе прежнего, ждёт
    его, а не убирает параллельно. Срок двигается и после отказа прохода: иначе отказ превратился бы
    в попытку раз в 0,05 с. ``done`` ставится в ``finally``: остановка ждёт его, а не ``Thread.join``
    (на CPython 3.12 ``join``/``is_alive`` одного потока из двух потоков сразу может бросить).
    """
    try:
        due = time.monotonic()
        while _take_pass(pass_lock, stop):
            interval = DEFAULT_PURGE_INTERVAL_SEC
            try:
                # mode="off": то же проверенное сшивкой значение; говорит вход конфига, не каждый такт.
                interval = _sane_interval(getattr(svc, _PURGE_INTERVAL_ATTR, None), mode="off")
                sweep_process_documents(svc, now=due)
            except Exception as exc:  # noqa: BLE001 — поток живёт, отказ слышен
                _sweeper_say(svc, f"[observability] поток уборки документов: {type(exc).__name__}")
            finally:
                pass_lock.release()
            due += interval
            moment = time.monotonic()
            if due < moment:
                due = moment
            if stop.wait(max(_SWEEPER_MIN_WAIT_SEC, due - moment)):
                break
    finally:
        done.set()


def start_document_sweeper(svc: Any) -> bool:
    """1.5i: (пере)завести поток уборки документов процесса — daemon ``documents-sweep-<имя процесса>``.

    Pre: ``wire_document_sink(svc)`` уже прошла.
    Post: прежний поток этого процесса остановлен — событие и ожидание его выхода до
    ``SWEEPER_STOP_TIMEOUT_SEC`` (не вышел — WARNING, как в :func:`unwire_document_sink`). У
    ``svc.document_sink`` есть ``purge_expired`` → заведён новый поток, возврат ``True``; иначе потока
    нет, возврат ``False``. Проходы всех потоков процесса идут под одним замком прохода
    (``_SWEEP_PASS_LOCK_ATTR``): двух убирающих потоков у процесса не бывает, в том числе после
    ``unwire`` с висящим проходом. Первый проход — сразу (срок ``sweep_process_documents``
    учитывается), дальше — раз в ``purge_interval_sec``. Остановка — в :func:`unwire_document_sink`.
    """
    store = getattr(svc, DOCUMENT_SINK_ATTR, None)
    wanted = callable(getattr(store, "purge_expired", None))
    fresh: Optional[_Sweeper] = None
    with _SWEEPER_LOCK:
        previous = getattr(svc, _SWEEPER_ATTR, None)
        previous = previous if isinstance(previous, _Sweeper) else None
        if previous is not None:
            previous.stop.set()
        try:
            if wanted:
                pass_lock = getattr(svc, _SWEEP_PASS_LOCK_ATTR, None)
                if pass_lock is None:
                    pass_lock = threading.Lock()
                    setattr(svc, _SWEEP_PASS_LOCK_ATTR, pass_lock)
                stop, done = threading.Event(), threading.Event()
                thread = threading.Thread(
                    target=_sweeper_loop,
                    args=(svc, stop, done, pass_lock),
                    name=f"{SWEEPER_THREAD_PREFIX}{getattr(svc, 'name', '') or ''}",
                    daemon=True,
                )
                fresh = _Sweeper(thread, stop, done)
            setattr(svc, _SWEEPER_ATTR, fresh)
            if fresh is not None:
                fresh.thread.start()
        except Exception as exc:  # noqa: BLE001 — без потока процесс живёт, документы копятся
            _process_warn(svc, f"[observability] поток уборки документов не заведён ({type(exc).__name__})")
            fresh = None
            try:
                setattr(svc, _SWEEPER_ATTR, None)
            except Exception:  # nosec B110 — объект без сеттеров: ручки и не было
                pass
    if previous is not None:
        _await_sweeper(svc, previous)
    return fresh is not None


def _await_sweeper(svc: Any, handle: _Sweeper, pass_lock: Any = None) -> None:
    """Ждать выхода остановленного потока не дольше ``SWEEPER_STOP_TIMEOUT_SEC``; не вышел — WARNING.

    С ``pass_lock`` (снятие плоскости) в тот же срок ждётся и конец идущего прохода любого потока
    процесса: остановленный поток мог ждать замка, пока проход держит прежний, застрявший. Поток,
    застрявший в проходе, остаётся daemon'ом и выйдет, когда проход вернётся.
    """
    if handle.thread is threading.current_thread():
        return  # остановка из самого прохода: ждать себя нельзя, цикл выйдет после возврата
    deadline = time.monotonic() + SWEEPER_STOP_TIMEOUT_SEC
    quiet = handle.done.wait(SWEEPER_STOP_TIMEOUT_SEC)
    if quiet and pass_lock is not None:
        quiet = pass_lock.acquire(timeout=max(0.0, deadline - time.monotonic()))
        if quiet:
            pass_lock.release()
    if not quiet:
        _process_warn(svc, f"[observability] поток уборки документов не остановился за {SWEEPER_STOP_TIMEOUT_SEC} с")


def _stop_document_sweeper(svc: Any) -> None:
    """Событие остановки и ожидание выхода цикла и идущего прохода (:func:`_await_sweeper`).

    Ручка снимается под замком: остановку одного потока ведёт ровно один зовущий. Замок прохода
    остаётся на процессе: поток, заведённый после снятия, подождёт застрявший проход.
    """
    with _SWEEPER_LOCK:
        handle = getattr(svc, _SWEEPER_ATTR, None)
        if not isinstance(handle, _Sweeper):
            return
        handle.stop.set()
        try:
            setattr(svc, _SWEEPER_ATTR, None)
        except Exception:  # nosec B110 — объект без сеттеров: ручку держит только он
            pass
    _await_sweeper(svc, handle, getattr(svc, _SWEEP_PASS_LOCK_ATTR, None))


def _close_within(close: Callable[..., Any], budget: float) -> None:
    """``close(timeout=budget)``, если сигнатура принимает ``timeout``; иначе ``close()``. Вызов — один.

    Проверка — ``inspect.signature(close).bind(timeout=…)``: связывание без вызова, поэтому ``TypeError``
    изнутри самого ``close`` не превращается во второй вызов без аргумента. Сигнатуру не прочесть
    (``ValueError`` встроенных) — старая форма.
    """
    try:
        inspect.signature(close).bind(timeout=budget)
    except (TypeError, ValueError):
        close()
        return
    close(timeout=budget)


def unwire_document_sink(svc: Any) -> None:
    """Отцепить сток от аудита и закрыть его (graceful teardown).

    Порядок обратный сшивке: сперва аудит перестаёт писать, потом закрывается БД.
    Наоборот — и запись, пришедшая между двумя строками, ушла бы в закрытое
    соединение, то есть отказ появился бы ровно на остановке, где его труднее всего
    объяснить.

    Общий срок плоскости (1.5i, ревью этапа 5): ``DOCUMENT_STOP_BUDGET_SEC`` от входа. Ожидание потока
    уборки (до ``SWEEPER_STOP_TIMEOUT_SEC``) съедает начало срока, ``close`` стока получает остаток
    аргументом ``timeout``, если его сигнатура такой аргумент принимает; старая форма ``close(self)``
    зовётся без аргумента. ``close`` зовётся ровно один раз.
    """
    from ..configs.observability_layers import LAYERS_ATTR

    entered = time.monotonic()
    layers = getattr(svc, LAYERS_ATTR, None)
    audit = getattr(layers, "audit", None)
    if audit is not None:
        try:
            audit.sink = None
        except Exception:  # noqa: BLE001 — teardown best-effort
            pass
    # Наблюдатель снимается ДО close(). Снятие не ждёт идущих вызовов: сток обязан пережить поздний callback.
    unsubscribe = getattr(getattr(svc, "command_manager", None), "remove_observer", None)
    if callable(unsubscribe):
        try:
            unsubscribe(_COMMAND_OBSERVER_NAME)
        except Exception:  # nosec B110 — teardown best-effort
            pass
    # 1.5i: поток уборки — после наблюдателя и ДО close(): проход, вернувшийся до срока, не
    # встречает закрытый сток. Не вернулся за 0.5 с — WARNING, и сток закрывается при нём.
    _stop_document_sweeper(svc)
    store = getattr(svc, DOCUMENT_SINK_ATTR, None)
    close = getattr(store, "close", None)
    if callable(close):
        budget = max(_SWEEPER_MIN_WAIT_SEC, DOCUMENT_STOP_BUDGET_SEC - (time.monotonic() - entered))
        try:
            _close_within(close, budget)
        except Exception:  # nosec B110 — teardown best-effort
            pass
    try:
        setattr(svc, DOCUMENT_SINK_ATTR, None)
    except Exception:  # noqa: BLE001
        pass


#: Адрес секции истории в конфиге наблюдаемости (Ф5.2). Константа, а не строка по
#: месту: этот адрес печатается в readback и в предупреждениях, и он обязан
#: совпадать с тем, по которому оператор грепает конфиг.
HISTORY_CONFIG_ADDRESS = "observability.history"

#: Порог записи в историю по умолчанию. **INFO, а не ERROR**, и это решение задачи,
#: а не унаследованное число: вкладка «Логи» с порогом ERROR пуста по построению —
#: ровно та находка (Б-8), ради которой задача и заведена. Безопасным INFO делает
#: не скромность, а предел: :data:`DEFAULT_HISTORY_MAX_ROWS` ограничивает таблицу
#: сверху независимо от темпа записи.
#:
#: Ф2 (задача 2.2): дефолт живёт в СХЕМЕ (``ObservabilityHistoryConfig.level``) —
#: константа здесь читает его атрибутом, а не дублирует число вторым литералом.
#: Второй литерал разошёлся бы со схемой на первом же новом релизе (тот же
#: довод, что у ``_default_session_ttl`` в ``observability_layers.py``).
DEFAULT_HISTORY_LEVEL = ObservabilityConfig().history.level

#: Потолок истории по числу строк.
#:
#: **Число потолка измерено, а не оценено** (живой прогон `webcam_sketch`,
#: 2026-08-09): 1369 строк заняли 0.707 МиБ = **542 Б на строку** — это строка
#: стора с JSON-полем ``extra`` и двумя индексами, а не голая строка лога.
#: Первая редакция этого комментария брала 108 Б из замера Ф6 (длина строки в
#: ФАЙЛЕ журнала) и обещала 60–80 МБ — ошибка впятеро, ровно класс «уверенное
#: неверное число».
#:
#: Отсюда честный потолок: 200 000 × 542 Б ≈ **110 МБ** на стенд. Темп того же
#: прогона — 5040 строк/час, то есть предел по числу строк наступает примерно
#: через 40 часов и связывает раньше недельного возраста (7 сут × 5040 ≈ 847 000
#: строк). Оператору, которому 110 МБ много, ручка — ``max_rows`` в секции.
DEFAULT_HISTORY_MAX_ROWS = ObservabilityConfig().history.max_rows

#: Возраст, старше которого запись уходит: неделя. Столько живёт вопрос «что было
#: в прошлый вторник» на этом стенде; больше хранит файловый журнал, у него своя
#: ротация и свой объём.
DEFAULT_HISTORY_MAX_AGE_SEC = ObservabilityConfig().history.max_age_sec

#: Период уборки истории. Реже документов (там срок в сутках, здесь строки копятся
#: минутами), но не на каждый такт: уборка — хозяйство, а не горячий путь.
DEFAULT_HISTORY_PURGE_INTERVAL_SEC = ObservabilityConfig().history.purge_interval_sec

#: Потолок очереди записей, ждущих слива в стор (Task 3.3).
#:
#: Число из схемы, а не второй литерал: ``store_tap.DEFAULT_STORE_QUEUE_CAPACITY``
#: — тот же 4096 на случай, когда tap поднимают без конфига (тест, утилита).
#: Читается той же дорогой, что ``level``/``max_rows``, и по той же причине:
#: плоского ключа мимо секции не заводится, иначе его пришлось бы класть в двух
#: конструкторах ассемблера.
DEFAULT_HISTORY_QUEUE_CAPACITY = ObservabilityConfig().history.queue_capacity

_HISTORY_POLICY_ATTR = "_observability_history_policy"
_HISTORY_PURGE_DEADLINE_ATTR = "_observability_history_purge_at"


def resolve_history_policy(svc: Any) -> Dict[str, Any]:
    """Политика истории из слоёв конфига — с дефолтами и без тихого мусора (Ф5.2).

    Читается из ``observability.history`` теми же слоями, что и всё остальное
    (L0→L3): отдельного плоского ключа не заводится по той же причине, что у
    плоскости документов — его пришлось бы класть в ДВУХ конструкторах ассемблера,
    и забытый второй дал бы «дефект на одном пути из трёх».

    Мусор в значении **не молчит**: ключ падает на дефолт, и об этом говорится
    вслух. Тихое приведение к дефолту здесь опаснее обычного — оператор,
    опечатавшийся в ``max_rows``, ушёл бы уверенным, что поставил предел.
    """
    section: Any = {}
    try:
        from ..configs.observability_layers import process_observability_layers

        section = process_observability_layers(svc).resolve().get("history") or {}
    except Exception as exc:  # noqa: BLE001 — процесс без конфига живёт на дефолтах
        _process_warn(svc, f"[observability] секция {HISTORY_CONFIG_ADDRESS} не прочитана: {exc!r}")
        section = {}
    if not isinstance(section, dict):
        _process_warn(
            svc,
            f"[observability] {HISTORY_CONFIG_ADDRESS} не словарь ({type(section).__name__}) — история на дефолтах",
        )
        section = {}

    def _number(key: str, default: float, *, integer: bool) -> Any:
        raw = section.get(key)
        if raw is None:
            return int(default) if integer else float(default)
        try:
            value = int(raw) if integer else float(raw)
        except (TypeError, ValueError):
            _process_warn(
                svc,
                f"[observability] {HISTORY_CONFIG_ADDRESS}.{key}={raw!r} — не число, взят дефолт {default}",
            )
            return int(default) if integer else float(default)
        # Ноль и отрицательное = «предела нет». Это ОБЪЯВЛЕННЫЙ отказ от защиты, и
        # он проходит как есть — но громко, потому что молчаливая безлимитность и
        # была исходным состоянием, которое задача чинит.
        if value <= 0:
            _process_warn(
                svc,
                f"[observability] {HISTORY_CONFIG_ADDRESS}.{key}={value} — предел СНЯТ, история растёт без ограничения",
            )
        return value

    level = str(section.get("level") or DEFAULT_HISTORY_LEVEL).upper()
    if normalize_level_name(level) is None:
        _process_warn(
            svc,
            f"[observability] {HISTORY_CONFIG_ADDRESS}.level={level!r} — неизвестный уровень, "
            f"взят дефолт {DEFAULT_HISTORY_LEVEL}",
        )
        level = DEFAULT_HISTORY_LEVEL
    # Ёмкость очереди читается ОТДЕЛЬНО от `_number`, и это не небрежность:
    # у ретеншена «0 и меньше» значит «предела нет» (объявленный отказ от
    # защиты), а у очереди безлимитности не бывает вовсе — ноль там означал бы
    # либо рост памяти без потолка, либо отказ `BoundedChannel` на подъёме
    # процесса. Поэтому непонятое и неположительное значение здесь ГРОМКО
    # падает на дефолт, а не проходит как есть.
    raw_capacity = section.get("queue_capacity")
    queue_capacity = DEFAULT_HISTORY_QUEUE_CAPACITY
    if raw_capacity is not None:
        try:
            candidate = int(raw_capacity)
        except (TypeError, ValueError):
            candidate = 0
        if candidate >= 1:
            queue_capacity = candidate
        else:
            _process_warn(
                svc,
                f"[observability] {HISTORY_CONFIG_ADDRESS}.queue_capacity={raw_capacity!r} — "
                f"очередь не бывает без потолка, взят дефолт {DEFAULT_HISTORY_QUEUE_CAPACITY}",
            )
    return {
        "level": level,
        "max_rows": _number("max_rows", DEFAULT_HISTORY_MAX_ROWS, integer=True),
        "max_age_sec": _number("max_age_sec", DEFAULT_HISTORY_MAX_AGE_SEC, integer=False),
        "purge_interval_sec": _number("purge_interval_sec", DEFAULT_HISTORY_PURGE_INTERVAL_SEC, integer=False),
        "queue_capacity": queue_capacity,
    }


def resolve_history_store_settings(svc: Any) -> Dict[str, Any]:
    """``enabled``/``db_path`` секции истории — судьба СТОРА целиком (Ф2, задача 2.2).

    Отдельная функция от :func:`resolve_history_policy`: та возвращает четыре
    поля политики уборки (спрашивает их такт heartbeat через
    :func:`sweep_observability_history`), эти два поля решают, поднимать ли
    стор вовсе и куда положить файл — читаются РОВНО ОДИН РАЗ, при подъёме
    (``ProcessModule._wire_observability_hub``), а не на каждом такте.
    Разделены, чтобы не расширять зрелый контракт ``resolve_history_policy``
    (``test_observability_history_policy.py::test_section_values_win`` сверяет
    точным равенством словарь из четырёх ключей) полями, которых такт уборки
    не спрашивает.

    Читает СХЕМУ атрибутом (``cfg.history.enabled`` / ``cfg.history.db_path``) —
    критерий 4 задачи 2.2 (страж «каждое поле схемы имеет читателя»): у
    ``resolve_history_policy`` эти два поля читателя не имели вовсе, ``history``
    не входит в список секций со своим механизмом (не гейт документов/событий/
    дампа/наблюдения/голоса — стор не менеджер и своей проводки без этой
    функции не имел).

    Мусор в секции (например, невалидный ``level`` рядом) не имеет права
    уронить подъём стора: он падает на дефолты СХЕМЫ целиком, с громким
    предупреждением, — тем же принципом нетерпимости к тихому мусору, что и у
    :func:`resolve_history_policy`, но без по-полевого разбора: два независимых
    парсера одной секции разошлись бы в диагнозах на одном и том же мусоре.
    """
    section: Any = {}
    try:
        from ..configs.observability_layers import process_observability_layers

        section = process_observability_layers(svc).resolve().get("history") or {}
    except Exception as exc:  # noqa: BLE001 — процесс без конфига живёт на дефолтах
        _process_warn(svc, f"[observability] секция {HISTORY_CONFIG_ADDRESS} не прочитана: {exc!r}")
        section = {}
    try:
        cfg = ObservabilityConfig.model_validate({"history": section} if isinstance(section, dict) else {})
    except Exception as exc:  # noqa: BLE001 — негодная секция не роняет подъём стора
        _process_warn(
            svc,
            f"[observability] {HISTORY_CONFIG_ADDRESS} невалидна для стора ({exc!r}) — "
            "взяты дефолты схемы (enabled=True, db_path по умолчанию)",
        )
        cfg = ObservabilityConfig()
    return {"enabled": cfg.history.enabled, "db_path": cfg.history.db_path}


def sweep_observability_history(svc: Any, now: Optional[float] = None) -> Optional[Dict[str, int]]:
    """Уборка истории по такту heartbeat — не чаще ``purge_interval_sec`` (Ф5.2).

    Форма повторяет :func:`sweep_process_documents` дословно, и это намеренно:
    второй способ делать хозяйственное дело в такте означал бы вторую процедуру
    остановки и второе место, где его забудут.

    Возвращает отчёт :meth:`ObservabilityStore.purge` либо ``None`` — такт пропущен
    (стора нет или срок не наступил).

    **Голос (задача 3.8).** До неё уборка работала молча: отчёт возвращался и
    выбрасывался вызывающим, поэтому «сколько строк снято» не знал никто, а
    единственным признаком её существования был WARNING при отказе БД. Теперь
    исход сказан вслух, и уровень выбирает САМ ИСХОД:

    * снято больше нуля — ``INFO`` с числами (сколько всего, раскладка по возрасту
      и по числу строк, сколько осталось): это факт хозяйственной работы, оператор
      обязан его видеть без включения debug;
    * снято ноль — ``DEBUG``: свип идёт раз в ``purge_interval_sec`` (дефолт 300 с)
      на КАЖДОМ процессе, и на восьми процессах «снято 0» дало бы 96 строк в час.
      Болтовня уходит на DEBUG по правилу задачи 3.2;
    * такт пропущен (стора нет либо срок не наступил) — не сказано ничего.

    Последнее различение — главное в этом голосе, и оно не косметическое:
    **«не убирали» не должно выглядеть как «убрали ноль»**. Первое означает, что
    механизм мог и не работать вовсе; второе — что он отработал и резать было нечего.
    Свести их в одну строку значило бы построить сторожа, который отвечает за вызов,
    а не за охват.

    **Отказ голоса не имеет права выглядеть отказом уборки — и для этого нужны ДВА
    предохранителя, а не один.** Голос стоит за пределами ``try`` вокруг ``purge``
    (иначе сломанный логгер докладывался бы как «уборка истории не удалась» прямо
    здесь) **и** обёрнут собственным ``try`` (иначе то же исключение улетело бы к
    вызывающему — ``ProcessHeartbeat._sweep_observability_history`` ловит ЛЮБОЕ и
    говорит «уборка истории сорвалась», то есть ложь производилась бы на кадр выше).
    Первой редакции хватало только внутри функции; вторую половину нашло ревью фазы
    воспроизведением, а не чтением. Если сказать не удалось ничем — механизм молчит:
    молчание честнее ложного диагноза, отправляющего чинить БД вместо логгера.
    """
    store = getattr(svc, "_observability_store", None)
    purge = getattr(store, "purge", None)
    if not callable(purge):
        return None
    policy = getattr(svc, _HISTORY_POLICY_ATTR, None) or {}
    moment = time.monotonic() if now is None else float(now)
    deadline = getattr(svc, _HISTORY_PURGE_DEADLINE_ATTR, None)
    if deadline is not None and moment < float(deadline):
        return None
    interval = float(policy.get("purge_interval_sec") or DEFAULT_HISTORY_PURGE_INTERVAL_SEC)
    if interval <= 0:
        interval = DEFAULT_HISTORY_PURGE_INTERVAL_SEC
    # Срок ставится ДО уборки: упади она — такт не превратится в попытку каждый
    # heartbeat, то есть отказ БД не станет ещё и источником нагрузки на неё же.
    try:
        setattr(svc, _HISTORY_PURGE_DEADLINE_ATTR, moment + interval)
    except Exception:  # noqa: BLE001
        pass
    try:
        report = purge(max_rows=policy.get("max_rows"), max_age_sec=policy.get("max_age_sec"))
    except Exception as exc:  # noqa: BLE001 — хозяйство не имеет права ронять liveness
        _process_warn(svc, f"[observability] уборка истории не удалась: {exc!r}")
        return None
    if isinstance(report, dict):
        try:
            by_age = int(report.get("by_age") or 0)
            by_rows = int(report.get("by_rows") or 0)
            removed = by_age + by_rows
            remaining = report.get("remaining")
            # «осталось» печатается только когда ключ ЕСТЬ: подставив ноль вместо
            # отсутствующего значения, строка сообщала бы «в сторе пусто» там, где
            # на самом деле «сколько осталось — не сказано». Найдено ревью фазы.
            tail = "" if remaining is None else f", осталось {int(remaining)}"
            process_say(
                svc,
                f"[observability] уборка истории: снято {removed} "
                f"(по возрасту {by_age}, по числу строк {by_rows}){tail}",
                "INFO" if removed else "DEBUG",
            )
        except Exception as exc:  # noqa: BLE001
            # **Отказ ГОЛОСА — не отказ уборки, и это приходится удерживать явно.**
            # Уборка к этой строке уже отработала и отчёт вернёт. Пропусти исключение
            # выше — и вызывающий (`process_heartbeat.py:536`) доложит «уборка истории
            # сорвалась», отправив оператора чинить БД вместо логгера. Прежняя редакция
            # полагалась на то, что голос стоит ЗА `try` вокруг `purge`, и этого хватало
            # ВНУТРИ функции; ревью фазы воспроизвело ложь на кадр выше — свойство не
            # было проверено у второго участника.
            try:
                _process_warn(svc, f"[observability] голос уборки истории не удался: {exc!r}")
            except Exception:  # noqa: BLE001 — сказать нечем; молчание честнее ложного диагноза
                pass
    return report


def wire_observability_store(
    error_manager: Optional[Any],
    logger_manager: Optional[Any] = None,
    db_path: Optional[str] = None,
    process: str = "",
    min_level: str = "ERROR",
    queue_capacity: int = DEFAULT_HISTORY_QUEUE_CAPACITY,
) -> Tuple[ObservabilityStore, list]:
    """Создать персистентный стор и повесить store-tap на менеджеры ошибок (Ф5.20a).

    error/critical идут write-through в реальные менеджеры (Ф5.16 + R1/R3): через
    error_manager (track_error) И через logger_manager (logger-слот пилота — сам
    реальный logger_manager, 2.2). tap ловит их у реального sink'а и кладёт в стор
    (так вкладка «Ошибки» получает историю). stats пишутся в стор из drain-петли
    (см. drain_process_observability); лог в стор из drain-петли больше не приходит.

    **Live-урок (2026-07-09):** ошибки приложения (напр. CapturePlugin через
    `ctx.log_error`) идут в logger_manager, НЕ в error_manager — tap только на
    error_manager видит ~0 ошибок. Поэтому store-tap вешаем НА ОБА менеджера на
    уровне ERROR: и error_manager (write-through track_error/log_exception), и
    logger_manager (`logger.error`/`ctx.log_error`, а также error/critical
    logger-слота пилота). Оба пишут kind='error'; это разные менеджеры-инстансы.
    **Ключ к отсутствию дублей (R1):** лог пилота приходит в logger_manager РОВНО
    один раз — hub-буфера для лога больше нет вообще (2.2), поэтому drain-адаптеру
    нечего переигрывать (раньше переигрывал → tap срабатывал дважды). Одна эмиссия →
    одна запись у одного tap'а, и это свойство теперь структурное, а не соглашение
    о severity.

    Args:
        error_manager: реальный ErrorManager (LoggerCore с add_tap).
        logger_manager: реальный LoggerManager (LoggerCore с add_tap).
        db_path: путь к SQLite-файлу стора. None → resolve_default_db_path().
        queue_capacity: потолок очереди записей, ждущих слива в стор
            (`observability.history.queue_capacity`, Task 3.3).
        process: имя процесса-источника (5.21 (c)) — tap проставит колонку
            ``process`` в стор-записи (иначе виден только ``module`` — имя
            источника внутри процесса).
        min_level: порог записи в историю (Ф5.2). Прежнее ``ERROR`` оставляло
            вкладку «Логи» пустой ПО ПОСТРОЕНИЮ — это и была находка Б-8. Теперь
            порог задаёт ``observability.history.level`` (дефолт INFO), а от роста
            таблицы защищает ретеншен (:func:`sweep_observability_history`), а не
            высокий порог.

    **Владение плоскостью ошибок — у того, кто встал, а не у роли.** Записи с
    маркером ``origin=error_manager`` принимает РОВНО ОДИН tap: обычно error-tap,
    а если ErrorManager'а нет (или он не поддержал ``add_tap``) — логгер-tap
    берёт владение на себя. Иначе маркированную строку не принимает никто, и
    инцидент процесса без ErrorManager исчезает из стора целиком (ревью Task 1.3a
    воспроизвело: контроль 1 строка, опыт 0).

    Returns:
        (store, taps) — taps: список (manager, tap_name) для unwire. Отсутствие
        :data:`STORE_ERROR_TAP` в списке означает «у плоскости ошибок своего
        tap'а нет» — по нему вызывающий и предупреждает (см.
        ``ProcessModule._wire_observability_hub``).
    """
    store = ObservabilityStore(db_path)
    taps = _attach_store_taps(store, error_manager, logger_manager, process, min_level, queue_capacity)
    return store, taps


def _attach_store_taps(
    store: ObservabilityStore,
    error_manager: Optional[Any],
    logger_manager: Optional[Any],
    process: str,
    min_level: str,
    queue_capacity: int = DEFAULT_HISTORY_QUEUE_CAPACITY,
) -> list[Tuple[Any, str]]:
    """Повесить store-tap'ы (error+logger) на СУЩЕСТВУЮЩИЙ стор с заданным порогом.

    Общее тело для :func:`wire_observability_store` (подъём — стор создаётся здесь
    же) и :func:`reapply_observability_store_level` (Ф2, задача 2.2, добор
    ADR-PM-047 — `config.reload`, стор ПЕРЕЖИВАЕТ правку, переустанавливается
    только порог tap'ов). Тело одно: развести его на два места означало бы, что
    порог создания и порог пересборки могут разойтись на следующей правке рядом —
    тот же довод, что у `compose_managers_payload` («сборка живёт здесь одна»).
    """
    taps: list[Tuple[Any, str]] = []
    error_plane_owned = False
    for mgr, tap_name, owns_by_role in (
        (error_manager, STORE_ERROR_TAP, True),
        (logger_manager, STORE_LOGGER_TAP, False),
    ):
        if mgr is None or not hasattr(mgr, "add_tap"):
            continue
        # Вид записи (log/error) считает её важность — tap'у он не задаётся (Б-4).
        # ``owns_error_plane`` — другое: он говорит, ЧЕЙ этот tap. Записи с
        # маркером ``origin=error_manager`` кладёт в стор только tap плоскости
        # ошибок; остальные их пропускают, иначе один инцидент даёт две строки
        # (Task 1.3a, дедуп ПУТЕЙ).
        #
        # Ревью Task 1.3a: владелец вычисляется по тому, кто РЕАЛЬНО встал, а не
        # по таблице ролей. Прежняя редакция раздавала флаг константой, и на
        # раскладке «есть logger-tap, нет error-tap» (процесс без ErrorManager:
        # секции ``error`` в конфиге нет → ``_create_error_manager`` вернул None)
        # маркированную строку не принимал НИКТО — замер: контроль 1 строка,
        # опыт 0, инцидент исчезал целиком. Инвариант теперь структурный:
        # владелец маркированных строк — ровно один, и он есть, пока встал хотя
        # бы один tap.
        owns_error_plane = owns_by_role or not error_plane_owned
        # `add_tap` идемпотентен ПО ИМЕНИ (`ChannelRoutingManager._tap_sinks[tap_name]
        # = (channel, threshold)` — ОДНО присваивание словаря по уже
        # СУЩЕСТВУЮЩЕМУ ключу при переустановке, без изменения размера словаря).
        # Поэтому переустановка порога на `reapply_observability_store_level` не
        # требует предварительного `remove_tap`: окна «tap снят, новый ещё не
        # встал», в котором запись потерялась бы молча, здесь нет СТРУКТУРНО —
        # см. докстринг `reapply_observability_store_level` про гонку двух
        # `config.reload`.
        mgr.add_tap(
            StoreTapChannel(
                store,
                name=tap_name,
                process=process,
                owns_error_plane=owns_error_plane,
                queue_capacity=queue_capacity,
            ),
            min_level=min_level,
            name=tap_name,
        )
        error_plane_owned = error_plane_owned or owns_error_plane
        taps.append((mgr, tap_name))
    return taps


def reapply_observability_store_level(
    store: Optional[ObservabilityStore],
    error_manager: Optional[Any],
    logger_manager: Optional[Any],
    process: str,
    min_level: str,
    queue_capacity: int = DEFAULT_HISTORY_QUEUE_CAPACITY,
) -> list[Tuple[Any, str]]:
    """Переустановить ПОРОГ store-tap'ов на `config.reload`, стор не трогая.

    Ф2 (задача 2.2), добор ADR-PM-047 («остаток по history, назван, а не
    закрыт»). До этой функции `history.level` менял ТОЛЬКО кэш
    `svc._observability_history_policy` (читает такт уборки) — `min_level`
    уже поднятого SQLite-тапа (`StoreTapChannel`, поставлен
    `wire_observability_store` на подъёме) выставлялся РОВНО ОДИН РАЗ и
    `config.reload` его не видел. Следствие: `config_reload_verified` отвечал
    `confirmed` (readback честно показывал новый уровень политики), а живой
    стор ПРОДОЛЖАЛ принимать записи по СТАРОМУ порогу до рестарта — ложный
    `confirmed`, худший класс вердикта (молчащий `unverifiable` хотя бы не
    врёт).

    **Стор не пересоздаётся.** Новый `ObservabilityStore(db_path)` открыл бы
    ВТОРОЕ соединение к тому же SQLite-файлу и потерял бы накопленную историю
    из вида старого соединения — вместо этого сюда передаётся ЖИВОЙ
    `svc._observability_store`, и меняется только порог tap'ов поверх него,
    ровно как переустройство `resolve_history_policy`'ем не создаёт заново
    очередь уборки.

    **Гонка двух `config.reload` подряд (опасность, названная ADR-PM-047 и НЕ
    проверенная задачей 2.2).** `_attach_store_taps` НЕ зовёт `remove_tap` —
    он создаёт НОВЫЙ `StoreTapChannel` и кладёт его в
    `ChannelRoutingManager._tap_sinks[tap_name]` ОДНИМ присваиванием словаря по
    уже существующему ключу (без структурного изменения размера — не вставка,
    а замена значения). Раздельного `remove_tap` перед `add_tap` здесь
    намеренно НЕТ: он внёс бы РЕАЛЬНОЕ окно между `pop` и следующим `[...] =`,
    в котором эмиссия, попавшая ровно в этот момент, увидела бы у себя НОЛЬ
    tap'ов и запись потерялась бы молча — структурная замена по существующему
    ключу такого окна не имеет вовсе (доказано наблюдением: `reapply` не вызывает
    `remove_tap` НИ РАЗУ, см. `test_observability_store_wiring.py::
    TestReapplyStoreLevel::test_reapply_never_calls_remove_tap_no_absence_window`
    — детерминированное доказательство, не полагающееся на удачу таймингов).
    Конкурент, оказавшийся МЕЖДУ двумя присваиваниями двух гонящихся `reapply`,
    увидит ОДНО из двух валидных состояний (старый канал+порог либо новый) —
    последняя запись выигрывает гонку, тем же приёмом, которым в этом проекте
    уже принят атомарный rebind у `_observability_forwarders` (см. докстринг
    `ProcessModule.subscribe_observability_tail`).

    **Честно про то, что НЕ доказано.** Потоковый стресс-тест
    (`TestReapplyStoreLevelRace`) не уронил ни одного исключения ни на этой
    реализации, ни на инъекции, воспроизводящей НАИВНЫЙ `remove_tap`+`add_tap`
    (проверено вручную: 2000×8 переустановок против 6 эмиттеров, уменьшенный
    `sys.setswitchinterval(0.00001)` — 0 ошибок на ОБЕИХ версиях). Похоже, что
    `list(dict.values())` в CPython не отдаёт GIL посередине своего C-вызова, и
    поэтому гонка по КРАШУ не воспроизводится потоковым стрессом ни у одной из
    двух версий — это наблюдение об интерпретаторе, а не гарантия языка, и
    полагаться на него как на доказательство было бы неверно. Довод против
    `remove_tap` в этой функции держится на СТРУКТУРНОМ доказательстве (тест
    выше, без потоков) — «есть окно потери записи» доказано устройством кода
    (наивная версия ЗОВЁТ `remove_tap`, эта — нет), «не крашится» доказано
    отдельно и слабее (потоковый стресс, отрицательный результат которого не
    отличает эту реализацию от отвергнутой альтернативы).

    Тело — тот же цикл `_attach_store_taps`, что и у подъёма (см. её докстринг):
    два места, применяющие один и тот же порог, разошлись бы на первой же
    будущей правке цикла.

    Args:
        store: живой стор процесса (`svc._observability_store`). ``None`` —
            стор не поднят (`history.enabled=False` или hub'а нет) — no-op,
            пустой список (то же самое решение, что у `wire_observability_store`
            без менеджеров).
        error_manager/logger_manager: те же живые менеджеры, что на подъёме.
        process: имя процесса-источника — тем же значением, что и на подъёме
            (иначе новые записи сменили бы колонку ``process`` посреди истории).
        min_level: НОВЫЙ порог (`resolve_history_policy(svc)["level"]`).

    Returns:
        Список `(manager, tap_name)` — та же форма, что у `wire_observability_store`,
        для замены `svc._observability_store_taps` (менеджеры и имена tap'ов не
        меняются между вызовами, но вызывающий обязан держать актуальный список,
        а не выводить его из факта самого вызова).
    """
    if store is None:
        return []
    return _attach_store_taps(store, error_manager, logger_manager, process, min_level, queue_capacity)


def error_plane_store_warning(process_name: str, taps: Optional[list]) -> Optional[str]:
    """Чего не хватает истории ошибок после :func:`wire_observability_store`.

    Живёт ЗДЕСЬ, а не веткой у вызывающего, ровно потому, что решение читает
    результат этой проводки и ничего больше: у вызывающего остаются три строки
    без собственного условия, а сам вопрос «кто владеет плоскостью ошибок»
    проверяем литералом.

    Возвращает готовый текст предупреждения или ``None``, если у плоскости
    ошибок есть свой tap. Два разных повода молчать нельзя путать:

    * tap'ов НЕТ вовсе — вкладка «Ошибки» будет пуста, это потеря;
    * своего tap'а у плоскости ошибок нет, владение взял логгер-tap — инциденты
      в сторе будут, но приедут дорогой ГОЛОСА. Прежняя редакция условия
      (у вызывающего, «список tap'ов пуст») эту раскладку пропускала молча — и
      ревью Task 1.3a показало, что до починки проводки инцидент на ней
      исчезал целиком.
    """
    names = [name for _, name in (taps or [])]
    if not names:
        return (
            f"Process '{process_name}': ObservabilityStore без error-tap "
            "(ни logger_manager, ни error_manager не поддержали add_tap) "
            "— ошибки в стор попадать НЕ будут"
        )
    if STORE_ERROR_TAP not in names:
        return (
            f"Process '{process_name}': у ПЛОСКОСТИ ОШИБОК нет своего store-tap "
            "(ErrorManager не создан или не поддержал add_tap) — владение "
            "маркированными записями взял на себя логгер-tap. Инциденты в сторе "
            "будут, но приедут дорогой ГОЛОСА, а не дорогой факта: без трассы и "
            "без полей track_error"
        )
    return None


def unwire_observability_store(
    store: Optional[ObservabilityStore],
    taps: Optional[list],
) -> None:
    """Снять store-tap'ы с их менеджеров и закрыть стор (graceful teardown)."""
    for mgr, tap_name in taps or []:
        if mgr is not None and hasattr(mgr, "remove_tap"):
            try:
                mgr.remove_tap(tap_name)
            except Exception:  # nosec B110 — teardown best-effort
                pass
    if store is not None:
        try:
            store.close()
        except Exception:  # nosec B110
            pass
