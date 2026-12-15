# Воспроизведение проверки от 14.12.2026

[Выводы, ограничения и задачи](2026-12-14_device-contracts.md). Это снимок поведения на указанных ревизиях.
Пробы выводят наблюдения, в том числе ошибки реализации. После исправления ожидаемые результаты изменятся.
Ни одна проба не требует запущенного приложения или физического прибора.

## Как повторить

Каждый блок PowerShell запускается из корня основного рабочего дерева. Используются существующие локальные
деревья и Python 3.12.12 из `.venv`. Фикстуры зависят от ревизии. Если ветки сдвинулись, сравнивать по SHA.
Для передачи кириллицы выполнить в той же консоли

```powershell
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"
git -C .claude/worktrees/pair-red rev-parse --short=9 HEAD
git -C .claude/worktrees/lane-zh-41 rev-parse --short=9 HEAD
git rev-parse --short=9 HEAD
```

Ожидаются `ca4c713a9`, `37ff1d8b7` и `a31ac34c0`. У последнего учитывались также незакоммиченные правки.

## Наборы проекта

В `pair-red` прошли 109 тестов, включая `test_event_window.py` сверх набора из [протокола](../stage-0.md).
В рабочем дереве `main` прошли 72 теста, в ветке журнала — 128. Три независимых прогона показали ноль незакрытых корней
G3 и ноль потоков без области владения G4. В первом были предупреждения о незарегистрированном маркере
`timeout`. Действие таких таймаутов данным запуском не подтверждено.

```powershell
Push-Location .claude/worktrees/pair-red
try {
    & ../../../.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --tb=short `
        Services/robot_comm/tests/test_line_stop_order.py `
        Plugins/processing/word_layout/tests/test_job_outcome_slice.py `
        Plugins/processing/word_layout/tests/test_pair_restart.py `
        Plugins/io/robot_io/tests/test_forward_outcomes.py `
        multiprocess_prototype/recipes/tests/test_operation_routes.py `
        Plugins/hub/device_hub/tests/test_async_outcomes.py `
        Services/device_hub/tests/test_v2_job_outcomes.py `
        Plugins/processing/word_layout/tests/test_pair_pm.py `
        Plugins/processing/word_layout/tests/test_pair_execution.py `
        Plugins/hub/device_hub/tests/test_operation_journal.py `
        multiprocess_framework/modules/state_store_module/tests/test_event_window.py
} finally { Pop-Location }

& .venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --tb=short `
    Services/device_hub/tests/test_link_state.py `
    Services/camera_device/tests/test_link_state.py `
    multiprocess_framework/modules/process_module/tests/test_link_state.py `
    multiprocess_framework/modules/process_module/tests/test_condition_codes.py `
    multiprocess_framework/modules/command_module/tests/test_command_observer_hazards.py `
    multiprocess_framework/modules/command_module/tests/test_preempt_stop_hazards.py

