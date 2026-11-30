# Стандарты: глубокая проверка OPC UA Part 9, PackML (OPC 30050), ROS 2 / ros2_control

Дата: 2026-11-30. Продолжение отчета 04-standards.md. Запросы обобщенные, без привязки к проекту.
Правило: каждое утверждение имеет URL, открытый в этом прогоне. Вторичное помечено. Не открытое помечено «не проверено».

STATUS: DONE_WITH_CONCERNS (часть полей не открыта, см. раздел 4).

## 1. OPC UA Part 9 (Alarms and Conditions) и Part 100 (Devices)

### 1.1a Поля Condition и типы

| Элемент | Что дает | Как проверено |
|---|---|---|
| Condition instance (4.2) | Condition описывает «состояние системы или ее компонента»; базовая модель Disabled/Enabled, Enabled расширяется подсостояниями. Инстанс типа; сервер решает, экспонировать ли его в адресном пространстве. | https://reference.opcfoundation.org/specs/OPC-10000-9/4 |
| ConditionType (5.5.2) | Абстрактный подтип BaseEventType; условия «не переходные» (5.5.1). | https://reference.opcfoundation.org/specs/OPC-10000-9/5.5 |
| ConditionId (5.5.2–5.5.3) | Не отдельное поле: NodeId инстанса и есть ConditionId; стабилен между активациями. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.5 |
| ConditionName, SourceNode (5.5.2) | Имя инстанса (если один инстанс и имени нет, берется BrowseName типа); источник, NULL если не узел адресного пространства. | то же |
| Retain (5.5.2) | Обязательный Boolean: True = состояние «интересно». События идут, пока Retain True, плюс переход в False. При Disable Retain = False. | то же |
| Quality (5.5.2) | Обязательный StatusCode качества данных; без поддержки качества возвращает Good. | то же |
| EnabledState (5.5.2) | Обязательный TwoState; при False событий нет. | то же |
| Comment, ClientUserId, LastSeverity (5.5.2) | Изменение Comment порождает новое событие; LastSeverity хранит предыдущую серьезность. | то же |
| AddComment, Enable, Disable (5.5.4–5.5.6) | Методы; нельзя вызывать с ObjectId типа. | то же |
| Severity (1–1000), Message | Наследуются из BaseEventType (Part 5). Диапазон и текст поля в открытом фрагменте не подтверждены. | не проверено |
| ActiveState, SuppressedState, OutOfServiceState, ShelvingState (5.8.2) | ActiveState = «ситуация существует сейчас». SuppressedState внутренний, восстанавливается при рестарте. OutOfServiceState для обслуживания. ShelvingState по ShelvedStateMachineType; при любом подавлении SuppressedOrShelved = True, клиент обычно не показывает аларм. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.8 |
| LimitAlarmType (5.8.18) | Лимиты HighHigh > High > Low > LowLow, есть deadband. | то же |
| OffNormalAlarmType (5.8.24.2) | Дискретное «не норма»; NormalState — нормальное значение; Active, пока InputNode != NormalState. Подтипы TripAlarmType, SystemOffNormalAlarmType. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.8.24.2 |
| Branch (4.2, 4.4) | BranchId; trunk (текущее) имеет NULL BranchId. Финальное уведомление ветки: Retain = False. Сервер хранит ветки неквитированных предыдущих состояний до квитирования или финального состояния. | https://reference.opcfoundation.org/specs/OPC-10000-9/4 |
| Методы на Condition (4.2, 4.3, 4.8, 4.10, 4.11) | Enable/Disable методом или вендорским путем; квитирование клиентом или сервером; shelving оператором через методы, suppression сервером; вызовы меняют состояние с аудитом. | https://reference.opcfoundation.org/specs/OPC-10000-9/4 |
| DeviceSet, ComponentType, DeviceType, NAMUR NE 107 (Part 100, 4.1–4.9) | DeviceType абстрактный, конкретные подтипы инстанцируются; DeviceSet точка входа; у сложного устройства виден корень, компоненты по иерархии; интерфейс NAMUR NE 107 для здоровья (4.5.4). Отдельного типа «менеджер/хаб» нет: сервер может быть хостом инстансов или шлюзом. | https://reference.opcfoundation.org/specs/OPC-10000-100/4 |
| Executable / UserExecutable | Атрибуты методов. Не открыто. | не проверено |
| Part 10 (Programs) | Не открыт. | не проверено |

