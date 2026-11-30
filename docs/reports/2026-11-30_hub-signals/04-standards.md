# Стандарты и фреймворки: модель сигналов машины от индикации до действия оператора, роль «менеджера/хаба устройств»

Дата: 2026-11-30. Исполнитель: Web Researcher (haiku). Бюджет: 40 вызовов, использовано около 29.

STATUS: DONE_WITH_CONCERNS

Источники разных уровней. Первичные (OPC Foundation, ROS 2 design, GitHub-описание `diagnostic_msgs`, ISA-страница) отмечены как первичные. Вторичные (вендорские статьи, Yokogawa, поисковые сниппеты) помечены явно. Всё, что не удалось открыть, помечено как «не проверено».

## 0. Сужение вопроса

- Стандарты ISA-18.2 и IEC 62682 (тексты) закрытые; открыть удалось только страницу ISA и статью-перепечатку. Детальная модель «alarm / warning / prompt» не подтверждена первичным текстом.
- IEC 60204-1 закрыт; подтверждения клаузул не получено.
- ISA-101: удалось открыть только сводку Yokogawa (2015).
- PackML: первичный OPC 30050 открыт частично; PDF ISA-TR88.00.02 нечитаем.

## 1. ISA-18.2 / IEC 62682: alarm, warning, prompt, атрибуты, квитирование, действие, shelving

- Первичная страница ISA: редакция ANSI/ISA-18.2-2016 «Management of Alarm Systems for the Process Industries» описана как базовый стандарт полного жизненного цикла аварийной сигнализации (идентификация, рационализация, внедрение, сопровождение, управление изменениями); упомянуты требования: документированная философия аварий, приоритизация, мониторинг эффективности, требования к оператору (HMI). IEC 62682 упомянут в списке как пример регуляторного требования, без пояснения соотношения. Источник: https://www.isa.org/standards-and-publications/isa-standards/isa-18-series-of-standards (первичный, открыт).
- Та же страница: отдельный TR18.2.1-2018 «Alarm Philosophy» дополняет стандарт. Источник: там же.
- Определение аларма (цитата из ISA-18.2 через статью): «An audible and/or visible means of indicating to the operator» состояния, требующего ответа. Источник: https://www.yokogawa.com/us/library/resources/media-publications/implementing-alarm-management-per-the-ansi-isa-182-standard-control-engineering/ (вторичный, перепечатка 2013 г.). Там же: предупреждения (warning) и prompt/notification статья не определяет; квитирование не рассматривается; рекомендуемая нагрузка ~6 аварий в час «очень вероятно приемлемо», ~12 «максимум управляемо» (вторичный, цитата автора статьи).
- Та же статья (интерпретация автора, не текст стандарта): у каждого аларма желательно иметь приоритет, возможную первопричину и рекомендуемую процедуру реакции. Источник: тот же URL.
- Shelving: в статье описано лишь как функция сводок аварий («sort, filter, shelving»). Правила стандарта не подтверждены. Поисковые сниппеты (не открыты) называют shelving оператором инициированным, временным, с автовозвратом; это не проверено по первичному источнику.
- Количество приоритетов (3–4) и требования к документированию изменения приоритета: из поисковых сниппетов, не проверено.
- IEC 62682: определения и текст пункта о shelving не получены. Не проверено.

## 2. NAMUR NE 107: категории статуса

- Четыре категории с severity и priority (вендорская страница Endress+Hauser с описанием NE 107):
  - Failure: высокая severity, priority 1; «invalid signal caused by a malfunction».
  - Function check: низкая severity, priority 2; временно недействительный сигнал (например, ручное форсирование выходов при проверке).
  - Out of specification: средняя severity, priority 4; работа за допустимыми пределами.
  - Maintenance required: низкая severity, priority 3; «nearing the end of its lifecycle».
  Источник: https://www.endress.com/en/support-overview/learning-center/namur-ne-107 (вторичный, вендор; стандарт сам не открыт).
- Та же страница: в тексте нет правил отображения и не сказано, что назначение категории конфигурируется. Поисковый сниппет (не открыт) утверждает, что сопоставление можно менять; не проверено.
- Редакция: сниппет DIN (2017-04-10 и 2025-07-15) не открыт; содержание новой редакции не проверено.

