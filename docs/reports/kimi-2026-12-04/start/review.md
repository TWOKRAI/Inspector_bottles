# review.md — поток start (Промт 0), ревю камерного диффа и коммита c92dfa8a3

Смотрел: рабочий дифф (7 камерных файлов), целиком `Services/code_reader/driver.py`,
`Services/code_reader/plugin/device_plugin.py`, `Services/code_reader/plugin/device_registers.py`,
дифф `Services/camera_device/plugin_base.py` и `backend_ctl/probes/camera_stand_probe.py` из c92dfa8a3,
вызывающие места `READINESS_TEXT`, `source_target_fps` → `SourceProducer.target_fps`, интерфейс
`Services/camera_device/interface.py`. Независимого ревью не было — это мой прогон по правилам раздела
«Дополнительно».

## R1 — баг (красный тест на main), MEDIUM

- Где: `multiprocess_prototype/recipes/tests/test_stand_camera_packet_size.py:45,55`; причина —
  `multiprocess_prototype/recipes/hikvision_id3013_quad.yaml` и `..._quad_hw.yaml` (`packet_delay: 0`),
  внесённые коммитом c92dfa8a3.
- Что не так: коммит c92dfa8a3 перевёл quad-рецепты на `packet_delay: 0`, а старый тест
  `test_stand_camera_packet_size.py` ожидает `packet_delay == 400` и «не (True, 1500, 0)». Тест красный
  на чистом `HEAD` (c92dfa8a3): прогон во временном дереве `.claude/worktrees/kimi-start-clean`,
  команда и вывод — `logs/packet_size_clean_head.txt` (2 failed). В `plans/queue/defects.md` и
  `backlog.md` записи нет (grep по `packet|stand_camera` пусто). Человек видит красный прогон тестов
  и не может отличить старый дефект от нового.
- Важность: MEDIUM (тест-репутация; не падение).
- Совет: привести ожидание теста к решению владельца (`packet_delay: 0`) в отдельной задаче — вход
  `hikvision_*.yaml` с `packet_delay: 0`, ожидание `400` устарело по замеру стенда. Правка мала
  (один тест-файл), проверка — прогон этого файла. В Промте 0 файл вне списка разрешённых, не трогаю.
- Черновик строки реестра (`plans/queue/defects.md`):
  `test_stand_camera_packet_size (2 теста) — ожидает packet_delay=400, рецепты quad/quad_hw на 0 с c92dfa8a3; красный на main c92dfa8a3, docs/reports/kimi-2026-12-04/start/logs/packet_size_clean_head.txt`.

## R2 — баг (гипотеза, по чтению кода), MEDIUM

- Где: `Services/code_reader/driver.py:39-42` (`_ENUM_NAMES["TriggerSource"] = {0: "Line0", 7: "SelfTrigger", 9: "SelfTrigger"}`),
  чтение в `get_param` (`driver.py:115-117`).
- Что не так: код 9 при read-back тоже переводится в `"SelfTrigger"`, хотя запись `set_enum_str(..., "SelfTrigger")`
  ставит 7 (тест `test_reader_device_slice.py:140`). Если прибор вернул 9, проверка «прочитанное == цели»
  пройдёт, хотя фактический enum отличается от записанного. Кроме того, коды вне таблицы возвращаются
  как `int` (`get_param` вернёт `1`, а не строку) — тип ответа нестабилен, а register ждёт
  `Literal["Line0", "SelfTrigger"]`. Прогон не делал — гипотеза по чтению кода. Человеку: сверка
  «записано = прочитано» может пройти при неверном режиме триггера.
- Важность: MEDIUM.
- Совет: обратная таблица строится из одной прямой таблицы имя→код (7), дублирование 9 убрать или
  задокументировать, чей это код; неизвестный код возвращать как строку `"unknown:<n>"` либо ошибку
  `PortError("other")`, чтобы сверка честно падала. Затронет только `driver.py` + тест
  `test_mvcr_port_contract.py`. Размер — мало.

## R3 — костыль (дубль логики), LOW

- Где: `Services/code_reader/driver.py:49-72` (`MvcrSdk` со счётчиком ссылок) и аналог в
  `Services/hikvision_camera/driver.py` (`MvsSdk`, используется в `test_driver_mvs.py:281-286`).
- Что не так: один и тот же паттерн «refs + lock + RuntimeError при разбалансе» реализован дважды
  в двух драйверах; интерфейс уже требует его (`interface.py:216` «SDK взят через acquire()»).
- Важность: LOW (дрейф копий при правках).
- Совет: вынести счётчик ссылок в `Services/camera_device/` (общий helper рядом с `interface.py`),
  оба драйвера берут его. Размер — мало/средне, проверка — существующие тесты refs в
  `Services/camera_device/tests` и `Services/hikvision_camera/tests/test_driver_mvs.py`.

## R4 — костыль (мёртвая ветка + тип), LOW