#### 1.1b Квитирование, shelving, диалог, обновление

| Элемент | Что дает | Как проверено |
|---|---|---|
| Acknowledge / Confirm (5.7.2–5.7.4) | AckedState, ConfirmedState, EventId; при открытом предыдущем квитировании сервер создает ветку; клиент отслеживает ветки с AckedState = False. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.7 (открыт в прошлом прогоне) |
| Shelving (5.8.17) | Оператор инициирует. OneShotShelved снимается, когда аларм возвращается в неактивное состояние; TimedShelved держится заданное время; Unshelve из любого состояния. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.8.17 (открыт в прошлом прогоне) |
| DialogConditionType (5.6.2) | Подтип ConditionType. DialogState (TwoState): True = диалог ждет ответа. Prompt — текст. ResponseOptionSet — массив LocalizedText; индекс опции используется в Respond. DefaultResponse, LastResponse, OkResponse, CancelResponse — индекс или -1. Cancel оставляет диалог неактивным без выполнения операции. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.6 |
| Respond (5.6.3), Respond2 (5.6.4) | Respond: вход SelectedResponse (Int32), завершает диалог (DialogState → False); ошибки Bad_DialogNotActive, Bad_DialogResponseInvalid. Respond2 (опц.) добавляет Comment. | то же |
| EventId в диалоге | Не описан в открытом фрагменте 5.6. | не проверено |
| ConditionRefresh (5.5.7) | Метод на ConditionType, аргумент SubscriptionId. Порядок: RefreshStartEventType на каждый Notifier MonitoredItem; затем retained Conditions и ветки с тем же EventId; возможные новые события; RefreshEndEventType. Клиент должен проверять несколько уведомлений по одной ветке. Ошибки: Bad_SubscriptionIdInvalid, Bad_NothingToDo, Bad_RefreshInProgress, Bad_UserAccessDenied. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.5.7 |
| ConditionRefresh2 (5.5.8) | Опционален; обновляет один MonitoredItem. Клиент переходит на ConditionRefresh при Bad_MethodInvalid. | https://reference.opcfoundation.org/specs/OPC-10000-9/5.5 |

### 1.2 Что годится малому Python-приложению (OPC UA Part 9)

Годится как модель, без полного стека:
- Stable ID = ключ из конфигурации (аналог ConditionId). Не выводить из текста сообщения.
- Минимальный набор полей: Enabled, Active, Acked, Retain, Quality, Severity, Comment, LastSeverity.
- Ветки: сохранять предыдущие состояния с незавершенным квитированием, иначе очередь квитирования нечестна.
- Refresh для поздно подключившегося клиента (GUI после рестарта): маркер начала, все retained-состояния, маркер конца. Главное, что нужно от Part 9.
- Dialog: вопрос с индексированными вариантами ответа; «исправить» = выбор опции, а не произвольный вызов.

Тяжело (не брать): полный OPC UA сервер, адресное пространство, подписки, аудит-события, полный BaseEventType, LimitAlarm с deadband, ShelvedStateMachine со всеми переходами.

Не путать: Retain (интересно ли уведомлять сейчас) и ActiveState (ситуация существует). Аларм может оставаться Active после квитирования.

## 2. PackML (ISA-TR88.00.02 / OPC 30050)

### 2.1a Состояния, команды, ингибиторы

