# 1.5m-fix, часть B: отчёт исполнителя (developer)

Дерево `.claude/worktrees/kimi-journal`, ветка `feat/kimi-journal`, база `a462e9eb6`. Без push.

## Коммиты

| SHA | Что |
|---|---|
| `74629234a` | `fix(command)`: `observers_enabled`, отчёт плоскости спрашивает менеджер команд |
| `6670a600f` | `fix(robot_io)`: `_publish_lock` |
| `bd7fe4f77` | `test(observability)`: hazard-тесты голоса при отказе выключателя |

Этот отчёт — отдельный `docs`-коммит следом.

## Что сделано

- П.10. `ICommandManager.observers_enabled` — абстрактное свойство только для чтения. `CommandManager` читает его под
  `_observers_lock` (`core/command_manager.py:947-954`). README и STATUS модуля дополнены.
- П.11. `_COMMAND_OBSERVE_APPLIED_ATTR` и `setattr` убраны. `document_plane_report` спрашивает
  `observers_enabled is False` (`observability_wiring.py:1385`). Строка о выключении и раньше шла после успешного
  `set_observers_enabled(False)`; порядок не менялся.
- П.12. `Plugins/io/robot_io/plugin.py`: `_publish_lock` (`:93`); снимок регистров и `proxy.merge` под ним (`:331-348`);
  `log_warning` о сбое — после замка (`:352`). Флаг `_publish_failed` проверяется и ставится под замком.
- R1 и гонка `shutdown`/`_client` не тронуты.

## Блокируется ли `StateProxy.merge` на отправке

Нет. Путь по коду:

1. `state_store_module/proxy/state_proxy.py:271-292` — `merge` строит dict и зовёт `self._send`.
2. `state_proxy.py:1603-1617` — `_send` зовёт `router.send_async`; исключение ловит и пишет `_log_error`.
3. `router_module/core/router_manager.py:539-550` — `send_async` делает `_to_dict` и `AsyncSender.enqueue`. Middleware
   и `channel.send` идут в потоке отправителя.
4. `router_module/core/_sender.py:127-148` — `enqueue` использует `put_nowait`. При полной очереди сообщение
   отброшено, `dropped += 1`, `log_warning` в потоке вызывающего.
5. `process_module/generic/generic_process.py:99` — плагину достаётся именно этот `StateProxy` с `router_manager`.

Вывод: `process()` при вытеснении может ждать `_publish_lock`, пока другой поток строит сообщение и кладёт его в
очередь в памяти. IPC в это время не ждут. Исключения: полная очередь отправителя и брошенный `send_async` — тогда под
замком идёт ещё один вызов лога. Длительность не измерялась. Та же ветка `process()` до публикации уже пишет
`health.report_error` в своём потоке.

Проверка на настоящих объектах: `test_real_state_proxy_merge_returns_while_router_sender_is_stuck` — поток отправителя
стоит в send-middleware, 50 публикаций укладываются в 2 с.

## Прогоны

Все через гейт, сессия `claude-journal`:
`bash D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh <класс> claude-journal D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe -m pytest -q <ключи> <пути>`,
`PYTHONUTF8=1`, `PYTHONPATH` = корень дерева. Тесты фреймворка — из `multiprocess_framework/modules`.

Путь импорта (из корня дерева):
`D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\kimi-journal\multiprocess_framework\__init__.py`;
`Plugins.__path__` — то же дерево.

| Когда | Пути | Итог |
|---|---|---|
| до правок | `command_module/tests/test_observers_enabled_blind.py process_module/tests/test_command_report_blind.py` | `4 failed` |
| до правок | `Plugins/io/robot_io/tests/test_publish_order_blind.py` | `1 failed` (`записано по порядку возвратов: [2, 1]`) |
| после | `Plugins/io/robot_io/tests` (`-p no:randomly`, первый прогон) | `1 failed, 59 passed`: ошибка моего теста (`ctx.health` без сеттера) |
| после | `Plugins/io/robot_io/tests` | `60 passed` |
| после | `command_module/tests` | `172 passed` |
| после | `process_module/tests/`: `test_command_observer_seam.py test_command_report_blind.py test_document_plane_symmetry.py test_journal_companion_protection.py test_journal_seam.py test_journal_seam_hazards.py test_layer_policy_blind.py test_observability_document_wiring.py test_observability_documents_hazards.py test_plugin_context_contract.py` | `149 passed` |
| после | `Services/journal/tests` | `805 passed` |
| после | `process_module/tests/test_command_report_hazards.py test_command_report_blind.py` | `4 passed` |

5 слепых тестов зелёные. Слепые файлы не менялись.

- `ruff check` и `ruff format --check` по изменённым `.py` — `All checks passed!`, `6 files already formatted`; новый
  `test_command_report_hazards.py` — отдельно, чисто.
- `scripts/validate.py` — `Ошибок нет! Предупреждений нет!`.
- Pre-commit на всех трёх коммитах прошёл.

