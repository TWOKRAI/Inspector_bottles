"""VfdDriver — драйвер ПЧ INVT GD20 для device_hub.

Порт семантики из Plugins/control/vfd_control (poll + ensure_alive + команды).

DRAW-gating (У4): если носитель-робот (bridge) в режиме DRAW, Lua не обслуживает
VFD_FLAG -> heartbeat замёрзнет -> ложный VfdBridgeStaleError. Вместо poll
возвращаем snapshot quality=stale, reason="carrier busy".

Замок на время рисования (C-125): пока носитель в режиме DRAW или идёт рисование,
``run`` / ``set_freq`` не пишутся в ПЧ и отвечают отказом; ``stop`` пишется всегда,
ответ помечен ``deferred`` (прошивка исполнит его после рисования).

Для tcp-транспорта (будущий прямой RTU) carrier'а нет — poll всегда, замка нет.

Стоп на мосте (F1b): запись стопа ждёт замок носителя не дольше ``_BRIDGE_STOP_LOCK_TIMEOUT_S``. Стоп считается
подтверждённым, только когда запись вернула истину. Иначе ответ ``stop_unconfirmed`` и состояние «стоп ждёт записи»:
``run`` / ``set_freq`` отклоняются, такт пишет отложенный стоп первым делом, пауза не подтверждается.
"""

from __future__ import annotations

import threading
from typing import Any

from multiprocess_framework.modules.logger_module import get_std_logger
from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.spi import STOP_UNCONFIRMED_CODE, VFD_OPS
from Services.modbus.sdk.errors import ModbusBusyError

logger = get_std_logger(__name__)

# Минимальный интервал между попытками (ре)подключения VFD, сек
_VFD_RECONNECT_THROTTLE_SEC = 3.0

# Тексты замка. Постоянные (без значения частоты): уходят в лог CommandManager и на вкладку ПЧ.
_TEXT_DRAW_REFUSAL = "ПЧ: робот в режиме DRAW (идёт рисование), команда не отправлена"
_TEXT_DRAW_STOP_DEFERRED = "ПЧ: стоп записан, но может исполниться только после рисования"

# Срок ожидания замка носителя для записи стопа на мосте, с (F1b, Д3): дольше стоп чужой обмен не ждёт.
_BRIDGE_STOP_LOCK_TIMEOUT_S = 0.2