| Элемент | Что дает | Как проверено |
|---|---|---|
| Модель состояния (4.2.5) | «PackML Interface State Model is used to visualize and control the state of a unit/machine»; детали в ISA-TR88. | https://reference.opcfoundation.org/specs/OPC-30050/4.2 |
| SUSPENDED (4.2.4) | Внешнее событие останавливает оборудование; нет в maintenance mode, там же нет COMPLETE. | то же |
| Aborting, Aborted, Cleared (6.3.6, Table 6) | Aborting входит из любого состояния по Abort или при неисправности (быстрый безопасный останов). Aborted выходит только через Clear после исправления и сброса. Cleared содержит подсостояние MachineState (6.3.7). | https://reference.opcfoundation.org/specs/OPC-30050/6.3.6 |
| Переходы (6.3.6, Table 7) | ClearedToAborting (метод Abort), AbortingToAborted, AbortedToCleared (метод Clear). | то же |
| Команды как методы (4.2.7.2, 6.7.5–6.7.17) | Abort, Clear, Stop, Reset, ToComplete, Start, Hold, Unhold, Suspend, Unsuspend, SetUnitMode, SetMachSpeed, SetProduct, RemoteCommand, SetInterlock, SetParameter. | https://reference.opcfoundation.org/specs/OPC-30050/4.2.7.2 (открыт в прошлом прогоне) |
| Start (6.7.10) | Переводит в Starting и принимает Parameter в том же вызове. Коды: Bad_InvalidState, Bad_InvalidArgument, Bad_TypeMismatch и др. Допустимые исходные состояния и permissives в тексте не перечислены. | https://reference.opcfoundation.org/specs/OPC-30050/6.7.10 |
| AvailableStates, AvailableTransitions (6.3.6) | Обязательные переменные; как влияют на доступность методов, не описано в открытом фрагменте. | https://reference.opcfoundation.org/specs/OPC-30050/6.3.6 |
| Механизм «запрет команды» (StateCommandInhibit-подобный) | В открытых фрагментах 4.2, 6.3.6, 6.7.10 не найден. Гейтинг описан через Bad_InvalidState и переходы. Не подтверждено, что его нет. | не проверено (поиск по открытым страницам) |
| Статусные переменные (6.3.3) | CurrentState (обяз.), StateRequested, StateChangeInProcess; UnitSupportedModes, UnitModeCurrent (обяз.), UnitModeRequested, UnitModeChangeInProcess; MachSpeed, CurMachSpeed; EquipmentBlocked и EquipmentStarved (обяз.); MaterialInterlocked и MaterialInterlock (массив); Parameter, RemoteParameter, Product. | https://reference.opcfoundation.org/specs/OPC-30050/6.3.3 (открыт в прошлом прогоне) |
| Interlock (6.6.1, SetInterlock 6.7.16) и MaterialInterlock | Битовый массив готовности материалов. Связь с permissives не подтверждена. | https://reference.opcfoundation.org/specs/OPC-30050/6.3.3 |
| Unit mode / менеджер единицы | UnitModeCurrent, UnitModeRequested, SetUnitMode (6.7.2). Отдельного менеджера единицы в открытом тексте не найдено. | https://reference.opcfoundation.org/specs/OPC-30050/6.3.3 |

### 2.1b Admin, аварии, остановы, предупреждения

| Элемент | Что дает | Как проверено |
|---|---|---|
| PackMLAdminObjectType (6.3.4, Table 5) | Все переменные опциональны, только чтение. Alarm (AlarmExtent) — массив PackMLAlarmDataType для активных аварий. AlarmHistory — архив. Warning — массив того же типа; по тексту «do not stop the machine but may need operator action». StopReason — одна запись: первое событие, захваченное при abort, hold, suspend или stop. Счетчики ProdConsumedCount, ProdProcessedCount, ProdDefectiveCount; времена ModeCurrentTime, StateCurrentTime (секунды). | https://reference.opcfoundation.org/specs/OPC-30050/6.3.4 |
| Admin tags (4.2.7.4) | «Информация о тревогах»: alarm history и сводная статистика. | https://reference.opcfoundation.org/specs/OPC-30050/4.2.7.4 |
| PackMLAlarmDataType (6.8.2.2) | ID (Int32, тип аварии, остановки или предупреждения), Value (Int32, уточнение), Message (строка, если поддерживается), Category (Int32, пользовательская группа), DateTime, AckDateTime (квитирование выражено временем, булева флага нет), Trigger (Boolean, True пока активна). | https://reference.opcfoundation.org/specs/OPC-30050/6.8 |
| Alarm events (6.8.3) | Заглушка: «will be defined in a future release». | то же |
| Severity в PackML | Отдельного поля severity в 6.8 нет; Category пользовательский. | то же |
| HasStopReason (6.6.5) | Reference type на StopReason (наследует HasComponent). Кто выставляет причину (машина или оборудование) — в открытом тексте нет. | https://reference.opcfoundation.org/specs/OPC-30050/6.6.5 |
| HasWarning (6.6.4) | Reference type на Warning. Чем предупреждение отличается от аларма, здесь не сказано; различие видно из 6.3.4 (warning не останавливает). | https://reference.opcfoundation.org/specs/OPC-30050/6.6.4 |
| EquipmentBlocked, EquipmentStarved (6.3.3) | Суспензия из-за соседнего оборудования (выход или вход материала). Для малого приложения это «ожидание соседа», не авария. | https://reference.opcfoundation.org/specs/OPC-30050/6.3.3 |

