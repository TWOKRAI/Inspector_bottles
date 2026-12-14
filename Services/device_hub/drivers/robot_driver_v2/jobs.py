"""``robot_driver_v2.jobs`` (T5.3f f2).

Purpose:
    Задания и возвраты драйвера робота Delta v2 (T3.7): дренаж очередей тиком, операции постановки.

Stability: lite
"""

from __future__ import annotations

from typing import Any

from Services.device_hub.drivers.base import logger
from Services.device_hub.drivers.robot_driver_v2.args import _BadArgs, _check_wire, _coord, _whole
from Services.device_hub.drivers.robot_driver_v2.state import _Job, _Place, _Return
from Services.device_hub.drivers.robot_driver_v2.texts import (
    TEXT_BAD_JOB_ARGS,
    TEXT_BAD_RETURN_ARGS,
    TEXT_JOB_NOT_REQUEUED,
    TEXT_RETURN_NOT_REQUEUED,
    _BUSY_REPLIES,
    _NOT_CONNECTED,
    _PARKED,
)
from Services.device_hub.drivers.robot_driver_v2.tlm import _parse_tlm
from Services.robot_comm.core.client_v2 import AdmissionRevoked, RobotClientV2, SessionChanged
from Services.robot_comm.core.params_v2 import to_eng
from Services.robot_comm.core.protocol_v2 import ERR, STOP_LEVEL
from Services.robot_comm.errors import RobotCommandError, RobotNak, RobotTimeout
from Services.robot_comm.programs import Point

__all__ = ["JobMixin", "_JobStopped"]


class _JobStopped(Exception):
    """``stop_event`` хаба взведён, пока тик ждёт завершения задания (DESIGN п.5)."""


