# F7c. Инвентаризация настроек устройств в рецептах

Шаг 0 от 14 декабря 2026 года. Рабочая копия `pair-red`, срез `9264fb8779bd50307ceece8e6b398f15428db18b`.
Зависимость 0.1 открыта. Проведена только диагностика по [заданию F7c](../tasks/F7c.md).

**Кандидаты на удаление — девять строк в трёх записях `robot_main` протокола `delta_v2`.** Три ключа
`word_order`, `feed_poll_s` и `telemetry_interval_s` унаследованы из рецептов v1. У v2 нет читателя этих
полей в `params`. Все пять значений `poll_interval_s` относятся к частотным преобразователям и используются.

## Охват

Разобраны все 31 файла `multiprocess_prototype/recipes/*.yaml` через `yaml.safe_load`. Учитывался только
верхний уровень `devices`, как в `multiprocess_prototype/recipes/devices_sync.py:26–61`. В девяти файлах
нашлось 16 записей, включая четыре с пустым `params`. Всего 67 вхождений 18 разных ключей первого уровня.
Вложенный `P_ZONE_MAX` учитывается внутри `robot_params`. Конфигурация плагинов в `blueprint` и файлы
из `recipes/tests/fixtures` в выборку не входят.

Классы определены по `Services/device_hub/kinds.py:202–226`. Из девяти роботов три используют
`RobotDriverV2`, шесть — `RobotDriver`. Все семь ПЧ используют `VfdDriver`. В том же реестре есть
`hikvision` и `generic_modbus`, но в верхнем разделе `devices` у них нет записей.

## Записи рецептов

В первой колонке указаны строки записи внутри `multiprocess_prototype/recipes/`. Пути в последней
колонке приведены от `Services/device_hub/drivers/`. Полный путь до читателя хаба указан ниже.

| Файл и строки | id | Вид / протокол | Ключи `params` | Кто читает |
|---|---|---|---|---|
| `camera_robot_calibration.yaml:41–53` | `robot_main` | robot / delta_universal3 | word_order, feed_poll_s, telemetry_interval_s | `robot_driver.py:98–99,995` |
| `camera_robot_calibration.yaml:54–65` | `vfd_belt` | vfd / gd20_bridge | freq_max_hz, default_freq_hz, poll_interval_s, stale_polls_limit | `vfd_driver.py:83,160` и хаб |
| `dataset_circle_capture.yaml:408–417` | `1` | robot / delta_universal3 | `{}` | Явных настроек нет |
| `dataset_circle_capture.yaml:418–425` | `2` | vfd / gd20_bridge | `{}` | Явных настроек нет |
| `hikvision_letter_robot.yaml:56–72` | `robot_main` | robot / delta_v2 | word_order, feed_poll_s, telemetry_interval_s, max_reconnect_attempts, servo_off_running | Первые три не читаются. Остальные — `base.py:409`, `robot_driver_v2/driver.py:182–185` |
| `hikvision_letter_robot.yaml:73–85` | `vfd_belt` | vfd / gd20_bridge | freq_max_hz, default_freq_hz, poll_interval_s, stale_polls_limit, max_reconnect_attempts | `vfd_driver.py:83,160`, `base.py:409` и хаб |
| `hikvision_letter_robot_noreconn.yaml:59–75` | `robot_main` | robot / delta_v2 | word_order, feed_poll_s, telemetry_interval_s, max_reconnect_attempts, servo_off_running | Первые три не читаются. Остальные — `base.py:409`, `robot_driver_v2/driver.py:182–185` |
| `hikvision_letter_robot_noreconn.yaml:76–88` | `vfd_belt` | vfd / gd20_bridge | freq_max_hz, default_freq_hz, poll_interval_s, stale_polls_limit, max_reconnect_attempts | `vfd_driver.py:83,160`, `base.py:409` и хаб |
| `letter_robot_sim.yaml:71–87` | `robot_main` | robot / delta_v2 | word_order, feed_poll_s, telemetry_interval_s, max_reconnect_attempts, servo_off_running, robot_params.P_ZONE_MAX | Первые три не читаются. Остальные — `base.py:409`, `robot_driver_v2/driver.py:182–185,263–274` и источник параметров |
| `letter_robot_sim.yaml:88–100` | `vfd_belt` | vfd / gd20_bridge | freq_max_hz, default_freq_hz, poll_interval_s, stale_polls_limit, max_reconnect_attempts | `vfd_driver.py:83,160`, `base.py:409` и хаб |
| `line_filter_inspect.yaml:146–155` | `23` | robot / delta_universal3 | `{}` | Явных настроек нет |
| `line_filter_inspect.yaml:156–163` | `55` | vfd / gd20_bridge | `{}` | Явных настроек нет |
| `phone_sketch.yaml:34–58` | `robot_main` | robot / delta_universal3 | word_order, feed_poll_s, telemetry_interval_s, draw_speed_pct, draw_travel_pct, draw_accel, pen_down_mm, pen_up_mm, draw_pass_size, draw_verify, draw_retry | `robot_driver.py:98–99,115–119,122,995–999` |
| `robot_demo.yaml:26–31` | `robot_main` | robot / delta_universal3 | word_order, feed_poll_s, telemetry_interval_s | `robot_driver.py:98–99,995` |
| `robot_demo.yaml:32–37` | `vfd_belt` | vfd / gd20_bridge | freq_max_hz, default_freq_hz, poll_interval_s, stale_polls_limit | `vfd_driver.py:83,160` и хаб |
| `webcam_sketch.yaml:33–57` | `robot_main` | robot / delta_universal3 | word_order, feed_poll_s, telemetry_interval_s, draw_speed_pct, draw_travel_pct, draw_accel, pen_down_mm, pen_up_mm, draw_pass_size, draw_verify, draw_retry | `robot_driver.py:98–99,115–119,122,995–999` |

