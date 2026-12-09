"""BaseDeviceDriver — базовый класс драйверов устройств (Р5/У7).

Наследует BaseManager + ObservableMixin (правило владельца: все компоненты
через BaseManager). Инъекции clock/sleep — как у RobotClient — для
детерминированных тестов.

Quality codes (ревью Р8): каждый snapshot несёт quality + ts:
    good  — последний tick успешен
    stale — драйвер сам пометил (напр. carrier busy)
    bad   — последний tick упал / нет соединения

Stats: tx_ok, tx_err, reconnects, last_latency_ms — диагностические счётчики.
"""

from __future__ import annotations

import inspect
import time
from typing import Any, ClassVar

from multiprocess_framework.modules.base_manager import BaseManager, ObservableMixin
from multiprocess_framework.modules.logger_module import get_std_logger
from Services.device_hub.spi import OpSpec

#: Писатель драйверов. НЕ ``self._log_*`` миксина: слоты ``logger``/``error``/
#: ``stats`` драйверу никто не регистрирует (проверено grep'ом по
#: ``Services/device_hub``: ни одного ``register_manager``), поэтому вызов миксина
#: тихо возвращает ``None`` и считает отказ в ``manager_call_failures`` — запись не
#: доезжает никуда. Через вид над единственным писателем она доезжает; так же
#: устроен соседний ``Services/modbus/sdk/client.py``. Разъём драйверов —
#: отдельный долг, не эта правка.
logger = get_std_logger(__name__)

#: Операции, допустимые как действие паузы (``pause_action`` драйвера и ``params.pause_action`` записи). Правило
#: ``immediate=True`` каталога операций не годится одно: ``park`` (возит робота «домой») и ``jog_hold`` (движение)
#: тоже ``immediate``. Остановка — только ``stop`` и ``abort``.
PAUSE_OPS: frozenset[str] = frozenset({"stop", "abort"})