class VfdDriver(BaseDeviceDriver):
    """Драйвер ПЧ: run/stop/set_freq/reset_fault + poll-зеркало.

    Args:
        entry:          DeviceEntry с kind=vfd.
        protocol:       DeviceProtocol (gd20_bridge / gd20_direct).
        resolve_device: Функция (id) -> driver для получения носителя (bridge).
        transport:      Инъекция RegisterTransport для тестов.
        clock/sleep:    Инъекция времени.
    """

    kind = "vfd"
    OP_SPECS = VFD_OPS  # описания операций _OPS (SPI хаба)
    pause_action = ("stop", {})  # ОСТАНОВИТЬ: стоп ПЧ (ADR-DH-015)
    RECONNECT_THROTTLE_S = _VFD_RECONNECT_THROTTLE_SEC

    def __init__(
        self,
        entry: Any,
        protocol: Any = None,
        *,
        resolve_device: Any = None,
        transport: Any = None,
        clock: Any = None,
        sleep: Any = None,
    ) -> None:
        super().__init__(entry, protocol, clock=clock, sleep=sleep)
        self._resolve_device = resolve_device
        self._injected_transport = transport
        self._vfd_client: Any = None
        # Последняя заданная частота клиента: переживает его пересоздание в connect() после disconnect/set_degraded.
        self._last_freq: float | None = None
        self._bridge_alive: bool = False
        self._handoff_heartbeat: int | None = None

        # Параметры из entry.params.
        # Приоритет — всегда робот. ПЧ управляется/читается В ОСНОВНОМ ПО ЗАПРОСУ:
        # дефолт poll_interval_s=0 = фоновый poll ВЫКЛЮЧЕН (статус из ответов
        # команд run/set_freq/get_status). Фоновый пульс VFD_FLAG перехватывал бы
        # единственный Motion-цикл робота — голод servo/движения. Чтобы включить
        # редкий keep-alive — задать poll_interval_s>0 в params устройства.
        self._poll_interval_s: float = float(entry.params.get("poll_interval_s", 0.0))
        # -inf: первый запрошенный poll не троттлится (как _last_reconnect).
        self._last_poll: float = float("-inf")

        # НР-2: throttle для reconnect при desired=True + not connected.
        # -inf чтобы первая попытка прошла сразу (аналог robot_driver).
        self._last_reconnect: float = float("-inf")

        # F1b, Д10: «стоп ждёт записи» и номер последнего запроса стопа. Потоки: приём команд, пауза, такт, device_io.
        # Замок держится только на чтении/смене полей, НИКОГДА во время обмена с носителем.
        self._stop_state_lock = threading.Lock()
        self._stop_seq: int = 0
        self._stop_pending: bool = False
        self._stop_pending_text: str | None = None

    # ------------------------------------------------------------------ #
    # Соединение
    # ------------------------------------------------------------------ #

    @property
    def is_connected(self) -> bool:
        """ПЧ подключён, если его транспорт (мост) подключён."""
        if self._vfd_client is not None:
            return self._vfd_client.is_connected
        return False

    # F1b: свойства перекрывают атрибуты класса ``BaseDeviceDriver`` (хаб читает их через ``getattr``).

    @property
    def stop_write_pending(self) -> bool:  # type: ignore[override]
        """Стоп пытались записать и не смогли: ждёт записи (такт, повторная пауза, прямой ``stop``)."""
        return self._stop_pending

    @property
    def stop_unconfirmed(self) -> bool:  # type: ignore[override]
        """Для health плагина: то же, что «стоп ждёт записи»."""
        return self._stop_pending

    @property
    def stop_unconfirmed_text(self) -> str | None:  # type: ignore[override]
        """Причина незаписанного стопа (текст T из ``_op_stop``) или ``None``."""
        return self._stop_pending_text

    @property
    def stop_without_link(self) -> bool:  # type: ignore[override]
        """Пауза шлёт стоп этому ПЧ и без связи: мост И прибор хотят подключённым (решение 5 владельца, Д14)."""
        return self._is_bridge() and bool(self.desired_connected)

    def connect(self) -> bool:
        """Создать VfdClient поверх транспорта (bridge -> носитель, tcp -> own).

        н7: транспорт получается исключительно через build_transport, который
        валидирует kind носителя и цикл. TransportBuildError -> quality=bad +
        сообщение в last_error (через _record_err и пробрасывание исключения).
        """
        if self._vfd_client is not None:
            return self._vfd_client.is_connected

        from Services.device_hub.errors import TransportBuildError

        try:
            transport = self._get_transport()
        except TransportBuildError:
            # Понятная ошибка: носитель не существует / не robot / цикл
            self._last_quality = "bad"
            self._record_err()
            raise  # Пусть caller (DeviceManager.connect) логирует
        if transport is None:
            self._last_quality = "bad"
            return False

        from Services.vfd_comm import VfdClient, VfdConfig

        register_map = None
        if self.protocol is not None:
            register_map = self.protocol.register_map

        vfd_config = VfdConfig.from_dict(self.entry.params)

        kwargs: dict[str, Any] = {}
        if register_map is not None:
            kwargs["register_map"] = register_map
        # Память последней частоты переживает пересоздание клиента (реконнект).
        kwargs["last_freq"] = self._last_freq

        self._vfd_client = VfdClient(transport, vfd_config, **kwargs)
        self._handoff_heartbeat = None

        # VFD не имеет собственного connect — делегирует транспорту
        connected = self._vfd_client.is_connected
        self._last_quality = "good" if connected else "bad"
        return connected

    def confirm_handoff(self) -> bool:
        """Проверить сам ПЧ через новый транспорт даже при выключенном фоновом опросе."""
        client = self._vfd_client
        if client is None or not client.is_connected or self.stop_write_pending or self.stop_unconfirmed:
            return False
        status = client.poll()
        self._record_ok()
        if self._is_bridge():
            client.ensure_alive()
            # Первый опрос даёт исходную метку. Перед открытием того же кандидата
            # нужна смена метки, даже если обычный лимит пропусков ещё не исчерпан.
            if status.heartbeat is None or status.heartbeat == self._handoff_heartbeat:
                return False
            self._handoff_heartbeat = status.heartbeat
        return client is self._vfd_client and client.is_connected and not status.has_fault

    def disconnect(self) -> None:
        """VFD не владеет соединением — просто отпускаем клиента (последняя частота сохраняется в драйвере).

        Явное отключение снимает «стоп ждёт записи» (Д9); если стоп ждал записи — WARNING в лог.
        """
        self._remember_last_freq()
        self._vfd_client = None
        self._last_quality = "bad"
        with self._stop_state_lock:
            self._stop_seq += 1  # исход записи, начатой раньше отключения, состояние уже не меняет
            was_pending = self._stop_pending
            self._stop_pending = False
            self._stop_pending_text = None
        if was_pending:
            logger.warning("ПЧ %s: незаписанный стоп снят отключением ПЧ", self.entry.id)

    def set_degraded(self) -> bool:
        """Перевести в деградированное состояние (носитель отключился); True — деградация наступила."""
        self._remember_last_freq()
        self._vfd_client = None
        self._last_quality = "bad"
        self._bridge_alive = False
        return True

    # ------------------------------------------------------------------ #
    # Tick
    # ------------------------------------------------------------------ #

    def tick(self, stop_event: Any = None) -> dict | None:
        """Один шаг: reconnect при desired + not connected, DRAW-gating, poll.

        НР-2 ревью Fable: если desired_connected=True но VFD не подключён
        (напр. носитель-робот был offline при первом connect), пытаемся
        (ре)подключиться через build_transport с throttle. Это позволяет
        bridged-VFD автоматически подняться когда робот-носитель появится.

        F1b, Д8: первым делом, раньше «poll выключен», «носитель занят» и троттлинга, дописывается отложенный стоп
        (сознательное исключение из «приоритета у робота»). Без связи — переподключение как раньше.
        """
        if self._stop_pending and self._vfd_client is not None and self.is_connected:
            self._tick_write_pending_stop()
            return None
        if self._vfd_client is None or not self.is_connected:
            if not self.desired_connected:
                return self.snapshot(quality="bad")
            # НР-2: throttled reconnect — пробуем (ре)подключиться
            return self._attempt_reconnect()

        # ПЧ — в основном ПО ЗАПРОСУ: при poll_interval_s <= 0 фоновый poll
        # выключен полностью. Статус приходит из ответов команд (run/set_freq/
        # get_status сами поллят зеркало). Mailbox робота в фоне НЕ дёргаем —
        # приоритет всегда у робота (энкодер/движение).
        if self._poll_interval_s <= 0:
            return None

        # Приоритет робота: пока носитель занят (DRAW либо движение/доставка
        # задания), НЕ дёргаем mailbox ПЧ — иначе handle_vfd перехватит Motion-цикл.
        if self._is_carrier_busy():
            return self.snapshot(
                data={"reason": "carrier busy", "bridge_alive": self._bridge_alive},
                quality="stale",
            )

        # Throttle poll
        now = self._clock()
        if now - self._last_poll < self._poll_interval_s:
            return None
        self._last_poll = now

        try:
            t0 = self._clock()
            status = self._vfd_client.poll()
            latency = (self._clock() - t0) * 1000
            self._record_ok(latency)
        except Exception:
            self._record_err()
            return self.snapshot(quality="bad")

        # Проверка живости моста
        try:
            self._vfd_client.ensure_alive()
            self._bridge_alive = True
        except Exception:
            self._bridge_alive = False

        return self.snapshot(
            data={**status.to_dict(), "bridge_alive": self._bridge_alive},
            quality="good" if self._bridge_alive else "stale",
        )

    # ------------------------------------------------------------------ #
    # Call — диспетчер операций ПЧ
    # ------------------------------------------------------------------ #

    def call(self, op: str, args: dict) -> dict:
        """Диспетчер операций ПЧ."""
        handler = self._OPS.get(op)
        if handler is None:
            return {"status": "error", "message": f"Неизвестная операция ПЧ: {op!r}"}
        try:
            return handler(self, args)
        except Exception as exc:
            self._record_err()
            return {"status": "error", "message": str(exc)}

    def _op_run(self, args: dict) -> dict:
        if self._stop_pending:
            return self._run_refusal()
        if self._is_draw_locked():
            return _draw_refusal()
        # Контракт плагина (cmd_vfd_run) и GUI-presenter шлют freq_hz/direction;
        # старые тесты драйвера — freq/reverse. Принимаем оба (freq_hz приоритет).
        freq = args.get("freq_hz", args.get("freq"))
        reverse = bool(args.get("reverse", args.get("direction", 0)))
        self._vfd_client.run(
            float(freq) if freq is not None else None,
            reverse=reverse,
        )
        self._record_ok()
        return {"status": "ok", "freq_hz": freq, "reverse": reverse}

    def _op_set_freq(self, args: dict) -> dict:
        if self._stop_pending:
            return self._run_refusal()
        if self._is_draw_locked():
            return _draw_refusal()
        # GUI-presenter шлёт freq_hz (контракт cmd_vfd_set_freq); старые тесты — hz.
        raw = args.get("freq_hz", args.get("hz"))
        if raw is None:
            return {"status": "error", "message": "freq_hz обязателен"}
        hz = float(raw)
        self._vfd_client.set_freq(hz)
        self._record_ok()
        return {"status": "ok", "hz": hz}

    def _op_stop(self, _args: dict) -> dict:
        # Сначала запись: «Стоп» проходит всегда, состояние носителя влияет только на ответ.
        with self._stop_state_lock:
            self._stop_seq += 1  # Д10: прямой стоп берёт новый номер запроса
            seq = self._stop_seq
        text = self._write_stop()
        self._finish_stop(seq, text)
        if text is not None:
            self._record_err()
            return _unconfirmed_reply(text)
        self._record_ok()
        try:
            locked = self._is_draw_locked()
        except Exception as exc:
            # Стоп уже записан — в ошибку его не превращаем. Состояние носителя неизвестно: предупреждаем.
            logger.warning("ПЧ %s: не прочитано состояние носителя после стопа: %s", self.entry.id, exc)
            locked = True
        if locked:
            return {"status": "ok", "deferred": True, "message": _TEXT_DRAW_STOP_DEFERRED}
        return {"status": "ok"}

    def _op_reset_fault(self, _args: dict) -> dict:
        with self._stop_state_lock:
            seq = self._stop_seq  # Д10: сброс аварии пишет RUN=0 и читает текущий номер запроса
        ok = self._vfd_client.reset_fault()
        self._record_ok()
        if ok:
            self._finish_stop(seq, None)  # Д9: удачная запись RUN=0 снимает «стоп ждёт записи»
        return {"status": "ok"}

    def recovery_session(self):
        return self._vfd_client if self.is_connected else None

    def stationary(self) -> bool:
        if self._stop_pending or self._is_draw_locked() or self._is_carrier_busy():
            return False
        status = self._vfd_client.poll()
        return status.running is False and status.out_freq_hz == 0 and not self._stop_pending

    def _op_get_status(self, _args: dict) -> dict:
        status = self._vfd_client.poll()
        self._record_ok()
        return {
            "status": "ok",
            "vfd": status.to_dict(),
            "bridge_alive": self._bridge_alive,
        }

    _OPS: dict[str, Any] = {
        "run": _op_run,
        "set_freq": _op_set_freq,
        "stop": _op_stop,
        "reset_fault": _op_reset_fault,
        "get_status": _op_get_status,
    }

    # ------------------------------------------------------------------ #
    # Reconnect (НР-2)
    # ------------------------------------------------------------------ #

    def _attempt_reconnect(self) -> dict:
        """Throttled reconnect при desired=True + not connected.

        Возвращает snapshot: quality=bad + reason при неудаче.
        Не спамит connect каждый тик — throttle через _last_reconnect.
        """
        if not self._reconnect_due():
            return self.snapshot(
                data={"reason": "ожидание повторного подключения"},
                quality="bad",
            )
        self._record_reconnect()
        try:
            ok = self.connect()
        except Exception:
            ok = False
        if ok:
            self.reset_reconnect()
            return self.snapshot(quality="good")
        # Лимит попыток: после исчерпания «сдаёмся» (desired_connected=False) —
        # tick перестанет звать _attempt_reconnect, возобновление ручным «Подключить».
        if not self._note_reconnect_failed():
            return self.snapshot(
                data={"reason": "попытки подключения исчерпаны — нажмите «Подключить»"},
                quality="bad",
            )
        return self.snapshot(
            data={"reason": "носитель не готов или транспорт недоступен"},
            quality="bad",
        )

    # ------------------------------------------------------------------ #
    # Запись стопа (F1b)
    # ------------------------------------------------------------------ #

    def _write_stop(self) -> str | None:
        """Одна запись стопа тем же путём для прямого ``stop`` и такта: ``None`` — записан, иначе текст T (Д4).

        Клиент есть — запись пытаются ВСЕГДА (``is_connected`` заранее не смотрим: после обрыва стоп через мост ещё
        пишется). Не бросает. На мосте замок носителя ждётся не дольше ``_BRIDGE_STOP_LOCK_TIMEOUT_S``.
        """
        client = self._vfd_client
        if client is None:
            return _stop_text(self.entry.id, "нет связи с мостом")
        try:
            if self._is_bridge():
                ok = client.stop(lock_timeout_s=_BRIDGE_STOP_LOCK_TIMEOUT_S)
            else:
                ok = client.stop()  # прямой ПЧ: у него свой замок, носитель его не занимает
        except ModbusBusyError:
            return _stop_text(self.entry.id, "мост занят")
        except Exception as exc:
            logger.warning("ПЧ %s: запись стопа не прошла: %s", self.entry.id, exc)
            return _stop_text(self.entry.id, "запись не прошла")
        if not ok:
            return _stop_text(self.entry.id, "запись не прошла")
        return None

    def _finish_stop(self, seq: int, text: str | None) -> None:
        """Итог записи стопа: ``None`` — снять «стоп ждёт записи», иначе поставить его с причиной ``text``.

        Состояние меняет только запрос с номером, который всё ещё последний (Д10). Отказ прибора, который
        оператор не хочет подключённым (``desired_connected`` ложь), состояния не ставит (Д5).
        """
        with self._stop_state_lock:
            if seq != self._stop_seq:
                return
            if text is None:
                self._stop_pending = False
                self._stop_pending_text = None
            elif self.desired_connected:
                self._stop_pending = True
                self._stop_pending_text = text

    def _tick_write_pending_stop(self) -> None:
        """Такт: дописать отложенный стоп (Д8). Удача снимает ожидание и пишет INFO; неудача оставляет всё как есть."""
        try:
            with self._stop_state_lock:
                seq = self._stop_seq  # такт читает текущий номер запроса, нового не берёт
            text = self._write_stop()
            if text is not None:
                self._record_err()
                return
            with self._stop_state_lock:
                latest = seq == self._stop_seq
            self._finish_stop(seq, None)
            self._record_ok()
            if latest:
                logger.info("ПЧ %s: отложенный стоп записан", self.entry.id)
        except Exception:
            logger.exception("ПЧ %s: такт не записал отложенный стоп", self.entry.id)

    def _run_refusal(self) -> dict:
        """Отказ ``run`` / ``set_freq``, пока стоп ждёт записи (Д11): раньше проверки DRAW, в ПЧ ничего не пишется."""
        return _unconfirmed_reply(_stop_text(self.entry.id, "пуск отклонён"))

    def _is_bridge(self) -> bool:
        """Транспорт ПЧ — мост через носитель (у ``tcp`` / ``rtu`` свой замок)."""
        return self.entry.transport.get("type", "") == "bridge"

    # ------------------------------------------------------------------ #
    # Служебное
    # ------------------------------------------------------------------ #

    def _remember_last_freq(self) -> None:
        """Забрать память частоты у клиента перед тем, как его отпустить.

        Клиент — источник истины, включая ``None`` (после ``reset_fault`` память пуста: устаревшую частоту драйвера
        не оставляем). Клиента нет (повторный disconnect) — память драйвера не меняется.
        """
        if self._vfd_client is None:
            return
        self._last_freq = self._vfd_client.last_freq

    def _get_transport(self) -> Any:
        """Получить RegisterTransport: инъекция или build_transport (единый путь, н7).

        Ранее bridge резолвился напрямую через resolve_device, минуя валидацию
        в build_transport (_build_bridge: проверка kind носителя, цикл, None-transport).
        Теперь все типы (bridge/tcp/rtu) проходят через build_transport, который
        кидает TransportBuildError с понятным сообщением — silent-None исключён.
        """
        if self._injected_transport is not None:
            return self._injected_transport

        from Services.device_hub.errors import TransportBuildError
        from Services.device_hub.transports import build_transport

        try:
            return build_transport(self.entry, self._resolve_device or (lambda _: None))
        except TransportBuildError:
            # Пробрасываем как есть — caller (connect) обработает и вернёт quality=bad
            raise

    def _carrier(self) -> Any:
        """Робот-носитель моста; ``None`` — транспорт не bridge или носитель не найден."""
        if self.entry.transport.get("type", "") != "bridge":
            return None
        bridge_id = self.entry.transport.get("bridge", "")
        if not bridge_id or self._resolve_device is None:
            return None
        return self._resolve_device(bridge_id)

    def _is_draw_locked(self) -> bool:
        """Замок команд: носитель в режиме DRAW или идёт рисование (режим могли увести из ``draw``).

        Читается при каждой команде. ``busy`` (движение, доставка задания) не блокирует.
        ``getattr``: у носителя без режимов (``RobotDriverV2``) этих атрибутов нет.
        """
        carrier = self._carrier()
        if carrier is None:
            return False
        return getattr(carrier, "mode", None) == "draw" or bool(getattr(carrier, "drawing", False))

    def _is_carrier_busy(self) -> bool:
        """Занят ли носитель-робот: режим DRAW либо движение/доставка задания.

        Пока носитель busy, фоновый poll ПЧ пропускается (приоритет робота).
        Для tcp/rtu (прямое подключение без моста) — носителя нет, poll всегда.
        """
        carrier = self._carrier()
        if carrier is None:
            return False  # tcp/rtu или носителя нет — poll всегда

        if getattr(carrier, "mode", "cvt") == "draw":
            return True
        return bool(getattr(carrier, "busy", False))


def _stop_text(device_id: str, reason: str) -> str:
    """Текст T ответа «стоп не подтверждён» (Д4, Д11)."""
    return f"ПЧ {device_id}: стоп не подтверждён — {reason}"


def _unconfirmed_reply(text: str) -> dict:
    """Ответ ``stop_unconfirmed``: ``error`` дублирует ``message`` (CommandManager читает ``reason`` / ``error``)."""
    return {"status": "error", "code": STOP_UNCONFIRMED_CODE, "message": text, "error": text}


def _draw_refusal() -> dict:
    """Отказ замка: ``error`` дублирует ``message`` — CommandManager пишет в лог ``reason`` / ``error``."""
    return {"status": "error", "message": _TEXT_DRAW_REFUSAL, "error": _TEXT_DRAW_REFUSAL}
