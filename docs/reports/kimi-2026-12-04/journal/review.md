# Ревью области journal / robot_io

Смотрел собственный дифф, изменённые файлы целиком, их вызывающие пути и связанные тесты. Использованы
карточки Atlas `process_module`, `services/journal`, `prototype/frontend/widgets/tabs`, blueprint конструктора,
`multiprocess_framework/DECISIONS.md`, план журнала и реестры `plans/queue/`. Независимого reviewer не было.

## R1 — баг, HIGH: shutdown молча снимает ожидающие задания

- **Где:** `Plugins/io/robot_io/plugin.py:108-118`; прежний тест закрепляет очистку в
  `Plugins/io/robot_io/tests/test_robot_io_plugin.py:106-112`.
- **Вход → получено → должно быть:** два принятых задания в deque, затем `shutdown()` → deque пуст,
  `jobs_dropped=0`, `last_dropped_job=""`, health-инцидентов нет. Есть только INFO
  `remaining_in_deque=2`. Должна быть явная политика останова: либо ограниченный drain, либо каждая отмена
  посчитана и видна с подписью задания. Сейчас оператор не отличит ожидаемую отмену от потери.
- **Подтверждение на настоящем плагине и существующих тестовых doubles:**

```bash
export PYTHONUTF8=1 PYTHONPATH="$PWD" QT_QPA_PLATFORM=offscreen && bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-journal "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -c "from Plugins.io.robot_io.tests.test_loud_drops import _make_plugin, _job, _health_lines; p,c,s,_=_make_plugin(); p.process([_job('А',0), _job('Б',1)]); print('before:', len(p._deque), p._reg.jobs_dropped); p.shutdown(c); print('after:', len(p._deque), p._reg.jobs_dropped); print('last_dropped_job:', repr(p._reg.last_dropped_job)); print('incidents:', s.errors.incidents); print('health:', _health_lines(s)); print('logs:', [text for level,text in s.logs.records if 'remaining_in_deque' in text])" > docs/reports/kimi-2026-12-04/journal/logs/review_shutdown_drops.txt 2>&1
```

```output log=logs/review_shutdown_drops.txt
before: 2 0
after: 0 0
last_dropped_job: ''
incidents: []
health: []
logs: ['RobotIoPlugin v2: shutdown (forwarded=0, dropped=0, remaining_in_deque=2)']
```

- **Последствие для человека:** после останова нельзя узнать, какие детали робот уже не обработает.
- **Совет:** отдельной задачей владельца выбрать drain или отмену; при отмене вынимать элементы под общим
  замком, а health/state вызывать вне его. Проверить повторный shutdown, гонку enqueue/shutdown, отсутствие
  двойного счёта и срок останова. Размер: средне. Существующий тест очистки не ослаблять, а дополнить
  наблюдаемым исходом. В P6 это старое поведение вне ACCEPTANCE, поэтому здесь не изменено.
- **Реестр:** C-193 описывает eviction/no_client и драйвер, но не shutdown; C-104 — отказ хаба. Черновик:
  `| C-NN | robot_io.shutdown очищает ожидающие задания без jobs_dropped и health | 2 задания -> shutdown: deque 0, dropped 0, incidents []; logs/review_shutdown_drops.txt | открыт; выбрать bounded drain или громкую отмену, тест гонки enqueue/shutdown |`

## R2 — костыль, MEDIUM: readback живёт в чужом приватном атрибуте

- **Где:** `multiprocess_framework/modules/process_module/managers/observability_wiring.py:1380`,
  `:1465`, `:1491-1504`; состояние фактически хранится в
  `multiprocess_framework/modules/command_module/core/command_manager.py:203-206,933-949`.
- **Что не так:** `apply_command_observe_switch` после успеха пишет
  `command._observability_observe_applied` через `setattr`, а отчёт читает его через `getattr`.
  Получилось два источника состояния: `_observers_enabled` у менеджера и параллельный маркер снаружи.
  Сейчас тест отказа закрывает ложное `observe=false`, но контракт допускает дрейф при другом вызывающем.
  Это гипотеза о риске по чтению кода, не воспроизведённый функциональный дефект.