class JobMixin:
    """Миксин ``RobotDriverV2``: очереди заданий и возвратов (дренаж тиком, постановка).

    Без ``__init__`` и полей: читает атрибуты драйвера ``RobotDriverV2``.
    Поля и атрибуты базы: ``_pick_lead_mm``, ``_state``, ``_values``, ``entry``, ``jobs_done``, ``jobs_failed``,
        ``jobs_sent``.
    Методы соседей: ``_admission``, ``_admitted_as``, ``_link_lost``, ``_publish_error``, ``_read_tlm``,
        ``_record_err``, ``_record_ok``, ``_spawn_fn``, ``_stop_and_wait``, ``_stop_latched``, ``is_connected``,
        ``start_return``.
    """

    def _dispatch(self, client: RobotClientV2, free: bool, stop_event: Any) -> None:
        """Одно действие за тик (DESIGN п.4): возврат из очереди, иначе задание. Обе ветки требуют ``free``.

        «Захват свободен» и взятие задания — один переход ``take_next_action``: ``job_active`` ставится ДО
        ``cvt_job``, поэтому ``jog_hold`` / ``start_program`` между проверкой и записью видят ``_BUSY_JOB`` (R7).
        """
        if not free:
            return
        item, job = self._state.take_next_action()
        if item is not None:
            self._start_next_return(item)
        elif job is not None:
            self._run_next_job(client, job, stop_event)

    def _run_next_job(self, client: RobotClientV2, job: _Job, stop_event: Any) -> None:
        """CVT_JOB + ожидание завершения в потоке тика (R1); пульс — ``on_poll``. Исключения из тика не выходят."""
        x, y, z, ecap, place, session, operation = _Job(*job)
        revoked = operation.revoked if operation is not None else None
        terminal, reason = "unknown", "execution.interrupted"
        # 2.15a (ревью, B): такт, занятый заданием, кормит состояние серво из каждого чтения TLM ожидания. Метка —
        # ДО чтения, чьё значение пишется: первая — до wait_done, следующая — в конце on_poll (чтение идёт после)
        servo_mark = [0]

        def on_poll(tlm: Any) -> None:
            self._state.servo_tlm_put(servo_mark[0], _parse_tlm(tlm)[0]["servo"])
            servo_mark[0] = self._state.servo_mark()
            if stop_event is not None and stop_event.is_set():
                raise _JobStopped
            client.kick_heartbeat()

        try:
            flags = (1 if z != 0.0 else 0) | (2 if place is not None else 0)
            if place is not None:
                px, py, pz, turn = place
                prz = to_eng("P_PICK_RZ", self._values["P_PICK_RZ"]) + turn  # R3: v2 забирает под P_PICK_RZ
            else:
                px = py = pz = prz = 0.0
            try:
                if revoked is not None and revoked.is_set():
                    terminal, reason = "cancelled", "admission.closed"
                    return
                with (
                    self._admitted_as(session, revoked=revoked),
                    self._exchange_log.job(operation.key if operation else ""),
                ):
                    res = client.cvt_job(ecap & 0xFFFFFFFF, x, y, z, flags, px, py, pz, prz)
            except RobotNak as exc:
                if exc.errno != ERR["E_BUSY"]:
                    terminal, reason = "refused", "device.nak"
                    raise
                terminal = ""
                if not self._state.requeue_job(job):  # робот занят — повтор следующим тиком (паритет v1)
                    self._report_not_requeued(TEXT_JOB_NOT_REQUEUED)
                return
            self._state.outcome(operation, "sent", cmd_seq=res.seq)
            self.jobs_sent += 1
            servo_mark[0] = self._state.servo_mark()  # строкой перед wait_done: первое чтение TLM — после неё
            client.wait_done(res.seq, on_poll=on_poll)
            self._state.outcome(operation, "done", cmd_seq=res.seq)
            terminal = ""
            self.jobs_done += 1
            self._record_ok()
        except (RobotTimeout, _JobStopped) as exc:
            self.jobs_failed += 1
            try:
                # R9: HARD (SOFT на CVT отложился бы до точки захвата). Останов хаба — через защёлку без эха (H1):
                # стоп процесса уже записал HARD этому заданию; таймаут задания — стоп с эхом, как раньше
                if isinstance(exc, _JobStopped):
                    self._stop_latched(STOP_LEVEL["HARD"])
                else:
                    self._stop_and_wait(STOP_LEVEL["HARD"])
            except Exception as stop_exc:
                self._record_err()
                logger.warning(f"робот {self.entry.id!r}: стоп задания не доставлен: {type(stop_exc).__name__}")
            text = "останов хаба" if isinstance(exc, _JobStopped) else str(exc)
            self._publish_error(f"задание прервано: {text}")
        except AdmissionRevoked:
            terminal, reason = "cancelled", "admission.closed"
            self.jobs_failed += 1
        except (RobotNak, RobotCommandError) as exc:
            self.jobs_failed += 1  # RobotAborted — подкласс RobotCommandError; задание теряется (паритет v1)
            self._publish_error(exc.text)
        except ValueError as exc:
            self.jobs_failed += 1  # R8: аргумент вне провода — не обрыв связи
            self._publish_error(f"задание не отправлено: {exc}")
        except SessionChanged as exc:
            terminal, reason = "cancelled", "connection.changed"
            # Сеанс сменился после допуска: на провод ничего не ушло. _link_lost не зовём — он закрыл бы уже новое
            # соединение
            self.jobs_failed += 1
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: задание принято до обрыва связи: {exc}")
            self._publish_error(f"задание не отправлено: {exc}")
        except Exception as exc:
            self.jobs_failed += 1
            self._record_err()
            logger.warning(f"робот {self.entry.id!r}: задание прервано сбоем связи: {type(exc).__name__}: {exc}")
            self._link_lost()  # урок fd5c003e8: сырой OSError оставляет is_connected == True
        finally:
            if terminal:
                self._state.outcome(operation, terminal, reason)
            self._state.job_finished()

    def _start_next_return(self, item: tuple[float, float, float]) -> None:
        """Возврат, взятый тиком из очереди, — программой ``return_slot`` на потоке исполнителя (R2, DESIGN п.6)."""
        x, y, z, session, operation = _Return(*item)
        if operation is not None and operation.revoked.is_set():
            self._state.outcome(operation, "cancelled", "admission.closed")
            return
        v = self._values
        slot = Point(
            name="return_slot",
            x=x,
            y=y,
            z=z if z != 0.0 else to_eng("P_PLACE_Z", v["P_PLACE_Z"]),
            rz=to_eng("P_PICK_RZ", v["P_PICK_RZ"]),
            hand=int(v["P_HAND"]),
        )
        try:
            with self._admitted_as(session):  # поток программы возьмёт это значение в _launch
                res = self.start_return(slot, operation=operation) if operation is not None else self.start_return(slot)
        except Exception as exc:  # H2: возврат не теряется молча — отказ считается и виден
            res = {"status": "error", "message": str(exc)}
        if res.get("status") == "ok":
            return
        if res in _BUSY_REPLIES:
            if not self._state.requeue_return(item):  # захват перехвачен между секциями — повтор следующим тиком
                self._report_not_requeued(TEXT_RETURN_NOT_REQUEUED)
            return
        self._state.outcome(operation, "refused", "return.not_started")
        self._state.return_failed()
        self._publish_error(str(res.get("message")))

    def _report_not_requeued(self, text: str) -> None:
        """R2-S1: под защёлкой элемент в очередь не возвращается — отказ виден в логе и ``last_error``."""
        logger.warning(f"робот {self.entry.id!r}: {text}")
        self._publish_error(text)

    def _op_enqueue_job(self, args: dict) -> dict:
        """Задание CVT_JOB в очередь (R1, R3-R6, R8): ключи v1 {x_mm, y_mm, z_mm?, e_capture?, place_x?, place_y?,
        place_z?, place_rz?}; ``place_rz`` — доворот к ``P_PICK_RZ``. Плохой ввод -> постоянный текст, очередь цела."""
        try:
            x, y = _coord(args, "x_mm"), _coord(args, "y_mm")
            z = _coord(args, "z_mm", 0.0)  # R6: 0 — умолчание прошивки P_PICK_Z (бит0 = 0)
            place: _Place | None = None
            if args.get("place_x") is not None and args.get("place_y") is not None:
                turn = _coord(args, "place_rz", 0.0)
                _check_wire(to_eng("P_PICK_RZ", self._values["P_PICK_RZ"]) + turn, "place_rz")
                place = (_coord(args, "place_x"), _coord(args, "place_y"), _coord(args, "place_z", 0.0), turn)
            raw_ecap = args.get("e_capture")
            ecap = None if raw_ecap is None else _whole(raw_ecap, "e_capture")
        except _BadArgs:
            return {"status": "error", "message": TEXT_BAD_JOB_ARGS, "queue_len": self._state.job_queue_len()}
        refusal = self._state.disconnect_refusal()  # C-29 (В4): между «Отключить» и концом отключения
        if refusal is not None:
            return {**refusal, "queue_len": self._state.job_queue_len()}
        if not self.is_connected:
            return {**_NOT_CONNECTED, "queue_len": self._state.job_queue_len()}
        if ecap is None:
            ecap = _parse_tlm(self._read_tlm())[2]  # R5: энкодер сейчас, в потоке команды (s32)
        if self._pick_lead_mm != 0.0:
            # R4: ход ленты на импульс — P_BELT_FACTOR × 1e-5 мм/имп (не константа v1)
            ecap -= round(self._pick_lead_mm / (self._values["P_BELT_FACTOR"] * 1e-5))
        # maxlen: старейшее вытесняется (паритет v1); шестое поле — сеанс допуска, requeue его сохраняет
        job = _Job(x, y, z, ecap, place, self._admission())
        if "job_id" in args:
            return self._state.enqueue_operation("enqueue_job", args, job)
        n = self._state.enqueue_job(job)
        if n is None:  # R2-S1: защёлка легла, пока операция читала TLM
            return {**_PARKED, "queue_len": self._state.job_queue_len()}
        return {"status": "ok", "queue_len": n}

    def _op_return_job(self, args: dict) -> dict:
        """Возврат из слота {x_mm, y_mm, z_mm?} в очередь возвратов; исполнение — тиком (R2, DESIGN п.3).

        Без ``spawn`` — ``RuntimeError`` до очереди: возврат идёт программой на потоке исполнителя (H2).
        """
        self._spawn_fn()
        try:
            item = (_coord(args, "x_mm"), _coord(args, "y_mm"), _coord(args, "z_mm", 0.0))
        except _BadArgs:
            return {
                "status": "error",
                "message": TEXT_BAD_RETURN_ARGS,
                "return_queue_len": self._state.return_queue_len(),
            }
        refusal = self._state.disconnect_refusal()  # C-29 (В5)
        if refusal is not None:
            return {**refusal, "return_queue_len": self._state.return_queue_len()}
        if not self.is_connected:
            return {**_NOT_CONNECTED, "return_queue_len": self._state.return_queue_len()}
        work = _Return(*item, self._admission())
        if "job_id" in args:
            return self._state.enqueue_operation("return_job", args, work)
        n = self._state.enqueue_return(work)  # четвёртое поле — сеанс допуска
        if n is None:  # R2-S1: защёлка легла после ранней проверки
            return {**_PARKED, "return_queue_len": self._state.return_queue_len()}
        return {"status": "ok", "return_queue_len": n}