## Что определяет поведение устройства

- **Робот v1.** В `Services/device_hub/drivers/robot_driver.py:98–99,370,377,571,1017–1029` задаются
  и применяются интервалы чтения телеметрии и опроса при ожидании приёма задания и освобождения робота.
  В строках 989–999 драйвер передаёт `word_order`,
  `draw_pass_size`, `draw_verify` и `draw_retry` в `RobotConfig`. Клиент проверяет результат прохода
  в `Services/robot_comm/core/client.py:627,643`. Удаление полей v1 из `robot_demo.yaml` не требуется.
- **Робот v2.** `Services/device_hub/drivers/robot_driver_v2/driver.py:178–200,355` читает
  `servo_off_running` и передаёт политику в условие работы. Сохранить `warning` во всех трёх записях.
  Поля клиента отбираются по `robot_driver_v2/texts.py:117–124`. Трёх ключей v1 там нет.
  Фабрика транспорта на пути `robot_driver_v2/driver.py:485–491` читает `transport.word_order`
  (`Services/device_hub/transports.py:40,63,92`). Перенос `params.word_order` в `transport` изменил бы
  действующую конфигурацию. При очистке этот перенос исключить.
- **Параметры симулятора.** Сохранить `robot_params.P_ZONE_MAX = 6000`. Без хранилища настройки
  загружаются в `Services/device_hub/drivers/robot_driver_v2/driver.py:263–274`. С хранилищем путь проходит
  через `Services/device_hub/kinds.py:187–198`, `Services/device_hub/robot_data_ops.py:318–332` и
  `Services/robot_comm/robot_data.py:155–165,204–208`. Если `data/robot/<id>/params.yaml` существует,
  переопределения рецепта проходят проверку, а значения и метку задаёт файл. Инвентаризация не определяет
  фактические значения на машине.
- **Общий параметр робота и ПЧ.** `max_reconnect_attempts = 0` сохраняется во всех шести записях.
  `Services/device_hub/drivers/base.py:408–409,696–711` трактует его как отсутствие лимита.
  Базовый конструктор и обработчики ошибок вызываются в `robot_driver_v2/driver.py:178,713` и
  `vfd_driver.py:69,382`. Проверка только прямых обращений к полям в классе v2 дала бы ложный отказ.