- **Последствие:** диагност может видеть не состояние менеджера, а результат прошлой записи одного помощника.
- **Совет:** добавить read-only `observers_enabled` в `ICommandManager` и `CommandManager`, читать под тем же
  замком; внешний маркер заморозить и после миграции не использовать. Отчёт должен отличать `True`, `False`
  и «менеджер не поддерживает readback». Затронуты `command_module/interfaces.py`, `core/command_manager.py`,
  `observability_wiring.py`, mocks и тесты. Размер: средне. Проверить успех, исключение переключателя и
  конкурентное переключение.
- **Реестр:** совпадений нет. Черновик backlog:
  `- CommandManager: публичный read-only observers_enabled вместо внешнего _observability_observe_applied; тесты успеха/отказа/гонки.`

## R3 — костыль, MEDIUM: политика журнала прибита строками в общем composer

- **Где:** `multiprocess_framework/modules/process_module/configs/observability_companion.py:251-290`.
- **Что не так:** общий `compose_recipe_layer` знает точную фабрику
  `Services.journal.wiring:make_journal_sink`, resolver и форму `rejected_overrides`. Динамический import-path
  сохраняет слои, но следующий защищённый service потребует новой ветки во фреймворке. Обёртка журнальной
  фабрики под другим именем не попадёт в эту защиту; это гипотеза по условию `if _JOURNAL_FACTORY not in …`,
  отдельно не прогонялась.
- **Последствие:** расширение конструктора новым сервисом снова создаст специальный случай и риск пропуска.
- **Совет:** не импортировать `Services` статически, а разрешить секции фабрики декларативный
  `policy: "пакет:resolver"`; общий composer передаёт L1/L2 и получает каноническую секцию плюс структурные
  отказы. Журнал объявляет свой resolver в конфиге, остальные секции без `policy` не меняются. Нужны схема,
  whitelist/валидация import-path и одинаковые boot/reload/switch тесты. Размер: средне. Сначала отдельный
  DESIGN и стадия 0: это новый общий контракт, а не точечный рефакторинг.
- **Пересечения:** 1.5m требовал только журнал и запрещал статический `Services`; общего resolver в
  `plans/2026-11-27_journal-unified-service` и `multiprocess_framework/DECISIONS.md` не найдено.
- **Реестр:** совпадений нет. Черновик backlog:
  `- Observability layers: декларативный policy import-path у factory вместо журнального if в composer; boot/reload/switch и чужая фабрика.`

## R4 — слабый тест, MEDIUM: массовая гонка не ловила неверный замок

- **Где:** исходный `test_two_writers_drop_count_equals_warning_count` в
  `Plugins/io/robot_io/tests/test_loud_drops.py:78-100`.
- **Вход → получено → должно быть:** в `_enqueue` заменён общий замок на `threading.Lock()` → три исходных
  теста дали `3 passed`, хотя атомарности нет. Сторож должен краснеть на таком патче.
- **Доказательство:** `logs/p6_inject_new_lock.txt`, итог `3 passed`. После добавления управляемого
  чередования повторный патч дал `1 failed, 3 passed`: вторая потеря повторила `исходное 0` вместо
  `исходное 1` (`logs/p6_inject_new_lock_interleave.txt`).
- **Последствие:** одного равенства счётчиков недостаточно — можно потерять одно задание дважды в отчёте и
  не заметить другое.
- **Совет и итог:** оставить детерминированный `InterleavedDeque` (`test_loud_drops.py:103-148`) вместе с
  массовым тестом: первый проверяет конкретное окно, второй — инвариант на длинной нагрузке. Уже исправлено
  в `e437c123b`, результат подтверждён в `73da61016`; пакет после восстановления — `31 passed`.
- **Реестр:** новая запись не нужна, слабость закрыта в этой ветке.

## R5 — костыль, LOW: ожидание воркера не пробуждается событием останова