## Новые тесты автора

- `command_module/tests/test_observers_enabled.py` — абстрактность и read-only, переключение из другого потока,
  читатель во время незаконченного переключения, чтение из callback, `pickle`.
- `process_module/tests/test_command_report_hazards.py` — отказ выключателя; менеджер без свойства.
- `Plugins/io/robot_io/tests/test_publish_lock_hazards.py` — `_deque_lock` свободен при висящем `merge`; вытеснение ждёт
  только порядок публикации; два сбоя разом — одна строка; висящий лог не держит замок; настоящие `StateProxy` и
  `RouterManager`.

## Кандидаты инъекций (не прогонялись, это прогнозы)

| Свойство | Какую строку сломать | Какой тест покраснеет |
|---|---|---|
| Читатель не видит половину переключения | `command_manager.py:953` — убрать `with self._observers_lock` | `test_observers_enabled.py::test_reader_does_not_get_half_applied_switch` |
| Свойство отдаёт положение выключателя | `command_manager.py:954` — `return True` | `test_observers_enabled_blind.py::test_b3_observers_enabled_is_false_after_switch_off` |
| Отчёт без своего маркера | вернуть `setattr` после `switch(enabled)` (`observability_wiring.py:1505`) | `test_command_report_blind.py::test_b2_...` |
| `commands` есть только при выключенных | `observability_wiring.py:1385` — `is not True` | `test_command_report_hazards.py::test_report_without_observers_enabled_on_manager_has_no_commands_key` |
| Голос только после успешного выключения | перенести строку «выключены» выше `switch(enabled)` | `test_command_report_hazards.py::test_failed_switch_does_not_say_disabled` |
| Старый снимок не ложится поверх нового | `plugin.py:331` — убрать `with self._publish_lock` | `test_publish_order_blind.py::test_b4_...` |
| Снимок берётся под замком | собрать dict до `with` | `test_publish_lock_hazards.py::test_evicting_process_puts_job_first_...` (B4 это, по расчёту, не ловит) |
| `merge` не под `_deque_lock` | обернуть `with` в `with self._deque_lock` | `test_publish_lock_hazards.py::test_enqueue_passes_while_forwarder_publish_hangs_in_merge` |
| Лог не под замком публикации | перенести `log_warning` внутрь `with` | `test_publish_lock_hazards.py::test_hanging_failure_log_does_not_hold_publish_lock` |
| Одна строка на переход при двух потоках | убрать `with self._publish_lock` | `test_publish_lock_hazards.py::test_concurrent_publish_failures_give_one_warning` |
| `merge` не ждёт отправку | `state_proxy.py:1613` — `send` вместо `send_async` | `test_publish_lock_hazards.py::test_real_state_proxy_merge_returns_while_router_sender_is_stuck` |

## Отклонения

- Вне буквального списка FILES добавлен `process_module/tests/test_command_report_hazards.py` («тесты рядом» к п.11).
- `test_reader_does_not_get_half_applied_switch` держит приватный `_publish_observers`: другого шва для окна нет.
  Переименование метода сломает тест.
- Сообщение `DESIGN / FILES` перед первой правкой не отправлено; первая правка — позже пятого вызова (сначала
  читал код под вопрос о блокировке `merge`).

## Что осталось открытым / ненадёжно

- `process_module/managers/observability_reload.py:525-526` по-прежнему читает приватный `_observers_enabled` для
  readback. Публичное свойство теперь есть. Файл вне части B — не менял.
- ADR-CMD-008 (`command_module/DECISIONS.md`) свойство не называет: `DECISIONS.md` нет в FILES части B.
- `document_plane_report` показывает `commands` при любой причине выключения, не только из конфига. Так велит DESIGN.
- Снимок state не атомарен между полями: регистры пишутся без `_publish_lock` (часть — под `_deque_lock`, часть без
  замка). Порядок публикаций гарантирован, согласованность полей одного снимка — нет. Так было и раньше.
- Полная очередь `AsyncSender` отбрасывает новое сообщение: тогда в дереве остаётся старое значение до следующей
  публикации. Замок это не лечит.
- `_publish_lock` нереентерабелен. Путь «`merge` → лог → снова `_publish_state`» в коде не найден (поиск по чтению
  пути отправки, не доказательство).
- Если в процесс подставят другой `state_proxy` с блокирующим `merge`, `process()` при вытеснении будет ждать его.
- Тест на настоящем роутере проверяет только зависшую отправку, не полную очередь.
- Весь каталог `process_module/tests` и `multiprocess_prototype/backend/tests` (радиус из TESTS файла задачи) не
  запускались: бриф назвал файлы. Приложение и стенд не запускались.
- Инъекции не прогонялись.
- qex, serena, sentrux не использовались: поиск — `git grep` по дереву.

memory hits: `python .../scripts/memory/search.py observers publish lock robot_io state merge` -> по задаче полезного
нет (уроки о `state.merge` на стороне сервера).