## 3. PackML (ISA-TR88.00.02 / OPC 30050)

- Теги трёх групп: command (управление состоянием и режимом), status (состояние и обратная связь), admin. Источник: https://reference.opcfoundation.org/specs/OPC-30050/4.2.7.3 (первичный, открыт): «Status tags provide information about the state of the machine or device… includes feedback from the commands issued». Командные теги в OPC UA сопоставлены с методами: https://reference.opcfoundation.org/specs/OPC-30050/4.2.7.2 (первичный, открыт): «In OPC UA command tags are generally mapped to Methods». Методы: SetUnitMode, Start, Stop, Hold, Suspend, Abort, Clear, Reset, ToComplete, Unhold, Unsuspend, RemoteCommand, SetInterlock, SetParameter (те же страницы).
- Статусные переменные (PackMLStatusObjectType): CurrentState (обязательно); StateRequested, StateChangeInProcess (опционально); UnitSupportedModes, UnitModeCurrent (обязательно), UnitModeRequested, UnitModeChangeInProcess; MachSpeed, CurMachSpeed; EquipmentBlocked и EquipmentStarved (обязательно, «suspended because downstream/upstream equipment…»); MaterialInterlocked и MaterialInterlock (массив, опционально); Parameter, RemoteParameter, Product. Источник: https://reference.opcfoundation.org/specs/OPC-30050/6.3.3 (первичный, открыт).
- Причины останова (HasStopReason, 6.6.5) и предупреждения (HasWarning, 6.6.4) упомянуты в оглавлении, но текст не открыт. Не проверено.
- «Стартовые разрешения» (start permissives) в открытом тексте OPC 30050 не названы. Ближайшее — HasInterlock и SetInterlock, а также MaterialInterlock. Соответствие permissive ↔ interlock не подтверждено. Не проверено.
- PDF ISA-TR88.00.02 preview (https://www.isa.org/getmedia/300dbd50-d549-41ac-b372-a5e52f32fc97/tr_880002_preview.pdf) открыт, но текст не извлечён (сжатый PDF). Содержимое ТР не подтверждено.

## 4. OPC UA Part 9: Alarms and Conditions

- Acknowledgeable condition (5.7.2): AckedState = False, если нужно квитирование; ConfirmedState — отдельное под-состояние; EventId обязателен при вызове методов; при открытом предыдущем квитировании сервер создаёт ветку (branch); клиент должен отслеживать все ветки с AckedState = False. После рестарта: если состояние неизвестно — False. Источник: https://reference.opcfoundation.org/specs/OPC-10000-9/5.7 (первичный, открыт).
- Acknowledge (5.7.3): обязателен; сервер обязан принимать вызов с ConditionId как ObjectId (не у узла типа); результаты Bad_ConditionBranchAlreadyAcked, Bad_EventIdUnknown и др.; аудит при поддержке. Confirm (5.7.4) — опционален, логика сброса «server specific». Тот же источник.
- ConditionId как определение и поля Severity, Message в открытом тексте не получены. Не проверено.
- Shelving (5.8.17, первичный, открыт: https://reference.opcfoundation.org/specs/OPC-10000-9/5.8.17): состояния Unshelved, TimedShelved, OneShotShelved; методы TimedShelve, OneShotShelve, Unshelve (метода «Shelve» нет). Shelving — «an Operator initiated activity». OneShotShelving автоматически снимается, когда аларм возвращается в неактивное состояние. TimedShelving держится на заданное время. Сервер может отказать в длительности (Bad_ShelvingTimeOutOfRange). При рестарте неизвестное состояние → Unshelved.

## 5. IEC 60204-1: запуск и включение приводов от HMI

- Не подтверждено первичным текстом. Поисковые сниппеты (не открыты, стоит считать неверифицированными): в редакции 2005 г. есть 10.6 Start devices, 10.7 Emergency stop, 10.8 Emergency switching off, 10.9 Enabling control device; в редакции 2016 г. enabling-функция в 9.2.3.9 (по сниппету IEC 60947-5-8). Актуальная консолидированная версия, по одному сниппету, 2016+AMD1:2021.
- Вендорская памятка (Schneider, не открыта — ответ 403/404): сигнал «enable» сам по себе не должен инициировать пуск; нужна отдельная намеренная команда пуска. Не проверено.
- Сводка (не первичный источник, не открыта): сброс аварийного останова не должен сам инициировать перезапуск. Не проверено.
- Вывод для проекта: в открытых источниках нет подтверждённых цитат; нельзя ссылаться на номер клаузулы как на факт.

## 6. ISA-101: HMI и кнопка действия рядом с алармом

- ISA-101 описывает жизненный цикл HMI (Design, Implement, Operate), документы HMI Philosophy, Style Guide, Toolkit; рекомендует не более четырёх уровней дисплеев (обзор установки, обзор единицы, детали задачи, диагностика). Источник: https://www.yokogawa.com/us/library/resources/media-publications/isa-101-toward-a-more-effective-hmi-strategy (вторичный, сводка Yokogawa 2015).
- Про отображение аварий: только «presentation of alarm priorities» в Toolkit и «easy access to alarm information». Про то, можно ли ставить управляющие элементы рядом с алармом, сводка ничего не говорит; это интерпретация. Тот же источник.
- Текст ISA-101 и ТР ISA-TR101.01/02 не открыт. Не проверено.

## 7. ROS 2 (diagnostics, lifecycle), ros2_control, Kubernetes-подобные conditions

- ROS 2 managed lifecycle (первичный, открыт: https://design.ros2.org/articles/node_lifecycle.html): первичные состояния Unconfigured, Inactive, Active, Finalized; переходные Configuring, Activating, Deactivating, CleaningUp, ShuttingDown, ErrorProcessing; переходы — запросы «супервизора» (configure, activate, deactivate, cleanup, shutdown). Статья разделяет состояния и переходы; термин «condition» в ней не используется.
- ROS 2 diagnostics: в `diagnostic_msgs/DiagnosticStatus` константы OK=0, WARN=1, ERROR=2, STALE=3; поля level, name, message, hardware_id, values[]. Источник: https://github.com/ros2/common_interfaces/blob/rolling/diagnostic_msgs/msg/DiagnosticStatus.msg (первичный, открыт, GitHub-файл).
- REP 107 (https://www.ros.org/reps/rep-0107.html) и docs `diagnostic_aggregator` не открыты (Anubis 403). Поведение «STALE выставляет агрегатор при отсутствии обновлений» и факт «диагностика не предназначена для безопасности» — только из поисковых сниппетов (форум ROS Discourse). Не проверено.
- ros2_control: открыта только landing-страница https://control.ros.org/rolling/doc/ros2_control/doc/index.html — подтверждено лишь наличие разделов Hardware Components, Lifecycle of a Hardware Component, Controller Manager. Разделение state/command interface не подтверждено. Не проверено.
- Kubernetes: https://kubernetes.io/docs/concepts/architecture/nodes/ открыта до раздела Node Conditions (обрезано). Из общих знаний (не проверено по этой странице): `node.status.conditions` с типом, статусом True/False/Unknown, reason, временными метками; taints выводятся контроллером из conditions. Не проверено.

## 8. Практические правила проектирования (до 10)

Правила выведены из подтверждённых моделей (OPC UA Part 9, PackML status, ROS 2 lifecycle и diagnostic levels, NE 107 severity/priority). Это рекомендации, не требования стандарта.

1. Разделять три вещи: состояние (что устройство сообщает, read-only сигнал), condition (именованный факт с постоянным ID, severity и состоянием квитирования, OPC UA-подобный) и action (команда оператора, которую выполняет владелец устройства). Кнопка в UI — не condition.
2. ID condition задаётся в конфигурации, а не выводится из текста сообщения. Текст — шаблон, отдельно от ID и severity.
3. Квитирование меняет только состояние уведомления, не сам дефект. Снятие дефекта — отдельная команда (как AckedState и ConfirmedState в OPC UA).
4. Shelving — временный, оператором инициированный, с обоснованием и автовозвратом (по OPC UA 5.8.17). Он подавляет уведомление, но не меняет состояние процесса и не отключает останов.
5. Кнопка «исправить» показывается только тогда, когда команда разрешена по текущему состоянию, но владелец команды проверяет разрешение сам и возвращает код отказа с причиной (PackML-подобные stop/start reasons; состав причин — не проверено).
6. Старт и включение движения только по явной команде пуска; перезапуск после аварии или сброса аварийного останова не должен происходить автоматически. Формулировка по IEC 60204-1 — не проверено, это принцип, а не цитата.
7. Хаб (менеджер устройств) владеет таблицей condition и агрегирует состояния, но не выполняет управление приводами: команда уходит к процессу-владельцу устройства. Хаб может быть headless, а GUI только показывает и отправляет запросы.
8. Жизненный цикл каждого процесса явный (unconfigured → inactive → active → finalized, по ROS 2): переход — callback, который может не сработать; неудача возвращает процесс в известное состояние, соседние процессы продолжают работу.
9. Диагностические уровни — закрытый набор (OK/WARN/ERROR, плюс STALE, вычисляемый по таймстампам, а не источником). Уровни публикует источник, агрегирует хаб.
10. Между процессами передаются только dict с версией схемы (ваше правило Dict at Boundary); condition, команда и ответ — три разных типа сообщения, чтобы ack не путался с командой.

## 9. What I left open / unreliable

- Первичных текстов ISA-18.2 и IEC 62682 не получено. Определения alarm / warning / prompt, правила shelving, приоритеты и «рекомендуемая процедура оператора» — либо из вторичного источника (Yokogawa 2013, автор интерпретирует), либо не проверены.
- Количество приоритетов (3–4), требование документировать изменение приоритета, и «shelving обязателен в IEC 62682» — только из поисковых сниппетов. Не проверено.
- NAMUR NE 107: категории и priority подтверждены вендорской страницей, не стандартом. Конфигурируемость назначения и редакция 2025 не проверены.
- PackML: permissives и stop reasons в открытом тексте не подтверждены. PDF ISA-TR88 не читается.
- OPC UA: ConditionId, Severity, Message не открыты в тексте.
- IEC 60204-1: номера клаузул различаются между редакциями; содержание клауз не подтверждено. Не использовать номера как факты.
- ISA-101: вывод о том, можно ли ставить кнопку рядом с алармом, не подтверждён; сводка молчит.
- ROS 2: REP 107, diagnostic_aggregator и ros2_control не открыты. Поведение STALE и разделение state/condition/action в ros2_control — не проверено.
- Kubernetes Node Conditions: раздел не прочитан; описание — из общих знаний, не проверено.
- Вопросы, которые переживут задачу (например, открыть текст ISA-18.2-2016 и IEC 60204-1:2016 через официальный магазин с подпиской), стоит занести в docs/claude/OPEN_QUESTIONS.md. Сам файл не редактировался.

## Sources (fetched in this run)

- https://reference.opcfoundation.org/specs/OPC-10000-9/5.7
- https://reference.opcfoundation.org/specs/OPC-10000-9/5.8.17
- https://reference.opcfoundation.org/specs/OPC-30050/4.2.7.2
- https://reference.opcfoundation.org/specs/OPC-30050/4.2.7.3
- https://reference.opcfoundation.org/specs/OPC-30050/6.3.3
- https://www.isa.org/getmedia/300dbd50-d549-41ac-b372-a5e52f32fc97/tr_880002_preview.pdf (открыт, текст не извлечён)
- https://www.isa.org/standards-and-publications/isa-standards/isa-18-series-of-standards
- https://www.yokogawa.com/us/library/resources/media-publications/implementing-alarm-management-per-the-ansi-isa-182-standard-control-engineering/
- https://www.yokogawa.com/us/library/resources/media-publications/isa-101-toward-a-more-effective-hmi-strategy
- https://www.endress.com/en/support-overview/learning-center/namur-ne-107
- https://design.ros2.org/articles/node_lifecycle.html
- https://github.com/ros2/common_interfaces/blob/rolling/diagnostic_msgs/msg/DiagnosticStatus.msg
- https://control.ros.org/rolling/doc/ros2_control/doc/index.html (только landing)
- https://kubernetes.io/docs/concepts/architecture/nodes/ (обрезано до раздела Node Conditions)

Не открыты (ошибка доступа или не нужно): https://www.ros.org/reps/rep-0107.html (Anubis 403), https://docs.ros.org/en/rolling/p/diagnostic_aggregator/ (Anubis 403), https://product-help.se.com/docs/Machine%20Expert/V2.2/fr/SF_EnableSwitch_SE/SF_EnableSwitch_SE/_modules/safetyrequirements.html (403).
