"""``robot_driver_v2.park`` (T5.3e): автомат основной остановки робота v2 в тике драйвера.

Purpose:
    ``ParkMachine`` ведёт принятый ``robot_park``: конец текущей команды или цикла -> простой -> домой -> серво OFF
    (2.15c, ``keep_servo``: серво оставить — SERVO 0 не пишется, итог ``"servo": True``, защёлку снимает и START).
    Единственный писатель ``devices.state.<id>.park``; терминал (``done`` / ``failed``) — сравнением по ``seq``
    (``RobotState.park_end``). Шаги идут в тике драйвера (``guard`` — первой строкой, ``step`` — после TLM), без
    циклов ожидания и ``sleep``: шаг идёт до первого ожидания и выходит. Своих потоков нет.

Public API:
    ``ParkMachine`` (конструктор с колбэками; ``accept``, ``guard``, ``step``, ``abort``, ``fail``;
    ``wait_terminal`` — ожидание итога ``seq`` из чужого потока, T5.3e.5a); ``safe_stop_via_park`` — договор
    драйвера ``safe_stop(deadline)`` поверх park (F1s).

Pre/post:
    R2-S1 (Д6): park ничего не включает и защёлку не обходит. Дома — ``done``; не дома и стоит защёлка — ход домой
    отказан ``RobotState.admit_launch`` и итог ``failed`` с причиной ``TEXT_PARKED``.
    ``accept`` — после ``RobotState.park_begin`` и пометок release / SOFT; ``abort`` из ``request_stop`` —
    после записи стопа (при выключении итог ставит только он). Порядок замков: ``_mlock`` -> замок состояния;
    ``launch_home``, ``servo_off``, ``heartbeat`` — вне ``_mlock``; после их возврата — сверка ``_active`` / ``seq`` /
    выключения. Публикация — под ``_mlock`` (fire-and-forget IPC).

Stability: lite
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from Services.device_hub.drivers.base import logger
from Services.device_hub.drivers.robot_driver_v2.state import ParkView, RobotState
from Services.device_hub.drivers.robot_driver_v2.texts import (
    TEXT_DISCONNECTING,
    TEXT_PARK_DROPPED,
    TEXT_PARK_HOME_ABORTED,
    TEXT_PARK_HOME_FAILED,
    TEXT_PARK_LINK,
    TEXT_PARK_NOT_HOME,
    TEXT_PARK_TIMEOUT,
    TEXT_PARKING,
    _HOME_TOL_DEG,
    _HOME_TOL_MM,
    _PARK_RETRY,
)
from Services.robot_comm.programs import Point

__all__ = ["ParkMachine", "safe_stop_via_park"]

# Выключение процесса: автомат замирает — итог ставит только abort(stop=True) из request_stop после записи стопа
_FREEZE = object()
# Сколько последних терминалов хранит автомат для wait_terminal (ждущий живёт ≤ 33,5 с; на деле 1–2 park за это время)
_TERMINALS_KEPT = 8


def _copy_terminal(value: dict) -> dict:
    """Копия терминала: вложенный ``dropped`` тоже копируется (ждущий не портит память итогов)."""
    out = dict(value)
    if isinstance(out.get("dropped"), dict):
        out["dropped"] = dict(out["dropped"])
    return out


class ParkMachine:
    """Автомат основной остановки одного робота v2 (T5.3e, В2). Драйвер не импортирует: всё через колбэки."""

    def __init__(
        self,
        *,
        state: RobotState,
        clock: Callable[[], float],
        publish: Callable[[dict], None],
        home_point: Callable[[], Point],
        launch_home: Callable[[int], dict],
        servo_off: Callable[[], bool],
        heartbeat: Callable[[], None],
        record_err: Callable[[], None],
        log_id: str,
        keep_servo: bool = False,
    ) -> None:
        # 2.15c: True — шаг "servo" не пишет SERVO 0 (``params.servo_off_on_stop: false``), защёлка park — вида keep
        self._keep_servo = keep_servo
        self._state = state
        self._clock = clock
        self._publish = publish
        self._home_point = home_point
        self._launch_home = launch_home
        self._servo_off = servo_off
        self._heartbeat = heartbeat
        self._record_err = record_err
        self._log_id = log_id
        # Не _lock: имя совпало бы со швом журнала обмена в сторожах тестов (Opus M7)
        self._mlock = threading.Lock()
        # Итоги для ждущих из чужого потока (T5.3e.5a): условие на том же замке, 8 последних терминалов по seq
        self._done = threading.Condition(self._mlock)
        self._terminals: dict[int, dict] = {}
        self._active = False
        self._seq = 0
        self._t0: float | None = None
        self._deadline: float | None = None
        self._step: str | None = None
        self._launched = False
        self._home: str | None = None
        self._last_pub: str | None = None
        self._home_grace = False  # одна проверка позы отложена на тик (TLM мог быть прочитан до DONE)

    # ------------------------------------------------------------------ #
    # Вход и выход
    # ------------------------------------------------------------------ #

    def accept(self, seq: int, timeout_s: float) -> None:
        """Принять park ``seq`` (последний шаг ``_op_park``): сброс полей, публикация ``parking`` / ``activity``.

        park уже закрыт (``abort`` / ``fail`` успели) — выход без записи.
        """
        with self._mlock:
            v = self._state.park_view()
            if not (v.parking and v.seq == seq):
                return
            self._active = True
            self._seq = seq
            self._t0 = self._clock()
            self._deadline = self._t0 + timeout_s
            self._step = "activity"
            self._launched = False
            self._home = None
            self._last_pub = None
            self._home_grace = False
            self._publish_parking_locked()

    def fail(self, seq: int, reason: str) -> None:
        """``_op_park`` упал до ``accept``: терминал ``failed`` этого ``seq``."""
        with self._mlock:
            self._finish_locked(seq, False, reason)

    def abort(self, reason: str, *, stop: bool = False) -> None:
        """Закрыть идущий park (``request_stop`` — ``stop=True``, ``disconnect``). Закрывает и не принятый автоматом.

        При выключении итог ставит только ``request_stop`` (``stop=True``): прочие вызовы — без записи.
        """
        v = self._state.park_view()
        if v.shutdown and not stop:
            return
        if v.parking:
            with self._mlock:
                self._finish_locked(v.seq, False, reason)

    def wait_terminal(self, seq: int, timeout_s: float) -> dict | None:
        """Ждать терминал park ``seq`` не дольше ``timeout_s`` секунд реального времени (T5.3e.5a).

        Pre:
            ``seq`` — номер park этого автомата (из ответа ``robot_park`` или ``park_view().seq``). ``timeout_s``
            — любое число; отрицательное трактуется как 0 (одна проверка без ожидания). Зовут из чужого потока
            (исполнитель команды хаба), не из тика и не под ``_mlock``.
        Post:
            ``None`` — терминала ``seq`` нет к сроку (в том числе ``seq`` неизвестен или вытеснен из памяти
            итогов: хранятся 8 последних терминалов). Иначе — копия значения терминала, ровно та, что
            публикуется в ``devices.state.<id>.park``::

                {"seq": int, "state": "done" | "failed", "step": str,
                 "home": "moved" | "already" | None, "servo": bool | None,
                 "dropped": {"jobs": int, "returns": int},
                 "reason": str | None, "elapsed_s": float | None}

            Терминал, записанный до вызова, возвращается сразу. Сбой публикации терминала итог не отнимает.
            Время ожидания — ``time``/``Condition`` (реальное), не часы автомата: ``FakeClock`` его не двигает.
            Не бросает; состояние автомата не меняет.
        """
        with self._done:
            self._done.wait_for(lambda: seq in self._terminals, timeout=max(0.0, timeout_s))
            found = self._terminals.get(seq)
            return _copy_terminal(found) if found is not None else None

    # ------------------------------------------------------------------ #
    # Тик
    # ------------------------------------------------------------------ #

    def guard(self, connected: bool) -> None:
        """Первая строка тика: причины закрыть park (выключение — замереть). Не бросает."""
        seq: int | None = None
        try:
            with self._mlock:
                v = self._live_view_locked()
                if v is None:
                    return
                seq = self._seq
                reason = self._reason(v, connected)
                if reason is _FREEZE or reason is None:
                    return
                self._finish_locked(seq, False, reason)
        except Exception as exc:
            self._on_error(seq, exc)

    def step(self, telemetry: Mapping[str, Any], free: bool) -> None:
        """Шаги park после TLM и ``poll_errors``, до ``_dispatch``: до первого ожидания. Не бросает."""
        seq: int | None = None
        try:
            while True:
                with self._mlock:
                    v = self._live_view_locked()
                    if v is None:
                        return
                    seq = self._seq
                    reason = self._reason(v, True)
                    if reason is _FREEZE:
                        return
                    if reason is not None:
                        self._finish_locked(seq, False, reason)
                        return
                    call = self._advance_locked(v, telemetry, free)
                    if call == "servo" and self._keep_servo:
                        # 2.15c: серво оставить — SERVO 0 не пишется, итог в той же секции (срез живой, не выключение)
                        self._finish_locked(seq, True, None, keep=True)
                        return
                if call is None:
                    return  # ждать следующего тика или терминал уже поставлен
                if call == "launch":
                    reply = self._launch_home(seq)
                    with self._mlock:
                        if not self._still_mine_locked(seq):
                            return
                        if not self._on_launch_reply_locked(seq, reply):
                            return
                    continue
                # call == "servo"
                self._heartbeat()
                ok = self._servo_off()
                self._heartbeat()
                with self._mlock:
                    if not self._still_mine_locked(seq) or not ok:
                        return  # ok False — выключение: итог ставит abort(stop=True)
                    self._finish_locked(seq, True, None)
                return
        except Exception as exc:
            self._on_error(seq, exc)

    # ------------------------------------------------------------------ #
    # Под _mlock
    # ------------------------------------------------------------------ #

    def _live_view_locked(self) -> ParkView | None:
        """Срез своего живого park; устаревший (закрыт снаружи или начат другой) — ``_active = False``, None."""
        if not self._active:
            return None
        v = self._state.park_view()
        if not (v.parking and v.seq == self._seq):
            self._active = False
            return None
        return v

    def _still_mine_locked(self, seq: int) -> bool:
        """После вызова вне ``_mlock``: тот же park жив и не выключение — иначе выход без записи."""
        if not (self._active and self._seq == seq):
            return False
        return not self._state.park_view().shutdown

    def _reason(self, v: ParkView, connected: bool) -> object:
        """Первая причина закрыть park: выключение (``_FREEZE``), отключение, стоп оператора, связь, срок."""
        if v.shutdown:
            return _FREEZE
        if v.disconnecting:
            return TEXT_DISCONNECTING
        if v.cancel:
            return v.cancel
        if not connected:
            return TEXT_PARK_LINK
        if self._deadline is not None and self._clock() > self._deadline:
            return TEXT_PARK_TIMEOUT
        return None

    def _advance_locked(self, v: ParkView, telemetry: Mapping[str, Any], free: bool) -> str | None:
        """Один переход шага. -> ``"launch"`` / ``"servo"`` (вызов вне ``_mlock``) или None (ждать / терминал)."""
        while True:
            step = self._step
            if step == "activity":
                if v.job_active or v.jog_busy or v.program_active:
                    return None  # программы возврата и смены инструмента доезжают сами (В-1)
                self._set_step_locked("idle")
            elif step == "idle":
                if not free:
                    return None
                self._set_step_locked("home")
            elif step == "home":
                if not self._launched:
                    if self._at_home(telemetry):
                        self._home = "already"
                        self._set_step_locked("servo")
                        continue
                    return "launch"
                if v.program_active:
                    return None
                outcome = v.home_outcome
                if outcome == "done":
                    if self._at_home(telemetry):
                        self._home = "moved"
                        self._set_step_locked("servo")
                        continue
                    if not self._home_grace:
                        self._home_grace = True  # TLM этого тика мог быть прочитан до DONE — ещё один тик
                        return None
                    self._finish_locked(self._seq, False, TEXT_PARK_NOT_HOME)
                    return None
                if outcome == "link":
                    text = TEXT_PARK_LINK  # поток программы дома увидел обрыв раньше guard тика
                elif outcome == "aborted":
                    text = TEXT_PARK_HOME_ABORTED
                else:
                    text = TEXT_PARK_HOME_FAILED
                self._finish_locked(self._seq, False, text)
                return None
            elif step == "servo":
                return "servo"
            else:
                return None

    def _on_launch_reply_locked(self, seq: int, reply: dict) -> bool:
        """Ответ запуска хода домой. -> True: продолжать шаги в этом тике."""
        if reply.get("status") == "ok":
            self._launched = True
            return True  # дальше — ждать конца программы дома (program_active)
        message = reply.get("message")
        if message in _PARK_RETRY:
            return False  # захват занят на миг — повтор следующим тиком
        self._finish_locked(seq, False, str(message))
        return False

    def _at_home(self, telemetry: Mapping[str, Any]) -> bool:
        home = self._home_point()
        return (
            abs(float(telemetry["x_mm"]) - home.x) <= _HOME_TOL_MM
            and abs(float(telemetry["y_mm"]) - home.y) <= _HOME_TOL_MM
            and abs(float(telemetry["z_mm"]) - home.z) <= _HOME_TOL_MM
            and abs(float(telemetry["rz_deg"]) - home.rz) <= _HOME_TOL_DEG
        )

    def _set_step_locked(self, step: str) -> None:
        self._step = step
        self._publish_parking_locked()

    def _publish_parking_locked(self) -> None:
        """``parking`` — только при смене шага и только у живого park."""
        if not self._active or self._last_pub == self._step:
            return
        self._last_pub = self._step
        self._publish(
            {
                "seq": self._seq,
                "state": "parking",
                "step": self._step,
                "home": self._home,
                "servo": None,
                "dropped": None,
                "reason": None,
                "elapsed_s": None,
            }
        )

    def _finish_locked(self, seq: int, ok: bool, reason: str | None, *, keep: bool = False) -> None:
        """Терминал ``seq``: ``park_end`` (сравнить-и-поставить); проиграл — без записи.

        ``keep`` (2.15c) — park оставил серво: ``"servo": True`` в итоге, защёлка вида keep (её снимает START).
        """
        won, jobs, returns = self._state.park_end(seq, ok, keep)
        if not won:
            return
        own = self._seq == seq
        if own:
            self._active = False
        elapsed = round(self._clock() - self._t0, 3) if own and self._t0 is not None else None
        value = {
            "seq": seq,
            "state": "done" if ok else "failed",
            "step": self._step if own else "activity",
            "home": self._home if own else None,
            "servo": (keep if ok else None),
            "dropped": {"jobs": jobs, "returns": returns},
            "reason": reason,
            "elapsed_s": elapsed,
        }
        # До публикации: сбой publish не отнимает итог у ждущих (T5.3e.5a)
        self._terminals[seq] = _copy_terminal(value)
        while len(self._terminals) > _TERMINALS_KEPT:
            del self._terminals[min(self._terminals)]
        self._done.notify_all()
        self._publish(value)
        if ok:
            servo = "серво оставлено" if keep else "серво OFF"
            logger.info(f"робот {self._log_id!r}: основная остановка {seq} выполнена: дом {value['home']}, {servo}")
        else:
            logger.warning(f"робот {self._log_id!r}: основная остановка {seq} не выполнена: {reason}")
        if jobs or returns:
            logger.warning(f"робот {self._log_id!r}: {TEXT_PARK_DROPPED.format(jobs=jobs, returns=returns)}")

    def _on_error(self, seq: int | None, exc: Exception) -> None:
        """Исключение шага: счётчик, лог, ``failed`` этого ``seq`` — кроме выключения (итог ставит request_stop)."""
        self._record_err()
        logger.warning(f"робот {self._log_id!r}: шаг основной остановки прерван: {type(exc).__name__}: {exc}")
        if seq is None:
            return
        try:
            with self._mlock:
                if self._state.park_view().shutdown:
                    return
                self._finish_locked(seq, False, f"{type(exc).__name__}: {exc}")
        except Exception as fin_exc:
            self._record_err()
            logger.warning(f"робот {self._log_id!r}: итог основной остановки не записан: {type(fin_exc).__name__}")


# --------------------------------------------------------------------------------------------------
# safe_stop (F1s)
# --------------------------------------------------------------------------------------------------


def safe_stop_via_park(
    call: Callable[[str, dict], dict],
    current_seq: Callable[[], int],
    wait: Callable[[int, float], dict | None],
    deadline: float,
) -> dict:
    """Безопасная остановка робота v2 (F1s, Д3): park и ожидание своего итога до ``deadline``.

    ``call`` / ``current_seq`` / ``wait`` — вызываемые драйвера (``call``, ``park_current_seq``, ``park_wait``);
    ``deadline`` — абсолютный ``time.monotonic()``, может быть <= now. Блокирующая: зовут из потока исполнителя,
    не из тика и не под ``_mlock``, как ``wait_terminal``. Время — реальное (``time.monotonic()``): часы драйвера
    (``FakeClock``) здесь не годятся, ``park_wait`` ждёт реальное время.
    Логика: ``deadline`` не впереди (прошёл, равен now, ``NaN``, ``-inf``) — park не зовём (код
    ``device.safe_stop.deadline``); ``call("park")`` принят — ждём его ``seq``; отказ «идёт основная остановка
    робота» — присоединяемся к ``current_seq()`` (вторая запись PARK на провод не уходит); иной отказ —
    ``device.safe_stop.refused``. Итога нет к сроку — ``...deadline`` (park идёт дальше своим сроком); ``done``
    — ``{"status": "ok"}``; ``failed`` — ``...park_failed``. Любое исключение — ``device.safe_stop.error`` и
    запись в лог, наружу не бросает.

    Сроки: park идёт со своим сроком (``params.park_timeout_s``, иначе 30 с), от ``deadline`` он не зависит.
    Возврат — не позже ``deadline`` плюс время приёма park: приём (``call``) синхронный и сроком не ограничен,
    своего потока здесь нет — общий срок держит вызывающий. Один ``wait`` — не дольше 60 с, поэтому при
    ``deadline`` дальше 60 с ответ ``...deadline`` придёт раньше срока.
    """
    try:
        if not deadline > time.monotonic():  # прошёл, равен, NaN, -inf
            return {
                "status": "error",
                "code": "device.safe_stop.deadline",
                "message": "срок safe_stop уже вышел",
            }
        reply = call("park", {})  # срок park — свой, не остаток safe_stop
        if reply.get("accepted") is True:
            seq = reply["seq"]
        elif reply.get("message") == TEXT_PARKING:
            seq = current_seq()
        else:
            return {
                "status": "error",
                "code": "device.safe_stop.refused",
                "message": str(reply.get("message")),
            }
        # остаток — после приёма park; потолок 60 с: +inf и 1e12 в Condition дают OverflowError
        value = wait(seq, min(60.0, max(0.0, deadline - time.monotonic())))
        if value is None:
            return {
                "status": "error",
                "code": "device.safe_stop.deadline",
                "message": "срок safe_stop вышел, park прибора идёт дальше",
            }
        if value["state"] == "done":
            return {"status": "ok"}
        return {
            "status": "error",
            "code": "device.safe_stop.park_failed",
            "message": value["reason"] or "",
        }
    except Exception as exc:
        logger.exception(f"safe_stop прервано исключением драйвера: {type(exc).__name__}: {exc}")
        return {
            "status": "error",
            "code": "device.safe_stop.error",
            "message": f"{type(exc).__name__}: {exc}",
        }
