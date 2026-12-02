# -*- coding: utf-8 -*-
"""BatchDrainWorker — дренаж пачкой из фонового потока поверх :class:`BoundedChannel`.

**Что это.** Разъём между быстрым эмитентом и медленным стоком. Эмитент зовёт
:meth:`BatchDrainWorker.write` и платит только цену постановки в кольцевой буфер;
собственный поток забирает накопленное пачками и отдаёт стоку —
одним вызовом на пачку, а не на запись. Задача Task 3.3 плана
``observability-closure``: последняя строка ``StoreTapChannel.write`` звала
``store.append_records([rec])`` — ``executemany`` на ОДИН ряд и ``commit`` на
КАЖДУЮ запись, синхронно в потоке эмитента. Числа «до/после» живут в ОДНОМ
месте — ``channel_routing_module/STATUS.md``, раздел «Цена лог-записи у
эмитента»; копия здесь разошлась бы с ним на первом же перезамере (замеров у
этой задачи было три, и все настоящие).

**Класс не знает про свой сток.** Ни класса стора наблюдаемости, ни SQLite, ни
сети здесь нет вовсе — и это утверждение стережёт тест, читающий ИСХОДНИК этого
файла: ``sink`` — любое вызываемое, принимающее список записей, либо любой
объект с методом ``append_records(list)`` (две формы приняты намеренно —
см. :func:`_resolve_sink`). Это условие переиспользования: тот же класс берёт
трек ``otel-export`` (Task 2.4), у которого за очередью **сеть**, а не файл.
По той же причине имя счётчика потерь — **параметр** (``counter_name``):
плоскость истории передаёт своё имя, трек otel — своё. Счётчик именует
ПЛОСКОСТЬ, а не механизм; класс, зашивший чужое имя, перестаёт быть общим
ровно в этом месте, поэтому ни одного имени плоскости в этом файле нет —
включая докстринги (сторож читает их наравне с кодом).

## Учёт: «принято = записано + потеряно», и это проверяемо

Каждый вызов :meth:`write` попадает ровно в одну из трёх корзин, и третьего
исхода («исчезла молча») нет ни на одном пути, включая аварийный:

* **записано** — сток принял запись (``_written``);
* **потеряно на переполнении** — буфер был полон (счётчик ``BoundedChannel``);
* **потеряно у стока / на останове** — сток бросил или вернул меньше, чем ему
  дали; либо остаток не дожали до дедлайна ``close()``;
* **в полёте на закрытии** (1.5j, ``inflight_on_close``) — отдано стоку, ответа
  к сроку ``close()`` нет. Это не потеря: поздний ответ переносит запись в
  ``written`` или ``sink_failed``. Корзины не пересекаются: принято = сумма
  пяти корзин ``counters()`` + очередь + полёт.

:meth:`totals` отдаёт пару, :meth:`flush` возвращает её же. **Пара — НАКОПЛЕННЫЕ
итоги за жизнь экземпляра, а не дельта этого вызова.** Дельта здесь была бы
недостоверна: фоновый поток пишет параллельно, и «сколько дожал именно этот
``flush``» зависело бы от планировщика — ровно тот класс дефекта, когда счётчик
означает «передано», а читатель понимает «записано».

## Почему поток, а не запись на месте

``flush()`` умеет всю работу сам, и в тестах этого хватает. В проде — нет: без
фонового потока записи копились бы до потолка между останóвами и вытеснялись.
Поток спит на :class:`threading.Event` и просыпается либо по такту
``flush_interval_sec``, либо досрочно, когда глубина дошла до ``batch_size``.

**У стока РОВНО ОДИН писатель — поток дренажа.** Отсюда сразу два свойства:
порядок записей (второй писатель перемешал бы пачки) и честность дедлайна —
``flush(timeout)`` не зовёт сток сам, а будит поток и ждёт прогресса. Прервать
заблокировавшийся вызов в своём же кадре нельзя, поэтому ``flush``, сливающий
очередь собственными руками, соблюдал бы ``timeout`` только против стока,
который БРОСАЕТ; сток, который ЖДЁТ, уносил бы вызывающего с собой (замер на
зависшем стоке: ``flush(timeout=0.05)`` не вернулся за 5 с).

Импорт голоса (``log_windowed``) ЛЕНИВЫЙ и внутри функции — по той же причине,
что у ``base_manager.mixins.observable_mixin``: ``logger_module`` тянет
``channel_routing_module``, и импорт на уровне модуля замкнул бы цикл на
пакетных ``__init__``.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .bounded_channel import DROP_OLDEST, BoundedChannel

#: Размер ОДНОЙ пачки, уезжающей стоку одним вызовом (одна транзакция у SQLite).
DEFAULT_BATCH_SIZE = 100

#: Такт фонового дренажа, сек: «N записей ИЛИ 100 мс» — вторая половина правила.
DEFAULT_FLUSH_INTERVAL_SEC = 0.1

#: Дедлайн по умолчанию для :meth:`BatchDrainWorker.close`.
DEFAULT_CLOSE_TIMEOUT_SEC = 2.0

#: 1.5j: пауза повтора старта потока дренажа после отказа ``Thread.start``, сек.
_THREAD_RETRY_SEC = 1.0


def _resolve_sink(sink: Any) -> Callable[[List[Dict[str, Any]]], Any]:
    """Привести сток к вызываемому «принять список записей».

    Приняты ДВЕ формы, и это не всеядность ради всеядности:

    * вызываемое — ``store.append_records`` (связанный метод), лямбда, функция
      отправки в сеть у трека otel;
    * объект с методом ``append_records(list)`` — сам стор, двойник стора в
      тесте, любой приёмник пачки.

    Вторая форма нужна потому, что приёмочный набор Task 3.3 передаёт именно
    объект-двойник, а первая — потому что связанный метод не тянет за собой
    владельца и держит обещание «класс не знает про стор». Отказ громкий и на
    месте вызова конструктора: тихо проглотить неподходящий сток значило бы
    потерять всё, что в него положат, и узнать об этом на останове.
    """
    if callable(sink):
        return sink
    append = getattr(sink, "append_records", None)
    if callable(append):
        return append
    raise TypeError(
        "sink обязан быть вызываемым (список записей) либо объектом с методом "
        f"append_records(list); получено {type(sink).__name__}"
    )


class BatchDrainWorker:
    """Очередь с потолком + фоновый дренаж пачкой + ``flush(timeout)`` с исходом.

    Пример:
        w = BatchDrainWorker(sink.append_records, 4096, counter_name="<имя плоскости>")
        w.write({"kind": "log", ...})     # цена — постановка в кольцевой буфер
        written, lost = w.close()         # дожать остаток и назвать исход
    """

    def __init__(
        self,
        sink: Any,
        capacity: int = 1024,
        *,
        counter_name: str,
        overflow: str = DROP_OLDEST,
        batch_size: int = DEFAULT_BATCH_SIZE,
        flush_interval_sec: float = DEFAULT_FLUSH_INTERVAL_SEC,
        name: str = "batch_drain",
        voice_window_sec: Optional[float] = None,
    ) -> None:
        """
        Args:
            sink: приёмник пачки — вызываемое ``f(list)`` либо объект с
                ``append_records(list)``. Возврат-число трактуется как «сколько
                принято»: разница с длиной пачки считается потерей (стор так и
                отвечает на ``database is locked`` — 0 при непустой пачке).
            capacity: потолок очереди в записях (>= 1).
            counter_name: имя счётчика вытеснений — ПАРАМЕТР, а не литерал:
                под этим именем счётчик отдаётся в :meth:`counters` и звучит в
                голосе.
            overflow: политика переполнения ``BoundedChannel``.
            batch_size: сколько записей уезжает стоку ОДНИМ вызовом; он же —
                порог досрочного пробуждения потока.
            flush_interval_sec: такт фонового дренажа, сек (> 0).
            name: имя для журнала и ключа окна голоса.
            voice_window_sec: окно голоса о потере, сек; ``None`` — политика
                процесса (``observability.voices.default_window_sec``, 5 с).
        """
        if int(batch_size) < 1:
            raise ValueError(f"batch_size должен быть >= 1, получено {batch_size}")
        if float(flush_interval_sec) <= 0:
            raise ValueError(f"flush_interval_sec должен быть > 0, получено {flush_interval_sec}")

        self._sink = _resolve_sink(sink)
        self._name = str(name)
        self._counter_name = str(counter_name)
        self._batch_size = int(batch_size)
        self._interval = float(flush_interval_sec)
        self._voice_window_sec = voice_window_sec
        self._channel = BoundedChannel(self._name, capacity, overflow)

        # У стока РОВНО ОДИН писатель — поток дренажа. Это не про порядок (его
        # держал бы и лок), а про ДЕДЛАЙН: заблокировавшийся сток нельзя
        # прервать в своём же кадре, поэтому ``flush()`` не имеет права звать
        # сток сам — иначе его ``timeout`` бросал бы вызывающего внутрь сети
        # или залоченной БД на всё время их зависания. Замер, на котором это
        # поймано: сток, ждущий события, — ``flush(timeout=0.05)`` не вернулся
        # за 5 с. ``flush`` теперь ЖДЁТ прогресса на ``_progress`` и уходит по
        # дедлайну; работа остаётся в потоке.
        self._progress = threading.Condition()
        self._inflight_items = 0
        # 1.5j: часть ``_inflight_items``, уже ОТДАННАЯ стоку и без ответа. Взятое, но не
        # отданное, — разность. На закрытии по сроку отданное идёт в ``inflight_on_close``,
        # не отданное — в ``lost_on_close``. Меняется только под ``_progress``.
        self._handed_items = 0
        self._abandoned = False
        # Сколько из ``_inflight_items`` держит НЕРЕШЁННЫМ каждый поток (свои кадры ``_push``):
        # ``close`` из стока или из своего ``_drain_inline`` себя не ждёт.
        self._own = threading.local()
        self._counters_lock = threading.Lock()
        self._written = 0
        self._lost_sink = 0
        self._lost_closed = 0
        self._inflight_on_close = 0
        self._dropped_after_close = 0

        self._wake = threading.Event()
        # Приёмный лок: закрывает окно между «я ещё открыт» и «положил в канал».
        self._intake_lock = threading.Lock()
        self._closed = False
        self._thread: Optional[threading.Thread] = None
        self._thread_lock = threading.Lock()
        self._thread_retry_at = 0.0  # 1.5j: не раньше — повтор старта потока после отказа
        self._thread_failure = ""  # 1.5j: класс последнего отказа старта — для голоса

    # ------------------------------------------------------------------
    # Приём (горячий путь эмитента)
    # ------------------------------------------------------------------

    def write(self, record: Dict[str, Any], *, voice: bool = True) -> Dict[str, Any]:
        """Положить запись в очередь. Не блокирует и не ходит к стоку.

        Args:
            record: запись для стока.
            voice: ``True`` (умолчание) — голоса (о вытеснении; 1.5j — о потоке
                дренажа, который не поднялся) звучат здесь же. ``False`` — голосов
                нет, факты уходят зовущему ключами ответа ``"overflowed": True`` и
                ``"thread_failed": True``; голоса он подаёт сам (:meth:`voice_overflow`,
                :meth:`voice_thread_failure`), когда отпустит свои замки. Нужен тому,
                кто зовёт ``write`` под своим замком: голос идёт в обработчики
                логов, а обработчик вправе писать обратно и ждать этот замок.

        Returns:
            Ответ ``BoundedChannel.write`` (``status``/``channel``/``dropped``)
            либо ``{"status": "dropped", ...}``, если воркер уже закрыт. Ключ
            ``"overflowed"`` есть только при ``voice=False`` и вытеснении (при
            любой политике переполнения), ``"thread_failed"`` — только при
            ``voice=False`` и отказе старта потока на этой записи (запись при этом
            принята и ждёт в очереди); прочий ответ прежний.
        """
        # Решение «принимаю» и сама постановка — под ОДНИМ локом (ревью, Б-2).
        # Прежняя редакция читала флаг, а клала в канал уже вне его: эмитент,
        # вытесненный планировщиком между двумя шагами, получал ``success``, а
        # запись ложилась в канал ПОСЛЕ последнего ``drain()`` останова — её не
        # было ни в сторе, ни в ``written``, ни в ``lost``. Воспроизведено с
        # расширенным окном: принято 2, записано+потеряно 1. Считать её
        # постфактум было нельзя: на другом исходе гонки ту же запись досчитал
        # бы ``close()`` остатком канала, и она уехала бы в потери ДВАЖДЫ.
        # Приёмный лок берётся только на постановку (O(1) у обоих участников),
        # поэтому цена эмитента остаётся ценой постановки.
        with self._intake_lock:
            if self._closed:
                # Запись после останова — потеря, а не тишина: её считает
                # ОТДЕЛЬНАЯ корзина, потому что переполнением она не является.
                with self._counters_lock:
                    self._dropped_after_close += 1
                return {"status": "dropped", "channel": self._name, "closed": True}
            before = self._channel.dropped
            result = self._channel.write(record)
        # ВНИМАНИЕ: голос идёт СТРОГО вне ``_intake_lock`` — и перенести его на две
        # строки вверх, под лок, нельзя. ``threading.Lock`` не реентрантен, а голос
        # уходит в ``logger_module``, который вправе вернуться в этот же воркер
        # (сток, пишущий обратно, — штатный сценарий). Ревью итерации 2 (Н-4)
        # воспроизвело: перенос под лок ВЕШАЕТ процесс на 20 с со стеком на
        # ``with self._intake_lock``, и НИ ОДИН тест этого не ловит. Правка
        # выглядит безобидной уборкой, а стоит молчаливого зависания логирования.
        if self._channel.dropped != before:
            if voice:
                self._voice_overflow()
            else:
                result["overflowed"] = True  # голос — за зовущим, вне его замков (voice_overflow)

        if self._thread is None:
            failure = self._ensure_thread()
            if failure is not None:  # поток не поднялся: запись ждёт в очереди
                if voice:
                    self._voice_thread_failure()
                else:
                    result["thread_failed"] = True  # голос — за зовущим, вне его замков (voice_thread_failure)
        # Досрочное пробуждение — только на пересечении порога: `is_set()` это
        # чтение атрибута, а `set()` берёт лок Event'а, и звать его на каждой
        # записи после порога значило бы платить локом за уже отданный сигнал.
        if not self._wake.is_set() and len(self._channel) >= self._batch_size:
            self._wake.set()
        return result

    # ------------------------------------------------------------------
    # Дренаж
    # ------------------------------------------------------------------

    def _push(self, items: Sequence[Dict[str, Any]]) -> None:
        """Отдать записи стоку пачками по ``batch_size``.

        Единственный вызывающий — поток дренажа; исключение одно и оно
        проверяемое: :meth:`_drain_inline`, который работает лишь когда потока
        нет или он мёртв (то есть конкурента у стока всё равно нет).

        Записи, ВЗЯТЫЕ из очереди, но ещё не отданные стоку, числятся «в
        полёте» (:attr:`_inflight_items`) — без этого учёта они не лежали бы ни
        в очереди, ни в счётчиках, и останов при зависшем стоке отчитался бы
        нулём при двадцати принятых (воспроизведено: ``close()`` вернул
        ``(0, 0)``). После того как ``close()`` объявил остаток потерянным
        (:attr:`_abandoned`), ни одна пачка не имеет права ещё и записаться в
        ``written`` — иначе тот же остаток был бы посчитан дважды.

        1.5j: брошенность проверяется и кусок помечается «отдан» ОДНОЙ секцией
        ``_progress`` перед каждым куском — после брошенности сток не зовётся, а
        отданное до неё ``close`` числит ``inflight_on_close``. Ответ по куску —
        тоже одной секцией: до брошенности ``written``/``sink_failed`` и снять с
        полёта; после — снять с ``inflight_on_close`` и разложить по ответу
        (поздний ответ — в ``written``). Голос — вне замков, после брошенности
        его нет.
        """
        total = len(items)
        done = 0  # решено записей этой пачки (ответ учтён)
        handed = 0  # отданный стоку кусок без учтённого ответа
        self._own.held = getattr(self._own, "held", 0) + total
        try:
            for start in range(0, total, self._batch_size):
                chunk = list(items[start : start + self._batch_size])
                size = len(chunk)
                with self._progress:
                    if self._abandoned:
                        # Остаток уже счёл close() (lost_on_close); стоку он не идёт.
                        break
                    self._handed_items += size
                    handed = size
                failure: Optional[BaseException] = None
                try:
                    accepted = self._sink(chunk)
                except Exception as exc:  # сток упал — кусок потерян, но НЕ молча
                    failure, taken = exc, 0
                else:
                    # Сток, вернувший число, судит сам: `append_records` отвечает 0 на
                    # `database is locked`. Не-число (None у произвольного вызываемого)
                    # читается как «принял всё» — иначе всякий сток без возврата
                    # выглядел бы полностью потерянным.
                    if isinstance(accepted, int) and not isinstance(accepted, bool):
                        taken = max(0, min(size, accepted))
                    else:
                        taken = size
                with self._progress:
                    late = self._abandoned
                    with self._counters_lock:
                        if late:  # close по сроку счёл кусок «в полёте» — ответ переносит его
                            self._inflight_on_close -= size
                        self._written += taken
                        self._lost_sink += size - taken
                    if not late:
                        self._inflight_items = max(0, self._inflight_items - size)
                        self._handed_items = max(0, self._handed_items - size)
                    handed = 0
                    done += size
                    self._own.held -= size
                    self._progress.notify_all()
                if not late and taken < size:
                    self._voice_sink_failure(size - taken, failure)
        finally:
            rest = total - done
            if rest:
                # Выход мимо штатного учёта (брошенность, BaseException): нерешённое решается здесь.
                with self._progress:
                    late = self._abandoned
                    with self._counters_lock:
                        if late:  # не отданное close уже счёл lost_on_close; отданный кусок — отказ
                            self._inflight_on_close -= handed
                            self._lost_sink += handed
                        else:
                            self._lost_sink += rest
                    if not late:
                        self._inflight_items = max(0, self._inflight_items - rest)
                        self._handed_items = max(0, self._handed_items - handed)
                    self._own.held -= rest
                    self._progress.notify_all()

    def _drain_inline(self) -> None:
        """Слить очередь В ТЕКУЩЕМ потоке. Только когда потока дренажа нет или он мёртв.

        Нужен ради ЖИВУЧЕСТИ: если поток так и не поднялся (записей ещё не
        было) или умер, ``flush()`` обязан всё равно донести записи, а не
        отсидеть дедлайн и объявить их потерянными.

        1.5j: записи берутся через :meth:`_take_batch` — с отметкой «в полёте»;
        иначе ``close`` рядом не видел пачку в этом кадре и отчитывался ``(0, 0)``.
        """
        items = self._take_batch()
        if items:
            self._push(items)

    def _take_batch(self) -> List[Dict[str, Any]]:
        """Забрать пачку из канала И отметить её «в полёте» — ОДНОЙ секцией (ревью, Б-1).

        Прежняя редакция делала это двумя шагами, и в зазоре между ними
        ``flush()`` видел пустой канал при нулевом ``_inflight_items`` — то есть
        «дожимать нечего» при непереданной стоку пачке. Воспроизведение с
        расширенным окном: ``flush(timeout=5.0)`` вернул за 0.0 мс с
        ``(0, 0)``, а запись приехала к стоку через 500 мс; естественным
        прогоном при ``switchinterval=1e-6`` — 81 ложь на 4000 повторов (2 %).

        Это важнее, чем выглядит: ``flush``/``flush_writers`` — единственная
        дверь читателя к своим же записям, и дверь, умеющая соврать «пусто»,
        возвращает ровно ту вакуумность, которую снимали правки тестов.

        Порядок локов (``_progress`` → лок канала) тот же, что у :meth:`flush`,
        обратного нигде нет; ``drain()`` под ним O(1).
        """
        with self._progress:
            items = self._channel.drain()
            if items:
                self._inflight_items += len(items)
            self._progress.notify_all()
        return items

    def _wake_flush_waiters(self) -> None:
        with self._progress:
            self._progress.notify_all()

    def _run(self) -> None:
        """Тело фонового потока: такт ``flush_interval_sec`` или досрочный сигнал."""
        while True:
            self._wake.wait(self._interval)
            self._wake.clear()
            closing = self._closed
            items = self._take_batch()
            if items:
                # Полёт снимает сам _push (его finally решает нерешённое): второй
                # снятой страховки здесь нет — она вычла бы чужой полёт.
                self._push(items)
            else:
                self._wake_flush_waiters()
            if closing and len(self._channel) == 0:
                self._wake_flush_waiters()
                return

    def _ensure_thread(self) -> None:
        """Поднять поток дренажа на ПЕРВОЙ записи, а не в конструкторе.

        Экземпляров, которые создали и ни разу не написали, в дереве много
        (tap на менеджере, который не сработал ни разу); поток на каждый из них
        был бы платой за ничего.

        1.5j (проба F): поток, который не поднялся (``can't start new thread``), — не
        исключение пишущему. Прежде ``_thread`` ставился ДО ``start()``: запись уже лежала в
        канале, ``write`` бросал (журнал отвечал ``record`` → 0 при ``accepted`` 1), а
        ``close`` падал на ``join`` неподнятого потока, и запись не попадала ни в одну
        корзину. Теперь ``_thread`` ставится только поднятому потоку; записи ждут в очереди
        (их дожимают ``flush``/``close`` сами, :meth:`_drain_inline`), повтор старта — на
        записи не чаще :data:`_THREAD_RETRY_SEC`.

        Returns:
            Исключение отказа ``start()`` на этой попытке либо ``None`` (поток поднят,
            уже есть, воркер закрыт или пауза повтора не прошла). Голоса здесь нет: его
            подаёт :meth:`write` по своему ``voice`` (ревью 1.5j: голос под замком журнала).
        """
        with self._thread_lock:
            if self._thread is not None or self._closed:
                return None
            now = time.monotonic()
            if now < self._thread_retry_at:
                return None
            thread = threading.Thread(target=self._run, name=f"batch-drain-{self._name}", daemon=True)
            try:
                thread.start()
            except Exception as exc:  # noqa: BLE001 — нет потока: очередь живёт без него
                self._thread_retry_at = now + _THREAD_RETRY_SEC
                self._thread_failure = type(exc).__name__
                return exc
            self._thread = thread
            return None

    @staticmethod
    def _alive(thread: threading.Thread, join_timeout: Optional[float] = None) -> bool:
        """``join`` (со сроком) и ``is_alive`` потока дренажа; гонку stdlib читает как «потока нет».

        CPython 3.12: ``join``/``is_alive`` одного кончающегося потока из двух потоков сразу (``flush``
        рядом с ``close``) делят его tstate-замок, и stdlib бросает ``RuntimeError``/``AssertionError``
        (ревью 1.5j: 3 из 3000 голых пар ``join``; ``flush`` рядом с ``close`` — 10 из 800, исключение
        выходило из ``close`` и ``flush``). Бросает он только после того, как поток отпустил этот замок, то
        есть кончился, — это и есть ответ. Прочие ``RuntimeError`` ``join`` здесь невозможны: свой поток
        зовущие отсекают, а ``_thread`` ставится только поднятому потоку. Своего замка нет — новых рёбер
        порядка замков тоже.
        """
        try:
            if join_timeout is not None:
                thread.join(timeout=join_timeout)
            return thread.is_alive()
        except (RuntimeError, AssertionError):
            return False

    # ------------------------------------------------------------------
    # Останов и исход
    # ------------------------------------------------------------------

    def flush(self, timeout: float = DEFAULT_CLOSE_TIMEOUT_SEC) -> Tuple[int, int]:
        """Дожать очередь до дедлайна и вернуть ``(записано, потеряно)``.

        Пара — НАКОПЛЕННЫЕ итоги экземпляра (см. шапку модуля), а не дельта
        вызова.

        **Дедлайн честен против ЛЮБОГО стока, включая зависший.** Работу делает
        поток дренажа, а ``flush`` только будит его и ждёт прогресса: пока
        очередь не опустеет или пока не истечёт ``timeout``. Прежняя редакция
        сливала очередь сама и потому соблюдала дедлайн только против стока,
        который БРОСАЕТ, — сток, который ЖДЁТ, уносил вызывающего с собой
        (замер: ``flush(timeout=0.05)`` не вернулся за 5 с). Это тот же класс
        дефекта, ради которого К-Т2 и написан, только этажом ниже.

        Записи, оставшиеся в очереди по дедлайну, не числятся ни записанными,
        ни потерянными — их судьбу закрывает :meth:`close`.

        **Без потока дедлайна нет** (1.5j, ревью): если поток так и не поднялся
        (отказ ``Thread.start``) или умер, ``flush`` зовёт сток В СВОЁМ потоке
        (:meth:`_drain_inline`), и зависший сток держит зовущего сколько угодно
        дольше ``timeout``.
        """
        thread = self._thread
        if thread is None or thread is threading.current_thread() or not self._alive(thread):
            # Передать работу некому (потока нет, он мёртв) либо мы САМИ и есть
            # поток дренажа — ждать себя было бы дедлоком.
            self._drain_inline()
            return self.totals()

        deadline = time.monotonic() + max(0.0, float(timeout))
        self._wake.set()
        with self._progress:
            while len(self._channel) or self._inflight_items:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._progress.wait(remaining)
        return self.totals()

    def close(self, timeout: float = DEFAULT_CLOSE_TIMEOUT_SEC) -> Tuple[int, int]:
        """Закрыть приём, дожать остаток, назвать исход. Идемпотентно.

        1.5j: по сроку исход раскладывается на три корзины, и ни одна запись не
        считается дважды: отданное стоку без ответа — ``inflight_on_close``
        (поздний ответ переносит его в ``written`` или ``sink_failed``); взятое
        потоком, но не отданное, и остаток канала — ``lost_on_close``. Свой полёт
        (``close`` из стока или из своего :meth:`_drain_inline`) не ждётся.

        **Без потока дедлайна нет** (ревью 1.5j): поток не поднялся (отказ
        ``Thread.start``) или умер — остаток канала ``close`` отдаёт стоку В СВОЁМ
        потоке (:meth:`_drain_inline`), и медленный сток держит его дольше
        ``timeout`` (ревью: ``close(0.3)`` вернул ``(5, 0)`` через 4,0 с).
        """
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._thread_lock:
            already = self._closed
            # Флаг ставится под ПРИЁМНЫМ локом (Б-2): пока он взят, ни одна
            # запись не может пройти проверку «открыт» и лечь в канал после
            # того, как останов уже посчитал остаток.
            with self._intake_lock:
                self._closed = True
            thread = self._thread
        if already:
            return self.totals()

        self._wake.set()
        me = threading.current_thread()
        # Нерешённая часть пачек, которые держит ЭТОТ поток (не вся пачка): из стока
        # или из своего _drain_inline ждать её — ждать себя до срока.
        own = getattr(self._own, "held", 0)
        alive = False
        if thread is not None and thread is not me:
            # Поток сам знает, когда закончил: его условие выхода — «закрыты и
            # очередь пуста». Join с дедлайном, потому что зависший сток не
            # имеет права держать останов процесса. Гонка stdlib join — в _alive.
            alive = self._alive(thread, max(0.0, deadline - time.monotonic()))
        if own == 0 and (thread is None or (thread is not me and not alive)):
            # Конкурента у стока нет — можно дожать здесь же (потока не было
            # вовсе или он уже закончил и мог не успеть забрать последнее).
            # Из своего же кадра стока (own > 0) сток второй раз не зовётся.
            self._drain_inline()

        with self._progress:
            # Чужой полёт (поток дренажа, flush без потока в другом потоке) — до срока.
            while self._inflight_items - own > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._progress.wait(remaining)
            # Секция решения — ВСЕГДА, и остаток канала забирается в ней же (CTO, отчёт
            # журнала §A): вне секции поток, получивший ответ стока в этом окне, уносил
            # остаток в брошенную корзину мимо счётчиков. `_take_batch` берёт тот же
            # `_progress`, поэтому после секции забирать ему нечего, а `_push` перед
            # каждым куском видит `_abandoned` и стоку больше ничего не отдаёт.
            self._abandoned = True
            handed = self._handed_items
            taken_not_handed = max(0, self._inflight_items - handed)
            rest = len(self._channel.drain())
            self._inflight_items = 0
            self._handed_items = 0
            # Порядок замков `_progress` -> `_counters_lock`; обратного нет нигде.
            with self._counters_lock:
                self._inflight_on_close += handed
                self._lost_closed += taken_not_handed + rest
            self._progress.notify_all()
        # Канал пуст (остаток забрала секция), поэтому close() канала ничего не досчитает.
        self._channel.close()
        return self.totals()

    # ------------------------------------------------------------------
    # Показания
    # ------------------------------------------------------------------

    def totals(self) -> Tuple[int, int]:
        """``(записано, не подтверждено записанным)`` — накопленные итоги за жизнь экземпляра.

        Второе число (1.5j) — ``sink_failed + lost_on_close + inflight_on_close +
        <counter_name>``: на закрытии оно прежнее у всех пользователей, а поздний
        ответ стока переносит запись из него в первое.
        """
        # Свои слагаемые — под одним локом (ревью, М-4): та же дисциплина, что у
        # ``BoundedChannel.get_info`` этажом ниже и у ``counters()`` рядом.
        # ЧУЖОЙ счётчик ``self._channel.dropped`` читается БЕЗ лока канала, и
        # ``_counters_lock`` его не защищает (ревью итерации 2, Н-3: прежняя
        # редакция говорила «все слагаемые», и это было шире правды). Значение
        # от этого не портится — счётчик монотонный, сверки идут через ``>=``,
        # — но снимок пары может разъехаться на запись, летящую в этот момент.
        with self._counters_lock:
            lost = (
                self._lost_sink
                + self._lost_closed
                + self._inflight_on_close
                + self._dropped_after_close
                + self._channel.dropped
            )
            written = self._written
        return written, lost

    def counters(self) -> Dict[str, int]:
        """Счётчики под ИМЕНАМИ плоскости: ``counter_name`` — вытеснения."""
        with self._counters_lock:
            after_close = self._dropped_after_close
            return {
                # Вытеснение переполнением и отказ после останова — один факт
                # для читателя («принято write(), стоку не отдано»), поэтому
                # они складываются под именем, которое дал вызывающий.
                self._counter_name: self._channel.dropped + after_close,
                "sink_failed": self._lost_sink,
                "lost_on_close": self._lost_closed,
                # 1.5j: отдано стоку, ответа к сроку close нет (не пересекается с прочими).
                "inflight_on_close": self._inflight_on_close,
                "written": self._written,
            }

    def get_info(self) -> Dict[str, Any]:
        """Снимок очереди + счётчики (для readback и диагностики)."""
        info = self._channel.get_info()
        info.update(self.counters())
        info["batch_size"] = self._batch_size
        info["flush_interval_sec"] = self._interval
        info["closed"] = self._closed
        return info

    @property
    def depth(self) -> int:
        """Сколько записей ждёт дренажа прямо сейчас."""
        return len(self._channel)

    @property
    def capacity(self) -> int:
        return self._channel.capacity

    @property
    def counter_name(self) -> str:
        return self._counter_name

    def __len__(self) -> int:
        return len(self._channel)

    # ------------------------------------------------------------------
    # Голос (окном, не строкой на каждую потерю)
    # ------------------------------------------------------------------

    def _voice(self, key_suffix: str, message: str, **ctx: Any) -> None:
        """Сказать вслух не чаще окна. Импорт ленивый — см. шапку модуля."""
        try:
            from ...logger_module.core.windowed_voice import log_windowed

            log_windowed(
                f"batch_drain.{self._name}.{key_suffix}",
                self._voice_window_sec,
                "warning",
                message,
                **ctx,
            )
        except Exception:  # nosec B110 — голос не имеет права ронять эмитента
            pass

    def voice_overflow(self) -> None:
        """Голос о вытеснении — тот же, что у :meth:`write` (текст и ключ окна прежние).

        Для зовущего ``write(..., voice=False)``: он получил ``"overflowed": True`` и
        подаёт голос сам, когда отпустил свои замки. Окно голоса прежнее: частые
        вызовы не дают строки чаще окна.
        """
        self._voice_overflow()

    def voice_thread_failure(self) -> None:
        """Голос «поток дренажа не поднялся» — тот же, что у :meth:`write` (1.5j).

        Для зовущего ``write(..., voice=False)``: он получил ``"thread_failed": True`` и подаёт
        голос сам, когда отпустил свои замки. Окно голоса — общее с ``write``.
        """
        self._voice_thread_failure()

    def _voice_thread_failure(self) -> None:
        self._voice(
            "thread",
            "поток дренажа не поднялся — записи ждут в очереди, дожмёт flush/close",
            reason=self._thread_failure,
        )

    def _voice_overflow(self) -> None:
        # Переменная часть — в ctx, постоянная — в тексте (иначе ключ окна и
        # текст разъезжаются). Значение едет под ИМЕНЕМ счётчика: читателю
        # строки важно, какой именно счётчик вырос.
        self._voice(
            "overflow",
            "очередь дренажа переполнена, запись вытеснена",
            **{self._counter_name: self._channel.dropped, "capacity": self._channel.capacity},
        )

    def _voice_sink_failure(self, count: int, exc: Optional[BaseException]) -> None:
        self._voice(
            "sink",
            "сток не принял пачку",
            records=count,
            reason=type(exc).__name__ if exc is not None else "отказ стока",
        )


__all__ = [
    "BatchDrainWorker",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_CLOSE_TIMEOUT_SEC",
    "DEFAULT_FLUSH_INTERVAL_SEC",
]