- **ПЧ.** `Services/device_hub/drivers/vfd_driver.py:160` передаёт словарь в
  `Services/vfd_comm/core/config.py:27–40`. Клиент использует `freq_max_hz` как верхний предел,
  `default_freq_hz` как начальную уставку и `stale_polls_limit` как порог отсутствия роста
  счётчика моста (`Services/vfd_comm/core/client.py:184,90,167`). Сохранить все три поля.

## Решение по `poll_interval_s`

**Для F7c сохранить текущее имя и все пять значений 0,5 с.** Драйвер ПЧ и хаб не читают раздельных
имён для этих двух интервалов. Переименование одного ключа в рецепте отключило бы фоновый опрос ПЧ.

| Где читается | Значение и поведение без ключа |
|---|---|
| Все виды, `Plugins/hub/device_hub/plugin.py:1042–1045,1074,1092,1145` | Хаб передаёт интервал в метку свежести и ждёт его после вызова `drv.tick`. По умолчанию 0,5 с. Длительность самого вызова добавляется к паузе. |
| ПЧ, `Services/device_hub/drivers/vfd_driver.py:83,223–246` | Минимальный интервал между фоновыми опросами. Занятый носитель задерживает опрос. Без ключа или при значении ≤ 0 фоновый опрос отключён. В двух записях с `params: {}` хаб по-прежнему запускает такт. Явный ноль также обнулил бы ожидание хаба. |
| Робот v2, `Services/device_hub/drivers/robot_driver_v2/driver.py:200,535–537,725–745`, `texts.py:114` | Драйвер сравнивает интервал хаба с периодом пульса клиента. По умолчанию 0,5 с. Пульс и чтение телеметрии выполняются на такте. |
| Робот v1, Hikvision и generic_modbus | Только интервал хаба. Собственного обращения к `params.poll_interval_s` в `Services/device_hub/drivers/robot_driver.py`, `hikvision_driver.py`, `generic_modbus_driver.py` нет. У v1 отдельно действуют `feed_poll_s` и `telemetry_interval_s`. |

`client_poll_interval_s` у v2 задаёт паузу в циклах ожидания ответов клиента, по умолчанию 0,02 с
(`Services/device_hub/drivers/robot_driver_v2/driver.py:187–190`, `Services/robot_comm/core/client_v2.py:175,708,787,899`).
Этот ключ не заменяет интервал хаба. Вопрос для F7b — нужно ли разделить настройку такта хаба и опроса ПЧ
с сохранением поведения существующих рецептов?

## Что учесть перед правкой рецептов

1. В списке файлов F7c пропущен `hikvision_letter_robot_noreconn.yaml`. Для Д1 требуется включить его
   вместе с двумя указанными рецептами. Удаляемые строки — `hikvision_letter_robot.yaml:68–70`,
   `hikvision_letter_robot_noreconn.yaml:71–73` и `letter_robot_sim.yaml:81–83`.
   В `multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py:69–73` разрешены отличия
   только в имени и настройке переподключения камеры.
2. Фактический путь теста сравнения — `multiprocess_prototype/recipes/tests/test_letter_robot_sim_diff.py:168–175,214–220`.
   Путь через `backend/tests` в задании устарел. После Д1 у двух рецептов с камерой должны остаться
   `max_reconnect_attempts` и `servo_off_running`, у симулятора дополнительно `robot_params`.
3. Перечень оставшихся ключей описывает эти три записи. Будущая проверка должна учитывать и общие поля,
   в том числе `on_run_start` в `Services/device_hub/drivers/base.py:369–373`, `pause_action` в
   `Services/device_hub/manager.py:430–444`, `conn_stale_s` и `tick_fails_limit` в
   `Plugins/hub/device_hub/plugin.py:1046–1059`.

Код, YAML и тесты не изменялись. Тесты и оборудование для инвентаризации не запускались.
