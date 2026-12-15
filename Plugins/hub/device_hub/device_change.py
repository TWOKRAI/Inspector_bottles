"""Purpose: Проверка решения PM и исполнение смены на штатном супервизоре соединений."""

from __future__ import annotations

import threading
import time
from uuid import uuid4

from multiprocess_framework.modules.message_module import build_system_command_message
from multiprocess_framework.modules.recipe import recipe_values_equal
from Services.device_hub.errors import DeviceNotFoundError
from Services.device_hub.registry.entry import DeviceEntry

from .operation_barrier import OperationBarrier

__all__ = ["HubChange"]


class HubChange:
    """Состояние одной смены в одном процессе. Долгие операции выполняет только супервизор."""

    def __init__(self, hub, ctx):
        self.hub = hub
        self.ctx = ctx
        self.boot = uuid4().hex
        self.revision = ctx.config.get("recipe_revision") or uuid4().hex
        self.phase = "idle"
        self.reason = ""
        self.change_id = ""
        self._pending = ""
        self._running = False
        self._barrier = None
        self._lock = threading.Lock()
        self._plan = {}
        self._handles = {}
        self._targets = {}
        self._added: set[str] = set()
        self._removed: set[str] = set()
        self._awaiting_tick: set[str] = set()
        self._release_routes = set()

    def before_issue(self, driver, spec, args):
        """Привязать квитанцию к сохранённому резерву до обращения к исполнителю."""
        subject = driver.entry.id
        with self._lock:
            if subject not in self._release_routes:
                return None
            key, revision = self.change_id, self.revision
        ledger = driver.operations.ledger
        with ledger.lock:
            owner, arm = ledger.owner, ledger.arm
        item = dict(op=spec.name, result_key=spec.result_key, key=args[spec.result_key])
        request = dict(
            cmd="device_change.operation",
            change_id=key,
            revision=revision,
            subject=subject,
            boot=self.boot,
            owner=owner,
            arm=arm,
            items=[item],
            receipt=uuid4().hex,
        )

        def finish(record):
            if record.get("stage") in ("done", "cancelled", "refused") and all(
                record.get(k) == v
                for k, v in {
                    "subject": subject,
                    "op": spec.name,
                    "owner": owner,
                    "arm": arm,
                    spec.result_key: item["key"],
                    "run_token": args["run_token"],
                }.items()
            ):
                # drain обслуживает и соседние устройства. Утрата сообщения оставит unknown.
                terminal = dict(request, step="terminal", outcome=record["stage"])
                self.ctx.router_manager.send_async(build_system_command_message(terminal, sender=self.ctx.process_name))

        msg = build_system_command_message(dict(request, step="issue"), sender=self.ctx.process_name)
        response = self.ctx.router_manager.request(msg, timeout=0.4)
        result = response.get("result") if response.get("success") is True else None
        if not isinstance(result, dict) or result.get("status") not in ("ok", "closed"):
            raise RuntimeError("Не подтверждена контрольная точка задания")
        with ledger.lock:
            if not driver.operations.current or (ledger.owner, ledger.arm, ledger.token) != (
                owner,
                arm,
                args["run_token"],
            ):
                raise RuntimeError("Сменилось поколение операции")
        with self._lock:
            if not self.ctx.run_requested:
                raise RuntimeError("Выдача отозвана")
            if result["status"] == "closed":
                # Сосед мог перейти к новой смене, пока возвращался ответ.
                if key == self.change_id and result.get("pending") is False:
                    self._release_routes.discard(subject)
                return None
            if key != self.change_id or self.phase != "applied":
                raise RuntimeError("Выдача отозвана")
        return finish

    @property
    def blocking(self):
        return self.phase not in {"idle", "applied"}

    @property
    def prevents_start(self):
        return self.blocking and (not self._running or self.phase == "hold")

    def expected_disconnect(self, subject):
        return (
            self._running
            and self.phase in {"installing", "connecting"}
            and not self.reason
            and subject in self._handles
            and time.monotonic() < self._plan["deadline"]
        )

    def stop(self):
        if self._barrier is not None:
            self._barrier.cancel()
        with self._lock:
            self._release_routes.clear()

    def confirm_tick(self, subject):
        """После подтверждённого выхода прежнего писателя отвечает только новый воркер."""
        with self._lock:
            self._awaiting_tick.discard(subject)

    def status(self):
        with self._lock:
            return dict(
                phase=self.phase,
                boot=self.boot,
                revision=self.revision,
                reason=self.reason,
                running=self.ctx.run_requested,
                change_id=self.change_id,
                subjects=list(self.hub._recipe_ids),
                awaiting_tick=sorted(self._awaiting_tick),
                supervisor_interval_s=self.hub._reg.supervisor_interval_s,
                routes={key: publisher.route["sender"] for key, publisher in self.hub._operation_publishers.items()},
            )

    def submit(self, data, *, running=False):
        """Вызывающий не определяет ни настройки, ни решение. Из конверта берём только ID."""
        key = data.get("change_id")
        if type(key) is str and len(key) == 32 and all(c in "0123456789abcdef" for c in key):
            with self._lock:
                if key == self.change_id:
                    return {"status": "ok", "phase": self.phase}
                if not self.blocking and not self._pending and self.ctx.run_requested is running:
                    self._pending = key
                    self._running = running
                    return {"status": "ok", "phase": "pending"}
        elif not key and self._already_applied(data):
            return {"status": "ok", "phase": "applied", "revision": self.revision}
        return {
            "status": "error",
            "reason_code": "device.change_required",
            "message": "Смена настроек требует подтверждения ProcessManager",
        }

    def blocks_update(self, row):
        # План уже принят, но захват мог ещё не начаться. Остальное проверяет
        # DeviceManager под тем же замком, что и регистрацию драйвера.
        key = row.get("id") if isinstance(row, dict) else None
        return type(key) is str and key in self._targets

    def _already_applied(self, data):
        rows = data.get("devices")
        ids = self.hub._recipe_ids
        if self.blocking or not isinstance(rows, list) or not all(isinstance(d, dict) for d in rows):
            return False
        if tuple(d.get("id") for d in rows) != ids:
            return False
        manager = self.hub._manager
        for row in rows:
            try:
                current = manager.get(row["id"]).to_dict()
            except DeviceNotFoundError:  # no-health: повтор после удаления не относится к активному набору
                return False
            if (
                data.get("origin") != current["origin"]
                or manager.would_change(row)
                or not recipe_values_equal(current, {**current, **DeviceEntry.recipe_settings(row)})
            ):
                return False
        return True

    def _decision(self, key):
        msg = build_system_command_message({"cmd": "device_change.get", "change_id": key}, sender=self.ctx.process_name)
        response = self.ctx.router_manager.request(msg, timeout=0.4)
        plan = response.get("result") if response.get("success") is True else None
        if (
            not isinstance(plan, dict)
            or plan.get("change_id") != key
            or plan.get("target") != self.ctx.process_name
            or plan.get("boot") != self.boot
            or plan.get("previous") != self.revision
        ):
            return None
        return plan

    def preview(self, data):
        """Только чтение на стороне фактического владельца, до смены топологии или резервов."""
        if self.blocking or data.get("previous") != self.revision or data.get("boot") != self.boot:
            raise RuntimeError("Устаревшая ревизия исполнителя")
        return {"affected": list(self._inspect(data))}

    def _needs_change(self, key, raw):
        manager = self.hub._manager
        current = manager.get(key)
        if (
            not current.origin.startswith("recipe:")
            or raw["kind"] != current.kind
            or raw.get("enabled", current.enabled) is not current.enabled
            or raw.get("protocol", "") != current.protocol
        ):
            raise RuntimeError(f"{key}: изменился владелец или профиль")
        driver = manager.get_driver(key)
        if driver is None:
            raise RuntimeError(f"{key}: нет действующего исполнителя")
        if not isinstance(raw.get("params", {}), dict) or not isinstance(raw.get("transport", {}), dict):
            raise ValueError(f"{key}: неверные параметры рецепта")
        manager.check_endpoint(driver, raw)
        return manager.would_change(raw)

    def _inspect(self, plan):
        manager = self.hub._manager
        targets = {entry["id"]: dict(entry, origin=plan["origin"]) for entry in plan["devices"]}
        previous = set(self.hub._recipe_ids)
        if len(targets) != len(plan["devices"]):
            raise RuntimeError("Повтор устройства в рецепте")
        added, removed = targets.keys() - previous, previous - targets.keys()
        if added or removed:
            if (
                plan.get("running") is not False
                or self.ctx.run_requested is not False
                or plan.get("subjects") != sorted(previous)
                or plan.get("next_subjects", sorted(targets)) != sorted(targets)
                or removed.intersection(self.hub._operation_publishers)
            ):
                raise RuntimeError("Для изменения маршрутов требуется перезапуск процесса")
            for key in added:
                manager.validate_addition(targets[key])
            for key, raw in targets.items():
                transport = raw.get("transport", {})
                if transport.get("type") == "bridge":
                    carrier = targets.get(transport.get("bridge"))
                    if not carrier or carrier.get("transport", {}).get("type") == "bridge":
                        raise RuntimeError(f"{key}: нет независимого носителя моста")
        changed = {key for key, raw in targets.items() if key in added or self._needs_change(key, raw)}
        changed.update(removed)
        for key in removed:
            targets[key] = manager.get(key).to_dict()
        # Реальный клиент моста хранит объект транспорта. Проверить и ручных зависимых.
        for entry in manager.snapshot_registry():
            if entry.transport.get("bridge") in changed:
                if entry.id not in targets:
                    raise RuntimeError(f"{entry.id}: зависимый прибор принадлежит оператору")
                changed.add(entry.id)
        return {
            key: raw
            for key, raw in sorted(targets.items(), key=lambda item: bool(item[1].get("transport", {}).get("bridge")))
            if key in changed
        }

    def _prepare(self):
        manager = self.hub._manager
        plan = self._plan
        self._targets = self._inspect(plan)
        planned = {row["id"] for row in plan["devices"]}
        self._added = planned - set(self.hub._recipe_ids)
        self._removed = set(self.hub._recipe_ids) - planned
        if plan.get("affected", list(self._targets)) != list(self._targets):
            raise RuntimeError("Изменился набор исполнителей после предварительной проверки")
        self._check()
        for key in self._targets:
            if key in self._added:
                self._handles[key] = manager.begin_addition(self._targets[key])
            else:
                self._handles[key] = manager.begin_handoff(key)
                self._handles[key].retiring = key in self._removed
        # Теперь у носителей закрыта регистрация мостов. Проверить окно между снимком и захватом.
        if not recipe_values_equal(self._inspect(plan), self._targets):
            raise RuntimeError("Изменился граф зависимостей до захвата")
        if self._running:
            if set(self._targets) & set(self.hub._operation_publishers) != set(plan["routes"]):
                raise RuntimeError("Иной набор маршрутов при установке")
            self._barrier = OperationBarrier(self.ctx, tuple(self._targets), plan["deadline"])
        self.phase = "draining"

    def _check(self):
        if (
            self.ctx.run_requested is not self._running
            or self.hub._shutting_down
            or time.monotonic() >= self._plan["deadline"]
        ):
            raise RuntimeError("Сменилось состояние работы или истёк срок смены")
        if self._barrier is not None and self._barrier.poll() is False:
            raise RuntimeError(self._barrier.reason)
        for key in self._targets:
            driver = self.hub._manager.get_driver(key)
            handle = self._handles.get(key)
            if (
                key in self._added
                and driver is None
                and (not handle or (not handle.interrupted and not handle.candidate))
            ):
                continue
            if (
                (key not in self._added and not self.hub._desired_connected.get(key))
                or driver is None
                or driver.disconnect_pending
                or driver.stop_unconfirmed
                or driver.stop_write_pending
                or (handle and handle.interrupted)
            ):
                raise RuntimeError(f"{key}: остановка или отключение во время смены")

    def _boundary_confirmed(self):
        if self.phase == "draining":
            if self._barrier.poll() is not True:
                return False
            for key in self._plan["routes"]:
                if not self.hub._operation_publishers[key].pause_migration(self.change_id):
                    raise RuntimeError(f"{key}: нет подтверждения границы издателя")
            self.phase = "paused"
            return False
        permission = self._decision(self.change_id)
        if not permission or permission["phase"] == "boundary":
            return False
        if permission["phase"] != "install":
            raise RuntimeError("Смена прервана координатором")
        if not recipe_values_equal({**permission, "phase": "boundary"}, self._plan):
            raise RuntimeError("Изменилось решение до отзыва исполнителя")
        self._plan = permission
        return True

    def _release_previous(self, manager):
        for key in self._targets:
            self._check()
            if not self.hub._stop_device_worker(key, timeout=max(0, self._plan["deadline"] - time.monotonic())):
                raise RuntimeError(f"{key}: не подтверждён выход тика")
        for key in reversed(self._targets):
            self._check()
            previous = self._handles[key].previous
            if previous is None:
                continue
            if previous.entry.transport.get("bridge"):
                if not previous.set_degraded():
                    raise RuntimeError(f"{key}: мост не освобождён")
                self.hub._set_conn(key, "disconnected")
            else:
                previous.desired_connected = False
                manager.disconnect(key)

    def _install(self):
        manager = self.hub._manager
        if not all(manager.handoff_ready(handle) for handle in self._handles.values()):
            return
        if self._running and not self._boundary_confirmed():
            return
        self.phase = "installing"
        self._release_previous(manager)
        for key, raw in self._targets.items():
            self._check()
            handle = self._handles[key]
            if handle.retiring:
                if not handle.previous.handoff_released():
                    raise RuntimeError(f"{key}: устройство не освобождено")
                continue
            new = manager.install_addition(handle, raw) if key in self._added else manager.replace_driver(handle, raw)
            with self.hub._workers_lock:
                new.desired_connected = key in self._added or self.hub._desired_connected.get(key) is True
            publisher = self.hub._operation_publishers.get(key)
            if publisher is not None and not publisher.rebind(handle, new):
                raise RuntimeError(f"{key}: не подтверждён прежний издатель")
        self.phase = "connecting"

    def _connect(self):
        manager = self.hub._manager
        for key, raw in self._targets.items():
            self._check()
            if key in self._removed:
                continue
            driver = manager.get_driver(key)
            if driver.is_connected:
                continue
            carrier = raw.get("transport", {}).get("bridge")
            if carrier and not manager.get_driver(carrier).is_connected:
                raise RuntimeError(f"{key}: нет подтверждения носителя")
            if key not in self._added:
                self.hub._set_conn(key, "connecting")
            self._check()
            if not driver.connect() or not driver.is_connected:
                self.reason = f"{key}: настройки не применены, подключение не подтверждено"
                if key not in self._added:
                    self.hub._set_conn(key, "error", reason=self.reason)
                return
            self._check()
            if self._running or key in self._added:
                # Только новый экземпляр, выдача ещё закрыта. ACK подключения не подтверждает
                # готовность. До первого снимка условия драйвера могут отражать начальные значения.
                self._confirm(key, driver)
            if key not in self._added:
                self.hub._set_conn(key, "connected")
        self._check()
        if any(not manager.get_driver(key).is_connected for key in self._targets if key not in self._removed):
            raise RuntimeError("Потеряна связь перед фиксацией настроек")
        self.reason = ""
        if self._running and not all(
            self.hub._operation_publishers[key].migration_ready(self.change_id) for key in self._plan["routes"]
        ):
            return
        self.phase = "ready"

    def _confirm(self, key, driver):
        if not driver.confirm_handoff():
            raise RuntimeError(f"{key}: первый снимок не подтверждён")
        self._check()
        for condition in driver.conditions():
            if condition["on_run"] == "stop":
                raise RuntimeError(f"{key}: {condition['code']} — {condition['text']}")

    def _commit(self):
        manager = self.hub._manager
        decision = self._decision(self.change_id)
        if decision is None:
            return
        if decision.get("phase") == "hold":
            raise RuntimeError("Потеря решения ProcessManager")
        if decision.get("phase") != "commit" or decision.get("decision") != "commit":
            return
        if not recipe_values_equal(self._plan, {k: decision.get(k) for k in self._plan} | {"phase": "install"}):
            raise RuntimeError("Изменилось решение ProcessManager")
        self._check()
        if self._running:
            for key in self._targets:
                self._confirm(key, manager.get_driver(key))
            for key in self._plan["routes"]:
                if not self.hub._operation_publishers[key].resume_migration(self.change_id):
                    raise RuntimeError(f"{key}: потеря подтверждения пустого заголовка")
        self._check()
        unchanged = [
            dict(row, origin=decision["origin"]) for row in decision["devices"] if row["id"] not in self._handles
        ]
        manager.finish_handoffs(tuple(self._handles.values()), unchanged=unchanged)
        with self.hub._workers_lock:
            for key in self._added:
                self.hub._desired_connected[key] = True
            for key in self._removed:
                self.hub._desired_connected.pop(key, None)
        for key in self._removed:
            self.hub._deliver_conn(key, None, {})
            self.hub._conn_stale_s.pop(key, None)
        for key in self._added:
            self.hub._set_conn(key, "connected")
        self.hub._update_counters()
        with self._lock:
            self.hub._recipe_ids = tuple(row["id"] for row in decision["devices"])
            self.revision = decision["revision"]
            self._release_routes = set(decision.get("routes", ())) if self._running else set()
            self._awaiting_tick = set(self._handles) - self._removed
            self.phase = "applied"
            self._barrier = None
            self._handles.clear()
            self._targets.clear()
            self._plan = {}
        try:
            self.hub._publish_full_registry()
        except Exception as exc:
            self.ctx.health.report_error(exc, context="device_hub.registry", change_id=self.change_id)

    def advance(self):
        """Один шаг на супервизоре. После потери решения не повторяет физическую выдачу."""
        key = self._pending
        if not key and self.phase in {"idle", "applied", "hold"}:
            return
        try:
            if key:
                plan = self._decision(key)
                if not plan or plan.get("phase") != ("boundary" if self._running else "install"):
                    return
                with self._lock:
                    self._release_routes.clear()
                    self.change_id = key
                    self._plan = plan
                    self.phase = "preparing"
                self._prepare()
            self._check()
            if self.phase in {"draining", "paused"}:
                self._install()
            if self.phase == "connecting":
                self._connect()
            if self.phase == "ready":
                self._commit()
        except Exception as exc:
            if self.blocking:
                self.phase = "hold"
                self.reason = self.reason or str(exc)
            self.ctx.health.report_error(exc, context="device_hub.settings", change_id=key or self.change_id)
        finally:
            if key:
                with self._lock:
                    self._pending = ""