### 2.2 Что годится малому Python-приложению (PackML)

Годится:
- Одна структура причины: ID, Value, Message, Category, DateTime, AckDateTime, Trigger. Лучший открытый пример структуры причин для малого приложения.
- Предупреждение не меняет состояние машины; аларм и остановка — меняют. Это прямой ответ на различие.
- StopReason: фиксировать первое событие при уходе в останов; последующие — в историю. Простое правило.
- Aborting/Aborted/Cleared: аварийный останов с выходом только по явному сбросу. Тот же принцип, что «не перезапускать автоматически».
- Счетчики и времена по состояниям — наблюдаемость, не обязательно.

Тяжело (не брать): полный state model с подсостояниями, OPC UA метод на каждый переход, AvailableStates/Transitions, Recipe/Product, RemoteCommand, индексированные счетчики.

## 3. ROS 2: диагностика, агрегатор, lifecycle, ros2_control

### 3.1a Диагностика и агрегатор

| Элемент | Что дает | Как проверено |
|---|---|---|
| DiagnosticArray | header (время) и массив DiagnosticStatus[]. | https://raw.githubusercontent.com/ros2/common_interfaces/rolling/diagnostic_msgs/msg/DiagnosticArray.msg |
| DiagnosticStatus: level, name, message, hardware_id, values | level: byte, OK=0, WARN=1, ERROR=2, STALE=3. name — идентификатор компонента; message — строка; hardware_id — строка; values — KeyValue[]. | https://github.com/ros2/common_interfaces/blob/rolling/diagnostic_msgs/msg/DiagnosticStatus.msg (открыт в прошлом прогоне) |
| Aggregator: группировка по конфигурации | Analyzer имеет имя и тип (GenericAnalyzer, AnalyzerGroup, DiscardAnalyzer, IgnoreAnalyzer). GenericAnalyzer отбирает по startswith, contains, regex. path задает префикс выходного имени. AnalyzerGroup вкладывает analyzers; base_path общий префикс; неучтенные уходят в «Other». | https://raw.githubusercontent.com/ros/diagnostics/ros2/diagnostic_aggregator/README.md (открыт) |
| Выходы агрегатора | diagnostics_agg (DiagnosticArray, по pub_rate, по умолчанию 1.0); diagnostics_toplevel_state (худший уровень). Параметр critical публикует ухудшение сразу. | то же |
| STALE в агрегаторе | Элементы «Other» устаревают через 5 с. Объявленный analyzer выводит статус из «Other». Роль STALE как выставляемого агрегатором подтверждена только README и сниппетами форума. | то же; сниппет (вторичный) |

#### 3.1b Lifecycle и ros2_control