- **Где:** `Plugins/io/robot_io/plugin.py:242-257`.
- **Что не так:** пауза и пустая очередь используют `time.sleep(0.1)` и `time.sleep(0.02)`. Вход stop во время
  сна → выход откладывается до конца интервала. Это подтверждение формы кода, не живой замер задержки.
- **Последствие:** небольшой лишний хвост останова и постоянный polling пустой очереди.
- **Совет:** минимально заменить сон на `stop_event.wait(timeout)` с проверкой результата; если профилирование
  покажет цену polling, использовать `Condition` над тем же замком и будить из `_enqueue`/`request_stop`.
  Health и IPC по-прежнему вне замка. Не создавать отдельный thread-loop: воркер уже принадлежит
  `worker_module`. Размер: мало для `Event.wait`, средне для Condition. Проверить stop на паузе, пустой
  очереди и во время IPC.
- **Реестр:** совпадений нет. Черновик backlog:
  `- robot_io forwarder: stop-aware wait вместо time.sleep; замерить задержку stop, Condition только после необходимости.`

## R6 — документ/инструмент, MEDIUM: два плана делят slug word-layout

- **Где:** канонический P6 в `plans/word-layout.md:229`; одноимённые P3/P4 также есть в
  `plans/word-layout/tasks/P3.md:1-5` и `plans/word-layout/tasks/P4.md:1-5`. Atlas отбрасывает повторный slug в
  `scripts/atlas/adapters/plans.py:112-123`.
- **Вход → получено:** `python -m scripts.atlas pack word-layout#P6` → `atlas: task not found`;
  `atlas check` на первых коммитах P6 → два `REF_TO_MISSING`. `plans_progress` показал одновременно
  `plans/word-layout` (P3/P4) и `plans/word-layout.md` (P1…P9). После удаления только трейлера `Task` из двух
  своих коммитов и сохранения точного `Refs: plans/word-layout.md`: `0 new blocking`.
- **Последствие:** ссылка на реально существующий P6 не работает, а гейт блокирует корректную задачу.
- **Совет:** владельцу документов выбрать один канонический план и уникальные slug; старые строки не удалять,
  а перевести по правилам `[SUPERSEDED]`/переноса с сохранением ссылок. Не ослаблять проверку Atlas.
  Размер: средне из-за истории ссылок. Проверить `pack`, `check` и все ссылки P3/P4/P6.
- **Логи:** `logs/atlas_check.txt`, `logs/atlas_word_layout_tasks.txt`, `logs/atlas_p6_pack.txt`,
  `logs/atlas_check_after_rebase.txt`.
- **Реестр:** отдельной записи не найдено. Черновик:
  `| C-NN | plans/word-layout и plans/word-layout.md делят slug; Task word-layout#P6 не разрешается | atlas pack -> task not found, check -> REF_TO_MISSING; после удаления Task 0 blocking | открыт; выбрать канонический путь и сохранить старые ссылки |`

## R7 — идея, MEDIUM: синхронное чтение журнала на потоке окна

- **Где:** `multiprocess_prototype/frontend/widgets/tabs/journals/journal_panel.py:4-7,98-109` и
  `journal_presenter.py:78-98`.
- **Что не так:** refresh, выбор группы и next_page синхронно читают журнал. На большой базе окно ждёт запрос.
  Для 1.0 это сознательно принято в `journal_panel.py`; новым дефектом не считаю.
- **Последствие:** на медленном хранилище оператор видит подвисшее окно.
- **Совет:** сначала выполнить уже запланированный замер `prefix` против `eq` на 500 000 строк. Если задержка
  остаётся, чтение вынести в существующий worker/Qt-механизм, а каждому запросу дать монотонный generation:
  поздний ответ прежней группы не должен перезаписать новую. Presenter остаётся Qt-free. Размер: средне.
- **Реестр:** уже есть `plans/queue/backlog.md:124` с замерами 0,28 с на 1 000 000 строк и решением
  «после 1.0». Новая строка не нужна.
