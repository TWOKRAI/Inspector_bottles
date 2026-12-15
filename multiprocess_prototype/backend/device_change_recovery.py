"""Purpose: Восстановить факт решения PM без восстановления допуска к физическому исполнению."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from multiprocess_framework.modules.app_module import ManifestStore

__all__ = ["ChangeCheckpoint", "snapshot", "operation_update", "unresolved"]


def unresolved(state: dict) -> bool:
    return any(row["outcome"] == "unknown" for row in state.get("operations", ()))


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
    """Не сохранять настройки, адреса подключения и срок с монотонных часов другого процесса."""
    return deepcopy({key: value for key, value in state.items() if key not in {"devices", "deadline"}})


def _terminal(record: dict) -> bool:
    """Согласованы ли решение, режим работы и фактические границы операции."""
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
            for row in rows:
                if record["release_authorized"] is not True or record["running"] is not True:
                    raise ValueError("Нет разрешения выдачи")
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