- Где: `Services/code_reader/driver.py:98` (`if ident is None`) при сигнатуре
  `open(self, ident: DeviceIdentity)` и контракте `interface.py:242`, где `ident` не `Optional`.
- Что не так: ветка «ident = None» недостижима по типу интерфейса; если её всё же вызывают с None,
  аннотация врёт. Ветка «на всякий случай».
- Важность: LOW.
- Совет: либо поправить аннотацию на `DeviceIdentity | None` в интерфейсе и драйвере (если вызов с
  None реален), либо убрать ветку. Размер — мало.

## R5 — документ/костыль (магическое число), LOW

- Где: `multiprocess_prototype/recipes/hikvision_dual.yaml`, `..._quad.yaml`, `..._quad_hw.yaml`
  (`source_target_fps: 60` при `frame_rate: 26.0` / `20.0`).
- Что не так: `source_target_fps` — потолок троттлинга `SourceProducer`
  (`multiprocess_framework/modules/process_module/generic/source_producer.py:46`,
  передача — `generic_process.py:391`), т.е. 60 против реальных 20–26 FPS безвредно, но число
  нигде не объяснено и выглядит как расхождение рецепта с камерой. Гипотеза по чтению кода,
  на стенде не проверял. Человеку: читая рецепт, ожидает 60 к/с там, где прибор даёт 20.
- Важность: LOW.
- Совет: комментарий в рецептах, почему потолок 60 (или выровнять с `frame_rate`). Размер — мало.

## R6 — костыль (запасной getattr), LOW

- Где: `Services/camera_device/plugin_base.py:495` (рабочий дифф, входит в камерный коммит).
- Что не так: `getattr(type(self), "READINESS_TEXT", CameraDevicePlugin.READINESS_TEXT)` — запасное
  значение недостижимо: `READINESS_TEXT` — `ClassVar` базового класса (`plugin_base.py:226`),
  переопределён только в `CodeReaderDevicePlugin` (`device_plugin.py:29`), удалить его наследнику
  нечем; `type(self).READINESS_TEXT` всегда разрешим. Запасное значение замаскировало бы реальную
  ошибку (например, частичный dict без ключа) вместо громкого падения. По правилам раздела
  «Дополнительно» — это паттерн «getattr с запасным значением».
- Важность: LOW.
- Совет: вернуть прямое обращение `type(self).READINESS_TEXT`; если задумано «не у всех наследников»,
  проверять полноту dict ключей на configure(). Размер — мало.

## R7 — баг (расширение известного красного C-106), MEDIUM

- Где: `Services/code_reader/driver.py:23` (`logger = logging.getLogger("code_reader.driver")`),
  внесено коммитом c92dfa8a3.
- Что не так: сторож `logger_module/tests/test_std_logger_guard.py::test_no_bare_stdlib_logger_outside_whitelist`
  на main и так красный (C-106, шесть мест), а c92dfa8a3 добавил седьмое место голого
  `logging.getLogger`. Подтверждено прогоном: в логе `logs/framework_outward.txt` (строки 127–134)
  семь Hit, среди них `Services/code_reader/driver.py:23`; на чистом HEAD по отдельности тест красный
  (`logs/framework_reds_clean_head.txt`). Человеку: новый код сразу добавляет нарушение правила
  проекта 6 вместо `get_std_logger(__name__)`.
- Важность: MEDIUM (правило проекта; не падение).
- Совет: заменить на `get_std_logger(__name__)` из `logger_module` либо осознанная строка белого
  списка с причиной. Затронет `Services/code_reader/driver.py` + прогон сторожа. Размер — мало.
- В реестре есть: C-106 (`plans/queue/defects.md`), открыт; нового места там нет — приложить к записи.

## R8 — баг (расширение известного красного C-94), MEDIUM

- Где: `multiprocess_prototype/recipes/hikvision_capture.yaml` (добавлен коммитом c92dfa8a3) против
  литерала 30 в `process_manager_module/tests/test_dotted_process_name.py:164` и
  `test_unapplied_metadata_check.py:368`.
- Что не так: рецептов стало 31, литерал сторожей остался 30 — оба теста красные
  (`assert 31 == 30`, лог `logs/framework_outward.txt` строки 145–160); на чистом HEAD по отдельности
  красные (`logs/framework_reds_clean_head.txt`). Тот же класс, что C-94: рецепт добавлен без правки
  литералов. Человеку: два сторожа рецептов постоянно красные, новые расхождения тонут в них.
- Важность: MEDIUM.
- Совет: поднять литералы до 31 и переименовать `test_m10_recipe_set_is_the_known_23` (имя уже врёт:
  внутри 30). Затронет два тест-файла фреймворка. Размер — мало.
- В реестре есть: C-94 (`plans/queue/defects.md`) — тот же класс, очередное повторение; черновик
  дополнения строки — в final.md.
