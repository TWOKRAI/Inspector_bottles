# -*- coding: utf-8 -*-
"""
RouterManager — наследник ChannelRoutingManager.

Координирует AsyncSender (outgoing pipeline), AsyncReceiver (incoming poll),
channel_dispatcher (outgoing routing) и event_dispatcher (incoming handling).
"""

import os
import threading
import time
import uuid
from collections import deque
from multiprocessing.connection import wait
from typing import Any, Callable, Dict, List, Optional, Union

from ...channel_routing_module import ChannelRoutingManager
from ...config_module.feature_flags import is_enabled
from ...dispatch_module import Dispatcher, DispatchStrategy
from ...message_module import (
    AddressValidationError,
    is_broadcast,
    process_of,
    split_address,
)
from ..channels.queue_channel import QueueChannel
from ..interfaces import IMessageChannel
from ..routing import UnknownMessageTypeError, channel_name, resolve_channel_kind

from ._sender import AsyncSender
from ._receiver import AsyncReceiver
from ._middleware import MiddlewarePipeline

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...message_module import Message


#: Класс груза «хвост наблюдаемости» (Ф7.3). Канонический владелец имени —
#: ``ProcessDataKeys.QUEUE_OBSERVABILITY``; здесь литерал дублируется СОЗНАТЕЛЬНО,
#: тем же приёмом, что ``QUEUE_STATE`` в ``delta_dispatcher`` — роутер не должен
#: тянуть зависимость на раскладку очередей ради одной строки. Сверку имён держит
#: контрактный тест (``test_observability_queue_split``).
QUEUE_OBSERVABILITY = "observability"

#: Потолок буфера ``pump_inbound`` на канал (ADR-RTR-014) — тот же, что у одного дренажа
#: ``QueueChannel.poll``: штатный дренаж в потолок не упирается, а недобранное достанется
#: следующему такту. Значение берётся у канала, а не дублируется.
POLL_DRAIN_CEILING = QueueChannel.POLL_DRAIN_CEILING


class RouterSendError(Exception):
    """Отправка не состоялась — повод для плоскости ошибок, а не только счётчика.

    Ф6.7. Ошибки роутера, у которых нет исходного исключения (маршрут не
    нашёлся, доставка провалилась), до этой правки существовали только как
    прирост числа ``errors``. ``_track_error`` требует объект исключения, и
    заворачивать причину в общий ``Exception`` значило бы слить их в одну кучу
    с чужими: у ErrorManager тип — часть адреса записи.
    """


class RouterReentrantRequestError(RuntimeError):
    """:meth:`RouterManager.request` вызван из потока, который сам крутит ``receive()``.

    Контракт ``request()`` был записан только в докстринге, и его нарушение
    выглядело как обычный таймаут: ответ некому разобрать — приёмный поток стоит
    внутри собственного запроса, — поэтому вызов молча досиживал до конца
    ``timeout`` и возвращал ``{"success": False, "error": "timeout"}``. Живьём это
    дало 5 с простоя всей системной почты процесса на каждую ресинхронизацию
    ``StateProxy`` (замер на стенде из 9 процессов, 2026-08-23: вытеснено 93.7%
    дельт, «опоздавшая» почта раз в 5.06 с — отпечаток того самого таймаута).

    Исключение, а не dict с кодом ошибки: нарушение делает не транспорт, а
    ВЫЗЫВАЮЩИЙ КОД, и починить его можно только зная место вызова — traceback
    показывает его, поле ``error`` не показывает никогда.
    """


class _PendingRequest:
    """Слот ожидания ответа на request (P0.5).

    Два режима, различаются наличием ``callback``:

    - синхронный (``callback is None``): поток-инициатор блокируется на
      ``event.wait(timeout)``; приёмный поток (``receive``) кладёт ответ в
      ``response`` и взводит ``event``;
    - асинхронный (``callback`` задан, :meth:`RouterManager.request_async`):
      никто не блокируется, ответ отдаётся ``callback`` ПРЯМО НА ПРИЁМНОМ
      ПОТОКЕ, а ``deadline`` (monotonic) нужен, чтобы слот не остался в реестре
      навсегда, если ответ не придёт никогда — просроченные подметает
      :meth:`RouterManager._expire_async_pending`.
    """

    __slots__ = ("event", "response", "callback", "deadline")

    def __init__(
        self,
        callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        deadline: Optional[float] = None,
    ) -> None:
        self.event = threading.Event()
        self.response: Optional[Dict[str, Any]] = None
        self.callback = callback
        self.deadline = deadline


def _result_is_success(result: Any) -> bool:
    """Успешен ли результат команды — для поля ``success`` конверта-ответа.

    Раньше авто-reply ставил ``success=True`` безусловно, и конверт рапортовал
    успех поверх ``{"status": "error", "reason": "No handler for key '...'"}``.
    Наблюдалось живьём 2026-07-21: проба готовности харнесса проверяет именно
    ``success`` конверта, поэтому считала систему готовой за 3.3 с ДО регистрации
    ``introspect.*`` — а всё, что спрашивало в этом окне (дамп контракта,
    live-тесты), получало «нет хендлера» под видом успеха.

    Транспорт доставил — это не то же самое, что команда отработала. Здесь
    именно вторая, прикладная семантика: ``success`` конверта = «команда
    выполнена», а не «сообщение доехало».
    """
    if isinstance(result, dict):
        if result.get("status") == "error":
            return False
        if "success" in result:
            return bool(result["success"])
    return True