class BaseDeviceDriver(BaseManager, ObservableMixin):
    """Базовый драйвер устройства.

    Подклассы обязаны реализовать:
        kind       — строка ("robot", "vfd", ...)
        connect()  — установить соединение
        disconnect() — закрыть соединение
        is_connected — property
        tick(stop_event) -> dict | None — один шаг поллинга
        call(op, args) -> dict — диспетчер операций

    Args:
        entry:    DeviceEntry описывающий устройство.
        protocol: DeviceProtocol или None (hikvision).
        clock:    Источник монотонного времени (для тестов).
        sleep:    Функция паузы (для тестов).
    """

    kind: str = ""

    # Умолчания контракта ``DeviceDriver`` (``Services/device_hub/spi.py``). Атрибуты класса, не ``property``:
    # подкласс вправе присвоить имя в ``__init__`` или перекрыть его своим свойством.
    OP_SPECS: ClassVar[tuple[OpSpec, ...]] = ()
    stop_aware: ClassVar[bool] = False  # True — драйвер получает стоп фазы 1 остановки (request_stop)
    # Действие паузы: (операция из PAUSE_OPS, аргументы) или None — драйвер паузой не останавливается (ADR-DH-015)
    pause_action: ClassVar[tuple[str, dict] | None] = None
    # Способность «включить серво в начале прогона» (2.15, объявление для 2.15c/2.15d): вне Protocol SPI, как
    # ``pause_action``; хаб читает её через ``getattr``. Умолчание — не включать
    servo_on_start: bool = False
    transport: Any = None  # транспорт регистров или None
    disconnect_pending: bool = False  # «Отключить» нажато, disconnect() не кончился (C-29)
    stop_unconfirmed: bool = False
    stop_unconfirmed_text: str | None = None
    # F1b: ПЧ с незаписанным стопом / ПЧ, которому пауза шлёт стоп и без связи. Хаб читает ``driver.<имя> is True``;
    # свойство-перекрытие — только у ``VfdDriver``. Не в ``Protocol`` SPI.
    stop_write_pending: bool = False
    stop_without_link: bool = False
    last_io: dict | None = None
    RECONNECT_THROTTLE_S: ClassVar[float] = 2.0  # минимальный интервал между попытками переподключения, с

    def __init__(
        self,
        entry: Any,
        protocol: Any = None,
        *,
        clock: Any = None,
        sleep: Any = None,
    ) -> None:
        BaseManager.__init__(self, manager_name=f"driver_{entry.id}")
        ObservableMixin.__init__(self)
        self.entry = entry
        self.protocol = protocol
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep

        # Диагностические счётчики (Р8)
        self._stats: dict[str, Any] = {
            "tx_ok": 0,
            "tx_err": 0,
            "reconnects": 0,
            "last_latency_ms": 0.0,
        }
        # Последнее качество (для snapshot)
        self._last_quality: str = "bad"

        # НР-1/НР-2: desired-state — проставляется плагином-supervisor'ом.
        # Драйвер НЕ должен реконнектиться при desired_connected=False.
        # Runtime-атрибут, НЕ persist.
        self.desired_connected: bool = False

        # Лимит подряд-неудачных попыток (ре)подключения. После исчерпания драйвер
        # перестаёт реконнектиться (desired_connected=False, reconnect_exhausted=True)
        # и ждёт ручного «Подключить» — иначе при отсутствии железа идёт бесконечный
        # спам connect раз в throttle. 0 = без лимита (старое бесконечное поведение).
        _params = getattr(entry, "params", {}) or {}
        self.max_reconnect_attempts: int = int(_params.get("max_reconnect_attempts", 3))
        self._reconnect_attempts: int = 0
        # Драйвер «сдался»: исчерпал попытки, ждёт ручного подключения (для conn="failed").
        self.reconnect_exhausted: bool = False
        # Метка последней попытки переподключения (часы ``self._clock``); подкласс вправе задать иное начало
        self._last_reconnect: float = 0.0

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Громко отказать классу, у которого ``request_stop`` и ``stop_aware`` не совпадают.

        Менеджер шлёт стоп фазы 1 только драйверам с ``stop_aware``: метод без флага стоп молча не получит, флаг без
        метода даст ``AttributeError`` на каждой остановке. Проверка — при определении класса, для любого вида.
        """
        super().__init_subclass__(**kwargs)
        # Стоп — способность класса: флаг — простой bool, найденный по MRO без вызова дескрипторов (property или
        # дескриптор миксина читался бы с класса как объект и всегда был бы истинным)
        flag = inspect.getattr_static(cls, "stop_aware")
        if type(flag) is not bool:
            raise TypeError(f"{cls.__name__}: stop_aware должен быть bool атрибутом класса, задан {flag!r}")
        if hasattr(cls, "request_stop") != flag:
            raise TypeError(
                f"{cls.__name__}: stop_aware={flag!r}, а метод request_stop "
                f"{'есть' if hasattr(cls, 'request_stop') else 'отсутствует'} — задай stop_aware = True ровно "
                f"драйверу с request_stop"
            )
        cls._check_pause_action()

    @classmethod
    def _check_pause_action(cls) -> None:
        """Громко отказать классу с негодным ``pause_action``: допустимы ``None`` или ``(op, args)``.

        ``op`` — из ``PAUSE_OPS``; при непустом ``OP_SPECS`` класса у операции есть описание с ``immediate=True``
        (пустой ``OP_SPECS`` — тестовые двойники — членство не проверяет). Чтение — без вызова дескрипторов.
        """
        action = inspect.getattr_static(cls, "pause_action")
        if action is None:
            return
        well_formed = isinstance(action, tuple) and len(action) == 2
        if not (well_formed and isinstance(action[0], str) and isinstance(action[1], dict)):
            raise TypeError(f"{cls.__name__}: pause_action — None или кортеж (op: str, args: dict), задан {action!r}")
        op = action[0]
        if op not in PAUSE_OPS:
            raise TypeError(f"{cls.__name__}: pause_action {op!r} вне PAUSE_OPS {sorted(PAUSE_OPS)}")
        specs = inspect.getattr_static(cls, "OP_SPECS")
        if isinstance(specs, tuple) and specs and not any(spec.name == op and spec.immediate is True for spec in specs):
            raise TypeError(f"{cls.__name__}: pause_action {op!r} — в OP_SPECS нет операции {op!r} с immediate=True")

    def _reconnect_due(self) -> bool:
        """Затвор попыток переподключения: True и метка = «сейчас», если прошло ``RECONNECT_THROTTLE_S``.

        Только затвор: счётчик попыток (``_record_reconnect``), сам ``connect`` и замки — у вызывающего драйвера.
        Вызывать из одного потока тика; v2 зовёт под ``_param_lock``.
        """
        now = self._clock()
        if now - self._last_reconnect < self.RECONNECT_THROTTLE_S:
            return False
        self._last_reconnect = now
        return True

    # ------------------------------------------------------------------ #
    # Контракт BaseManager
    # ------------------------------------------------------------------ #

    def initialize(self) -> bool:
        """Инициализация менеджера."""
        self.is_initialized = True
        return True

    def _on_shutdown(self) -> bool:
        """Остановка менеджера."""
        self.disconnect()
        self.is_initialized = False
        return True

    # ------------------------------------------------------------------ #
    # Контракт драйвера (переопределить в подклассах)
    # ------------------------------------------------------------------ #

    @property
    def is_connected(self) -> bool:
        """Установлено ли соединение."""
        return False

    def connect(self) -> bool:
        """Установить соединение. Возвращает True при успехе."""
        raise NotImplementedError

    def disconnect(self) -> None:
        """Закрыть соединение."""
        raise NotImplementedError

    def tick(self, stop_event: Any = None) -> dict | None:
        """Один шаг поллинга -> snapshot или None."""
        raise NotImplementedError

    def call(self, op: str, args: dict) -> dict:
        """Диспетчер операций."""
        return {"status": "error", "message": f"Неизвестная операция: {op!r}"}

    def request_disconnect(self) -> None:
        """«Отключить» нажато (C-29): умолчание — ничего; без ввода-вывода."""
        return None

    def safe_stop(self, deadline: float) -> dict | None:
        """Безопасная остановка прибора до срока (F1s). Умолчание — None: безопасной остановки у вида нет.

        Pre: ``deadline`` — абсолютный ``time.monotonic()``, может быть <= now; зовёт поток исполнителя, не тик
        и не под замками драйвера. Post: ``None``, либо dict со ``status`` в {"ok","error"}; при ``error`` —
        ``code`` из ``spi.SAFE_STOP_CODES``; не бросает. Возврат не позже ``deadline`` плюс время приёма остановки
        прибором (у робота v2 — приём park): приём синхронный и сроком не ограничен; общий срок держит вызывающий.
        Хаб прибор с ответом ``None`` пропускает. Мгновенный стоп нового вида зовётся ``stop`` или ``abort``
        (``PAUSE_OPS``, ``base.py:37``); ``pause_action`` с другим именем (``halt``) -> ``TypeError``
        (``base.py:152-153``).
        """
        return None

    def set_degraded(self) -> bool:
        """Носитель моста отключён. True — драйвер перешёл в деградацию (менеджер публикует ``disconnected``).

        Умолчание — деградации нет (False), без ``disconnect()``: у зависимого на мосте транспорт общий с носителем.
        """
        return False

    def servo_state(self) -> str | None:
        """Состояние серво (2.15a): ``"ready"`` | ``"off"`` | ``"locked"`` или None. Умолчание — None: у вида нет серво.

        Module contract: lite — способность вне Protocol SPI (как ``pause_action``): хаб читает её через ``getattr``,
        драйвер не от базы её может не иметь. Без ввода-вывода и без замков: зовёт поток снимка готовности (~2 Гц),
        а контракт хука ``readiness`` замки запрещает (``Plugins/hub/device_hub/DECISIONS.md``).
        """
        return None

    def park_keep_latched(self) -> bool:
        """Стоит защёлка park, которую снимет START (R215 Д6). Умолчание — False: у вида такой защёлки нет.

        Способность вне Protocol SPI, как ``servo_state``: хаб читает её через ``getattr`` в ``readiness``. Без
        ввода-вывода и без замков (поток снимка готовности). Временная частная вставка серво — уйдёт в драйвер с N7.
        """
        return False

    def on_run_start(self) -> dict | None:
        """Действие драйвера в начале прогона (объявление для 2.15c/2.15d): ответ операции или None — действия нет.

        Умолчание — None. Способность вне Protocol SPI, как ``servo_state``.
        """
        return None

    # ------------------------------------------------------------------ #
    # Stats и snapshot
    # ------------------------------------------------------------------ #

    @property
    def stats(self) -> dict[str, Any]:
        """Снимок диагностических счётчиков."""
        return dict(self._stats)

    def snapshot(self, data: dict | None = None, quality: str | None = None) -> dict:
        """Обёртка snapshot: добавляет quality + ts + stats.

        Args:
            data:    Kind-специфичные данные (None -> пустой dict).
            quality: ``good`` | ``stale`` | ``bad``. Если None — берётся
                     последнее сохранённое значение.

        Returns:
            Полный snapshot: {quality, ts, stats, ...data}.
        """
        if quality is not None:
            self._last_quality = quality
        result: dict[str, Any] = {
            "quality": self._last_quality,
            "ts": time.time(),
            "stats": dict(self._stats),
        }
        if data:
            result.update(data)
        return result

    def _record_ok(self, latency_ms: float = 0.0) -> None:
        """Зафиксировать успешную операцию."""
        self._stats["tx_ok"] += 1
        self._stats["last_latency_ms"] = latency_ms

    def _record_err(self) -> None:
        """Зафиксировать ошибку операции."""
        self._stats["tx_err"] += 1

    def _record_reconnect(self) -> None:
        """Зафиксировать переподключение."""
        self._stats["reconnects"] += 1

    # ------------------------------------------------------------------ #
    # Лимит попыток реконнекта (общий для всех драйверов)
    # ------------------------------------------------------------------ #

    def reset_reconnect(self) -> None:
        """Сбросить счётчик попыток и флаг «сдался».

        Зовётся при успешном connect и при ручном «Подключить» (supervisor),
        чтобы дать драйверу заново полный лимит попыток.
        """
        self._reconnect_attempts = 0
        self.reconnect_exhausted = False

    def _note_reconnect_failed(self) -> bool:
        """Учесть неудачную попытку (ре)подключения.

        Returns:
            True — лимит не исчерпан, можно пытаться дальше.
            False — лимит исчерпан: выставляет ``desired_connected=False`` и
            ``reconnect_exhausted=True``, чтобы драйвер замолчал до ручного
            «Подключить». При ``max_reconnect_attempts <= 0`` — всегда True
            (без лимита, прежнее бесконечное поведение).
        """
        if self.max_reconnect_attempts <= 0:
            return True
        self._reconnect_attempts += 1
        if self._reconnect_attempts >= self.max_reconnect_attempts:
            self.desired_connected = False
            self.reconnect_exhausted = True
            # ЕДИНСТВЕННОЕ громкое уведомление за всю серию. До 2026-08-12
            # исчерпание лимита не логировалось вообще: оператор видел россыпь
            # одинаковых WARNING от попыток, а потом тишину — и не мог отличить
            # «сдались» от «всё наладилось». Живой стенд: 12 строк на одно
            # недоступное устройство и ни одной про итог.
            logger.warning(
                f"устройство {getattr(self.entry, 'id', '?')!r} ({self._transport_addr()}) недоступно — "
                f"сдались после {self._reconnect_attempts} попыток; переподключение прекращено "
                f"до ручного «Подключить»"
            )
            return False
        return True

    def _transport_addr(self) -> str:
        """Адрес устройства для сообщений оператору (best-effort, без падений)."""
        transport = getattr(self.entry, "transport", None) or {}
        if not isinstance(transport, dict):
            return "адрес неизвестен"
        kind = transport.get("type", "?")
        host, port = transport.get("host"), transport.get("port")
        if host:
            unit = transport.get("unit_id")
            tail = f"#unit{unit}" if unit is not None else ""
            return f"{kind}://{host}:{port}{tail}"
        serial_port = transport.get("port_name") or transport.get("serial_port")
        return f"{kind}://{serial_port}" if serial_port else f"{kind}://адрес неизвестен"