| Элемент | Что дает | Как проверено |
|---|---|---|
| Lifecycle: состояния | Primary: Unconfigured, Inactive, Active, Finalized. Transition: Configuring, Activating, Deactivating, CleaningUp, ShuttingDown, ErrorProcessing. Переходы — запросы супервизора; ERROR — локальный. Авторизация в статье не описана. | https://design.ros2.org/articles/node_lifecycle.html (открыт) |
| Lifecycle: константы состояний | UNKNOWN=0, UNCONFIGURED=1, INACTIVE=2, ACTIVE=3, FINALIZED=4; CONFIGURING=10, CLEANINGUP=11, SHUTTINGDOWN=12, ACTIVATING=13, DEACTIVATING=14, ERRORPROCESSING=15. | https://raw.githubusercontent.com/ros2/rcl_interfaces/rolling/lifecycle_msgs/msg/State.msg |
| Lifecycle: константы переходов | CREATE=0, CONFIGURE=1, CLEANUP=2, ACTIVATE=3, DEACTIVATE=4, UNCONFIGURED_SHUTDOWN=5, INACTIVE_SHUTDOWN=6, ACTIVE_SHUTDOWN=7, DESTROY=8. Константы для ERROR в файле нет (есть внутренние ON_ERROR_* = 60–62). | https://raw.githubusercontent.com/ros2/rcl_interfaces/rolling/lifecycle_msgs/msg/Transition.msg |
| ChangeState (сервис) | Поля запроса и ответа не открыты: путь ChangeState.srv вернул 404. Поля не подтверждены. | не проверено (404 по https://raw.githubusercontent.com/ros2/rcl_interfaces/rolling/lifecycle_msgs/srv/ChangeState.srv) |
| ros2_control: lifecycle компонента | UNCONFIGURED (on_init, on_cleanup): инициализация, связи нет, интерфейсы не импортируются. INACTIVE (on_configure, on_deactivate): связь установлена, state-интерфейсы читаются. ACTIVE (on_activate): питание включено, command-интерфейсы доступны. FINALIZED (on_shutdown): готово к выгрузке. Возврат SUCCESS / FAILURE / ERROR; ERROR идет в on_error (что делает on_error — не открыто). | https://control.ros.org/rolling/doc/ros2_control/hardware_interface/doc/lifecycle_of_a_hardware_component.html (открыт; Rolling) |
| Противоречие в доке ros2_control | Страница говорит, что command-интерфейсы в INACTIVE недоступны, и одновременно, что все command-интерфейсы доступны и записываются. Какой вариант верен — не проверено. | то же |
| state vs command interface | Создаются фреймворком через on_export_*_interfaces по тегам ros2_control. Только сниппет поиска. | сниппет: https://docs.ros.org/en/jazzy/p/hardware_interface/doc/writing_new_hardware_component.html (не открыт). Не проверено. |
| controller_manager | «Main component»: управляет жизненным циклом контроллеров и доступом к hardware-интерфейсам. Инструменты: spawner, unspawner, hardware_spawner, switch_controllers. Ошибка чтения или записи hardware останавливает контроллеры; ошибка update деактивирует контроллер и активирует fallback. allow_controller_activation_with_inactive_hardware по умолчанию false. Авторизация переходов не описана. | https://control.ros.org/rolling/doc/ros2_control/controller_manager/doc/userdoc.html (открыт) |

### 3.2 Что годится малому Python-приложению (ROS 2)

Годится:
- Сообщение диагностики: name (стабильный ID), level (закрытый набор), message, hardware_id, values (ключ-значение).
- Агрегатор по правилам в конфиге: префикс, подстрока, regex; путь как префикс группы; корзина «Other» для неучтенного. Хаб получает правила конфигурацией, а не кодом.
- Топ-уровень = худший из агрегированных. Немедленная публикация ухудшения, остальное по периоду.
- Lifecycle процессов: четыре устойчивых состояния и переходные, где callback решает успех; неуспех возвращает в unconfigured.
- Разделение ros2_control: on_init без связи, on_configure со связью, on_activate с питанием, обратные переходы. Подходит для камеры и приводов.
- Controller manager как образец хаба: владеет жизненным циклом; потребители только запрашивают переходы; ошибка одного железа гасит только зависимые части.

Тяжело (не брать): rclpy, DDS, ROS-сервисы и топики lifecycle, плагинная загрузка, XML-описание hardware, полный aggregator с analyzer-плагинами.

## 4. Что оставил открытым / ненадежно

- OPC UA: диапазон Severity (1–1000), поле Message, EventId в диалоге, Executable/UserExecutable, DiscreteAlarmType (5.8.24.1), OffNormal Severity/Message — не открыты. Part 10 (Programs) не открыт.
- OPC UA Part 100: отдельного менеджера или хаба в открытом разделе 4 нет. Это вывод по отсутствию в открытом тексте, полный Part 100 не читался.
- PackML: механизм запрета команды (StateCommandInhibit-подобный) не найден в открытых фрагментах 4.2, 6.3.6, 6.7.10. Это не доказывает отсутствие.
- PackML: permissives не найдены; связь interlock и permissive не подтверждена; список исходных состояний для Start не открыт.
- PackML: кто выставляет StopReason (машина или оборудование) и как устроены поля StopReason, кроме PackMLAlarmDataType — не открыто полностью.
- PackML: различие warning и alarm — только из того, что warning не останавливает и структура общая. Квитирование и снятие — не проверено.
- ROS 2: REP 107 и docs ros.org (Anubis 403 в прошлом прогоне) не открыты. Логика STALE взята из README агрегатора, не из REP 107.
- ROS 2: ChangeState.srv не открыт (404); поля запроса и ответа не подтверждены.
- ros2_control: противоречие про command-интерфейсы в INACTIVE; документ Rolling (разработка); триггеры переходов и содержимое on_error не открыты; страница writing_new_hardware_component только сниппетом.
- Вторичные источники: поисковые сниппеты (ROS Discourse). Они отмечены в таблицах.

Вопросы, которые переживут задачу (полный OPC 30050 6.3.6–6.7 с permissive и inhibit; полный Part 9 5.5.2 с Severity и Message; ros2_control с командами в INACTIVE), стоит занести в docs/claude/OPEN_QUESTIONS.md. Файл не редактировался.

## Sources (открыты в этом прогоне)

- https://reference.opcfoundation.org/specs/OPC-10000-9/4
- https://reference.opcfoundation.org/specs/OPC-10000-9/5.5
- https://reference.opcfoundation.org/specs/OPC-10000-9/5.5.7
- https://reference.opcfoundation.org/specs/OPC-10000-9/5.6
- https://reference.opcfoundation.org/specs/OPC-10000-9/5.8
- https://reference.opcfoundation.org/specs/OPC-10000-9/5.8.24.2
- https://reference.opcfoundation.org/specs/OPC-10000-9/5.10
- https://reference.opcfoundation.org/specs/OPC-10000-100/4
- https://reference.opcfoundation.org/specs/OPC-30050/4.2
- https://reference.opcfoundation.org/specs/OPC-30050/4.2.7.4
- https://reference.opcfoundation.org/specs/OPC-30050/6.3.4
- https://reference.opcfoundation.org/specs/OPC-30050/6.3.6
- https://reference.opcfoundation.org/specs/OPC-30050/6.6.4
- https://reference.opcfoundation.org/specs/OPC-30050/6.6.5
- https://reference.opcfoundation.org/specs/OPC-30050/6.7.10
- https://reference.opcfoundation.org/specs/OPC-30050/6.8
- https://raw.githubusercontent.com/ros2/common_interfaces/rolling/diagnostic_msgs/msg/DiagnosticArray.msg
- https://github.com/ros2/common_interfaces/blob/rolling/diagnostic_msgs/msg/DiagnosticStatus.msg
- https://raw.githubusercontent.com/ros/diagnostics/ros2/diagnostic_aggregator/README.md
- https://raw.githubusercontent.com/ros2/rcl_interfaces/rolling/lifecycle_msgs/msg/State.msg
- https://raw.githubusercontent.com/ros2/rcl_interfaces/rolling/lifecycle_msgs/msg/Transition.msg
- https://design.ros2.org/articles/node_lifecycle.html
- https://control.ros.org/rolling/doc/ros2_control/hardware_interface/doc/lifecycle_of_a_hardware_component.html
- https://control.ros.org/rolling/doc/ros2_control/controller_manager/doc/userdoc.html

Не открыты: https://raw.githubusercontent.com/ros2/rcl_interfaces/rolling/lifecycle_msgs/srv/ChangeState.srv (404); https://raw.githubusercontent.com/ros-controls/ros2_control/master/hardware_interface/doc/hardware_component_lifecycle.md (404); https://docs.ros.org/en/jazzy/p/hardware_interface/doc/writing_new_hardware_component.html (сниппет поиска).