Push-Location .claude/worktrees/lane-zh-41
try {
    & ../../../.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --tb=short `
        Plugins/hub/device_hub/tests/test_command_journal.py `
        Plugins/hub/device_hub/tests/test_command_journal_blind.py
} finally { Pop-Location }
```

## 1. Рецепт и получатель

Два неизменённых рецепта проходят. После изменения только `word_layout.config.device_id` видим `mismatch []` в обоих. Прямая проверка маршрута тоже не бросает исключение.

```powershell
Push-Location .claude/worktrees/pair-red
try {
@'
from pathlib import Path
import yaml
from multiprocess_prototype.backend.recipe_format_hook import InspectorRecipeFormatHook
from multiprocess_prototype.recipes.devices_sync import validate_operation_routes

for recipe in ("letter_robot_sim", "hikvision_letter_robot"):
    raw = yaml.safe_load(
        (Path("multiprocess_prototype/recipes") / (recipe + ".yaml")).read_text(encoding="utf-8")
    )
    plugins = {
        pl["plugin_name"]: pl
        for p in raw["blueprint"]["processes"]
        for pl in p.get("plugins", [])
        if pl.get("plugin_name") in ("word_layout", "robot_io")
    }
    assert not InspectorRecipeFormatHook().validate(raw)
    print(recipe, plugins["robot_io"]["config"]["device_id"])
    plugins["word_layout"]["config"]["device_id"] = "no_such_robot"
    print("mismatch", InspectorRecipeFormatHook().validate(raw))
    validate_operation_routes(raw)
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 2. Противоречие и неопределённость

Один и тот же ключ, без повторного запроса. Обе очередности дают `blocked False`, `next_job True`. В отдельном опыте `unknown` закрывает выдачу, но возвращается пустой список причин и отсутствует `last_job_outcome`.

```powershell
Push-Location .claude/worktrees/pair-red
try {
@'
from Plugins.processing.word_layout.tests.test_state_progress import _disc, _feed, _make
from Plugins.processing.word_layout.tests.outcome_fixture import publish

for order in [("transfer", "execution"), ("execution", "transfer")]:
    p, _, state = _make("МИ")
    job = _feed(p, _disc("М", 1))["robot_job"]
    for role in order:
        args = (
            dict(stage="refused", reason_code="test.refused", reason="denied")
            if role == "transfer"
            else dict(stage="done", cmd_seq=1)
        )
        publish(p, role, job_id=job["job_id"], op="enqueue_job", **args)
    print(
        order,
        "slots",
        state.last()["slots_filled"],
        "fault",
        p._progress.fault,
        "blocked",
        p._progress.blocked,
        "next_job",
        "robot_job" in _feed(p, _disc("И", 2)),
    )

p, _, state = _make("МИ")
job = _feed(p, _disc("М", 1))["robot_job"]
publish(
    p,
    "execution",
    job_id=job["job_id"],
    op="enqueue_job",
    stage="unknown",
    reason_code="test.unknown",
    reason="no proof",
)
print(
    p._progress.blocked,
    p._progress.fault,
    p.readiness(p._ctx),
    state.last().get("last_job_outcome", "missing"),
    state.last().get("slots_state"),
    "robot_job" in _feed(p, _disc("И", 2)),
)
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 3. Живой владелец между заданиями

Сравниваем два задания подряд и те же задания с четырьмя свежими публикациями по 200 мс между ними. Во втором случае дошло одно из двух, причина `robot_io.forward.stale`. Владелец и ответ хаба тестовые, поток отправителя настоящий.

```powershell
Push-Location .claude/worktrees/pair-red
try {
@'
import time
from Plugins.io.robot_io.tests.test_forward_outcomes import _Rig, _arm, _KEY, _POSE
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _wait

for ticks in (0, 4):
    rig = _Rig()
    owner = _arm(rig)
    read = rig.services.state_proxy.get
    path = rig.plugin._owner_path
    snapshot = read(path)
    rig.services.state_proxy.get = lambda *a, **kw: snapshot

    def send(n):
        info = dict(_KEY, job_id=owner["owner"] + "-" + str(n))
        rig.hub.default = dict(
            status="ok", stage="queued", job_id=info["job_id"], position=1, queue_len=1
        )
        rig.process(dict(robot_job=dict(_POSE, **info)))
        assert _wait(lambda: rig.reg.jobs_dropped + rig.reg.jobs_forwarded >= n)

    rig.start()
    try:
        send(1)
        for i in range(ticks):
            time.sleep(0.2)
            snapshot = read(path)
        send(2)
    finally:
        rig.finish()
    print(
        "ticks",
        ticks,
        "rev",
        owner["rev"],
        "requests",
        len(rig.hub.calls),
        "forwarded",
        rig.reg.jobs_forwarded,
        "dropped",
        rig.reg.jobs_dropped,
        rig.services.contexts(),
    )
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 4. Имена полей операции и экспорт

При `stage` и `status` возникает `TypeError` после добавления одной активной записи. При `seq` ключ в событии становится числом. Отдельно проверяется наличие `contract` в параметрах регистрации четырёх команд.

```powershell
Push-Location .claude/worktrees/pair-red
try {
@'
from Services.device_hub.spi import OpSpec
from Services.device_hub.drivers.base import OperationLedger
from Plugins.hub.device_hub.tests.test_async_outcomes import _Hub

for key in ["ticket", "stage", "seq", "op", "subject", "status", "owner"]:
    spec = OpSpec(
        name="bin", args_schema=(key, "bin"), result_key=key, output="sorting.{device_id}.outcomes"
    )
    ledger = OperationLedger("sort_a", {"bin": spec}, lambda: 0)
    assert ledger.open("source", "arm", "token", 10)
    with ledger.lock:
        try:
            item, reply = ledger.admit("bin", {key: "tt1", "bin": 1, "run_token": "token"})
            print(
                key, "reply", reply["stage"], "event field", ledger.snapshot(1)[0]["events"][0][key]
            )
        except Exception as exc:
            print(key, type(exc).__name__, "active", len(ledger.snapshot(1)[0]["active"]))
for command in ("robot_enqueue_job", "robot_return_job", "sort_bin", "vfd_set_freq"):
    opt = _Hub().command_options(command)
    print(command, opt.get("metadata", {}).get("operation"), "contract" in opt)
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 5. Предел билетов сортировщика

Первые 64 операции завершены, активных ноль. 65-я и 66-я получают `operation.ticket_limit`. Это граница профиля учебного примера.

```powershell
Push-Location .claude/worktrees/pair-red
try {
@'
from Plugins.hub.device_hub.tests.test_async_outcomes import _Hub, DeviceManager

manager = DeviceManager(store=None, kinds=_Hub.device_kinds)
manager.upsert({"kind": "sorter", "id": "sort_a", "name": "Sorter"})
assert manager.connect("sort_a")
try:
    d = manager.get_driver("sort_a")
    assert d.open_operations("feed", "a1", "t1", d._clock() + 10)
    for i in range(1, 67):
        r = manager.call("sort_a", "bin", dict(ticket=f"tt{i}", bin=1, run_token="t1"))
        if r.get("stage") == "queued":
            d.complete()
        if i >= 64:
            print(i, r, "active", len(d.operation_snapshot(0)[0]["active"]))
finally:
    manager.disconnect("sort_a")
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 6. Подписка на действия прибора

Реальные `StateProxy`, очереди, `RouterManager`, `StateStoreManager` на стенде `route`. Уведомления приходят списком, пустым списком и маркером `MISSING`. После снятия остаётся 0 подписок. Писатель здесь тестовый.

```powershell
Push-Location .claude/worktrees/pair-red
try {
@'
from contextlib import contextmanager
from types import SimpleNamespace
from Plugins.processing.word_layout.tests.test_job_outcome_slice import route, _wait_until, _read

path = "devices.conditions.g1"
value = [dict(code="gate.closed", command="gate_open", args={"device_id": "g1"}, label="Open")]
with contextmanager(route.__wrapped__)(SimpleNamespace(param="gui")) as (proxy, subs, system):
    delta = []
    key = proxy.subscribe(
        "devices.conditions.*", lambda ds: delta.extend(ds), sync=True, exclude_self=False
    )
    assert proxy.is_subscription_confirmed(key)
    try:
        for index, v in enumerate([value, [], None], 1):
            if v is not None:
                proxy.set(path, v)
            else:
                proxy.delete(path)
            assert _wait_until(lambda: len(delta) >= index, 2), delta
            print(index, delta[-1].path, delta[-1].new_value, _read(proxy, path))
    finally:
        proxy.unsubscribe(key, timeout=0.8)
        print("active", subs.subscription_count)
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 7. Цена снимка

Одна публикация, один уже догнавший читатель, 500 повторов после прогрева. Часы в данных условные, длительность измеряется на этой машине. Строки владельца и допуска переиспользуются. Размер дан для `pickle` с протоколом 4, без конвертов и очередей.

```powershell
Push-Location .claude/worktrees/pair-red
try {
@'
from multiprocess_framework.modules.state_store_module.core.event_window import (
    EventWindow,
    WindowCursor,
)
from time import perf_counter_ns
from pickle import dumps
from statistics import median

for count in (0, 16, 64):
    w = EventWindow()
    cursor = WindowCursor()
    owner, arm, token = "a" * 32, "b" * 32, "c" * 32
    for i in range(count):
        w.append(
            dict(
                owner=owner,
                arm=arm,
                run_token=token,
                subject="robot_main",
                op="enqueue_job",
                job_id=f"{owner}-{i // 3 + 1}",
                stage=("queued", "sent", "done")[i % 3],
                cmd_seq=i // 3 + 1,
                reason_code="",
                reason="",
            )
        )
    writes = []
    reads = []
    for rev in range(501):
        now = 1000 + rev * 0.2
        t0 = perf_counter_ns()
        snap = w.snapshot(now, owner=owner, arm=arm, run_token=token, accepting=True, active=[])
        t1 = perf_counter_ns()
        entries, gap = cursor.read(snap, now, w.epoch)
        t2 = perf_counter_ns()
        if rev:
            assert not gap and not entries
            writes.append((t1 - t0) / 1000)
            reads.append((t2 - t1) / 1000)
    print(
        "events",
        count,
        "bytes",
        len(dumps(snap, protocol=4)),
        "median_us",
        round(median(writes), 1),
        round(median(reads), 1),
        "p95_us",
        sorted(writes)[474],
        sorted(reads)[474],
    )
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 8. Ключ и итог в ветке журнала

Только `37ff1d8b7`. Драйвер подменён, диспетчер настоящий, хранилище журнала в памяти. Ответ `queued` без факта исполнения даёт `admit` и `outcome=done`. Ключ до драйвера не дошёл.

```powershell
Push-Location .claude/worktrees/lane-zh-41
try {
@'
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from pytest import MonkeyPatch
from Plugins.hub.device_hub.tests.test_stop_not_blocked import make_rig
from Plugins.hub.device_hub.tests.test_command_journal import _real_journal, _rig, _rows, _send

with TemporaryDirectory() as td, MonkeyPatch.context() as mp:
    sink = _real_journal(mp)
    try:
        with contextmanager(make_rig.__wrapped__)(Path(td), mp) as make:
            rig = _rig(make)
            d = rig.add("r1", "robot")
            calls = []

            def call(op, args):
                calls.append((op, dict(args)))
                return dict(status="ok", stage="queued", position=1, queue_len=1)

            d.call = call
            reply = _send(
                rig,
                "robot_enqueue_job",
                {"device_id": "r1", "job_id": "j-1", "run_token": "t-1", "x_mm": 2.0},
                origin="line",
                sender="layout",
            )
            print("driver", calls, "reply", reply)
            print("rows", [(r["event"], r.get("outcome"), r.get("job_id")) for r in _rows(sink)])
    finally:
        sink.close(timeout=2.0)
'@ | & ../../../.venv/Scripts/python.exe -B -
} finally { Pop-Location }
```

## 9. Действия, адресат и удаление в рабочем дереве

Прямой ввод дельт через тестовый мост в `GuiStateBindings` и `TelemetryViewModel`. Видны позднее подключение, пустой список и удаление. Отдельно проверены подмена `device_id` при сборке из проекта N7 и поведение `TreeStore` для C-203/C-209.

```powershell
@'
from unittest.mock import MagicMock
from multiprocess_framework.modules.frontend_module.state.telemetry_view_model import (
    TelemetryViewModel,
)
from multiprocess_prototype.frontend.state.bindings import GuiStateBindings, DELETED
from multiprocess_framework.modules.process_module.health.actions import check_action
from multiprocess_framework.modules.state_store_module.core.tree_store import TreeStore

vm = TelemetryViewModel()
b = GuiStateBindings(MagicMock(), read_model=vm)
action = dict(command="gate_open", args={"device_id": "g1"}, label="Open")
value = [dict(action, code="gate.closed")]
got = []


def delta(x, deleted=False):
    m = dict(data_type="state_delta", path="devices.conditions.g1", value=x, deleted=deleted)
    b._on_state_msg(m)
    vm.on_state_delta(m)


delta(value)
b.bind_fanout("devices.conditions.*", lambda p, v: got.append((p, v)))
delta([])
delta(None, True)
print("conditions", got, "removed", got[-1][1] is DELETED, vm.snapshot("devices.conditions"))
foreign = {"device_id": "g2"}
action["args"] = {"device_id": "g1", **foreign}
print("target", action["args"], "errors", check_action(action, {"gate_open"}, button=True))
tree = TreeStore()
tree.set("devices.state.g1.conn", {"conn": "connected"})
print("deltas", tree.merge("devices.state.g1", {}), "state", tree.get("devices.state.g1"))
tree.merge("devices.registry.g1", {"params": {"old": True}})
tree.merge("devices.registry.g1", {"params": {"new": True}})
print("params", tree.get("devices.registry.g1.params"))
tree.delete("devices.state.g1")
print("deleted", tree.get("devices.state.g1", None))
'@ | & .venv/Scripts/python.exe -B -
```
