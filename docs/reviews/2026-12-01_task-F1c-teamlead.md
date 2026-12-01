# F1c — правило П-СТОП во framework: отчёт teamlead (2026-12-01)

**STATUS: DONE_WITH_CONCERNS** (код и тесты зелёные; замечания — в «Что осталось открытым»).

Ветка `feat/dsf-f1c-preempts`, дерево `.claude/worktrees/dsf-f1c`. Задача: `plans/2026-11-30_device-signal-foundation/tasks/F1c.md` (Д1–Д7).

## Итог

- `CommandManager.register_command(..., preempts=...)`: привязка стоп-класса хранится отдельно от `_executors`;
  отказы Д1 без значений аргументов; `metadata["preempts"]`; `preempts` вызывающего убирается в `register_command`,
  `overwrite_command`, `update_command_metadata` (там настоящее значение сохраняется).
- `handle_command`: для стоп-класса — снимок сообщения → `cancel_pending(key)` на потоке вызова → прежний путь
  (`_dispatch_command`, вынесен без изменений тела) → в `finally` повтор `sticky="stop:" + <имя>` при `key_from` и
  «занято». Повтор ловит `BaseException`, заменённый повтор молчит, прочий отказ — WARNING + метрика + `refused`.
- `ctx` наблюдателя — 11 ключей (`preempt_repeat`).
- `KeyedExecutor`: служебная запись никогда не исполняется на месте (Д7); тест h3a переписан (приёмка 23).
- `plugins/base.py`: `preempts` в белом списке; отказ с `preempts` — ERROR вместо INFO.
- Документы: ADR-CMD-009, README/interfaces `command_module`, `worker_module` (interfaces, README, DECISIONS),
  `process_module` README и строка в ADR-PM-056; `python -m scripts.sync` переписал глобальный индекс
  `multiprocess_framework/DECISIONS.md`.

## Прогоны (все — по одному файлу через гейт `light`, сессия `inspector-bottles-24`)

Путь импорта (тот же cwd и PYTHONPATH):
`python -c "import multiprocess_framework as m; print(m.__file__)"` ->
`D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\dsf-f1c\multiprocess_framework\__init__.py`.

Команда: `PYTHONPATH=<дерево> PYTHONUTF8=1 bash $M/scripts/machine_gate.sh light inspector-bottles-24 $M/.venv/Scripts/python.exe -m pytest -q --tb=short -p no:cacheprovider <файл>`.

| Файл | Итог |
|---|---|
| command_module/tests/test_preempt_stop.py (тестер) | 53 passed (до правки: 53 red) |
| process_module/tests/test_plugin_preempt_options.py (тестер) | 5 passed (до правки: 4 red, 1 green) |
| command_module/tests/test_preempt_stop_hazards.py (мой) | 9 passed |
| command_module/tests/test_base_command_manager.py | 10 passed |
| command_module/tests/test_command_executor_by_name_acceptance.py | 2 passed |
| command_module/tests/test_command_executor_fork_acceptance.py | 5 passed |
| command_module/tests/test_command_executor_fork_hazards.py | 15 passed |
| command_module/tests/test_command_manager.py | 18 passed |
| command_module/tests/test_command_observer.py | 9 passed |
| command_module/tests/test_command_observer_hazards.py | 14 passed |
| command_module/tests/test_command_observer_unknown.py | 4 passed |
| worker_module/tests/test_keyed_executor_acceptance.py | 10 passed |
| worker_module/tests/test_keyed_executor_hazards.py | 18 passed |
| worker_module/tests/test_keyed_executor_preempt.py | 10 passed |
| worker_module/tests/test_keyed_executor_preempt_hazards.py | 16 passed |
| process_module/tests/test_plugin_command_options.py | 8 passed |
| process_module/tests/test_plugin_command_options_acceptance.py | 5 passed |
| Services/journal/tests/test_command_origin.py | 15 passed |

`ruff check -q` по изменённым файлам — чисто; `scripts/validate.py` (гейт light) — «Ошибок нет»; `sentrux check .` —
1 нарушение `no_god_files` (4 файла, в том числе `Services/journal/tests/test_command_origin.py` fan-out 17). Импорты
этого файла я не менял (правка — литерал списка); бриф говорит, что одно такое нарушение есть в `main`. Сравнения
списка с `main` прогоном я не делал.

## Хазард-тесты (`test_preempt_stop_hazards.py`)

h1 СТОП на потоке приёма, пока повтор держится на рабочем (параллельно; свой повтор после первого); h2 два СТОП одного
ключа из двух потоков (повтор один); h3 обработчик `stop` зовёт `clear_queue` того же прибора (порядок повторов);
h3b `reply` снятой шлёт `stop` (повторный вход в снятие); h4 `should_reject` между постановкой и исполнением повтора;
h5 / h5b наблюдатель бросает `Exception` / `BaseException` на фазах повтора; h6 порядок ответов снятых и поток;
h7 снятие до подачи в свой исполнитель (`targets="all"`), зонд — `should_reject` исполнителя `stop_ex`.

## Матрица инъекций (скрипт: патч -> прогоны файлов через гейт -> откат байт в байт)

Ожидание записано в скрипт до прогона. 14 из 15 — совпало точно.