class RouterManager(ChannelRoutingManager):
    """Фасад маршрутизации: AsyncSender/Receiver, CRM-каналы, channel_dispatcher + event_dispatcher."""

    # Срок тела _on_shutdown во втором вызове shutdown() (Task 1.2b-2, ADR-BM-009):
    # AsyncSender.stop 1.0 (put) + 1.0 (join) + AsyncReceiver.stop 5.0.
    # QueueChannel.stop_listening (join 1.0 на канал) не учтён — предел (6) ADR-BM-009.
    _ON_SHUTDOWN_WAIT_S: float = 7.0

    def __init__(
        self,
        manager_name: str,
        process: Optional[Any] = None,
        queue_registry: Optional[Any] = None,
        dispatch_strategy: DispatchStrategy = DispatchStrategy.EXACT_MATCH,
        send_queue_size: int = 512,
        logger: Optional[Any] = None,
        relay_hub: Optional[str] = "ProcessManager",
        use_kind_channels: Optional[bool] = None,
        use_kind_channels_config: bool = False,
        **kwargs: Any,
    ) -> None:
        managers = kwargs.pop("managers", {})
        if logger and "logger" not in managers:
            managers["logger"] = logger

        ChannelRoutingManager.__init__(
            self,
            manager_name=manager_name,
            process=process,
            config=None,
            buffer_strategy=None,  # AsyncSender handles buffering (not CRM buffer)
            managers=managers,
            observable_config=kwargs.pop("observable_config", None),
            auto_proxy=kwargs.pop("auto_proxy", True),
            **kwargs,
        )

        self.router_id = manager_name
        self.queue_registry = queue_registry
        # Ф1.7 (relay push→хаб): куда однократно пересылать билет, который в ЭТОМ
        # процессе доставить некому (нет ни очереди, ни канала — внешний подписчик
        # зарегистрирован каналом только в хабе). None/"" = relay выключен.
        self._relay_hub = relay_hub
        # Ф7 G.2 (kind-каналы за флагом): дефолт OFF → резолв бит-в-бит прежний.
        # Приоритет (F3): явный ctor-аргумент > env MULTIPROCESS_USE_KIND_CHANNELS >
        # значение из конфига (use_kind_channels_config, проводится в
        # _create_router_manager) > False.
        self._use_kind_channels = self._resolve_use_kind_channels(
            use_kind_channels, config_default=use_kind_channels_config
        )
        self._sender = AsyncSender(
            name=manager_name,
            send_fn=self._do_send,
            queue_size=send_queue_size,
            log_warning=self._log_warning,
            log_error=self._log_error,
        )

        self._receiver = AsyncReceiver(
            name=manager_name,
            log_warning=self._log_warning,
            log_error=self._log_error,
            log_info=self._log_info,
        )

        self._send_mw = MiddlewarePipeline("send", log_warning=self._log_warning)
        self._recv_mw = MiddlewarePipeline("receive", log_warning=self._log_warning)
        # Ф4.6: диспетчер теперь СВОЙ, а не алиас базового слота.
        #
        # Раньше здесь стояло ``self.channel_dispatcher = self._dispatcher`` —
        # объект создавала база ``ChannelRoutingManager`` для всех четырёх
        # наследников, и пользовался им ровно один: этот. Трём остальным он
        # доставался мёртвым, но выглядел общим механизмом, а имя ``register_route``
        # у базы и у роутера означало РАЗНОЕ (база писала в канал напрямую, роутер
        # возвращает имя канала). Имя объекта оставлено прежним, чтобы записи и
        # статистика не уехали под другим адресом.
        self.channel_dispatcher = Dispatcher(
            f"{manager_name}_dispatcher",
            process=process,
            default_strategy=dispatch_strategy,
        )
        self.event_dispatcher = Dispatcher(
            f"{manager_name}_event_dispatcher",
            process=process,
            default_strategy=dispatch_strategy,
        )

        self._stats: Dict[str, int] = {
            "sent_attempted": 0,
            "sent_ok": 0,
            "received": 0,
            "errors": 0,
            # Ф6.7 (находка Н-1 живого прогона 2026-08-03). До этой правки
            # ``errors`` был ОДНИМ числом на три разных случая, и живой прогон
            # это доказал: 45 ошибок за 7.7 мин на трёх процессах, ни строки в
            # логах, и по счётчикам нельзя было сказать, что именно случилось.
            # Три ключа — три разных диагноза и три разных действия:
            #   errors_no_route         — адресата не нашли вовсе (опечатка в
            #                             имени канала/процесса, не поднятая
            #                             топология): чинить конфигурацию;
            #   errors_delivery_failed  — адресат найден, доставка провалилась
            #                             (очередь мертва/полна, канал вернул
            #                             error): чинить пропускную способность;
            #   errors_exception        — исключение на пути отправки: чинить код.
            # Сумма трёх равна приросту ``errors`` — общий счётчик остаётся
            # совместимым и продолжает работать как раньше.
            "errors_no_route": 0,
            "errors_delivery_failed": 0,
            "errors_exception": 0,
            "middleware_dropped": 0,
            # Ф4.2 (fencing-token): сколько входящих отброшено fence-фильтром как
            # stale (epoch отправителя < известного получателю). Подмножество
            # middleware_dropped; растёт только на стейл control-plane после switch
            # (жёсткая гарантия «старый процесс не вкидывает в новую топологию»).
            "fence_dropped": 0,
            # Ф4.2 (реестр контрактов): сколько входящих нарушили контракт (warn-режим
            # — залогировано + пропущено; strict — дроп попадает и в middleware_dropped).
            "contract_violations": 0,
            # Ф3.1 (routing-epoch): сколько билетов ушло в хаб-relay (Ф1.7).
            # На горячем direct-пути = 0; рост означает, что доставка шла окольно
            # через system-очередь PM (диагностика: стейл-очередь сброшена refresh'ем
            # → send упал в relay). Попадает в introspect.router_stats автоматически.
            "relayed_to_hub": 0,
            # План transport-single-policy, Task 0.1: какой «дверью» ушло сообщение.
            # Двери различаются политикой переполнения: канальная (channels[N].send)
            # её НЕ применяет, targets-доставка (send_to_queue) применяет. Пока обе
            # живы — распределение надо видеть, иначе унификацию нечем доказать.
            # Разбивка по kind (`sent_via_channel.data` и т.п.) заводится на лету.
            "sent_via_channel": 0,
            "sent_via_targets": 0,
            # Сколько раз kind-резолв не собрал ВСЕХ получателей и по правилу F4
            # (all-or-fallback) вернул пусто → сообщение ушло targets-дверью.
            # Рост на старте = окно до регистрации kind-каналов (register_router_channels
            # вызывается один раз, ре-скана нет) — рабочая гипотеза §8.4.
            "kind_fallback_total": 0,
            # Ф7.х.2: замьюченная потеря хвоста наблюдаемости (см. _report_send_error).
            # Инициализируется здесь, а не заводится на лету первым отказом: типизированная
            # обёртка судит форму ответа по ``missing``, и ленивый ключ означал бы, что на
            # ЗДОРОВОМ сервере счётчика нет вовсе — «отказов не было» и «сборка без учёта»
            # становятся неотличимы. Два соседа (queue_observability_evicted/_send_failed)
            # всегда в снимке, потому что читаются из queue_registry; этот считается сам.
            # Пер-причинные ``observability_errors_<reason>`` остаются ленивыми — состав
            # причин заранее не перечислим, и обёртка их не читает.
            "observability_delivery_failed": 0,
        }
        self._stats_lock = threading.Lock()

        # Ф7 G.6 (ревью 2026-07-13, F5 — «статистика через штатный механизм», без
        # колбэка и без лишнего lock на горячем пути): зарегистрированные
        # frame-middleware (FrameShmMiddleware), каждый копит СВОЙ счётчик границ
        # локально (plain int, без lock — диагностическая метрика, best-effort под
        # GIL). RouterManager ничего не инкрементит сам — только суммирует счётчики
        # зарегистрированных middleware в get_stats() (frame_boundary_crossings),
        # см. register_frame_middleware(). Список короткий (обычно 1 middleware на
        # процесс) — суммирование раз в introspect-запрос, не на send-пути.
        self._frame_middlewares: List[Any] = []
        # LIVE-2: активен ли где-либо loan-протокол (owner ИЛИ consumer роль). Кэш-флаг
        # пересчитывается при (un)register_frame_middleware — чтобы на flags-off пути
        # доставки НЕ навешивать on_evict-хук вовсе (ноль оверхеда, бит-в-бит прежний
        # send_to_queue). При active — вытеснение кадра из полной очереди чинит утечку
        # займа через release-on-evict (см. _on_frame_evicted).
        self._frame_loan_active: bool = False

        # P2.2 (Гибрид, control-plane): реестр обработчиков воркеров по имени.
        # Билет с иерархическим адресом `proc.worker[.…]` на приёме уходит в
        # handler своего воркера (модель «почта»). Кадры (data) сюда НЕ попадают —
        # они едут топологией in-process очередей (модель «трубы», assigned_worker).
        self._worker_handlers: Dict[str, Callable] = {}

        # P0.5: request-response поверх fire-and-forget транспорта.
        # Реестр pending-запросов: correlation_id → _PendingRequest.
        # Заполняется request() на инициаторе, резолвится в receive() при
        # входящем ответе с тем же id. Пустой реестр → нулевой оверхед на
        # горячем приёмном пути (guard `if self._pending_requests`).
        self._pending_requests: Dict[str, _PendingRequest] = {}
        self._pending_lock = threading.Lock()
        # Число АСИНХРОННЫХ pending-слотов (request_async). Отдельно от общего
        # реестра: guard на горячем приёмном пути (`if self._async_pending_count`)
        # — пока асинхронных запросов нет, подметание просроченных не стоит ничего.
        self._async_pending_count: int = 0

        # Исполняемый контракт request() (2026-08-23). Приёмный поток обязан быть
        # виден роутеру, иначе «нельзя вызывать из receive()» остаётся комментарием:
        #  - _recv_local.depth — глубина входа В receive() ДЛЯ ТЕКУЩЕГО потока;
        #    >0 значит «этот поток сейчас и есть приёмный» → request() из него
        #    отвечать некому (RouterReentrantRequestError);
        #  - _pump_seen — «приёмный цикл на этом роутере хоть раз крутился».
        #    Взводится в receive() и больше не гаснет. Пока не взведён, ждать
        #    ответа бессмысленно: разбирать его некому.
        self._recv_local = threading.local()
        self._pump_seen = threading.Event()

        # Task 1.8 (L-9, ADR-RTR-014): буфер входящих, перенесённых из pipe каналов
        # ``pump_inbound()`` пока обработчик внутри receive() долго ждёт (стоп ребёнка).
        # FIFO на имя канала; следующий receive() отдаёт буфер раньше pipe того же канала.
        # Пустой словарь — ноль затрат на горячем приёмном пути (guard `if self._inbound_stash`).
        # Лок: pump и receive зовутся из потоков роутера (приёмный, воркер по data), а
        # словарь у них общий.
        self._inbound_stash: Dict[str, deque] = {}
        self._stash_lock = threading.Lock()
        # Каналы, о полном буфере которых уже записан WARNING в текущем эпизоде
        # (эпизод кончается, когда буфер канала снова ниже потолка).
        self._stash_full_warned: set = set()

        # Ф6.7: троттлинг записей об ошибках отправки — по причине, а не общий.
        # Отдельное окно на причину: шторм «нет маршрута» не имеет права
        # заглушить редкое «исключение», иначе диагностика теряет как раз тот
        # случай, ради которого её и читают.
        #
        # Ф1.4: собственного состояния окна здесь БОЛЬШЕ НЕТ. Пара словарей
        # `_send_error_last_log`/`_send_error_suppressed` была прототипом общего
        # механизма и переехала в него целиком (`ObservableMixin.should_voice` →
        # `logger_module.core.windowed_voice`). Ключ окна — по-прежнему причина,
        # окно — из политики процесса (`observability.voices.default_window_sec`),
        # а не из константы: шесть СНЯТЫХ ручных копий одного и того же 5.0,
        # перечисленных в `windowed_voice.REPLACED_MANUAL_WINDOWS`, и были той
        # причиной, по которой «тише на линии» нельзя было настроить. Число —
        # про РЕЕСТР снятых копий, а не про инвентаризацию дерева целиком:
        # живой держатель окна ВНЕ реестра известен (Н-3, ревью Ф2) — см.
        # docs/claude/OPEN_QUESTIONS.md.

    def _inc_stat(self, key: str, value: int = 1) -> None:
        # get(key, 0): счётчики с разбивкой по kind (``sent_via_channel.data`` и т.п.)
        # заводятся на лету — состав kind'ов зависит от топологии и не может быть
        # перечислен в _stats заранее. Для статических ключей поведение прежнее.
        with self._stats_lock:
            self._stats[key] = self._stats.get(key, 0) + value

    #: Префикс ключа окна: не чаще одной записи об ошибке отправки НА ПРИЧИНУ.
    #: Троттлинг по времени, а не «каждая N-я»: живой прогон дал 45 ошибок за
    #: 7.7 мин на трёх процессах, но темп зависит от нагрузки, и порог по счёту
    #: при шторме дал бы несколько записей в секунду — вторая беда того же рода,
    #: что раздула messages.log до 645 МБ.
    #:
    #: Ф1.4: величина окна больше НЕ живёт здесь константой — она приходит из
    #: политики процесса (``observability.voices.default_window_sec``).
    _SEND_ERROR_VOICE_KEY = "router.send_error"

    @staticmethod
    def _is_observability_traffic(msg_dict: Dict[str, Any]) -> bool:
        """Это груз ХВОСТА наблюдаемости (Ф7.3)?

        Единственное следствие ответа — молчание на путях отказа и счётчик вместо
        записи. Признак — класс груза, а не команда: их две (``log.record`` и
        ``observability.record``), список команд разъехался бы с раскладкой
        очередей, а ``queue_type`` проставляют оба отправителя и он же выбирает
        транспорт.
        """
        return msg_dict.get("queue_type") == QUEUE_OBSERVABILITY

    def _report_send_error(
        self,
        reason: str,
        detail: str,
        error: Optional[Exception] = None,
        *,
        muted: bool = False,
    ) -> None:
        """Учесть ошибку отправки и — троттлированно — сказать о ней вслух.

        Ф6.7, находка Н-1. Ветка «no channel resolved» инкрементила ``errors``
        и возвращала error-dict — без единой записи и без ``_track_error``.
        Итог на живом прогоне: 45 потерянных data-сообщений (≈0.37 %), которых
        не видела ни плоскость логов, ни плоскость ошибок; узнать о них можно
        было только вычитанием счётчиков вручную.

        Что троттлируется, а что нет — граница проведена сознательно:

        * **счётчики полные** (``errors`` + пер-причинный) — арифметика обязана
          сходиться, иначе «0.37 % теряется» не посчитать;
        * **запись и ``_track_error`` — троттлированы** одним окном, и число
          подавленных названо в самой записи. Плоскость ошибок не батчится
          (пол ошибок пишет синхронно), поэтому нетроттлированный
          ``_track_error`` под штормом сам стал бы источником объёма.

        ``muted`` — груз хвоста наблюдаемости (Ф7.х, блокер B-3). Ф7.3 замьютила
        провал доставки в ``_deliver_by_targets``, но это только один кадр стека:
        ``_do_send`` ВЫШЕ звал ``_report_send_error`` на том же отказе — то есть
        петля Б-6 оставалась живой, просто через общий ``errors``. 500 отказов
        доставки хвоста давали 500 ERROR-записей и 500 к ``errors``, а тот
        публикуется как аномалия ``router_errors`` в overview: объём диагностики
        сам порождал ложную тревогу о транспорте. Здесь потеря считается —
        отдельными ключами, — но НЕ пишется и НЕ трогает общий ``errors``:
        под штормом хвоста он перестал бы отличать «транспорт сломан» от
        «диагностики слишком много», и этой слепотой Б-6 и запомнился.
        """
        if muted:
            self._inc_stat("observability_delivery_failed")
            self._inc_stat(f"observability_errors_{reason}")
            return
        # ФАКТ — всегда, окно его не касается (Ф1.4: два обязательства разделены).
        self._inc_stat("errors")
        self._inc_stat(f"errors_{reason}")
        with self._stats_lock:
            # Число снимается СРАЗУ ЗА фактом — то есть «включая это вхождение».
            # До Task 1.3b оно снималось после решения о голосе, потому что и
            # запись плоскости стояла ТАМ ЖЕ; вместе с переносом факта наверх
            # исчезла и причина откладывать замер.
            total = self._stats.get(f"errors_{reason}", 0)
        # ФАКТ + ГОЛОС — одной дверью (Task 1.3b). Прежде здесь стояла ручная
        # связка, и `if not voiced: return` был ВЫШЕ `_track_error`: замер до
        # правки — 5 вхождений отказа дали 5 в счётчиках, 1 запись в плоскости
        # ошибок и 4 потерянных целиком, вместе с трассами. Порядок теперь живёт
        # в теле `ObservableMixin.report_error`, а не в дисциплине этого сайта.
        self.report_error(
            error if error is not None else RouterSendError(f"[{reason}] {detail}"),
            context=f"{self._SEND_ERROR_VOICE_KEY}:{reason}",
            detail=detail,
            reason=reason,
            errors_total=total,
        )

    def _count_door(self, door: str, msg_dict: Dict[str, Any]) -> None:
        """Учесть, какой «дверью» ушло сообщение, + разбивка по kind.

        План transport-single-policy (Task 0.1). Двери различаются политикой
        переполнения: канальная её не применяет, targets-доставка применяет.
        Пока обе живы — распределение надо видеть, иначе унификацию нечем
        доказать, а после неё нечем показать, что дверь осталась одна.

        Разбивка по kind — best-effort: неизвестный тип сообщения НЕ должен
        ронять отправку, поэтому общий счётчик инкрементится всегда, а
        под-счётчик — только когда kind разрешился.
        """
        self._inc_stat(door)
        try:
            kind = resolve_channel_kind(msg_dict)
        except Exception:  # noqa: BLE001 — включая UnknownMessageTypeError; диагностика не ломает доставку
            return
        if kind:
            self._inc_stat(f"{door}.{kind}")

    def register_frame_middleware(self, middleware: Any) -> None:
        """Зарегистрировать FrameShmMiddleware для агрегации счётчика границ (Ф7 G.6).

        Middleware сам копит ``frame_boundary_crossings`` (plain int-атрибут, без
        lock — см. его докстринг); ``get_stats()`` суммирует по всем
        зарегистрированным middleware. Без колбэка/reference-cycle между
        FrameShmMiddleware и RouterManager (ревью 2026-07-13, F5) — middleware не
        держит ссылку на router вообще, а router держит middleware, только пока тот
        зарегистрирован (идемпотентно не проверяем — на процесс обычно один
        middleware, повторная регистрация того же объекта задвоила бы счёт, поэтому
        вызывающие регистрируют один раз при создании).
        """
        self._frame_middlewares.append(middleware)
        self._recompute_frame_loan_active()

    def unregister_frame_middleware(self, middleware: Any) -> None:
        """Снять frame-middleware из агрегации счётчиков (Ф7 G.3 H5b).

        wire.deconfigure обязан удалять middleware из ``_frame_middlewares`` — иначе
        каждый цикл configure/deconfigure копит объекты (утечка) и задваивает счётчики
        границ. Идемпотентно (по identity; тихо игнорирует отсутствующий).
        """
        try:
            self._frame_middlewares.remove(middleware)
        except ValueError:
            pass
        self._recompute_frame_loan_active()

    def _recompute_frame_loan_active(self) -> None:
        """LIVE-2: пересчитать кэш-флаг «loan-протокол активен» по зарегистрированным
        middleware. ``loan_protocol_enabled`` — сырой флаг (роль КОНСЬЮМЕРА тоже считается:
        процесс без своего пула, но читающий чужие views, обязан релизить вытесненные
        кадры ВВЕРХ владельцу). Flags-off у всех → False → on_evict-хук не навешивается."""
        self._frame_loan_active = any(getattr(mw, "loan_protocol_enabled", False) for mw in self._frame_middlewares)

    # ================================================================
    # LIFECYCLE
    # ================================================================

    def initialize(self) -> bool:
        try:
            self.channel_dispatcher.initialize()
            self.event_dispatcher.initialize()
            self._sender.start()
            self.is_initialized = True
            self._log_info(
                f"RouterManager '{self.manager_name}' initialized (channels: {self._channel_registry.names()})"
            )
            return True
        except Exception as e:
            self._log_error(f"initialize failed: {e}")
            return False

    def _on_shutdown(self) -> bool:
        try:
            self._sender.stop()
            self._receiver.stop()

            for ch in self._channel_registry.clear():
                try:
                    ch.stop_listening()
                except Exception:  # nosec B110 — best-effort остановка канала при shutdown
                    pass

            self.channel_dispatcher.shutdown()
            self.event_dispatcher.shutdown()
            self.is_initialized = False
            self._log_info("RouterManager shutdown completed")
            return True
        except Exception as e:
            self._log_error(f"shutdown error: {e}")
            return False

    # ================================================================
    # SEND
    # ================================================================

    def send_async(
        self,
        message: Union["Message", Dict[str, Any]],
        priority: str = "normal",
    ) -> None:
        """Non-blocking: помещает всё сообщение в AsyncSender → обработка в фоне.

        AsyncSender вызывает _do_send() который применяет middleware,
        резолвит каналы и вызывает channel.send(). Это отличие от CRM buffer:
        весь pipeline (включая middleware) выполняется в фоновом потоке.
        """
        self._sender.enqueue(self._to_dict(message), priority)

    def send(self, message: Union["Message", Dict[str, Any]]) -> Dict[str, Any]:
        """Синхронная отправка. Блокирует вызывающий поток."""
        return self._do_send(self._to_dict(message))

    def _do_send(self, msg_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Применить middleware → резолвить каналы → channel.send().

        Ф7.х B-3: у груза хвоста наблюдаемости все отказы ЗДЕСЬ считаются, но не
        пишутся — иначе отказ доставки диагностики порождает диагностику, которая
        едет тем же хвостом (петля Б-6). Мьют вычисляется ОДИН раз, до middleware:
        мидлварь вправе поменять словарь, и признак, снятый после неё, отвечал бы
        уже про другое сообщение.
        """
        self._inc_stat("sent_attempted")
        muted = self._is_observability_traffic(msg_dict)
        try:
            processed = self._send_mw.apply(msg_dict)
            if processed is None:
                self._inc_stat("middleware_dropped")
                return {"status": "dropped", "reason": "send middleware returned None"}

            channels = self._resolve_channels(processed)
            if not channels:
                # Fallback (U1): адресная доставка по msg["targets"] через общий
                # queue_registry ("адресная книга" оркестратора). Срабатывает ТОЛЬКО
                # когда channel/route не резолвится (раньше здесь был silent drop) —
                # реализует Message(targets=[...]) → RouterManager → доставлено,
                # не ломая существующие channel-маршруты.
                delivered, attempted = self._deliver_by_targets(processed)
                if delivered is not None:
                    self._count_door("sent_via_targets", processed)
                    return delivered
                # Ф6.7: два неразличимых прежде случая. ``attempted`` — сколько
                # валидных адресатов было, кому пытались положить в очередь.
                # Ноль означает «адреса не было вовсе», ненулевое — «адрес был,
                # доставка провалилась». Раньше и то и другое давало одинаковый
                # +1 к ``errors`` и одинаковый текст, то есть разбор упирался в
                # чтение кода.
                address = (
                    f"channel={processed.get('channel')!r} "
                    f"command={processed.get('command')!r} "
                    f"type={processed.get('type')!r}"
                )
                if attempted:
                    reason_key = "delivery_failed"
                    detail = (
                        f"ни один из {attempted} адресатов не принял: {address} targets={processed.get('targets')!r}"
                    )
                else:
                    reason_key = "no_route"
                    detail = f"адресат не найден: {address}"
                self._report_send_error(reason_key, detail, muted=muted)
                return {"status": "error", "reason": f"no channel resolved for {address}"}

            self._count_door("sent_via_channel", processed)

            if len(channels) == 1:
                result = channels[0].send(processed)
                if isinstance(result, dict) and result.get("status") == "error":
                    # Ф6.7: было ``_log_debug`` — то есть при выключенном DEBUG
                    # (боевой дефолт) отказ канала не оставлял НИКАКОГО следа,
                    # только +1 к общему ``errors``.
                    self._report_send_error(
                        "delivery_failed",
                        f"канал '{channels[0].name}' вернул ошибку: {result.get('reason')!r}",
                        muted=muted,
                    )
                else:
                    self._inc_stat("sent_ok")
                return result

            results = []
            all_ok = True
            for ch in channels:
                r = ch.send(processed)
                results.append({"channel": ch.name, **r})
                if isinstance(r, dict) and r.get("status") == "error":
                    self._report_send_error(
                        "delivery_failed",
                        f"канал '{ch.name}' вернул ошибку в broadcast: {r.get('reason')!r}",
                        muted=muted,
                    )
                    all_ok = False
            if all_ok:
                self._inc_stat("sent_ok")
            return {"status": "success", "broadcast": True, "results": results}

        except Exception as e:
            # Мьют распространяется и на исключение: под штормом хвоста оно
            # повторяется на каждой записи ровно так же, как отказ доставки.
            # Молчания при этом нет — ``observability_errors_exception`` называет
            # именно этот случай отдельно от отказов доставки.
            self._report_send_error("exception", f"_do_send: {e}", error=e, muted=muted)
            return {"status": "error", "reason": str(e)}

    @staticmethod
    def _select_queue_type(msg_dict: Dict[str, Any]) -> str:
        """Единое правило выбора очереди (qtype) для адресной доставки И broadcast.

        Канонизирует логику, ранее раздублированную в нескольких местах (recon #5:
        `send_to_process`, `_deliver_by_targets`, `broadcast`):
          1. явный `msg["queue_type"]` — высший приоритет;
          2. control-plane (`command`/`system`) → "system"-очередь — её опрашивает
             `SystemThreads._message_processing_loop` (channel_types=['system']);
          3. иначе (`data`/кадры/event) → "data"-очередь — её опрашивает
             `data_receiver` (channel_types=['data']).

        §11.12 (comm-system P0): добавлен `system` → "system". Раньше type="system"
        падал в else → "data", из-за чего heartbeat (type="system", command="heartbeat")
        уходил в data-очередь, мимо SystemThreads, который его и должен принимать
        (`ProcessMonitor._register_heartbeat_handler`). Одновременно `broadcast`
        перестал хардкодить дефолт "system" и теперь зовёт этот хелпер — устранён
        расходящийся дефолт (status-broadcast type="system" → "system", паритет).
        `event`/`response`/`request` сознательно остаются на "data"-правиле else:
        EVENT едет в data-очередь воркеров (см. SystemThreads/_message_processing_loop
        и data_receiver), request/response резолвятся в receive() до диспетчеризации.
        Богатую таблицу `MESSAGE_TYPE_TO_CHANNEL` вводим при kind-каналах (P1/P3).
        """
        explicit = msg_dict.get("queue_type")
        if explicit:
            return explicit
        return "system" if msg_dict.get("type") in ("command", "system") else "data"

    def _deliver_by_targets(self, msg_dict: Dict[str, Any]) -> tuple[Optional[Dict[str, Any]], int]:
        """Адресная доставка по msg["targets"] через общий queue_registry.

        "Адресная книга" оркестратора: queue_registry динамически хранит очереди
        всех процессов (обновляется при их создании/удалении). Кладёт сообщение
        напрямую в очередь каждого процесса-получателя по имени — тем же путём, что
        и ProcessCommunication.send_message (проверенный транспорт data-трафика).

        Вызывается из _do_send, КОГДА `_resolve_channels` не вернул ни одного
        канала. Поэтому возможный остаточный `msg["channel"]` (напр. vestigial
        `channel:"data"` у кадров — recon #3) уже доказанно НЕ зарезолвился: targets
        — авторитетный адрес, доставляем по нему (раньше здесь был silent drop из-за
        guard'а на `msg["channel"]`).

        **Иерархическая адресация (P2.1).** Каждый элемент `targets` — dotted-адрес
        `process[.worker[.…]]` (см. `message_module.addressing`). Cross-process
        доставка идёт в очередь `address[0]` (`process_of`); нижние уровни
        (воркер и глубже, `address[1:]`) едут в билете под `_address` для
        intra-process резолва на приёме (P2.2). Плоское имя `"proc"` →
        `address == ["proc"]` → паритет: тот же объект билета (ноль копий —
        важно для горячего data-path кадров), та же очередь, тот же qtype.

        Выбор очереди — :meth:`_select_queue_type`.

        Returns:
            Пара ``(результат, attempted)``.

            Первый элемент — dict-результат, если доставлено хотя бы одному
            валидному таргету; ``None`` — если targets пуст, queue_registry
            недоступен, все таргеты отфильтрованы или ни один не принял.

            Второй — сколько валидных адресатов было (после фильтрации
            broadcast/невалидных). Ф6.7: без него вызывающий не отличал «адреса
            не было» от «адрес был, доставка провалилась» — оба случая давали
            одинаковый ``None`` и сливались в один счётчик ``errors``. Число, а
            не флаг, потому что оно же идёт в текст записи: «ни один из N».

            A-2 (bug-hunt 2026-07-20 §5): при ЧАСТИЧНОМ fan-out (доставлено не всем
            валидным таргетам) статус — ``"partial"``, не ``"success"``. Раньше
            сравнения с числом валидных таргетов не было — ``delivered > 0`` уже
            давало ``"success"`` при targets=[A,B,C] и доехавшем только A. Поле
            ``targets_total`` — знаменатель (число валидных таргетов, ПОСЛЕ
            фильтрации broadcast/невалидных адресов), для наблюдаемости расхождения.
        """
        targets = msg_dict.get("targets")
        if not targets:
            return None, 0
        qr = self.queue_registry
        if qr is None:
            return None, 0

        qtype = self._select_queue_type(msg_dict)

        delivered = 0
        attempted = 0  # A-2: валидных таргетов (после фильтрации broadcast/невалидных)
        for target in targets:
            if not target or is_broadcast(target):
                continue
            try:
                address = split_address(target)  # prefix-валидация dotted-адреса
            except AddressValidationError as exc:
                self._log_debug(lambda exc=exc: f"_deliver_by_targets: невалидный адрес {target!r}: {exc}")
                continue
            attempted += 1
            process = address[0]
            # len==1 (плоское имя) → исходный билет без копии (паритет, горячий путь).
            # Иначе — per-target копия с полным address (воркер+ резолвится на приёме).
            ticket = msg_dict if len(address) == 1 else {**msg_dict, "_address": address}

            # Ф1.1b (мост push→канал для внешних подписчиков): если у имени НЕТ очереди
            # процесса, но зарегистрирован IMessageChannel с тем же именем (внешний
            # подписчик — напр. SocketChannel 'backend_ctl' driver'а), доставляем push
            # через этот канал. Раньше такой билет молча дропался: targets=[X] +
            # queue_type='system' искал очередь 'X_system', которой у не-процесса нет,
            # а SocketChannel зовётся только через channel=-резолв.
            # Строго аддитивно: у реальных процессов канала с bare-именем не бывает
            # (каналы Router: system_events, {proc}_data/_local — с суффиксами), поэтому
            # `get(process)` для них → None и путь очереди НЕ меняется ни на бит. Гейт на
            # отсутствие очереди (`_queue_absent`) исключает перехват легитимного drop'а
            # у существующего процесса (переполнение очереди → прежнее поведение).
            channel = self._channel_registry.get(process)
            if channel is not None and self._queue_absent(process, qtype):
                if self._deliver_via_channel(channel, process, ticket):
                    delivered += 1
                continue

            # Ф1.7 (relay push→хаб для детей): у имени НЕТ ни очереди, ни канала —
            # в ЭТОМ процессе доставить некому. Внешний сокет-подписчик (например
            # 'backend_ctl') зарегистрирован каналом ТОЛЬКО в хабе (ProcessManager),
            # поэтому push дочернего процесса (log.record из RouterPushChannel)
            # раньше молча дропался здесь. Однократно пересылаем билет хабу командой
            # router.relay — хаб доставит через свой мост 1.1b. Гейты: метка _relayed
            # исключает цикл (недоставленный второй hop дропается, как раньше);
            # сам хаб как таргет не релеится; очередь хаба должна существовать.
            if (
                channel is None
                and self._relay_hub
                and process != self._relay_hub
                and not msg_dict.get("_relayed")
                and self._queue_absent(process, qtype)
                # Ф7.3: гейт спрашивает про ТУ ЖЕ очередь хаба, которой релей и поедет
                # (``_relay_via_hub``). Проверка «system» при отправке в observability
                # была бы вопросом не про тот сосуд: у хаба без хвостовой очереди
                # билет уходил бы в никуда, а гейт этого не заметил бы.
                and not self._queue_absent(self._relay_hub, qtype if qtype == QUEUE_OBSERVABILITY else "system")
            ):
                if self._relay_via_hub(ticket):
                    delivered += 1
                continue

            try:
                # LIVE-2: под активным loan-протоколом навешиваем on_evict — если очередь
                # получателя полна, вытесненный кадр несёт займ, который иначе не отпустит
                # никто (потребитель его не увидит) → free-list владельца утекает. Хук
                # НЕ на общем пути (только при full → drop_oldest), на flags-off не
                # передаётся вовсе (сигнатура send_to_queue та же, бит-в-бит).
                if self._frame_loan_active:
                    ok = qr.send_to_queue(process, qtype, ticket, on_evict=self._on_frame_evicted)
                else:
                    ok = qr.send_to_queue(process, qtype, ticket)
                if ok:
                    delivered += 1
            except Exception as exc:
                if qtype == QUEUE_OBSERVABILITY:
                    # Ф7.3, звено (в) петли самоусиления: билет хвоста не доехал →
                    # записи об этом НЕ делаем, иначе отказ доставки диагностики
                    # порождает новую диагностику в тот же хвост (Б-6: 97 066 отказов,
                    # каждый со своей записью). Счётчик здесь НЕ инкрементится
                    # (Ф7.х.2): потерю записи считает ``_report_send_error(muted=True)``
                    # кадром выше, когда провалились ВСЕ адресаты, — двойной учёт
                    # на обоих кадрах завышал величину вдвое (200 на 100 потерь).
                    continue
                # ``!r``, а не ``{exc}``: исключения транспорта (``queue.Full``)
                # приходят без аргументов, и запись превращалась в «failed:» без
                # причины — ревью Ф3, Б-6.
                self._log_debug(
                    lambda exc=exc: f"_deliver_by_targets: send_to_queue('{process}', '{qtype}') failed: {exc!r}"
                )

        if delivered == 0:
            return None, attempted
        if delivered < attempted:
            # A-2: часть валидных таргетов НЕ получила сообщение — честный статус
            # вместо молчаливого "success". Соседний _resolve_kind_channels
            # декларирует «частичный fan-out недопустим» — этот путь ту же гарантию
            # раньше нарушал. delivered>0 остаётся не-None (адресат получил билет,
            # ретраить с нуля вредно), но status отличим от полного success.
            self._inc_stat("sent_ok")
            self._log_warning(f"_deliver_by_targets: частичный fan-out — доставлено {delivered}/{attempted} таргетам")
            return {"status": "partial", "delivered_by_targets": delivered, "targets_total": attempted}, attempted
        self._inc_stat("sent_ok")
        return {"status": "success", "delivered_by_targets": delivered, "targets_total": attempted}, attempted

    def _on_frame_evicted(self, evicted_item: Any, reader_process: str) -> None:
        """LIVE-2 (release-on-evict): кадровое сообщение вытеснено из ПОЛНОЙ data-очереди
        ``reader_process`` раньше, чем тот успел его прочитать (drop_oldest в
        ``QueueRegistry.remove_old_if_full``). Потребитель этот кадр НЕ увидит → его loan
        не отпустит НИКТО → free-list владельца утекает до перманентной смерти кольца
        («кадры не сохраняются», skipped растёт со скоростью FPS — воспроизведено live).

        Чиним: достаём координаты слота из вытесненного конверта и шлём владельцу
        ``shm_release`` (та же system-почта, что и штатный release потребителя, тот же
        owner-handler ``_handle_shm_release`` → ``release_slots``). Флаг ``evicted`` →
        release без generation-guard (тикет поколения не несёт — сообщение не читалось).

        Почему через почту, а не прямой ``release_slots``: вытеснение идёт на ТРЕДЕ-ПИСАТЕЛЕ
        (send-путь), а штатный release — на треде message_processor владельца. Прямой вызов
        отсюда гонялся бы с ним за refcount (пул lock-free по контракту single-thread
        release). owner==этот процесс → почта ляжет в СВОЮ system-очередь → свой
        message_processor → тот же тред → инвариант сохранён. owner≠sender (fan-in из
        нескольких источников) → почта уедет владельцу по IPC. Потеря этой почты
        безопасна: reclaim соседа + В1 re-check остаются страховкой.

        reader = ``reader_process``: именно тот потребитель (владелец очереди, куда кадр
        клали) не прочитает вытесненный кадр → его долю refcount и снимаем (dedup-по-reader
        в пуле не даст задвоить, если он же пришлёт штатный release другого кадра).
        """
        qr = self.queue_registry
        if qr is None or not isinstance(evicted_item, dict):
            return
        data = evicted_item.get("data")
        if not isinstance(data, dict):
            return
        # Task 4.4: одна ссылка ``{owner, slot, idx, gen, name}`` на КАЖДЫЙ крупный массив (и
        # ``frame``) — по тикету на ссылку, пачкой на владельца. ``gen`` известен, но при
        # ``evicted=True`` пул поколением не гардится (сообщение не читалось).
        refs = data.get("_shm_refs")
        by_owner: dict = {}
        for ref in refs.values() if isinstance(refs, dict) else ():
            if not isinstance(ref, dict):
                continue
            owner = ref.get("owner")
            slot = ref.get("slot")
            idx = ref.get("idx")
            if not owner or not slot or idx is None:
                continue  # нет SHM-координат — займа нет, релизить нечего
            by_owner.setdefault(owner, []).append(
                {"slot": slot, "index": idx, "generation": ref.get("gen", -1), "reader": reader_process}
            )
        for owner, releases in by_owner.items():
            release_msg = {
                "target": owner,
                "type": "shm_release",
                "queue_type": "system",
                "data": {"evicted": True, "releases": releases},
            }
            try:
                # Прямой put в system-очередь владельца (не router.send) — избегаем ре-энтранта
                # в _do_send из его же send-пути. system never-drop → без вложенного on_evict.
                qr.send_to_queue(owner, "system", release_msg)
            except Exception as exc:  # noqa: BLE001 — потеря release покрыта reclaim/В1, не ронять доставку
                self._log_debug(
                    lambda exc=exc, owner=owner: f"_on_frame_evicted: release owner={owner!r} не отправлен: {exc!r}"
                )

    def _queue_absent(self, process: str, qtype: str) -> bool:
        """True, если у процесса нет очереди `(process, qtype)` в queue_registry.

        Гейт моста push→канал (Ф1.1b): fallback на канал разрешён ТОЛЬКО когда
        очереди действительно нет (dropped-путь). Так канал не перехватывает
        легитимный сбой доставки в очередь существующего процесса (переполнение),
        а лишь спасает пуш адресату-не-процессу (внешний сокет-подписчик).

        Если реестр не умеет отвечать (нет метода `get_queue`), подтвердить
        наличие очереди нельзя — тогда единственным гейтом остаётся сам факт
        наличия канала (его bare-имя с процессами не пересекается).
        """
        get_queue = getattr(self.queue_registry, "get_queue", None)
        if get_queue is None:
            return True
        try:
            return get_queue(process, qtype) is None
        except Exception as exc:  # noqa: BLE001 — реестр не должен ронять доставку
            self._log_debug(lambda exc=exc: f"_queue_absent('{process}', '{qtype}'): get_queue error: {exc!r}")
            return True

    def _relay_via_hub(self, ticket: Dict[str, Any]) -> bool:
        """Переслать недоставляемый билет хабу командой ``router.relay`` (Ф1.7).

        Билет едет в ``data.ticket`` с меткой ``_relayed=True``: хаб (обработчик
        BuiltinCommands) отправит его своим router'ом — там сработает мост 1.1b
        (канал внешнего подписчика). Повторный relay исключён меткой: если и хаб
        доставить не сможет, билет дропается — прежнее поведение, но с одним
        диагностируемым hop'ом вместо молчаливого дропа на месте.

        Ф7.3: билет хвоста релеится через очередь ``observability`` хаба, а не через
        его system-почту, и обе записи (успех/провал) заменены счётчиком. Иначе весь
        поток записей ребёнка снова упирался бы в сотню ячеек ``{хаб}_system`` — то
        самое место, где Б-6 намерил 97 066 отказов, — а каждая пересылка порождала бы
        ещё одну запись, которую тоже надо релеить.
        """
        muted = ticket.get("queue_type") == QUEUE_OBSERVABILITY
        hub_queue = QUEUE_OBSERVABILITY if muted else "system"
        envelope = {
            "type": "command",
            "command": "router.relay",
            "sender": self.router_id,
            "targets": [self._relay_hub],
            "queue_type": hub_queue,
            "data": {"ticket": {**ticket, "_relayed": True}},
        }
        try:
            if self.queue_registry.send_to_queue(self._relay_hub, hub_queue, envelope):
                self._inc_stat("relayed_to_hub")
                if not muted:
                    self._log_debug(
                        lambda: (
                            f"_deliver_by_targets: билет command={ticket.get('command')!r} "
                            f"targets={ticket.get('targets')!r} переслан хабу '{self._relay_hub}' "
                            "(relay push→хаб, Ф1.7)"
                        )
                    )
                return True
        except Exception as exc:  # noqa: BLE001 — relay не должен ронять доставку
            if muted:
                # Потерю считает ``_report_send_error(muted=True)`` кадром выше
                # (Ф7.х.2 — двойной учёт); здесь только молчание.
                return False
            self._log_debug(lambda exc=exc: f"_deliver_by_targets: relay хабу '{self._relay_hub}' не удался: {exc!r}")
        return False

    def _deliver_via_channel(self, channel: IMessageChannel, process: str, ticket: Dict[str, Any]) -> bool:
        """Доставить билет через зарегистрированный канал (мост push→канал, Ф1.1b).

        Возвращает True при успехе. `channel.send` сам решает, есть ли получатель:
        напр. SocketChannel вернёт `status='error'` (`no clients connected`), если
        внешний driver не подключён — тогда билет тихо не доставлен, как и раньше
        при отсутствии очереди (пуш без подписчика не копится).

        Ф7.3: для билета хвоста наблюдаемости все три записи здесь замьючены.
        Иначе отвалившийся сокет-подписчик (`no clients connected` на КАЖДУЮ запись)
        сам становится источником записей, которые пытаются ехать той же дорогой —
        второй вход в петлю Б-6, уже не через очередь, а через канал. Счётчик
        потери при этом живёт НЕ здесь: её считает ``_report_send_error(muted=True)``
        кадром выше, когда провалились все адресаты (Ф7.х.2 — инкремент на обоих
        кадрах завышал величину вдвое).
        """
        muted = ticket.get("queue_type") == QUEUE_OBSERVABILITY
        try:
            result = channel.send(ticket)
        except Exception as exc:  # noqa: BLE001 — граница канала не должна ронять доставку
            if muted:
                return False
            self._log_debug(lambda exc=exc: f"_deliver_by_targets: канал '{process}'.send бросил {exc!r}")
            return False
        if isinstance(result, dict) and result.get("status") == "error":
            if muted:
                return False
            self._log_debug(lambda: f"_deliver_by_targets: канал '{process}' не доставил: {result.get('reason')!r}")
            return False
        if not muted:
            self._log_debug(lambda: f"_deliver_by_targets: доставлено через канал '{process}' (мост push→канал, Ф1.1b)")
        return True

    # ================================================================
    # REQUEST-RESPONSE (P0.5) — синхронный round-trip поверх fire-and-forget
    # ================================================================

    @staticmethod
    def _extract_correlation_id(msg: Dict[str, Any]) -> Optional[str]:
        """Достать correlation-id из билета.

        Приоритет: top-level ``request_id`` (generic-путь), затем
        ``data.correlation_id`` (PM-обёртка ``process.command``). Симметрично
        используется и при отправке ответа (:meth:`reply_to_request`), и при
        резолве входящего ответа (:meth:`receive`).
        """
        rid = msg.get("request_id")
        if rid:
            return rid
        data = msg.get("data")
        if isinstance(data, dict):
            return data.get("correlation_id")
        return None

    #: Сколько ждать ПОЯВЛЕНИЯ приёмного цикла, если на этом роутере его ещё ни
    #: разу не было (см. ``_pump_seen``). Не таймаут ответа, а окно на гонку
    #: старта: вызвавший поток мог опередить создание ``message_processor`` на
    #: доли секунды — тогда ждать ответ законно. Если за окно приёмник так и не
    #: появился, разбирать ответ некому и ждать дальше нечего.
    #:
    #: 0.5 с: приёмный цикл процесса поднимается шагом 7 ``initialize()`` сразу
    #: за плагинами (``process_module.py``), запас к реальному разбегу — два
    #: порядка (тики цикла 10 мс). Цена ошибки в БОЛЬШУЮ сторону — простой на
    #: старте (ровно то, что чинится), в МЕНЬШУЮ — ложный отказ живому запросу,
    #: поэтому окно не 0.
    _NO_PUMP_GRACE_SEC = 0.5

    def _assert_not_receive_thread(self, what: str) -> None:
        """Исполнить контракт: блокирующее ожидание нельзя вести с приёмного потока.

        Единственный, кто мог бы разобрать ответ, — приёмный цикл; если он и есть
        вызывающий, ответ не разберёт никто, и ожидание гарантированно досидит до
        таймаута. Раньше это был абзац в докстринге :meth:`request` — теперь
        проверка. Отказ громкий (исключение с местом вызова), а не тихий таймаут.

        Args:
            what: имя операции для сообщения (``request``/``…``).

        Raises:
            RouterReentrantRequestError: если текущий поток сейчас внутри
                :meth:`receive` этого роутера.
        """
        if getattr(self._recv_local, "depth", 0) > 0:
            raise RouterReentrantRequestError(
                f"{self.manager_name}.{what}() вызван из приёмного потока "
                f"({threading.current_thread().name}), который сам крутит receive(): "
                "ответ разобрать некому, ожидание досидело бы до таймаута и всё это "
                "время системная почта процесса не разбиралась бы. Отправьте команду "
                "неблокирующим send_async()/request_async(callback=…) — ответ придёт "
                "штатным приёмным путём."
            )

    def request(
        self,
        message: Union["Message", Dict[str, Any]],
        timeout: float = 5.0,
        correlation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Синхронный request-response: отправить и дождаться ответа.

        Назначает ``correlation_id`` (если не задан), регистрирует pending-слот,
        отправляет через обычный транспорт (:meth:`send`) и блокирует поток до
        прихода ответа с тем же id (резолвится в :meth:`receive`) или таймаута.

        ВАЖНО (контракт, ПРОВЕРЯЕТСЯ): нельзя вызывать из того же потока, который
        крутит :meth:`receive`/``start_listening`` — ответ некому будет разобрать.
        Такой вызов теперь не досиживает до таймаута молча, а сразу бросает
        :class:`RouterReentrantRequestError` (см. :meth:`_assert_not_receive_thread`);
        сообщение при этом НЕ отправляется — иначе ответ на него приехал бы в
        пустой pending-слот и лёг «опоздавшей почтой» в системную очередь.
        Неблокирующая альтернатива для приёмного потока — :meth:`request_async`.

        Второй случай, когда ответа не будет никогда: приёмного цикла на этом
        роутере ещё не было вовсе (вызов из ``start()`` плагина, до шага 7
        ``ProcessModule.initialize()``). Здесь отказ мягче — сообщение УХОДИТ
        (fire-and-forget-деградация: команда доедет и исполнится, мы просто не
        узнаем результата), а ждать перестаём через ``_NO_PUMP_GRACE_SEC``.

        Returns:
            dict ответа (содержит ``success``/``result``, у PM-пути ещё
            вложенный ``data``). При таймауте — ``{"success": False,
            "error": "timeout", "correlation_id": cid}``; если ждать было заведомо
            некому, к нему добавляется ``"reason": "no_receive_pump"`` (поле
            ``error`` намеренно осталось ``timeout``: для вызывающего это
            по-прежнему «ответа нет», ломать разбор ошибки ради причины незачем).
            При ошибке отправки — ``{"success": False, "error": <reason>,
            "correlation_id": cid}``.

        Raises:
            RouterReentrantRequestError: вызов с приёмного потока.
        """
        self._assert_not_receive_thread("request")
        msg = self._to_dict(message)
        cid = correlation_id or self._extract_correlation_id(msg) or str(uuid.uuid4())
        msg["request_id"] = cid
        # Зеркалим id в data.correlation_id для приёмников, читающих вложенный id
        # (PM-обёртка process.command). setdefault — не затираем явный id.
        data = msg.get("data")
        if isinstance(data, dict):
            data.setdefault("correlation_id", cid)

        pending = _PendingRequest()
        with self._pending_lock:
            self._pending_requests[cid] = pending
        try:
            send_result = self.send(msg)
            if isinstance(send_result, dict) and send_result.get("status") == "error":
                return {
                    "success": False,
                    "error": send_result.get("reason", "send failed"),
                    "correlation_id": cid,
                }
            deadline = time.monotonic() + timeout
            if not self._pump_seen.is_set() and not self._pump_seen.wait(min(timeout, self._NO_PUMP_GRACE_SEC)):
                # Приёмного цикла нет — ответ разобрать некому. Ждать полный
                # таймаут значит просто задержать вызвавший поток на ровном месте.
                self._log_warning(
                    f"request('{msg.get('command')}'): приёмный цикл на роутере "
                    f"'{self.manager_name}' ещё не запускался — ответ разобрать некому. "
                    f"Сообщение отправлено, ожидание прервано через "
                    f"{min(timeout, self._NO_PUMP_GRACE_SEC)} с вместо {timeout} с."
                )
                return {
                    "success": False,
                    "error": "timeout",
                    "reason": "no_receive_pump",
                    "correlation_id": cid,
                }
            if not pending.event.wait(max(deadline - time.monotonic(), 0.0)):
                return {"success": False, "error": "timeout", "correlation_id": cid}
            return (
                pending.response
                if pending.response is not None
                else {
                    "success": False,
                    "error": "empty response",
                    "correlation_id": cid,
                }
            )
        finally:
            with self._pending_lock:
                self._pending_requests.pop(cid, None)

    def request_async(
        self,
        message: Union["Message", Dict[str, Any]],
        on_response: Callable[[Dict[str, Any]], None],
        timeout: float = 5.0,
        correlation_id: Optional[str] = None,
    ) -> str:
        """Неблокирующий request-response: отправить и получить ответ КОЛБЭКОМ.

        То же, что :meth:`request`, но никто не ждёт: pending-слот держит колбэк,
        и приёмный цикл, разобрав ответ, зовёт его сам — ПРЯМО НА ПРИЁМНОМ ПОТОКЕ,
        внутри :meth:`receive`. Отсюда два обязательства колбэка: он должен быть
        коротким (пока он работает, почта процесса не разбирается) и не имеет
        права звать блокирующий :meth:`request` (получит
        :class:`RouterReentrantRequestError`).

        Плата за неблокируемость — ответ приходит ПОЗЖЕ, чем вызывающий код
        вернул управление; всё, что случилось между отправкой и ответом, обязан
        учитывать сам вызывающий (пример — ``StateProxy._resync``, который
        помечает пути, изменённые за окно ожидания, и не даёт снимку их затереть).

        Колбэк вызывается РОВНО ОДИН РАЗ, в одном из трёх случаев:
          - пришёл ответ → конверт ответа (как у :meth:`request`);
          - истёк ``timeout`` → ``{"success": False, "error": "timeout", …}``
            (подметает :meth:`_expire_async_pending` на ближайшем ``receive()``);
          - отправка не удалась → ``{"success": False, "error": <reason>, …}``
            СИНХРОННО, ещё внутри этого вызова.
        Гарантию «ровно один раз» держит не соглашение, а арбитраж: и ответ, и
        подметание СНИМАЮТ слот из реестра под ``_pending_lock``, и зовёт колбэк
        только тот, кому слот достался.

        Returns:
            correlation_id запроса (для сопоставления с логами/трассой).
        """
        msg = self._to_dict(message)
        cid = correlation_id or self._extract_correlation_id(msg) or str(uuid.uuid4())
        msg["request_id"] = cid
        data = msg.get("data")
        if isinstance(data, dict):
            data.setdefault("correlation_id", cid)

        pending = _PendingRequest(callback=on_response, deadline=time.monotonic() + timeout)
        with self._pending_lock:
            self._pending_requests[cid] = pending
            self._async_pending_count += 1

        send_result = self.send(msg)
        if isinstance(send_result, dict) and send_result.get("status") == "error":
            failure = {
                "success": False,
                "error": send_result.get("reason", "send failed"),
                "correlation_id": cid,
            }
            if self._take_pending(cid) is not None:
                self._invoke_pending_callback(on_response, failure, cid)
            return cid
        return cid

    def _take_pending(self, correlation_id: str) -> Optional[_PendingRequest]:
        """Снять pending-слот из реестра под локом — арбитр «кто завершает запрос».

        Возвращает слот тому, кто снял его первым (ответ ИЛИ подметание таймаутов),
        и None всем остальным. Именно этим держится «колбэк ровно один раз».
        """
        with self._pending_lock:
            pending = self._pending_requests.pop(correlation_id, None)
            if pending is not None and pending.callback is not None:
                self._async_pending_count -= 1
        return pending

    def _invoke_pending_callback(
        self,
        callback: Callable[[Dict[str, Any]], None],
        response: Dict[str, Any],
        correlation_id: str,
    ) -> None:
        """Позвать колбэк асинхронного запроса, не давая ему уронить приёмный цикл."""
        try:
            callback(response)
        except Exception as exc:  # noqa: BLE001 — приёмный цикл не имеет права падать
            self._log_error(f"request_async callback error (cid={correlation_id}): {exc}")

    def _expire_async_pending(self) -> None:
        """Подмести асинхронные слоты, чей ответ не пришёл к дедлайну.

        Зовётся из :meth:`receive` и только когда асинхронные слоты вообще есть
        (``_async_pending_count``). Без этого запрос, ответ на который не придёт
        НИКОГДА (адресат умер, ответ вытеснен из очереди), оставил бы слот в
        реестре навсегда, а вызывающего — в состоянии «ресинхронизация всё ещё
        идёт», где он не начнёт следующую. Просроченному колбэку отдаётся тот же
        конверт таймаута, что вернул бы :meth:`request`.
        """
        now = time.monotonic()
        with self._pending_lock:
            expired = [
                cid
                for cid, pending in self._pending_requests.items()
                if pending.callback is not None and pending.deadline is not None and pending.deadline <= now
            ]
        for cid in expired:
            pending = self._take_pending(cid)
            if pending is None or pending.callback is None:
                continue  # ответ успел прийти между сбором списка и снятием — не наш случай
            self._invoke_pending_callback(
                pending.callback,
                {"success": False, "error": "timeout", "correlation_id": cid},
                cid,
            )

    def _resolve_pending(self, correlation_id: str, response: Dict[str, Any]) -> bool:
        """Доставить ответ ожидающему request()/request_async() по correlation_id.

        Синхронный слот взводится событием (снимет его сам инициатор в ``finally``),
        асинхронный — СНИМАЕТСЯ здесь (:meth:`_take_pending`) и его колбэк
        вызывается прямо на приёмном потоке.

        Returns True, если pending-слот найден и обработан; False — если такого
        запроса нет (чужой/просроченный ответ, билет идёт обычным путём).
        """
        with self._pending_lock:
            pending = self._pending_requests.get(correlation_id)
        if pending is None:
            return False
        if pending.callback is None:
            pending.response = response
            pending.event.set()
            return True
        # Асинхронный слот: снимаем его первыми — тогда параллельное подметание
        # таймаутов уже ничего не найдёт и колбэк не сработает дважды.
        taken = self._take_pending(correlation_id)
        if taken is None or taken.callback is None:
            return True  # успело подмести по таймауту: билет всё равно наш, дальше не диспатчим
        self._invoke_pending_callback(taken.callback, response, correlation_id)
        return True

    def reply_to_request(
        self,
        request_msg: Dict[str, Any],
        result: Any,
        success: bool = True,
        response_command: str = "command.response",
    ) -> Optional[Dict[str, Any]]:
        """Отправить ответ на request-билет, ЕСЛИ он его требует.

        No-op (возврат None), когда в ``request_msg`` нет correlation-id —
        сохраняет fire-and-forget совместимость для команд без ответа (весь
        нынешний GUI-трафик). Адресат: ``data.reply_to`` / ``reply_to`` /
        ``sender`` входящего билета. Ответ едет control-plane (system-очередь
        приёмника, ``queue_type="system"``), где крутится его message_processor.

        Исключение — ответ самому себе (адресат == ``process.name or router_id``) при
        ещё ждущем pending: он разрешается сразу, мимо очереди и middleware, возврат
        ``{"status": "success", "resolved_locally": True}`` (ADR-RTR-013).
        """
        cid = self._extract_correlation_id(request_msg)
        if not cid:
            return None
        data = request_msg.get("data")
        reply_target = data.get("reply_to") if isinstance(data, dict) else None
        reply_target = reply_target or request_msg.get("reply_to") or request_msg.get("sender")
        if not reply_target:
            self._log_debug("reply_to_request: нет адресата (sender/reply_to) — ответ не отправлен")
            return None

        sender_name = getattr(self.process, "name", None) or self.router_id
        response = {
            "type": "response",
            "command": response_command,
            "sender": sender_name,
            "targets": [reply_target],
            "queue_type": "system",
            "request_id": cid,
            "success": success,
            "result": result,
        }
        # Ответ самому себе (ADR-RTR-013): pending разрешается здесь, на потоке обработчика,
        # а не через собственную system-очередь. Иначе обработчик, гасящий процесс
        # (system.shutdown), терял ответ: раннер успевал остановить message_processor
        # раньше, чем receive() разбирал очередь. Pending уже снят (опоздавший ответ)
        # или адресат чужой — прежний send().
        if reply_target == sender_name and self._resolve_pending(cid, response):
            return {"status": "success", "resolved_locally": True}
        return self.send(response)

    def _dispatch_command(self, processed: Dict[str, Any]) -> None:
        """P4.4 (B2): исполнить входящую команду (`type=="command"`).

        CommandManager — единственный владелец командных ключей. Резолв по
        `command` ровно один (в CM). Транспортный авто-reply по `request_id`:
        после исполнения вызывается ``reply_to_request`` (no-op, если билет не
        несёт correlation-id — fire-and-forget паритет). Команды, отвечающие
        САМИ (например ``process.command`` строит свой ``process.command.response``),
        помечаются metadata ``manages_own_reply=True`` — для них авто-reply
        пропускается (иначе двойной ответ).

        Неизвестную команду CommandManager.handle_command возвращает как
        ``{"status": "error", ...}`` → инициатор получает error-reply (fail-loud,
        не silent drop). Fallback в ``event_dispatcher`` остаётся ТОЛЬКО для
        роутера без CommandManager (bare-процесс/тест) — там команды доставляются
        прямыми register_message_handler.
        """
        cm = getattr(self.process, "command_manager", None) if self.process else None
        cmd_name = processed.get("command")

        if cm is None:
            # Роутер без CommandManager (bare/тест): команды доставляются прямыми
            # register_message_handler в event_dispatcher по ключу.
            if cmd_name:
                try:
                    self.event_dispatcher.dispatch(processed, key_field="command")
                except Exception as exc:
                    self._log_warning(f"command dispatch '{cmd_name}': {exc}")
            return

        # CommandManager — владелец команд: исполняет (или возвращает error для
        # неизвестной команды). info нужен только для решения про авто-reply.
        info = cm.get_command_info(cmd_name) if cmd_name else None
        # ADR-RTR-015 (Task 1.9a): reply передаётся ТОЛЬКО команде с исполнителем
        # (metadata.executor) — подделки CM и BaseCommandManager зовутся по-старому.
        # Запасного пути через except TypeError нет: TypeError изнутри обработчика исполнил бы его дважды.
        deferred = bool(info and (info.get("metadata") or {}).get("executor"))
        try:
            if deferred:

                def reply(r: Any) -> None:
                    try:
                        self.reply_to_request(processed, r, success=_result_is_success(r))
                    except Exception as exc:
                        self._log_warning(f"reply_to_request '{cmd_name}': {exc}")

                result = cm.handle_command(processed, reply=reply)
            else:
                result = cm.handle_command(processed)
        except Exception as exc:
            self._log_warning(f"command '{cmd_name}' handler error: {exc}")
            result = {"status": "error", "reason": str(exc)}

        if deferred:
            from ...command_module import DEFERRED

            if result is DEFERRED:
                return  # ответ уйдёт через reply ровно один раз — авто-ответа нет

        if not (info and (info.get("metadata") or {}).get("manages_own_reply")):
            try:
                # success ВЫВОДИТСЯ из результата, а не берётся по умолчанию True.
                # Иначе конверт рапортует успех на провалившейся команде — включая
                # «No handler for key ...», — и всякий, кто проверяет success (а это
                # и проба готовности харнесса, и driver), видит зелёное на команде,
                # которой нет. Докстринг выше обещает fail-loud; здесь он обеспечен.
                self.reply_to_request(processed, result, success=_result_is_success(result))
            except Exception as exc:
                self._log_warning(f"reply_to_request '{cmd_name}': {exc}")

    def _route_by_kind(self, processed: Dict[str, Any]) -> None:
        """Kind-router (регулировщик по виду `type`): направить входящее
        сообщение нужному получателю.

        - ``type=="command"`` → CommandManager (через :meth:`_dispatch_command`):
          единственный владелец команд, резолв по `command`, авто-reply по request_id.
        - прочие виды (``event``/``system``/``data``…) → ``event_dispatcher`` по
          ключу `command|type` (обработчики событий `state.changed` и heartbeat
          зарегистрированы там по ключу).

        Вызывается из :meth:`receive` ПОСЛЕ `_route_to_worker` (P2.2) и резолва
        pending-ответа — порядок инвариантен.
        """
        if processed.get("type") == "command":
            self._dispatch_command(processed)
            return

        dispatch_key = processed.get("command") or processed.get("type", "")
        if dispatch_key:
            try:
                self.event_dispatcher.dispatch(
                    processed,
                    key_field="command" if processed.get("command") else "type",
                )
            except Exception as exc:
                self._log_warning(f"event_dispatcher error for '{dispatch_key}': {exc}")

    # ================================================================
    # RECEIVE
    # ================================================================

    @property
    def last_receive_had_input(self) -> bool:
        """Были ли пакеты во внешнем receive текущего потока, включая ответы request."""
        return getattr(self._recv_local, "had_input", False)

    def wait_for_input(self, timeout: float, *, channel_types: list[str]) -> bool | None:
        """Дождаться данных без чтения. None означает, что требуется обычный опрос."""
        selected = self._selected_channels(True, channel_types)
        if not selected:
            return None
        with self._stash_lock:
            if any(self._inbound_stash.get(name) for name, _ in selected):
                return True
        readers = [channel.input_connection if isinstance(channel, QueueChannel) else None for _, channel in selected]
        if any(reader is None for reader in readers):
            return None
        try:
            return bool(wait(list(dict.fromkeys(readers)), timeout=timeout))
        except (OSError, ValueError):
            # Канал мог закрыться между снимком реестра и ожиданием.
            return None

    def receive(
        self,
        timeout: float = 0.0,
        return_messages: bool = True,
        input_channels_only: bool = True,
        channel_types: Optional[List[str]] = None,
    ) -> List[Union["Message", Dict[str, Any]]]:
        """Sync опрос каналов + receive middleware + event_dispatcher.
        input_channels_only=True: опрашивать только каналы процесса (process.name_*).
        channel_types: если задан (например ['system'] или ['data']), опрашивать только
        каналы с соответствующим суффиксом (process_system, process_data).
        Это устраняет гонку между system_thread и worker: system_thread опрашивает
        только system, worker — только data.
        """
        # Исполняемый контракт request() (2026-08-23): приёмный цикл обязан быть
        # виден роутеру. depth — вход В receive() для ТЕКУЩЕГО потока (счётчик, а
        # не флаг: вложенный вызов не имеет права снять отметку, поставленную
        # внешним). _pump_seen взводится один раз и не гаснет — «приёмник тут
        # есть», без него request() ждать нечего.
        local = self._recv_local
        depth = getattr(local, "depth", 0)
        # Фильтр каналов ЭТОГО receive — для pump_inbound(): обработчик внутри receive
        # вычерпывает ровно те каналы, которые этот поток и читает (иначе pump украл бы
        # сообщения у соседнего приёмника, например воркера на data). Вложенный receive
        # возвращает внешний фильтр в finally вместе с depth.
        prev_filter = getattr(local, "filter", None)
        local.filter = (input_channels_only, channel_types)
        local.depth = depth + 1
        if depth == 0:
            if not self._pump_seen.is_set():
                self._pump_seen.set()
            # Просроченные асинхронные запросы (request_async): подметаются на
            # приёмном такте и только когда такие запросы есть — иначе ноль работы.
            if self._async_pending_count:
                self._expire_async_pending()
        try:
            from ...message_module import Message

            raw = self._poll_all_channels(
                timeout,
                input_channels_only=input_channels_only,
                channel_types=channel_types,
            )
            if depth == 0:
                # Вложенный receive и опрос data другим потоком не меняют этот признак.
                local.had_input = bool(raw)
            result = []

            for msg_dict in raw:
                try:
                    processed = self._recv_mw.apply(msg_dict)
                    if processed is None:
                        self._inc_stat("middleware_dropped")
                        continue

                    processed.setdefault("_receive_info", {}).update(
                        {
                            "router_id": self.router_id,
                            "receive_time": time.time(),
                        }
                    )

                    # P0.5 (request-response): входящий билет с correlation_id,
                    # совпадающим с нашим pending-запросом → это ОТВЕТ на наш
                    # request(). Резолвим pending и потребляем билет (дальше не
                    # диспетчеризуем). Guard на пустой реестр = ноль оверхеда,
                    # когда request() не используется. Чужие запросы с
                    # correlation_id безопасны: их id нет в нашем реестре.
                    #
                    # ВАЖНО (self-resolve guard): резолвим ТОЛЬКО билеты type="response".
                    # Без этого самоадресованный запрос (targets=[host], когда адаптер
                    # и приёмник в одном процессе — driver→ProcessManager) ловился бы
                    # собственным pending как «ответ» и НЕ доходил до handler'а
                    # (process.command → system.shutdown/process.stop молча эхо-резолвились).
                    # Все билдеры ответов (reply_to_request/адаптер/_handle_process_command)
                    # ставят type="response", запросы — type="command"/"data".
                    if self._pending_requests and processed.get("type") == "response":
                        cid = self._extract_correlation_id(processed)
                        if cid and self._resolve_pending(cid, processed):
                            self._inc_stat("received")
                            continue

                    # P2.2 (Гибрид, control-plane): билет с адресом до воркера
                    # (proc.worker[.…]) и НЕ data-кадр → доставляем worker-handler'у
                    # (модель «почта»). Кадры остаются на data-пути (трубы).
                    if self._route_to_worker(processed):
                        result.append(Message.from_dict(processed) if return_messages else processed)
                        self._inc_stat("received")
                        continue

                    # P4.4 (B2): kind-router — регулировщик по виду `type`.
                    self._route_by_kind(processed)

                    result.append(Message.from_dict(processed) if return_messages else processed)
                    self._inc_stat("received")

                except Exception as e:
                    self._inc_stat("errors")
                    self._log_error(f"receive error: {e}")

            return result
        finally:
            local.depth = depth
            local.filter = prev_filter

    def _route_to_worker(self, processed: Dict[str, Any]) -> bool:
        """P2.2 (Гибрид, control-plane): доставить билет worker-handler'у по адресу.

        Возвращает True, если билет адресован воркеру (`_address[1]`), это НЕ
        data-кадр, и обработчик воркера зарегистрирован — тогда вызывает его и
        билет считается доставленным (process-level dispatch пропускается).

        Возвращает False (билет идёт обычным путём — «дефолт на процесс»), когда:
          - нет ни одного worker-handler (быстрый выход, ноль накладных на горячем пути);
          - в билете нет адреса до воркера (`_address` отсутствует или длиной < 2);
          - билет — data-кадр (Гибрид: кадры едут трубами, не уводим в «почту»);
          - для воркера нет обработчика (лог + fallback на process-dispatch, не падение).

        Исключение в самом обработчике логируется и билет НЕ помечается
        consumed (return False) — иначе control-plane команды (process.stop,
        worker.pause) терялись бы при сбое handler'а. Fallback на
        process-dispatch даёт обработку по умолчанию или явный «нет хендлера»
        вместо тихой потери (§11.20 comm-system).
        """
        if not self._worker_handlers:
            return False
        address = processed.get("_address")
        if not address or len(address) < 2:
            return False
        if processed.get("type") == "data":
            # Гибрид: кадры остаются на data-пути (трубы), не уводим в worker-handler.
            return False
        worker = address[1]
        handler = self._worker_handlers.get(worker)
        if handler is None:
            self._log_debug(
                lambda: f"receive: нет worker-handler для '{worker}' (адрес {address}) — fallback на process-dispatch"
            )
            return False
        try:
            handler(processed)
        except Exception as exc:
            # НЕ помечаем consumed при провале — fallback на process-dispatch,
            # чтобы не потерять control-plane команду (§11.20 comm-system).
            self._log_error(f"worker-handler '{worker}' error: {exc} — fallback на process-dispatch")
            return False
        return True

    def _selected_channels(
        self,
        input_channels_only: bool = True,
        channel_types: Optional[List[str]] = None,
    ) -> List[tuple]:
        """Каналы, которые видит receive() с данным фильтром: пары ``(имя, канал)``.

        input_channels_only: только process.name_* (входные очереди).
        channel_types: если задан, только каналы с суффиксом _system, _data и т.д.
        Канал без ``poll`` не входит. Один выбор на ``_poll_all_channels`` и ``pump_inbound``.
        """
        snapshot = self._channel_registry.snapshot()
        process_name = getattr(self.process, "name", None) if self.process else None
        prefix = f"{process_name}_" if (input_channels_only and process_name) else None

        selected: List[tuple] = []
        for ch_name, ch in snapshot.items():
            if prefix and not ch_name.startswith(prefix):
                continue
            if channel_types:
                suffix = (
                    ch_name[len(prefix) :]
                    if prefix and len(ch_name) > len(prefix)
                    else ch_name.split("_")[-1]
                    if "_" in ch_name
                    else ch_name
                )
                if suffix not in channel_types:
                    continue
            if not hasattr(ch, "poll"):
                continue
            selected.append((ch_name, ch))
        return selected

    def _poll_all_channels(
        self,
        timeout: float = 0.0,
        input_channels_only: bool = True,
        channel_types: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Опросить каналы.
        input_channels_only: только process.name_* (входные очереди).
        channel_types: если задан, только каналы с суффиксом _system, _data и т.д.

        Канал с непустым буфером ``pump_inbound`` отдаёт буфер (не больше потолка) и в этом
        такте не опрашивается: содержимое pipe новее буфера, порядок FIFO важнее.
        """
        messages: List[Dict[str, Any]] = []

        for ch_name, ch in self._selected_channels(input_channels_only, channel_types):
            if self._inbound_stash:
                stashed = self._take_stashed(ch_name)
                if stashed:
                    messages.extend(stashed)
                    continue
            try:
                for msg in ch.poll(timeout):
                    if isinstance(msg, dict):
                        msg["_source_channel"] = ch_name
                    messages.append(msg)
            except Exception as e:
                self._log_error(f"poll error on '{ch_name}': {e}")
        return messages

    def _take_stashed(self, ch_name: str) -> List[Dict[str, Any]]:
        """Забрать из буфера канала не больше потолка (FIFO); пусто — ``[]``."""
        with self._stash_lock:
            stash = self._inbound_stash.get(ch_name)
            if not stash:
                return []
            count = min(len(stash), POLL_DRAIN_CEILING)
            taken = [stash.popleft() for _ in range(count)]
            if not stash:
                del self._inbound_stash[ch_name]
            return taken

    def pump_inbound(self) -> int:
        """Перенести сообщения из pipe каналов текущего receive() в буфер роутера (ADR-RTR-014).

        FROZEN (принцип 3, ADR-PMM-039): штатные стопы идут вне ``receive`` — вызов даёт 0; не удалять.

        Зовётся из обработчика, исполняемого ВНУТРИ ``receive()`` и долго ждущего (стоп
        ребёнка): пока поток ждёт, ребёнок на выходе ждёт, пока хвост его очереди кто-то
        прочитает (L-9). Только переносит — разбор, middleware и диспетчеризация остаются
        следующему ``receive()`` после возврата обработчика, поэтому внутри ожидания не
        исполняется ни одна команда.

        pre: поток внутри ``receive()`` (``depth > 0``); иначе возвращает 0 и ничего не
             читает — иначе гонка с настоящим приёмником канала.
        post: FIFO внутри канала сохранён; канал, чей буфер уже >= ``POLL_DRAIN_CEILING``,
              пропускается (один WARNING за эпизод, без содержимого), поэтому в буфере не
              больше ``2 * POLL_DRAIN_CEILING - 1`` на канал. Не бросает: сбой — в лог.

        Returns:
            Число перенесённых сообщений.
        """
        local = self._recv_local
        if getattr(local, "depth", 0) <= 0:
            return 0
        pump_filter = getattr(local, "filter", None)
        if pump_filter is None:
            return 0
        moved = 0
        try:
            for ch_name, ch in self._selected_channels(*pump_filter):
                try:
                    with self._stash_lock:
                        stash = self._inbound_stash.get(ch_name)
                        stashed = len(stash) if stash else 0
                    if stashed >= POLL_DRAIN_CEILING:
                        self._warn_stash_full(ch_name, stashed)
                        continue
                    self._stash_full_warned.discard(ch_name)
                    batch = list(ch.poll(0.0))
                    if not batch:
                        continue
                    for msg in batch:
                        if isinstance(msg, dict):
                            msg["_source_channel"] = ch_name
                    with self._stash_lock:
                        self._inbound_stash.setdefault(ch_name, deque()).extend(batch)
                    moved += len(batch)
                except Exception as e:
                    self._log_error(f"pump_inbound error on '{ch_name}': {e}")
        except Exception as e:
            self._log_error(f"pump_inbound error: {e}")
        return moved

    def _warn_stash_full(self, ch_name: str, stashed: int) -> None:
        """Один WARNING за эпизод: буфер канала полон, вычерпывание приостановлено."""
        if ch_name in self._stash_full_warned:
            return
        self._stash_full_warned.add(ch_name)
        self._log_warning(f"канал {ch_name}: буфер полон ({stashed}), вычерпывание приостановлено")

    # ================================================================
    # ASYNC RECEIVE
    # ================================================================

    def start_listening(self, poll_interval: float = 0.01) -> bool:
        return self._receiver.start(self.receive, poll_interval)

    def stop_listening(self, timeout: float = 5.0) -> bool:
        return self._receiver.stop(timeout)

    def add_message_callback(self, callback: Callable) -> None:
        self._receiver.add_callback(callback)

    def remove_message_callback(self, callback: Callable) -> None:
        self._receiver.remove_callback(callback)

    # ================================================================
    # CHANNEL REGISTRATION (override CRM — no auto-dispatcher registration)
    # ================================================================

    def register_channel(self, channel: IMessageChannel) -> bool:
        """Зарегистрировать IMessageChannel.

        Override CRM's register_channel() чтобы:
          1. Проверить тип (IMessageChannel, не просто IChannel)
          2. Inject log-callbacks (_attach_logger)
          3. НЕ auto-регистрировать в channel_dispatcher — RouterManager
             управляет routing через register_route() явно.
        """
        if not isinstance(channel, IMessageChannel):
            self._log_warning(
                f"[RouterManager] register_channel: expected IMessageChannel, got {type(channel).__name__}"
            )
            return False
        if hasattr(channel, "_attach_logger"):
            channel._attach_logger(self._log_warning, self._log_error)
        return self._channel_registry.register(channel)

    # ================================================================
    # CHANNEL ROUTING (channel_dispatcher API)
    # ================================================================

    def register_route(
        self,
        key: str,
        channel_name: Optional[str],
        strategy: DispatchStrategy = DispatchStrategy.EXACT_MATCH,
        efficiency: int = 0,
        tags: Optional[List[str]] = None,
    ) -> bool:
        """Привязать routing-ключ к каналу через channel_dispatcher.

        Использует name-returning handler pattern: dispatcher возвращает имя канала,
        RouterManager затем резолвит канал по имени в _resolve_channels().

        Это отличается от CRM's register_route() где handler пишет напрямую.
        """
        return self.channel_dispatcher.register_handler(
            key=key,
            handler=self._make_channel_handler(channel_name),
            expects_full_message=True,
            efficiency=efficiency,
            tags=tags or [],
            strategy=strategy,
        )

    def register_broadcast_route(
        self,
        key: str,
        channel_names: List[str],
        tags: Optional[List[str]] = None,
    ) -> bool:
        """Привязать ключ к группе каналов (fan-out / broadcast)."""
        names = list(channel_names)
        return self.channel_dispatcher.register_handler(
            key=key,
            handler=lambda msg: names,
            expects_full_message=True,
            tags=tags or [],
        )

    def register_channel_scenario(
        self,
        scenario_name: str,
        channel_names: List[str],
        description: str = "",
    ) -> bool:
        self.channel_dispatcher.create_scenario(scenario_name, description)
        for i, ch_name in enumerate(channel_names):
            _ch = ch_name
            self.channel_dispatcher.add_handler_to_scenario(
                scenario_name=scenario_name,
                handler_key=f"stage_{i}_{ch_name}",
                handler=lambda msg, captured=_ch: captured,
                stage=i,
            )
        return True

    # ================================================================
    # MESSAGE HANDLERS (event_dispatcher API)
    # ================================================================

    def register_message_handler(
        self,
        key: str,
        handler: Callable,
        expects_full_message: bool = True,
        metadata: Optional[Dict[str, Any]] = None,
        efficiency: int = 0,
        tags: Optional[List[str]] = None,
        strategy: DispatchStrategy = DispatchStrategy.EXACT_MATCH,
    ) -> bool:
        return self.event_dispatcher.register_handler(
            key=key,
            handler=handler,
            expects_full_message=expects_full_message,
            metadata=metadata or {},
            efficiency=efficiency,
            tags=tags or [],
            strategy=strategy,
        )

    def register_worker_handler(self, worker_name: str, handler: Callable) -> bool:
        """P2.2 (Гибрид, control-plane): зарегистрировать обработчик воркера.

        На приёме билет с адресом до воркера (`targets=["proc.worker"]` →
        `_address=["proc","worker"]`), не являющийся data-кадром, попадёт в
        `handler(message_dict)` (модель «почта»). Это транспортный дом для
        команд/конфига конкретному плагину-в-воркере; кадры (data-plane) сюда
        НЕ заходят — они едут топологией in-process очередей (assigned_worker).

        Идемпотентно: повторная регистрация заменяет обработчик. Новых
        IPC-очередей не создаёт — это in-process реестр.
        """
        if not worker_name or handler is None:
            return False
        self._worker_handlers[worker_name] = handler
        return True

    def unregister_worker_handler(self, worker_name: str) -> bool:
        """Снять обработчик воркера (см. :meth:`register_worker_handler`)."""
        return self._worker_handlers.pop(worker_name, None) is not None

    def register_message_scenario(self, scenario_name: str, description: str = "") -> bool:
        return self.event_dispatcher.create_scenario(scenario_name, description)

    def add_handler_to_message_scenario(
        self,
        scenario_name: str,
        handler_key: str,
        handler: Callable,
        stage: int = 0,
    ) -> bool:
        return self.event_dispatcher.add_handler_to_scenario(
            scenario_name=scenario_name,
            handler_key=handler_key,
            handler=handler,
            stage=stage,
        )

    # ================================================================
    # MIDDLEWARE
    # ================================================================

    def add_send_middleware(self, fn: Callable[[Dict], Optional[Dict]]) -> None:
        self._send_mw.add(fn)

    def add_receive_middleware(self, fn: Callable[[Dict], Optional[Dict]]) -> None:
        self._recv_mw.add(fn)

    def remove_send_middleware(self, fn: Callable[[Dict], Optional[Dict]]) -> None:
        """Удалить send middleware по identity."""
        self._send_mw.remove(fn)

    def remove_receive_middleware(self, fn: Callable[[Dict], Optional[Dict]]) -> None:
        """Удалить receive middleware по identity."""
        self._recv_mw.remove(fn)

    def clear_middleware(self) -> None:
        self._send_mw.clear()
        self._recv_mw.clear()

    # ================================================================
    # STATISTICS & MONITORING
    # ================================================================

    def get_shm_stats(self) -> Dict[str, int]:
        """УЗКИЙ снимок счётчиков кадрового транспорта и потерь в очередях.

        Двадцать два числа (тринадцать прежних + ``queue_retired`` и ``queue_buffered_dropped_at_retire``,
        C-36, + байты SHM записи/копии/view и сбои восстановления, 4.5c,
        + ``door_drops``, 4.7d-3, + ``deferred_closes`` и ``errors_delivery_failed``, 5.6; при
        ``overflow: every`` двадцать третье — ``not_inspected_door``),
        что телеметрия публикует в ``processes.<name>.state.shm``,
        но БЕЗ цены :meth:`get_stats`: не собираются ``channel_routes`` /
        ``message_handler_list`` / ``channels`` (обходы реестров каналов, хендлеров и
        dispatcher'ов), не читаются полные ``_stats``.

        **Зачем узкий путь — цена измерена, а не предположена.** Опрос уровней
        (``introspect.telemetry``, ADR-PM-035) и push-тик heartbeat'а звали ради этих
        тринадцати int'ов полный ``get_stats()``. A/B на живом стенде (15 вызовов,
        медианы): ``introspect.telemetry`` с полным ``get_stats`` — 56.25 мс против
        11.05 мс у процесса без опроса, при поле транспорта 11 мс и
        ``introspect.router_stats`` 64.13 мс. То есть весь прирост опроса — цена
        ``get_stats()``. Шторм опросов 21.7/с просаживал боевой fps camera_0 с 21.31
        до 19.73 Гц (−7.4 %). Задача 3.3 подключает опрос на восемь процессов.

        **Единственная точка вычисления этих тринадцати.** :meth:`get_stats` splice'ит
        результат к себе (``**self.get_shm_stats()``), поэтому «узкий» и «полный» пути
        не могут разойтись: добавленный сюда счётчик появляется в обоих сразу.
        Эквивалентность сторожит ``tests/test_shm_stats_narrow.py``.

        Returns:
            dict ``{ключ_источника: int}`` — имена те же, что у соответствующих ключей
            :meth:`get_stats` (``frame_*`` / ``queue_*`` / ``observability_*``).
        """
        mws = self._frame_middlewares

        def _mw(attr: str) -> int:
            return sum(int(getattr(mw, attr, 0) or 0) for mw in mws)

        qr = self.queue_registry

        def _q(attr: str) -> int:
            return int(getattr(qr, attr, 0) or 0)

        # Единственное место, где нужен замок: остальное — безлоковые счётчики
        # middleware и дешёвые property реестра очередей.
        with self._stats_lock:
            delivery_failed = int(self._stats.get("observability_delivery_failed", 0) or 0)
            errors_delivery_failed = int(self._stats.get("errors_delivery_failed", 0) or 0)

        stats = {
            "frame_pickle_fallbacks": _mw("frame_pickle_fallbacks"),
            "frame_torn_reads": _mw("frame_torn_reads"),
            "frame_boundary_crossings": _mw("frame_boundary_crossings"),
            "frame_stale_drops": _mw("frame_stale_drops"),
            "frame_loan_exhausted": _mw("frame_loan_exhausted"),
            "frame_slots_released": _mw("frame_slots_released"),
            "frame_slots_reclaimed": _mw("frame_slots_reclaimed"),
            "frame_handle_cache_size": _mw("frame_handle_cache_size"),
            # 4.5c: объём кадрового транспорта и ссылки, не восстановленные из-за сбоя/битой ссылки.
            "shm_bytes_written": _mw("bytes_written"),
            "shm_bytes_read": _mw("bytes_read"),
            "shm_bytes_mapped": _mw("bytes_mapped"),
            "frame_restore_failures": _mw("frame_restore_failures"),
            "queue_data_evicted": _q("data_evicted"),
            # C-36: брошенные очереди, отпущенные после рестарта получателя, и выброшенное из их буферов.
            "queue_retired": _q("queues_retired"),
            "queue_buffered_dropped_at_retire": _q("buffered_dropped_at_retire"),
            "queue_system_evict_blocked": _q("system_evict_blocked"),
            "queue_observability_evicted": _q("observability_evicted"),
            "queue_observability_send_failed": _q("observability_send_failed"),
            "observability_delivery_failed": delivery_failed,
            # 4.7d-3: дропы двери отправки — всегда; рождённые ею маркеры — только у узла с политикой every.
            "door_drops": _mw("door_drops"),
            # Task 5.6: отложенные закрытия handle'ов reader'а (живой view, 4.7b2) и проваленные
            # доставки найденному адресату — оба нужны стенд-гейту фазы 5 в дереве телеметрии,
            # а не только в полном get_stats(). Тот же ключ, что у get_stats() (splice ниже).
            "deferred_closes": _mw("deferred_closes"),
            "errors_delivery_failed": errors_delivery_failed,
        }
        if any(getattr(mw, "overflow", "latest") == "every" for mw in mws):
            stats["not_inspected_door"] = _mw("not_inspected_door")
        return stats

    def get_ring_info(self) -> List[Dict[str, Any]]:
        """4.5c: описание SHM-колец всех кадровых middleware роутера — конкатенация ``ring_info()``
        (`` {key, name, depth}`` на кольцо); middleware без ``ring_info`` пропускаются."""
        rings: List[Dict[str, Any]] = []
        for mw in list(self._frame_middlewares):
            info = getattr(mw, "ring_info", None)
            if callable(info):
                rings.extend(info())
        return rings

    def get_stats(self) -> Dict[str, Any]:
        """Полная статистика: счётчики, каналы, dispatcher'ы, потоки."""
        base = super().get_stats() if hasattr(super(), "get_stats") else {}
        ch_h = self.channel_dispatcher.get_all_handlers()
        msg_h = self.event_dispatcher.get_all_handlers()
        with self._stats_lock:
            stats_snap = dict(self._stats)

        router_stats: Dict[str, Any] = {
            "router_id": self.router_id,
            "is_initialized": self.is_initialized,
            "sender_alive": self._sender.is_alive,
            "listener_alive": self._receiver.is_alive,
            "send_queue_size": self._sender.qsize,
            "channels_count": len(self._channel_registry),
            "callbacks_count": self._receiver.callback_count,
            "send_middleware_count": len(self._send_mw),
            "recv_middleware_count": len(self._recv_mw),
            "channel_handlers": len(ch_h),
            "message_handlers": len(msg_h),
            "channel_routes": ch_h,
            "message_handler_list": msg_h,
            "queued_async": self._sender.queued,
            "dropped": self._sender.dropped,
            "processed": self._receiver.processed,
            **stats_snap,
            "errors": stats_snap["errors"] + self._receiver.errors,
            "channels": self._channel_registry.get_info(),
            # Тринадцать счётчиков кадрового транспорта и потерь в очередях считает
            # УЗКИЙ get_shm_stats() — единственная точка их вычисления (телеметрия
            # зовёт его напрямую, минуя цену этого метода; ADR-PM-035). Splice здесь
            # держит оба пути в согласии по построению. Раньше эти суммы стояли
            # инлайном и были бы вторым вычислением тех же величин.
            **self.get_shm_stats(),
            # LIVE-2: займов освобождено при вытеснении кадра из полной очереди до прочтения
            # (release-on-evict). Рост = устойчивая перегрузка приёмника (кадры вытесняются);
            # без этого пути займы утекли бы → перманентная смерть кольца. «Потеря видна».
            "frame_loans_released_on_evict": sum(
                getattr(mw, "frame_loans_released_on_evict", 0) for mw in self._frame_middlewares
            ),
            # F6: число frame-middleware с активным loan-протоколом (SHM-кольца). Публичный
            # агрегат для introspect.memory pool-секции — чтобы не читать приватный
            # _frame_middlewares второй точкой агрегации.
            "frame_loan_pools": sum(1 for mw in self._frame_middlewares if getattr(mw, "loan_protocol_enabled", False)),
            # frame_handle_cache_size / queue_data_evicted / queue_system_evict_blocked /
            # queue_observability_evicted / queue_observability_send_failed —
            # выше, в splice `**self.get_shm_stats()`. Разбор их семантики (потери кадров,
            # потери ХВОСТА наблюдаемости отдельными ключами от data-дропа, health-сигнал
            # утечки handle) переехал в докстринг того метода вместе с вычислением.
            # Ф4 Task 4.3 (plans/truth-holes-closure.md): БЕЗВОЗВРАТНЫЕ потери never-drop
            # груза. Счётчик существовал, но уходил только в stdlib-логгер — самая тяжёлая
            # потеря системы была недоступна интроспекции. Тот же дешёвый property-surface,
            # что у соседей выше.
            "queue_never_drop_loss_total": int(getattr(self.queue_registry, "never_drop_loss_total", 0) or 0),
            # Ф4 Task 4.3: «кто душит очередь X» — put'ы/потери ПО ОТПРАВИТЕЛЮ, счётчики
            # СТОРОНЫ-ОТПРАВИТЕЛЯ (receiver-side глубины под затором врут, см. AGENTS.md).
            "queue_senders": (
                self.queue_registry.get_sender_stats() if hasattr(self.queue_registry, "get_sender_stats") else {}
            ),
            # Task 0.1: потери на канальной двери (полная очередь → put упёрся в timeout).
            # Сумма по зарегистрированным каналам — та же схема агрегации, что у
            # frame-middleware выше: канал копит свой int, роутер суммирует по запросу.
            # Ненулевое значение = перегрузка, которую сегодня не ловит ни один leak-ключ.
            "channel_put_timeouts": sum(
                int(getattr(ch, "put_timeout_total", 0) or 0) for ch in self._channel_registry.all()
            ),
        }

        if isinstance(base, dict):
            base["router"] = router_stats
            return base
        return {"router": router_stats}

    def get_dispatcher_info(self) -> Dict[str, Any]:
        """Состояние обоих dispatcher'ов: handlers, scenarios, counts."""
        ch_h = self.channel_dispatcher.get_all_handlers()
        ch_s = self.channel_dispatcher.get_all_scenarios()
        msg_h = self.event_dispatcher.get_all_handlers()
        msg_s = self.event_dispatcher.get_all_scenarios()

        return {
            "channel_dispatcher": {
                "name": self.channel_dispatcher.manager_name,
                "handler_count": len(ch_h),
                "handlers": ch_h,
                "scenarios": ch_s,
            },
            "event_dispatcher": {
                "name": self.event_dispatcher.manager_name,
                "handler_count": len(msg_h),
                "handlers": msg_h,
                "scenarios": msg_s,
            },
        }

    # ================================================================
    # INTERNAL HELPERS
    # ================================================================

    @staticmethod
    def _to_dict(message: Union["Message", Dict[str, Any]]) -> Dict[str, Any]:
        if hasattr(message, "to_dict"):
            return message.to_dict()
        return dict(message)

    @staticmethod
    def _resolve_use_kind_channels(explicit: Optional[bool], config_default: bool = False) -> bool:
        """Разрешить флаг use_kind_channels (Ф7 G.2).

        Приоритет (ревью F3): явный ctor-аргумент (не None) > env
        MULTIPROCESS_USE_KIND_CHANNELS (если ЗАДАН — в т.ч. явное ``=0``
        перекрывает конфиг) > значение из конфига RouterManagerConfig > False.
        env — escape-hatch для smoke/CI без правки конфига; конфиг — декларативный
        дефолт (проводится из ``router_config`` в ``_create_router_manager``, F3).
        """
        if explicit is not None:
            return bool(explicit)
        raw = os.environ.get("MULTIPROCESS_USE_KIND_CHANNELS")
        if raw is not None and raw.strip() != "":
            return is_enabled("FW_USE_KIND_CHANNELS")
        return bool(config_default)

    def _resolve_kind_channels(self, msg_dict: Dict[str, Any]) -> List[IMessageChannel]:
        """Резолв исходящего в kind-каналы ``{process}_{kind}`` (Ф7 G.2, флаг ON).

        Нормализует kind билета через ``resolve_channel_kind`` (state.* → state,
        command → system, data → data, …) и для КАЖДОГО получателя ищет канал
        ``channel_name(process_of(target), kind)`` точечным lookup (F8: без
        snapshot на каждое сообщение; ``process_of`` вместо ручного split —
        валидация адреса + broadcast).

        F4 (частичный fan-out недопустим): kind-путь применяется ТОЛЬКО если
        разрезолвились ВСЕ получатели. Если хоть один не найден (нет kind-канала,
        broadcast или невалидный адрес) → WARNING со списком нерезолвленных и
        пустой результат → вызывающий делает полный fallback в прежний путь
        (получатель не теряется молча). Неизвестный kind — тоже пусто.
        """
        try:
            kind = resolve_channel_kind(msg_dict)
        except UnknownMessageTypeError:
            return []
        targets = msg_dict.get("targets") or []
        if not targets:
            return []
        resolved: List[IMessageChannel] = []
        unresolved: List[str] = []
        for target in targets:
            try:
                process = process_of(target)
            except AddressValidationError:
                unresolved.append(target)
                continue
            ch = self._channel_registry.get(channel_name(process, kind))
            if ch is not None:
                resolved.append(ch)
            else:
                unresolved.append(target)
        if unresolved:
            # Task 0.1: счётчик рядом с WARNING — лог throttl'ится/теряется, а
            # накопительный счётчик переживает и виден в introspect.router_stats.
            # Рост на старте = окно до регистрации kind-каналов (рабочая гипотеза §8.4).
            self._inc_stat("kind_fallback_total")
            self._log_warning(
                f"kind-каналы: не разрезолвлены получатели {unresolved} (kind={kind!r}) "
                f"— полный fallback в прежний путь, получатели не теряются"
            )
            return []
        return resolved

    def _resolve_channels(self, msg_dict: Dict[str, Any]) -> List[IMessageChannel]:
        """Найти каналы для исходящего сообщения.

        Приоритет (F5 — специфичное выигрывает у generic):
          1. msg["channel"] задан явно → прямой O(1) lookup
          2. channel_dispatcher.dispatch() → зарегистрированный маршрут
             (register_route) — специфичный, выигрывает у kind-каналов
          3. Ф7 G.2 (флаг ON): при промахе dispatcher — kind-каналы
             {process}_{kind} (generic по типу груза), all-or-fallback (F4)
          4. [] → ошибка / target-aware fallback в _do_send
        """
        ch_name = msg_dict.get("channel")
        # "queue" — легаси-дефолт из MESSAGE_TYPE_DEFAULTS, а НЕ реальный канал Router
        # (реальные: system_events, {proc}_data, {proc}_local). Трактуем как «канал не
        # задан»: проваливаемся в dispatcher/targets без WARNING-шума на старте.
        if ch_name and ch_name != "queue":
            ch = self._channel_registry.get(ch_name)
            if ch:
                return [ch]
            self._log_warning(f"channel '{ch_name}' not registered")
            return []

        key_field = "command" if msg_dict.get("command") else "type"
        if not msg_dict.get(key_field):
            self._log_warning("_resolve_channels: no 'channel', 'command' or 'type' in message")
            return []

        dispatch_result = self.channel_dispatcher.dispatch(msg_dict, key_field=key_field)

        if isinstance(dispatch_result, str):
            ch = self._channel_registry.get(dispatch_result)
            if ch:
                return [ch]
            self._log_warning(f"channel '{dispatch_result}' from dispatcher not registered")
            return []

        if isinstance(dispatch_result, list):
            snapshot = self._channel_registry.snapshot()
            resolved = [snapshot[n] for n in dispatch_result if n in snapshot]
            missing = [n for n in dispatch_result if n not in snapshot]
            if missing:
                self._log_warning(f"broadcast: channels not found: {missing}")
            return resolved

        # F5: dispatcher-маршрут не найден. Теперь — Ф7 G.2 kind-каналы за флагом
        # (generic по типу груза). OFF → пропускаем, поведение бит-в-бит прежнее.
        # ON → {process}_{kind} с all-or-fallback (F4). Специфичный register_route
        # уже проверен выше и выиграл бы — kind только как fallback для маршрутов
        # без явной регистрации.
        if self._use_kind_channels:
            kind_channels = self._resolve_kind_channels(msg_dict)
            if kind_channels:
                return kind_channels

        # Ф7.х M-1: у хвоста наблюдаемости «маршрута нет» — это ШТАТНЫЙ путь, а не
        # диагноз: обе его команды доставляются адресно (``targets``), и сюда они
        # заходят на КАЖДОЙ записи. Запись здесь давала усилитель 1:1 на успешном
        # пути — в артефактах живого прогона это 42 строки
        # `returned no route for ... value='observability.record'` на 42 записи.
        # Тот же класс, что B-3, только на здоровой дороге, а не на аварийной.
        if not self._is_observability_traffic(msg_dict):
            self._log_debug(
                lambda: (
                    f"channel_dispatcher returned no route for key_field={key_field!r} "
                    f"value={msg_dict.get(key_field)!r}"
                )
            )
        return []

    @staticmethod
    def _make_channel_handler(channel_name: Optional[str]) -> Callable:
        """Создать name-returning handler для channel_dispatcher.

        RouterManager routing pattern: handler returns channel NAME (str),
        not the written result. _resolve_channels() resolves name → channel.
        """
        if channel_name is not None:
            _name = channel_name
            return lambda msg: _name
        return lambda msg: msg.get("channel")

    # ================================================================
    # REGISTRATION API (config-driven, Phase 8)
    # ================================================================

    def register_channel_handler(self, key: str, handler: Callable, **kwargs) -> bool:
        """Зарегистрировать произвольный routing-handler в channel_dispatcher.

        Аналог command_manager.register_command() для каналов.
        Используется при config-driven channel setup (Phase 8).
        """
        return self.channel_dispatcher.register_handler(
            key=key,
            handler=handler,
            expects_full_message=kwargs.get("expects_full_message", True),
            efficiency=kwargs.get("efficiency", 0),
            tags=kwargs.get("tags", []),
        )

    def cleanup(self) -> None:
        """Alias for shutdown()."""
        self.shutdown()
