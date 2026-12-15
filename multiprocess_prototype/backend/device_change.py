"""Purpose: Решение о смене настроек защищённого хаба принимает текущий ProcessManager."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from copy import deepcopy
from uuid import uuid4

from multiprocess_framework.modules.message_module import build_command_message
from multiprocess_framework.modules.recipe import recipe_values_equal
from Services.device_hub.registry.entry import DeviceEntry

from .device_change_evidence import HotTopology, confirmed, generations, hub_plugin_entry, verify_hub
from .device_change_recovery import (
    RECOVERABLE_PHASES,
    ChangeCheckpoint,
    operation_update,
    recovery_keys,
    restart_fingerprint,
    snapshot,
    unresolved,
    validate_resolution,
)

__all__ = ["DeviceChanges"]


def _target(bp: dict) -> str:
    hubs = [
        process.get("process_name") or process.get("name")
        for process in bp["processes"]
        for plugin in process.get("plugins", [])
        if plugin.get("plugin_name") == "device_hub"
    ]
    if len(hubs) != 1 or not isinstance(hubs[0], str) or not hubs[0]:
        raise ValueError("Для смены устройств нужен один адрес device_hub")
    return hubs[0]


def _reject(reason: str, **details) -> dict:
    return {"success": False, "error": "device_change", "message": reason, **details}


def _hot_applied(state: dict) -> bool:
    return state.get("phase") == "applied" and state.get("running") is True


def _needs_hot_boot_verification(state: dict) -> bool:
    return _hot_applied(state) or (state.get("running") is True and "restart_fingerprint" in state)


class DeviceChanges:
    """Один владелец решения. IPC выполняет поток жизненного цикла, чтение решения не ждёт IPC."""

    def __init__(
        self,
        pm,
        *,
        timeout=10.0,
        request_timeout=0.6,
        manifest_path=None,
        resolve_topology=None,
        admit_hot: Callable[[dict, str], HotTopology] | None = None,
    ):
        self._pm = pm
        self._timeout = timeout
        self._request_timeout = request_timeout
        self._resolve_topology = resolve_topology
        self._admit_hot = admit_hot
        self._lock = threading.Lock()
        self._writes = threading.Lock()
        self._publishing = threading.Lock()
        self._retired = {}
        self._receipts_registered = False
        self._active = False
        self._identity = None
        self._checkpoint = ChangeCheckpoint(manifest_path) if manifest_path is not None else None
        self._current: dict = self._checkpoint.recover() if self._checkpoint else {}
        self._revision = ""
        if self._current and not _needs_hot_boot_verification(self._current):
            self._publish(self._current)

    def prevents_start(self):
        with self._lock:
            return self._active or self._current.get("phase") == "hold" or unresolved(self._current)

    def requires_manual_start(self):
        state = self._current
        return self.prevents_start() or state.get("phase") == "reconciled" or _hot_applied(state)

    def restore_hot_configuration(self, processes: dict) -> dict:
        """Сверить установленную ревизию с конфигурацией холодного запуска."""
        state = self._current
        if not _needs_hot_boot_verification(state):
            return processes
        try:
            config = deepcopy(processes[state["target"]])
            hub = hub_plugin_entry(config)
            if restart_fingerprint(hub) != state.get("restart_fingerprint"):
                raise RuntimeError("настройки или маршруты отличаются от подтверждённой ревизии")
            hub.pop("recipe_revision", None)
            hub.setdefault("config", {})["recipe_revision"] = state["revision"]
        except (KeyError, AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self._current = dict(
                state,
                phase="hold",
                interrupted_phase=state.get("interrupted_phase", state["phase"]),
                restart_config_unverified=True,
                reason=f"Восстановите конфигурацию подтверждённой горячей смены: {exc}",
            )
            self._publish(self._current)
            return processes
        self._revision = state["revision"]
        self._publish(state)
        return {**processes, state["target"]: config}

    def reconcile(self, data=None, **kwargs):
        """Снять холодное удержание после сверки каждого маршрута и исхода."""
        if data is not None and not isinstance(data, dict):
            return _reject("Нужны параметры сверки")
        request = {**kwargs, **(data or {})}
        step, change_id = request.get("step"), request.get("change_id")
        resolution = {field: request.get(field) for field in ("hub", "routes", "outcomes")}
        with self._lock:
            state = self._current
            if change_id == state.get("change_id") and state.get("restart_config_unverified"):
                return _reject(state["reason"])
            if step == "confirm" and change_id == state.get("change_id") and state.get("phase") == "reconciled":
                if state["resolution"] == resolution:
                    return dict(success=True, phase="reconciled", change_id=change_id)
                return _reject("Сверка уже сохранена с другими подтверждениями")
            if (
                self._active
                or not self._checkpoint
                or not change_id
                or state.get("change_id") != change_id
                or state.get("phase") != "hold"
                or state.get("owner") == self._checkpoint.owner
                or state.get("interrupted_phase") not in RECOVERABLE_PHASES
                or step not in ("prepare", "confirm")
            ):
                return _reject("Нет доступной холодной сверки для этой смены")
            self._active = True
        try:
            self._require_recovery_pause()
            keys = recovery_keys(state)
            hub = self._recovery_hub(state)
            addresses = [state["target"], *state["hub_routes"].values()]
            instances = generations(self._pm, addresses)
            proof = self._recovery_routes(state, step)
            if step == "prepare":
                return dict(success=True, phase="hold", change_id=change_id, hub=hub, outcomes=keys, routes=proof)

            validate_resolution(state, resolution)
            if resolution["hub"] != hub:
                raise RuntimeError("Ревизия или поколение хаба изменились после подготовки сверки")
            if proof != resolution["routes"]:
                raise RuntimeError("Маршруты не подтвердили актуальную сверку площадки")
            ready, reasons = self._pm._evaluate_or_fail(admission=True)
            if not ready:
                return _reject("Условия пуска ещё не подтверждены", reasons=reasons)
            self._check_recovery_window(state, hub, proof, instances)
            updated = dict(
                state,
                phase="reconciled",
                resolution=resolution,
                reason="Сверка подтверждена. Пуск выполняется отдельной командой.",
            )
            updated.pop("execution", None)
            updated.pop("release_authorized", None)
            with self._writes:
                self._checkpoint.save(updated)
            try:
                self._check_recovery_window(state, hub, proof, instances)
            except Exception:
                with self._writes:
                    self._checkpoint.save(state)
                raise
            with self._lock:
                self._current = updated
                self._revision = hub["revision"]
            self._publish(updated)
            return dict(success=True, phase="reconciled", change_id=change_id)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            return _reject(f"Холодная сверка не подтверждена: {exc}")
        finally:
            with self._lock:
                self._active = False

    def _require_recovery_pause(self):
        pm = self._pm
        if (
            not pm._run_gate
            or pm._run_event.is_set()
            or pm._pm_stopping()
            or pm._system_stop_snapshot() is not None
            or pm._run_snapshot()[0].value not in ("ready", "not_ready")
        ):
            raise RuntimeError("Сверка доступна после подтверждённой остановки и квитирования")

    def _check_recovery_window(self, state, hub, proof, instances):
        if (
            self._recovery_routes(state, "confirm") != proof
            or self._recovery_hub(state) != hub
            or generations(self._pm, instances) != instances
        ):
            raise RuntimeError("Изменился состав или поколение участников сверки")
        self._require_recovery_pause()

    def _recovery_hub(self, state):
        hub = self._status(state["target"])
        if (
            hub.get("phase") not in ("idle", "applied")
            or hub.get("running") is not False
            or not hub.get("boot")
            or hub["boot"] == state["boot"]
            or not hub.get("revision")
            or hub.get("routes") != state["hub_routes"]
            or sorted(hub["subjects"]) not in (state["subjects"], state["next_subjects"])
            or hub.get("awaiting_tick") != []
        ):
            raise RuntimeError("Хаб не подтвердил остановку, состав и новое поколение")
        return {key: hub[key] for key in ("boot", "revision")}

    def _recovery_routes(self, state, step):
        proof = {}
        for subject, address in state["hub_routes"].items():
            reply = self._request(
                address,
                "operation_recovery",
                change_id=state["change_id"],
                subject=subject,
                step="prepare" if step == "prepare" else "status",
            )
            if reply.get("status") != "ok":
                raise RuntimeError(f"{address}: сверка маршрута {subject} недоступна")
            proof[subject] = {field: reply[field] for field in ("owner", "recovery_id")}
        return proof

    def get(self, data=None, **kwargs):
        """Единственный read-only запрос от хаба. Ответ относится к одной операции."""
        change_id = (data or {}).get("change_id", kwargs.get("change_id"))
        with self._lock:
            if not change_id or self._current.get("change_id") != change_id:
                return _reject("Смена настроек не подтверждена")
            state = deepcopy(self._current)
        if state["phase"] in ("commit", "release") and state.get("running"):
            try:
                self._check(state)
            except (TimeoutError, RuntimeError) as exc:
                return dict(state, phase="hold", reason=str(exc))
        return state

    def _record(self, phase: str, **fields) -> dict:
        with self._writes:
            state = self._save_phase(phase, fields)
        self._publish(state)
        return state

    def _save_phase(self, phase, fields):
        # Фазы и квитанции разделяют CAS. STOP и get не ждут диска.
        if self._current.get("phase") == "hold" and phase != "hold":
            raise RuntimeError(self._current.get("reason", "Выдача отозвана"))
        state = {**self._current, **fields, "phase": phase}
        if self._checkpoint:
            try:
                self._checkpoint.save(state)
            except Exception as exc:
                if phase != "hold":
                    raise
                state["reason"] += f". Не сохранено удержание: {exc}"
        if phase in ("commit", "release", "applied"):
            # Блокировка файла могла пережить STOP, дедлайн или поколение участника.
            # Решение на диске уже существует, но выдавать разрешение после потери границы нельзя.
            try:
                self._check(state, state["running"])
            except Exception:
                with self._lock:
                    self._current = dict(state, phase="hold")
                raise
        with self._lock:
            self._current = state
            if phase == "commit":
                self._revision = state["revision"]
        return state

    def operation(self, message):
        """Только свидетельства открытого перехода. Ни один запрос здесь не вызывает привод."""
        try:
            request = message["data"]
            subject = request["subject"]
            with self._writes:
                state = self._current
                if self._closed_route(message, state):
                    self._require_running()
                    return {"status": "closed", "pending": False}
                if (
                    not self._checkpoint
                    or state.get("owner") != self._checkpoint.owner
                    or state.get("phase") not in ("release", "applied")
                    or state.get("release_authorized") is not True
                    or request["change_id"] != state["change_id"]
                    or request["revision"] != state["revision"]
                    or request["owner"] != state["owners"][subject]
                    or request["arm"] != state["arms"][subject]
                    or message["sender"]
                    != (state["routes"][subject] if request["step"] == "reserve" else state["target"])
                    or (request["step"] != "reserve" and request["boot"] != state["boot"])
                ):
                    return _reject("Нет действующего решения о выдаче")
                if state["phase"] == "applied" and request["step"] != "terminal":
                    keys = {item["key"] for item in request["items"]}
                    if keys and not any(
                        r["subject"] == subject and r["key"] in keys for r in state.get("operations", ())
                    ):
                        self._check_operation(state)
                        return {"status": "closed", "pending": unresolved(state)}
                updated = dict(state, operations=operation_update(state, request))
                failure = self._persist_operation(state, updated)
            if failure:
                return self._hold(failure, running=True)
            self._publish(updated)
            return {"status": "ok"}
        except Exception as exc:  # no-health: отказ до выдачи или неизвестный исход остаётся у владельца
            return _reject(str(exc))

    def _persist_operation(self, state, updated):
        # Под _writes. Нельзя показать терминал или открыть следующую смену до повторной сверки.
        saved = state
        try:
            self._check_operation(state)
            self._checkpoint.save(updated)
            saved = updated
            self._check_operation(updated)
            with self._lock:
                if self._current is state:
                    self._current = updated
                    return None
            reason = "Выдача отозвана"
        except Exception as exc:  # no-health: удержание публикуется после освобождения замка записи
            reason = f"Не подтверждена запись операции: {exc}"
        with self._lock:
            self._current = dict(saved, phase="hold", reason=reason, execution="unknown")
        return reason

    def _closed_route(self, message, state):
        """После смены соседа запоздалый первый запрос закрывает наблюдение прежнего окна."""
        request = message["data"]
        subject = request["subject"]
        prior = self._retired.get(subject)
        if not prior or state.get("phase") == "hold" or request["step"] not in ("reserve", "issue"):
            return False
        if subject in state.get("routes", {}) and state["phase"] not in ("preparing", "drain"):
            return False
        if any(request[k] != prior[k] for k in ("change_id", "revision", "owner", "arm")):
            return False
        if request["step"] == "reserve":
            return message["sender"] == prior["address"]
        return message["sender"] == prior["target"] and request["boot"] == prior["boot"]

    def _check_operation(self, state):
        if state["phase"] == "release":
            self._check(state)
        else:
            self._require_running()
            if generations(self._pm, state["generations"]) != state["generations"]:
                raise RuntimeError("Сменилось поколение участника")

    def _publish(self, state):
        # Наблюдатели не участвуют в принятии решения.
        try:
            with self._publishing:
                if state is not self._current:
                    return
                self._pm._state_store_manager.handle_state_set(
                    {"data": {"path": "system.device_change", "value": [snapshot(state)], "source": self._pm.name}}
                )
            self._pm._log_info(f"device_change {state.get('change_id')} {state['phase']} {state.get('target')}")
        except Exception as exc:  # no-health: состояние PM остаётся доступным через get
            try:
                self._pm._log_warning(f"Не опубликована смена {state.get('change_id')}: {exc}")
            except Exception:  # no-health: отказ диагностики не меняет решение
                return

    def _request(self, target, command, **args):
        msg = build_command_message(target, command, args, sender=self._pm.name)
        reply = self._pm.router_manager.request(msg, timeout=self._request_timeout)
        result = reply.get("result") if isinstance(reply, dict) and reply.get("success") is True else None
        return result if isinstance(result, dict) else {}

    def _status(self, target):
        reply = self._request(target, "device_list", sync_status=True)
        if reply and reply.get("status") != "ok":
            raise RuntimeError("Отказ при чтении состояния хаба")
        return reply.get("device_sync", {})

    def migrate(self, blueprint, *, change_id, expected_revision):
        """Стенд активной линии. У метода нет регистрации как команды PM."""
        return self._apply(blueprint, None, change_id=change_id, expected_revision=expected_revision)

    def apply(self, blueprint, super_apply, *, change_id=None, expected_revision=None):
        """Вход топологии из жизненного цикла PM."""
        if not callable(super_apply):
            return _reject("Требуется обработчик применения топологии")
        return self._apply(blueprint, super_apply, change_id=change_id, expected_revision=expected_revision)

    def _claim(self, change_id, request):
        """Повтор читает решение с тем же телом и режимом. Захват не держит замок во время IPC."""
        with self._lock:
            if change_id and self._current.get("change_id") == change_id:
                if not recipe_values_equal(self._identity, request):
                    return _reject("Конфликт идентификатора смены")
                return self._outcome(self._current)
            if self._active or self._current.get("phase") in {"hold", "commit", "install"} or unresolved(self._current):
                return _reject("Предыдущая смена не завершена")
            self._active = True
        return None

    def _validate(self, bp, change_id, *, running):
        if change_id is not None and (
            type(change_id) is not str or len(change_id) != 32 or any(c not in "0123456789abcdef" for c in change_id)
        ):
            raise ValueError("Некорректный идентификатор смены")
        devices = bp["devices"]
        if not isinstance(devices, list) or not all(isinstance(d, dict) for d in devices):
            raise ValueError("Нужен список устройств")
        if len({DeviceEntry.from_dict(DeviceEntry.recipe_settings(d)).id for d in devices}) != len(devices):
            raise ValueError("Повтор id устройства")
        topology = self._resolve_topology(bp) if self._resolve_topology else bp.get("blueprint", bp)
        return dict(target=_target(topology), devices=devices, origin=f"recipe:{bp.get('name') or 'active'}")

    def _preflight(self, plan, expected_revision, running, topology: HotTopology | None = None):
        if running:
            self._require_running()
        target = plan["target"]
        initial = self._status(target)
        previous = initial.get("revision")
        if (
            not previous
            or initial.get("phase") not in {"idle", "applied"}
            or (expected_revision is not None and expected_revision != previous)
            or (self._revision and self._revision != previous)
        ):
            raise RuntimeError("Нет подтверждения исходной ревизии")
        if initial.get("running") is not running:
            raise RuntimeError("Состояние работы не допускает смену")
        if topology is not None:
            if not initial.get("boot"):
                raise RuntimeError("Хаб не подтвердил поколение процесса")
            if initial.get("routes") != topology.routes:
                raise RuntimeError("Маршруты работающего хаба отличаются от собранной топологии")
            if topology.previous_revision is not None and topology.previous_revision != previous:
                raise RuntimeError("Ревизия работающего хаба отличается от конфигурации запуска")
        interval = initial.get("supervisor_interval_s")
        if interval is not None and self._timeout <= 2 * (interval + self._request_timeout):
            raise RuntimeError("Увеличьте device_change.timeout_s с учётом периода супервизора и срока запроса")
        next_subjects = sorted(row["id"] for row in plan["devices"])
        if sorted(initial["subjects"]) != next_subjects and (
            running or not set(initial["routes"]).issubset(next_subjects)
        ):
            raise RuntimeError("Для изменения состава хаба требуется перезапуск процесса")
        plan.update(
            previous=previous,
            boot=initial["boot"],
            subjects=sorted(initial["subjects"]),
            next_subjects=next_subjects,
            running=running,
            hub_routes=initial["routes"],
        )
        preview = self._request(target, "device_list", sync_preview=plan)
        affected = preview.get("affected")
        if preview.get("status") != "ok" or not isinstance(affected, list):
            raise RuntimeError(preview.get("message") or "Нет подтверждения параметров исполнителя")
        plan["affected"] = affected
        if running:
            routes = {key: address for key, address in initial["routes"].items() if key in affected}
            if not affected or len(routes) != len(set(routes.values())):
                raise RuntimeError("Нет однозначного маршрута для смены")
            plan["routes"] = routes
        plan["generations"] = generations(self._pm, [target, *plan.get("routes", initial["routes"]).values()])

    def _begin(self, request, change_id):
        """Проверить живую конфигурацию и сохранить исходное состояние до первого эффекта."""
        running = request["running"]
        blueprint = request["blueprint"]
        plan = self._validate(blueprint, change_id, running=running)
        topology = None
        if running:
            run_since = self._require_running()
            if self._admit_hot is None:
                raise RuntimeError("Не настроена проверка топологии для горячей смены")
            topology = self._admit_hot(blueprint, plan["target"])
            if not recipe_values_equal(topology.devices, plan["devices"]):
                raise RuntimeError("Настройки собранного хаба отличаются от списка устройств рецепта")
            plan["origin"] = topology.origin
            deployed = generations(self._pm, topology.processes)
        self._preflight(plan, request["expected"], running, topology)
        if running:
            self._require_running(run_since)
            if generations(self._pm, topology.processes) != deployed:
                raise RuntimeError("Изменилось поколение процесса после проверки графа")
            plan.update(run_since=run_since, topology_generations=deployed)
        if running and plan["routes"] and getattr(self._pm, "executor_manager", None):
            self._register_receipts()
        with self._lock:
            prior = self._current
            if prior.get("phase") == "applied" and prior.get("owner") == getattr(self._checkpoint, "owner", None):
                for subject, address in prior.get("routes", {}).items():
                    self._retired[subject] = dict(
                        change_id=prior["change_id"],
                        revision=prior["revision"],
                        owner=prior["owners"][subject],
                        arm=prior["arms"][subject],
                        address=address,
                        target=prior["target"],
                        boot=prior["boot"],
                    )
            self._identity = request
            self._current = dict(
                plan,
                schema=1,
                owner=self._checkpoint.owner if self._checkpoint else uuid4().hex,
                revision=uuid4().hex,
                change_id=change_id or uuid4().hex,
                phase="preparing",
                topology_applied=False,
                deadline=time.monotonic() + self._timeout,
            )
        self._record("preparing")
        return plan["target"]

    def _register_receipts(self):
        # Только закрытый стенд. Запись не занимает ни обработчик сообщений, ни очередь остановки.
        name = "device-change-receipts"
        manager = self._pm.executor_manager
        if self._receipts_registered:
            return
        if manager.get(name) is None:
            manager.create(name, {"kind": "keyed", "serial": True, "max_pending": 32})
        if not self._pm.command_manager.register_command(
            "device_change.operation",
            self.operation,
            executor=name,
            targets="all",
            tags=["system"],
            expects_full_message=True,
        ):
            raise RuntimeError("Не зарегистрирована фиксация исходов")
        self._receipts_registered = True

    def _apply(self, blueprint, super_apply, *, change_id, expected_revision):
        """Координатор сериализует решения, но не блокирует чтение и остановку."""
        running = super_apply is None
        if running and (not change_id or not expected_revision):
            return _reject("Обязательны идентификатор смены и исходная ревизия")
        if not isinstance(blueprint, dict) or "devices" not in blueprint:
            if self.prevents_start():
                return _reject("Предыдущая смена не завершена")
            return _reject("Нет настроек устройств") if running else super_apply(blueprint)
        bp = deepcopy(blueprint)
        request = dict(blueprint=bp, expected=expected_revision, running=running)
        replay = self._claim(change_id, request)
        if replay is not None:
            return replay
        result = {}
        try:
            target = self._begin(request, change_id)
            if not running:
                previous = set(getattr(self._pm, "_process_configs", ()))
                result = super_apply(deepcopy(bp))
                if result.get("success") is not True or result.get("rolled_back") or result.get("error"):
                    self._verify_rollback(result, previous)
                    self._record("aborted")
                    return result
                # Подтверждённое изменение адреса сохраняется в ответе даже при ошибке диска.
                with self._lock:
                    self._current = dict(
                        self._current, topology_applied=True, deadline=time.monotonic() + self._timeout
                    )
            state = self._prepare(target, result, running)
            return {**result, **self._coordinate(state, running)}
        except Exception as exc:  # no-health: ошибка явно возвращается оператору
            if self._current.get("phase") in {"preparing", "drain", "boundary", "install", "commit", "release", "hold"}:
                return {**result, **self._hold(str(exc), running)}
            return _reject(str(exc))
        finally:
            with self._lock:
                self._active = False

    def _verify_rollback(self, result, previous):
        if result.get("unstoppable") or result.get("cleanup_failures") or result.get("rolled_back") is False:
            raise RuntimeError("Не подтверждён возврат к прежней топологии")
        if result.get("rolled_back"):
            # Штатный rollback выполняется по возможности. Проверить и незащищённых детей.
            if previous != set(self._pm._process_configs):
                raise RuntimeError("Не восстановлен прежний состав процессов")
            generations(self._pm, previous)
            self._check(self._current, running=False)

    def _prepare(self, target, result, running):
        if running:
            self._freeze(self._record("drain"))
            self._require_running()
            return self._record("boundary")
        conflicts = set(result.get("protected_conflicts") or ())
        planner = getattr(self._pm, "_full_replace_planner", None)
        if target in getattr(planner, "last_device_settings_only", ()):
            conflicts.discard(target)
        if conflicts or result.get("cleanup_failures") or not all((result.get("ready") or {}).values()):
            raise RuntimeError("Состав или готовность процессов не подтверждены")
        return self._record("install")

    def _coordinate(self, state, running):
        """Единственная отправка. Потеря ответа допускает только чтение до исходного срока."""
        command = "hub_migration" if running else "device_sync_set"
        self._check(state, running)
        self._request(state["target"], command, change_id=state["change_id"])
        last = ""
        while time.monotonic() < state["deadline"]:
            self._check(state, running)
            observed = self._status(state["target"])
            if observed and observed.get("boot") != state["boot"]:
                raise RuntimeError("Сменился процесс хаба")
            if observed.get("change_id") == state["change_id"]:
                last = verify_hub(state, observed, running, last)
                state = self._transition(state, observed, running)
                if state["phase"] == "applied":
                    return self._outcome(state)
            elif observed and last:
                raise RuntimeError("Хаб потерял идентификатор смены")
            time.sleep(0.04)
        raise TimeoutError("Не подтверждена смена в установленный срок")

    def _check(self, state, running=True, *, timeout_reason="Истёк срок решения"):
        if running:
            self._require_running(state.get("run_since"))
        if time.monotonic() >= state["deadline"]:
            raise TimeoutError(timeout_reason)
        participants = state.get("topology_generations", state.get("generations", {}))
        if generations(self._pm, participants) != participants:
            raise RuntimeError("Сменилось поколение участника")

    def _transition(self, state, observed, running):
        self._check(state, running)
        transition = state["phase"], observed.get("phase")
        if transition == ("boundary", "paused"):
            for address in state["routes"].values():
                self._until(state, address, "layout_migration", "pause")
                self._until(state, address, "layout_migration", "status", flag="paused")
            self._require_running()
            return self._record("install")
        if transition == ("install", "ready") and observed["revision"] == state["previous"]:
            if running:
                self._require_running()
            return self._record("commit", decision="commit")
        if transition == ("commit", "applied") and observed["revision"] == state["revision"]:
            awaiting_tick = observed.get("awaiting_tick")
            if not isinstance(awaiting_tick, list):
                raise RuntimeError("Хаб не подтвердил состояние тиков нового поколения")
            if running and "restart_fingerprint" not in state:
                # Хаб уже установил ревизию. Первый тик остаётся условием открытия выдачи.
                hub = self._save_restart_config(state)
                state = self._record("commit", restart_fingerprint=restart_fingerprint(hub))
            if awaiting_tick:
                return state
            if running:
                self._rearm(state)
                self._require_running()
            else:
                self._save_restart_config(state)
            return self._record("applied")
        return state

    def _save_restart_config(self, state):
        """Следующее поколение хаба получает подтверждённую ревизию и состав."""
        name = state["target"]
        config = self._pm.live_process_config(name)
        hub = hub_plugin_entry(config)
        settings = dict(
            recipe_devices=deepcopy(state["devices"]), recipe_origin=state["origin"], recipe_revision=state["revision"]
        )
        for key in settings:
            hub.pop(key, None)
        hub.setdefault("config", {}).update(settings)
        self._pm._process_configs[name] = config
        return hub

    def _hold(self, reason, running):
        # Немедленно отозвать разрешение. STOP не должен ждать диска или публикации.
        with self._lock:
            self._current = dict(self._current, phase="hold", reason=reason)
        if running and self._pm._run_snapshot()[0].value == "running":
            try:
                self._pm._cmd_system_run_stop()
            except Exception as exc:  # no-health: сохранить оба отказа в решении и вернуть оператору
                reason += f". Не подтверждён STOP: {exc}"
        return self._outcome(self._record("hold", reason=reason, execution="unknown"))

    def _require_running(self, expected_since=None):
        state, since = self._pm._run_snapshot()
        if not getattr(self._pm, "_run_gate", True) or state.value != "running":
            raise RuntimeError("Остановка во время смены")
        if expected_since is not None and since != expected_since:
            raise RuntimeError("Изменилось поколение пуска во время смены")
        return since

    def _until(self, state, address, command, step, *, flag="", **args):
        """Только локальные идемпотентные переходы и чтение. Никаких команд движения."""
        timeout_reason = f"{address}: не подтверждён {command} {flag or step} в установленный срок"
        while time.monotonic() < state["deadline"]:
            self._check(state, timeout_reason=timeout_reason)
            result = self._request(address, command, step=step, change_id=state["change_id"], **args)
            self._check(state, timeout_reason=timeout_reason)
            value = result.get("value")
            if result.get("status") == "ok" and confirmed(value, flag, step):
                return value
            time.sleep(0.04)
        raise TimeoutError(timeout_reason)

    def _freeze(self, state):
        for subject, address in state["routes"].items():
            snapshot = self._until(state, address, "layout_migration", "begin")
            if snapshot.get("subject") != subject or snapshot.get("change_id") != state["change_id"]:
                raise RuntimeError(f"{address}: подмена маршрута")
            arm = snapshot.get("arm")
            if not isinstance(arm, str) or not arm:
                raise RuntimeError(f"{address}: нет исходного поколения маршрута")
            state = self._record(
                "drain",
                reservations={**state.get("reservations", {}), subject: snapshot["pending"]},
                owners={**state.get("owners", {}), subject: snapshot["owner"]},
                previous_arms={**state.get("previous_arms", {}), subject: arm},
            )
            self._until(state, address, "io_migration", "begin", snapshot=snapshot)
        for address in state["routes"].values():
            self._until(state, address, "layout_migration", "status", flag="drained")
            self._until(state, address, "io_migration", "pause")

    def _rearm(self, state):
        # Пока хаб не принял решение, держим пустой уровень и продолжаем пульс.
        for address in state["routes"].values():
            self._until(state, address, "io_migration", "resume")
            self._until(state, address, "layout_migration", "resume")
        for address in state["routes"].values():
            self._until(state, address, "layout_migration", "status", flag="ready")
        for address in state["routes"].values():
            self._until(state, address, "io_migration", "commit")
        for address in state["routes"].values():
            self._until(state, address, "layout_migration", "status", flag="sender_committed")
        arms = {}
        for subject, address in state["routes"].items():
            self._check(state)
            # Положительный ответ пока не открывает выдачу. Проверяем каждый статус.
            self._request(
                address, "layout_migration", step="commit", change_id=state["change_id"], revision=state["revision"]
            )
            status = self._until(state, address, "layout_migration", "status", flag="committed")
            arm = status.get("arm")
            if not isinstance(arm, str) or not arm or arm == state["previous_arms"][subject]:
                raise RuntimeError(f"{address}: нет подтверждения нового поколения маршрута")
            arms[subject] = arm
        if state["routes"]:
            self._check(state)
            hub = self._status(state["target"])
            if (
                hub.get("change_id") != state["change_id"]
                or hub.get("boot") != state["boot"]
                or hub.get("awaiting_tick") != []
            ):
                raise RuntimeError("Утеряно подтверждение хаба")
            verify_hub(state, hub, True, "applied")
            self._check(state)
            # Одно решение для всех. Участники сами читают его у PM на своём такте.
            state = self._record("release", release_authorized=True, arms=arms)
            for subject, address in state["routes"].items():
                status = self._until(state, address, "layout_migration", "status", flag="released")
                if status.get("arm") != arms[subject]:
                    raise RuntimeError(f"{address}: открытие относится к другому поколению маршрута")

    @staticmethod
    def _outcome(state):
        phase = state["phase"]
        sync = dict(status=phase, change_id=state["change_id"], revision=state["revision"])
        if phase != "applied":
            reason = state.get("reason", "Требуется сверка настроек")
            if state.get("topology_applied"):
                return _reject(
                    f"Топология применена. Устройства не подтверждены, запуск заблокирован. {reason}",
                    topology_applied=True,
                    rolled_back=False,
                    device_sync=sync,
                )
            return _reject(reason, device_sync=sync)
        return dict(success=True, device_sync=sync)