| № | Инъекция | Предсказано | Наблюдалось |
|---|---|---|---|
| I1 | убрать снятие (`busy=False`) | 32 | 32 (после добавления h7 — 33, h7 тоже ждан) |
| I2 | убрать повтор | 26 | 26 |
| I3 | снятие после обработчика | rule6, acc16_reply, h6 | + h7 (добавлен под эту инъекцию), + acc16_cancel_exception, acc17_base_exception, acc17_repeat_base — артефакт формы инъекции (перенесённый `cancel_pending` без своего `except`, повтор зависит от `busy` после обработчика) |
| I4 | повтор без метки | 5 | 5 |
| I5 | повтор без `sticky` | 6 (+ h2 «может») | 6 |
| I6 | имя без команды | acc10, acc13, h3 | то же |
| I7 | служебная снова на месте | acc18, acc23, h3a | то же |
| I8 | не считать `busy` при исключении | acc16 ×2 | то же |
| I9 | повтор не в `finally` | acc17_base, acc17_repeat_base | то же |
| I10 | без снимка | acc19 | то же |
| I11 | заменённый повтор шумит | acc12, h2 | то же |
| I12 | повтор выпускает `BaseException` | acc17_repeat_base, h5b | то же |
| I13 | нет `metadata["preempts"]` | acc09_metadata, acc07_accepted | то же |
| I14 | base.py: INFO вместо ERROR | 2 теста (3 узла) | то же |
| I15 | ключа `preempt_repeat` нет в `ctx` | 6 | 6 |

Расхождение с картой инъекций задачи: «снятие после подачи в свой исполнитель -> 14». Приёмка 14 смотрит только к
возврату `handle_command`, а перенос снятия за подачу (но до возврата) она не ловит: под I3 обе части приёмки 14
остались зелёными. Ловит h7.

## Что я истолковал, а не взял из текста

- Повтор не пишет метрику `execution.attempts` и DEBUG «Handling command»: Д3 называет только метрики исхода
  (`_finish_command`).
- `BaseException` обработчика повтора: одна ERROR **и** WARNING с метрикой `errors` через `_finish_command` («исход как
  неуспешный ответ»); причина в конверте — только имя типа (`{"status": "error", "reason": "<тип>"}`), без текста.
- `BaseException` вне обработчика на повторе (наблюдатель, логгер) ловит внешняя обёртка действия: одна ERROR, без
  метрики исхода.
- Сбой `executor.submit` повтора (`Exception`) — одна ERROR, ответ СТОП не меняется; `BaseException` из `submit`
  выходит наружу.
- Код отказа `preempted` в `command_manager.py` — литерал, без импорта `worker_module.keyed_executor`.
- `metadata` вызывающего копируется только когда в нём есть ключ `preempts` (иначе объект тот же, как сегодня).
- Строка `CTX_KEYS` журнального теста: одно слово добавлено, форматтер разбил строку на 13 строк (длина > 120).
- `Co-Authored-By` — `Claude Opus 5.5` (модель, которая писала), а не `Sonnet 5.5` из брифа; в коммите есть `Rejected:`
  (требование роли для архитектурных коммитов).

## Что осталось открытым / ненадёжным

- Повтор исполняется на рабочем параллельно новому СТОП на потоке приёма (h1 это фиксирует, а не запрещает):
  обработчик стоп-класса обязан быть потокобезопасным — проверить у драйверов F1a.
- Обработчик стоп-класса, который сам зовёт ту же стоп-команду того же прибора, на повторе ставил бы новый повтор
  снова и снова. Тестом не покрыто (записано в ADR-CMD-009 как остаток).
- `manages_own_reply` вместе с `preempts` (без своего исполнителя) не запрещён и не проверен.
- Нехешируемое имя команды при непустой таблице стоп-класса — `None` (как «нет привязки»); при непустой `_executors`
  `TypeError` остаётся как был. Не проверено тестом.
- Не проверено, один ли поток приёма команд в процессе на живом стенде (опровергатель П-СТОП, `design.md` §9).
- `sentrux`: сравнения списка god-файлов с `main` прогоном нет.
- Размер документов (`process_module/DECISIONS.md` 564 КБ, README `process_module` 92 КБ, `worker_module` README и
  DECISIONS > 32 КБ) превышает бюджет хука и до этой задачи; не делил — вне задачи.
- serena, qex, graphify, codegraph в этой сессии не применял (дерево — ветка, их индексы описывают `main`); поиск
  вызывающих — `git grep`.

## Правки по ревью кода (две находки, `af851e55f`)

1. `preempts` + `key_from` + `metadata.manages_own_reply` — отказ регистрации (`False`, один WARNING). Хазард h8.
2. Стоп из самого повтора с пересекающимся ключом повтора не ставит: метка потока (`threading.local` уровня модуля,
   стек ключей) ставится в действии повтора. Хазарды h9 (обработчик зовёт свой стоп), h10 (`A` -> `B` -> `A` на одном
   ключе), h11 (стоп другого ключа из повтора — повтор ставится).
Инъекции: J1 (отказ убран) -> h8; J2 (метка не читается) -> h9, h10; J3 (метка без пересечения ключей) -> h11 —
все три совпали с предсказанием. Хазард-файл: 13 passed; прочие файлы — без изменений в счёте.

memory hits: `scripts/memory/search.py preempt stop keyed executor sticky` -> `project_executor_pause_is_a_developer_mode.md`,
`project_one_keyed_queue_replace_pm_ready_gate.md`, `feedback_operator_stop_is_tested_while_the_robot_moves.md` (прочие не по теме).
