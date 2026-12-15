"""Purpose: Восстановить факт решения PM без восстановления допуска к физическому исполнению."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

import yaml

from multiprocess_framework.modules.app_module import ManifestStore
from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from Services.device_hub.operation_gate import ordered_key_number

__all__ = [
    "ChangeCheckpoint",
    "RECOVERABLE_PHASES",
    "snapshot",
    "operation_update",
    "recovery_keys",
    "restart_fingerprint",
    "validate_resolution",
    "unresolved",
]

RECOVERABLE_PHASES = frozenset({"preparing", "drain", "boundary", "install", "commit", "release", "applied", "hold"})


def restart_fingerprint(plugin: dict) -> str:
    """Отпечаток класса и конфига хаба в форме запуска."""
    config = PluginOrchestrator._extract_plugin_config(plugin)
    config.pop("recipe_revision", None)
    settings = {"plugin_class": plugin.get("plugin_class"), "config": config}
    try:
        encoded = yaml.safe_dump(settings, sort_keys=True).encode("utf-8")
    except yaml.YAMLError as exc:
        raise ValueError("Настройки хаба не удалось представить в YAML") from exc
    return sha256(encoded).hexdigest()


def unresolved(state: dict) -> bool:
    return state.get("phase") != "reconciled" and any(
        row["outcome"] == "unknown" for row in state.get("operations", ())
    )


def recovery_keys(state: dict) -> dict[str, dict[str, str]]:
    """Исходы на диске вместе с ключами, зарезервированными до смены."""
    routes = state["hub_routes"]
    if not isinstance(routes, dict) or not routes or len(routes) != len(set(routes.values())):
        raise ValueError("Нет однозначной группы сверки")
    keys: dict[str, dict[str, str]] = {}
    for subject, reservations in state.get("reservations", {}).items():
        owner = state["owners"][subject]
        if subject not in routes or any(ordered_key_number(key, owner) is None for key in reservations):
            raise ValueError("Не подтверждена принадлежность резервов")
        keys[subject] = dict.fromkeys(reservations, "unknown")
    for row in state.get("operations", ()):
        if (
            row["subject"] not in routes
            or row["op"] not in {"enqueue_job", "return_job"}
            or row["result_key"] != "job_id"
            or ordered_key_number(row["key"], row["owner"]) is None
        ):
            raise ValueError("Нет защиты от повтора для ключа задания")
        keys.setdefault(row["subject"], {})[row["key"]] = row["outcome"]
    return {subject: outcomes for subject, outcomes in keys.items() if outcomes}


def validate_resolution(state: dict, resolution: dict) -> None:
    """Сверка сохраняет исходные факты и явное решение по каждому ключу."""
    hub = resolution["hub"]
    if (
        not isinstance(hub, dict)
        or set(hub) != {"boot", "revision"}
        or not all(type(value) is str and value for value in hub.values())
        or hub["boot"] == state["boot"]
    ):
        raise ValueError("Требуется ревизия нового поколения хаба")
    keys = recovery_keys(state)
    receipts, outcomes = resolution["routes"], resolution["outcomes"]
    if not isinstance(receipts, dict) or set(receipts) != set(state["hub_routes"]):
        raise ValueError("Требуется подтверждение каждого маршрута")
    if not isinstance(outcomes, dict) or set(outcomes) != set(keys):
        raise ValueError("Требуется сверка каждого задания")
    old_owners = state.get("owners", {})
    for subject, receipt in receipts.items():
        if (
            not isinstance(receipt, dict)
            or not all(type(receipt.get(field)) is str and receipt[field] for field in ("owner", "recovery_id"))
            or receipt["owner"] == old_owners.get(subject)
        ):
            raise ValueError("Сверка относится к прежнему владельцу")
    for subject, known in keys.items():
        confirmed = outcomes[subject]
        if not isinstance(confirmed, dict) or confirmed.keys() != known.keys():
            raise ValueError("Требуется сверка каждого задания")
        for key, outcome in known.items():
            allowed = ("done", "cancelled", "refused", "cleared") if outcome == "unknown" else (outcome,)
            if confirmed[key] not in allowed:
                raise ValueError(f"{subject}: противоречивый исход задания {key}")


def _validate_operation(state, row):
    subject = row["subject"]
    if (
        not all(
            type(row[k]) is str and 0 < len(row[k]) <= 128 and row[k].isprintable()
            for k in ("subject", "owner", "arm", "op", "result_key", "key")
        )
        or subject not in state["routes"]
        or row["owner"] != state["owners"][subject]
        or row["arm"] != state["arms"][subject]
        or row["revision"] != state["revision"]
        or row["key"] in state["reservations"][subject]
        or row["outcome"] not in ("unknown", "done", "cancelled", "refused")
        or (
            "receipt" in row
            and (
                type(row["receipt"]) is not str
                or len(row["receipt"]) != 64
                or any(c not in "0123456789abcdef" for c in row["receipt"])
            )
        )
        or (row["outcome"] != "unknown" and "receipt" not in row)
    ):
        raise ValueError("Несогласованное обязательство маршрута")


def operation_update(state: dict, request: dict) -> list:
    """Проекция резерва и единственной квитанции. Повтор выдачи никогда не разрешается."""
    rows = list(state.get("operations", ()))
    step = request["step"]
    items = request["items"]
    if not isinstance(items, list) or not items or (step != "reserve" and len(items) != 1):
        raise ValueError("Некорректная партия")
    for item in items:
        row = {k: request[k] for k in ("subject", "owner", "arm", "revision")}
        row.update(op=item["op"], result_key=item["result_key"], key=item["key"], outcome="unknown")
        _validate_operation(state, row)
        prior = next((r for r in rows if (r["subject"], r["key"]) == (row["subject"], row["key"])), None)
        if step == "reserve":
            if prior or len(rows) >= 128:
                raise ValueError("Повтор или переполнение окна смены")
            rows.append(row)
            continue
        if request["boot"] != state["boot"] or not request["receipt"]:
            raise ValueError("Другое поколение хаба")
        proof = sha256(request["receipt"].encode()).hexdigest()
        if step == "issue" and prior == row:
            rows[rows.index(prior)] = dict(row, receipt=proof)
        elif step == "terminal" and prior == dict(row, receipt=proof):
            final = dict(prior, outcome=request["outcome"])
            _validate_operation(state, final)
            rows[rows.index(prior)] = final
        else:
            raise ValueError("Нет соответствующего резерва или квитанции")
    return rows


def snapshot(state: dict) -> dict:
    """Снимок решения без настроек устройств и локальных свидетельств допуска."""
    ephemeral = {"devices", "deadline", "run_since", "topology_generations"}
    return deepcopy({key: value for key, value in state.items() if key not in ephemeral})


def _terminal(record: dict) -> bool:
    """Согласованы ли решение, режим работы и фактические границы операции."""
    if record["phase"] == "reconciled":
        if (
            "execution" in record
            or "release_authorized" in record
            or record.get("interrupted_phase") not in RECOVERABLE_PHASES
        ):
            return False
        validate_resolution(record, record["resolution"])
        return True
    running = record.get("running")
    # Даже известный итог привода не доказывает, что владелец успел сверить площадку.
    if type(running) is not bool or "execution" in record or record.get("operations"):
        return False
    phase = record["phase"]
    if phase == "aborted":
        # Откат есть только у планировщика при смене топологии в паузе.
        return (
            not running
            and record.get("topology_applied") is False
            and "decision" not in record
            and "release_authorized" not in record
        )
    if phase != "applied" or record.get("decision") != "commit":
        return False
    topology_applied = record.get("topology_applied")
    if type(topology_applied) is not bool or topology_applied == running:
        return False
    if running and record["routes"]:
        return record.get("release_authorized") is True
    return "release_authorized" not in record


class ChangeCheckpoint:
    """Один писатель жизненного цикла. Никогда не загружает команды, токены или разрешения."""

    def __init__(self, path: str):
        self.owner = uuid4().hex
        self._store = ManifestStore(path) if path else None
        self._last = None

    def recover(self) -> dict:
        if self._store is None:
            return {}
        try:
            self._last = self._store.read_checkpoint("device_change")
            if self._last is None:
                return {}
            record = self._last
            if (
                type(record.get("schema")) is not int
                or record["schema"] != 1
                or not all(
                    type(record.get(k)) is str and record[k]
                    for k in ("owner", "change_id", "revision", "previous", "target", "boot")
                )
            ):
                raise ValueError("Неизвестный формат решения")
            phase = record["phase"]
            rows = record.get("operations", [])
            if (
                not isinstance(rows, list)
                or len(rows) > 128
                or len({(r["subject"], r["key"]) for r in rows}) != len(rows)
            ):
                raise ValueError("Повреждён список обязательств")
            if rows and (
                record["running"] is not True
                or (phase != "reconciled" and record.get("release_authorized") is not True)
            ):
                raise ValueError("Нет разрешения выдачи")
            for row in rows:
                _validate_operation(record, row)
            if _terminal(record):
                # Терминальный ответ остаётся доступен через get. Активную ревизию нового
                # хаба всё равно устанавливает его собственная проверка при следующей смене.
                return deepcopy(record)
            return dict(
                record,
                phase="hold",
                interrupted_phase=phase,
                reason="Прерван владелец смены. Требуется сверка устройств и заданий.",
                execution="unknown",
            )
        except Exception as exc:  # no-health: запрет старта отражается в system.device_change
            return dict(phase="hold", reason=f"Не прочитано решение о смене: {exc}", execution="unknown")

    def save(self, state: dict) -> None:
        if self._store is None:
            raise RuntimeError("Для смены устройств требуется манифест приложения")
        value = snapshot(state)
        self._store.write_checkpoint("device_change", value, expected=self._last)
        self._last = value
