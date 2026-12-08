# Исследование к Атласу: большие проекты, схемы, спецификации (2026-12-08)

Отчёты двух агентов веб-поиска, как они их вернули. Источники лид не открывал и не сверял:
это материал для проверки, а не установленные факты. Выводы — в досье
`2026-12-08_atlas-system-dossier.md`, решения — в `2026-12-08_atlas-system-verdict.md`.

---

# Как крупные проекты показывают архитектуру

Агент: web-researcher

STATUS: DONE_WITH_CONCERNS

# Исследование: архитектурные карты в крупных командах и схемотехника (2026-12-08)

Файл не записан: правила среды запрещают .md-отчёты, отчёт возвращён целиком. Бюджет ~40 вызовов почти исчерпан. Не проверено первоисточником: Sourcegraph, SciTools Understand, OpenAPI/AsyncAPI/protobuf, KiCad, EPLAN, SysML IBD, первоисточники node-link против матриц.

## A. Большие команды: механизмы

- **Backstage catalog** (вопрос: кто владеет и от чего зависит; ручной YAML в git). Изменения «видны after a short while»; механизм обновления, orphan и relations не описан на странице: https://backstage.io/docs/features/software-catalog/
- **Structurizr** (model-as-code, ручной DSL). Модель отделена от видов; «keeping diagrams in sync» описано как роль AI-агентов, а не готовый механизм: https://docs.structurizr.com/as-code
- **IcePanel**: правка объекта обновляет его во всех диаграммах: https://docs.icepanel.io/features/modelling . Флаг устаревших git-ссылок не подтверждён.
- **Ilograph**: один ресурс в нескольких перспективах; синхронизация с кодом не описана: https://www.ilograph.com/docs/editing/perspectives
- **SonarQube Architecture** (генерируется из кода, отклонения в quality gate): https://www.sonarsource.com/products/sonarqube/
- **CodeScene hotspots** (LOC × частота изменений, вероятностно): https://docs.enterprise.codescene.io/versions/4.0.1/guides/technical/hotspots.html
- **NDepend DSM** (генерируется из кода, циклы, triangularize): https://www.ndepend.com/docs/dependency-structure-matrix-dsm
- **ArchUnit 1.5.1** (правила как тесты; FreezingArchRule блокирует новые нарушения): https://www.archunit.org/userguide/html/000_Index.html
- **import-linter** (layers, forbidden, independence; lint-imports): https://import-linter.readthedocs.io/en/stable/
- **Tach** (depends_on, interfaces expose; tach check с ненулевым кодом выхода): https://github.com/gauge-sh/tach
- **CODEOWNERS** (авто-запрос ревью; блокирует merge только при «Require review from Code Owners»): https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners
- **ADR** (журнал решений, Y-statement; место хранения не указано): https://adr.github.io/

Выживание: проверенные фитнес-функции падают в CI при расхождении (мой вывод о причине выживания). Опрос Port (вендорский): 53% команд обновляют метаданные не чаще раза в неделю, 3% полностью доверяют, 50% сомневаются; размер выборки на странице не указан: https://www.port.io/state-of-internal-developer-portals . CodeSee куплен GitKraken 14.05.2024, судьба standalone не сказана: https://gitkraken.com/press/gitkraken-acquires-codesee-launches-devex-platform . Закрытие CodeSee и поглощение Structure101 Sonar'ом не подтверждены.

## B. Схемотехника и графы

- **Simulink Goto/From**: local, scoped (нужен Goto Tag Visibility), global; тег не пересекает границы atomic, conditional, function-call subsystem и model reference: https://www.mathworks.com/help/simulink/slref/gototagvisibility.html
- **IEC 61131-3 FBD vs IEC 61499**: в 61499 event и data не соединяются между собой, data без fan-in, глобальных переменных нет: https://eclipse.dev/4diac/doc/intro/iec61499.html . Критика (arXiv 1303.4761) не открыта.
- **Node-link vs matrix**: Okoe и др. (TVCG 2019), аннотация фиксирует «statistically significant differences»; направление по задачам не получено (PDF бинарный, сайт 403): https://arxiv.org/abs/1709.00293 . Ghoniem и др. (2004) и Ren и др. не открыты: не проверено.
- **Edge bundling**: Holten 2006, TVCG 12(5), 741-748, DOI 10.1109/TVCG.2006.147; оценка informal: https://research.tue.nl/nl/publications/hierarchical-edge-bundles-visualization-of-adjacency-relations-in/
- **KiCad, EPLAN, SysML IBD**: страницы KiCad 404; EPLAN и SysML только из сниппетов, не проверено.

Переносимые правила (мои выводы): лист = модуль или слой с портами = публичный интерфейс; длинный провод = именованный тег с областью видимости; два класса связей (управление/события и данные); перекрёстная таблица = сгенерированный индекс «тег → лист → производитель → потребители»; слоевой вид = DSM из кода, node-link только для одного модуля.

## 5 механизмов, по порядку
1. Одна модель, много видов, правка в одном месте (Structurizr, IcePanel): производные виды не расходятся с моделью.
2. Архитектурные правила как CI-тесты с замороженной базой (ArchUnit, import-linter, tach check): единственный проверенный механизм, который падает при расхождении.
3. Именованные теги с областью видимости вместо длинных проводов (Simulink Goto/From): пересечение слоя становится явным и проверяемым.
4. Разделение событийных и данных связей (IEC 61499): карта не смешивает управление и данные в одном проводе.
5. DSM из кода как слоевой обзор (NDepend, SonarQube): циклы и нарушения слоёв видны как клетки; проверьте на своих данных, исследования node-link против матриц противоречивы.

## Что я оставил открытым / ненадёжно
- Sourcegraph, Understand, OpenAPI/AsyncAPI/protobuf: не исследованы.
- Post-mortems и опросы о живучести диаграммных инструментов: не найдено; Port вендорский.
- KiCad, EPLAN, SysML IBD: только сниппеты.
- Матрицы против node-link на большом размере: первоисточники не открыты.
- Судьба CodeSee и Structure101: не подтверждено.

Sources (открыты в этом запуске): https://backstage.io/docs/features/software-catalog/ ; https://www.port.io/state-of-internal-developer-portals ; https://docs.structurizr.com/as-code ; https://docs.icepanel.io/features/modelling ; https://www.ilograph.com/docs/editing/perspectives ; https://www.sonarsource.com/products/sonarqube/ ; https://docs.enterprise.codescene.io/versions/4.0.1/guides/technical/hotspots.html ; https://gitkraken.com/press/gitkraken-acquires-codesee-launches-devex-platform ; https://www.ndepend.com/docs/dependency-structure-matrix-dsm ; https://www.archunit.org/userguide/html/000_Index.html ; https://import-linter.readthedocs.io/en/stable/ ; https://github.com/gauge-sh/tach ; https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners ; https://adr.github.io/ ; https://www.mathworks.com/help/simulink/slref/gototagvisibility.html ; https://eclipse.dev/4diac/doc/intro/iec61499.html ; https://arxiv.org/abs/1709.00293 ; https://research.tue.nl/nl/publications/hierarchical-edge-bundles-visualization-of-adjacency-relations-in/

Не открылись (не источники): ieeexplore.ieee.org/document/1382886 (пусто), arxiv.org/pdf/1709.00293 (бинарный), smsf.cs.arizona.edu/~kobourov/NL-AM-TVCG18.pdf (403), docs.kicad.org (404).

---

STATUS: DONE_WITH_CONCERNS

# Исследование: архитектурные карты в крупных командах и схемотехника (2026-12-08)

Файл не записан: правила среды запрещают записывать отчёты в .md, поэтому отчёт возвращён целиком (бюджет ~40 вызовов почти исчерпан). Не покрыто или не проверено первоисточником: Sourcegraph, SciTools Understand, OpenAPI/AsyncAPI/protobuf, KiCad, EPLAN, SysML IBD, первоисточники по матрицам против node-link. Подробности в разделе «Не проверено».

## A. Как большие команды держат архитектуру понятной и правдивой

| Механизм | Вопрос, на который отвечает | Ручной или генерируемый | Как не устаревает (по источникам) |
|---|---|---|---|
| Backstage catalog | Кто владеет сервисом, что от чего зависит | Ручной YAML в git (catalog-info.yaml), регистрация по URL или через шаблоны | Владельцы правят YAML через PR; изменения видны «after a short while». Механизм обновления, orphan и relations на загруженной странице не описан: [backstage.io](https://backstage.io/docs/features/software-catalog/) |
| Structurizr (C4, model-as-code) | Контейнеры, связи, разные виды одной модели | Ручной DSL в git | Модель отделена от видов; «keeping diagrams in sync» на странице описано как роль AI-агентов, а не готовый механизм. Минус: крутая кривая обучения: [docs.structurizr.com](https://docs.structurizr.com/as-code) |
| IcePanel | Одна модель, много диаграмм и потоков | Ручной, модель объектов | Правка объекта обновляет его во всех диаграммах; удаление из диаграммы не удаляет из модели: [docs.icepanel.io](https://docs.icepanel.io/features/modelling). Флаг «устаревших» git-ссылок не подтверждён на странице |
| Ilograph | Несколько перспектив на один набор ресурсов | Ручной YAML | Один ресурс в нескольких перспективах; синхронизация с кодом на странице не описана: [ilograph.com](https://www.ilograph.com/docs/editing/perspectives) |
| SonarQube Architecture | Где код расходится с целевой структурой | Генерируется из кода; архитектор задаёт целевую структуру | «derives a living map from the code»; отклонения попадают в quality gate: [sonarsource.com](https://www.sonarsource.com/products/sonarqube/) |
| CodeScene hotspots | Где чинить в первую очередь | Генерируется из git-истории | Hotspot = LOC как прокси сложности × частота изменений; ранжирование вероятностное («We cannot guarantee...»): [docs.enterprise.codescene.io](https://docs.enterprise.codescene.io/versions/4.0.1/guides/technical/hotspots.html) |
| NDepend DSM | Слои, циклы, нарушения направления | Генерируется из кода | Ячейка = ребро графа; цикл = красный квадрат; triangularize показывает слоистость: [ndepend.com](https://www.ndepend.com/docs/dependency-structure-matrix-dsm) |
| ArchUnit 1.5.1 (Java) | Правила зависимостей и слоёв | Правила пишутся руками, проверяются на байткоде | `FreezingArchRule` фиксирует существующие нарушения и блокирует новые: [archunit.org](https://www.archunit.org/userguide/html/000_Index.html) |
| import-linter (Python) | Запрещённые и слоистые импорты | Контракты в `.importlinter`, проверка `lint-imports` | Типы контрактов: layers, forbidden, independence: [import-linter docs](https://import-linter.readthedocs.io/en/stable/) |
| Tach (Python, Rust) | Declared depends_on и публичные interfaces модулей | Конфиг в tach.toml, `tach check` | Ненулевой код выхода при нарушении; `tach show --web`; заявлено «no runtime impact»: [github.com/gauge-sh/tach](https://github.com/gauge-sh/tach) |
| CODEOWNERS | Кто ревьюит изменения в каталоге | Ручной файл | Авто-запрос ревью; блокирует merge только при включённом «Require review from Code Owners»; побеждает последний подходящий паттерн: [docs.github.com](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners) |
| ADR | Почему решено так | Ручной текст | Журнал решений, формат Y-statement; место хранения на [adr.github.io](https://adr.github.io/) не указано |

**Что реально живёт, а что умирает (честно).** Фитнес-функции (ArchUnit, import-linter, Tach) и генерация из кода в CI — единственные механизмы из проверенных страниц, которые падают при расхождении; вывод о том, что именно поэтому они живут, — мой вывод, не источник. Ручные каталоги и диаграммы стареют по данным опроса: по Port (вендор, 2025) 53% команд обновляют метаданные не чаще раза в неделю, 3% считают данные полностью достоверными, 50% сомневаются в точности: [port.io](https://www.port.io/state-of-internal-developer-portals). Размер выборки на странице не указан; цифра «300 респондентов» из поискового сниппета не проверена. Standalone-визуализация: CodeSee куплен GitKraken 14.05.2024, код-карты включены в платформу DevEx; судьба отдельного продукта в пресс-релизе не сказана: [gitkraken.com](https://gitkraken.com/press/gitkraken-acquires-codesee-launches-devex-platform). Утверждения о закрытии CodeSee (LinkedIn, агрегатор) не проверены. Поглощение Structure101 Sonar'ом — только из соцсетей, на странице Sonar Structure101 не упомянут: не проверено.

## B. Схемотехника и графы

- **Simulink Goto/From.** Три области видимости тега: local (один subsystem), scoped (этот subsystem и ниже, нужен блок Goto Tag Visibility), global (везде, кроме пересечения nonvirtual subsystem boundaries). Тег не пересекает границы atomic, conditional, function-call subsystem и model reference: [mathworks.com](https://www.mathworks.com/help/simulink/slref/gototagvisibility.html). Это прямой аналог именованного провода с видимостью.
- **IEC 61131-3 FBD vs IEC 61499.** В FBD один тип соединения; в 61499 event и data разделены, их нельзя соединить между собой, data не имеет fan-in, event имеет fan-in и fan-out, глобальных переменных нет: [eclipse.dev 4diac](https://eclipse.dev/4diac/doc/intro/iec61499.html). Критика сравнения (Thramboulidis, arXiv 1303.4761) не открыта: не проверено.
- **Node-link vs matrix.** Okoe, Jianu, Kobourov (TVCG 2019): arXiv-аннотация фиксирует «statistically significant differences» между представлениями на широком наборе задач; направление по задачам из PDF не получено (PDF бинарный, сайт 403). Ghoniem и др. (InfoVis 2004): первоисточник не открыт; по вторичным пересказам матрицы медленнее на графах 20–100 вершин, кроме поиска пути; не проверено. Ren и др.: не проверено.
- **Edge bundling.** Holten (TVCG 12(5), 741–748, 2006, DOI 10.1109/TVCG.2006.147): связи между листьями иерархии сворачиваются в пучки вдоль пути по иерархии, что снижает захламлённость; оценка «informal»: [research.tue.nl](https://research.tue.nl/nl/publications/hierarchical-edge-bundles-visualization-of-adjacency-relations-in/).
- **KiCad, EPLAN, SysML IBD.** Страницы KiCad (eeschema) вернули 404; описание hierarchical/global/local labels — только из сниппетов, не проверено. EPLAN cross-references и terminal strips — только из учебников и блогов, не проверено. SysML IBD (ports, connectors, item flows) — только из сниппетов, OMG-спецификация не открыта, не проверено.

**Переносимые правила для карты ПО (мои выводы, опираются на источники выше):**
- Лист (sheet) = один модуль или слой с портами = его публичный интерфейс (как `expose` в Tach).
- Длинный провод = именованный тег с областью видимости (Goto/From): пересечение границы слоя или процесса только явным тегом.
- Два класса проводов: управление/события и данные (как 61499).
- Перекрёстная таблица = сгенерированный индекс «тег → лист → производитель → потребители» (аналог EPLAN cross-reference, сам EPLAN не проверен).
- Слоевой вид = DSM/матрица из кода; node-link оставить для детализации одного модуля.

## 5 механизмов, которые я бы скопировал, по порядку

1. **Одна модель, много видов, правка в одном месте (Structurizr, IcePanel):** дубли диаграмм — главный источник расхождения, а производные виды не могут разойтись с моделью.
2. **Архитектурные правила как CI-тесты с замороженной базой (ArchUnit FreezingArchRule, import-linter, tach check):** это единственный проверенный механизм, который падает при расхождении кода с картой, и замороженная база позволяет включить его без правки старого долга.
3. **Именованные теги с областью видимости вместо длинных проводов (Simulink Goto/From):** длинный провод нечитаем, а тег с правилом границы делает пересечение слоя явным и проверяемым.
4. **Разделение событийных и поточных данных связей (IEC 61499):** две категории связей делают карту читаемой без смешивания управления и данных в одном проводе.
5. **DSM из кода как слоевой обзор (NDepend, SonarQube Architecture):** циклы и нарушения слоёв видны как клетки матрицы, и вид генерируется из кода, а не рисуется вручную; сначала проверьте на своих данных, потому что исследования по матрицам против node-link противоречивы.

## Что я оставил открытым / ненадёжно
- Sourcegraph, SciTools Understand, OpenAPI/AsyncAPI/protobuf/buf, CODEOWNERS-практика в больших командах: не исследовано в рамках бюджета.
- Post-mortems и опросы о том, какие диаграммные инструменты реально живут после демо: не найдено; единственный опрос (Port) — вендорский.
- KiCad, EPLAN, SysML IBD: только сниппеты, первоисточники не открыты.
- Сравнение node-link и матриц на большом размере: первоисточники не открыты; только аннотация Okoe и вторичные пересказы.
- Судьба CodeSee как продукта и статус Structure101: не подтверждено.

## Sources (все успешно открытые в этом запуске)
- https://backstage.io/docs/features/software-catalog/
- https://www.port.io/state-of-internal-developer-portals
- https://docs.structurizr.com/as-code
- https://docs.icepanel.io/features/modelling
- https://www.ilograph.com/docs/editing/perspectives
- https://www.sonarsource.com/products/sonarqube/
- https://docs.enterprise.codescene.io/versions/4.0.1/guides/technical/hotspots.html
- https://gitkraken.com/press/gitkraken-acquires-codesee-launches-devex-platform
- https://www.ndepend.com/docs/dependency-structure-matrix-dsm
- https://www.archunit.org/userguide/html/000_Index.html
- https://import-linter.readthedocs.io/en/stable/
- https://github.com/gauge-sh/tach
- https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners
- https://adr.github.io/
- https://www.mathworks.com/help/simulink/slref/gototagvisibility.html
- https://eclipse.dev/4diac/doc/intro/iec61499.html
- https://arxiv.org/abs/1709.00293
- https://research.tue.nl/nl/publications/hierarchical-edge-bundles-visualization-of-adjacency-relations-in/

Не открылись (не источники): ieeexplore.ieee.org/document/1382886 (пустой ответ), arxiv.org/pdf/1709.00293 (бинарный), smsf.cs.arizona.edu/~kobourov/NL-AM-TVCG18.pdf (403), docs.kicad.org (404).

---

# Спецификации для агентной разработки

Агент: web-researcher

STATUS: DONE_WITH_CONCERNS

Report not written to file: the environment forbids report .md files, so the full report is returned here (under 1200 words). 39 of 40 tool calls used. [n] refers to the Sources list.

1. Tools: chain, format, sync, licence, maturity
- GitHub Spec Kit: constitution -> spec -> plan -> tasks -> implement -> converge, run as slash commands in the agent chat [2]. /speckit-converge repeats until "Converged"; the check mechanism is not described (probably agent judgement, not verified) [2]. MIT, ~154.5k stars, undated [2]. Latest release 1.4.8, "04 Dec" (year not shown) [3]. Fowler: "overkill" for a mid-sized feature; agent duplicated classes [1].
- Kiro (AWS): requirements.md, design.md, tasks.md [4]. Steering in .kiro/steering/*.md with always / fileMatch / manual / auto modes [5]. Sync is not described; steering is edited by hand and should be reviewed like code [5]. EARS appears in search snippets but not on the fetched page (conflict, not verified) [4]. Closed product; pricing not verified.
- OpenSpec: openspec/specs and openspec/changes/<change>/ with proposal.md, specs/, design.md, tasks.md; "### Requirement:" and "#### Scenario:" WHEN/THEN [6]. Delta merge on archive and a validate command are not described (not verified) [6]. MIT, 76.7k stars, undated [6]. Claims 30+ agents; telemetry on by default, can be disabled [6].
- Tessl: @generate creates code from a spec; @describe documents existing code; capabilities link to tests [11]. Framework in closed beta, registry in open beta; framework licence not found [11]. Fowler (Oct 2025): identical specs gave different output, so specs had to be refined [1]. A secondary review says no GA by mid-2026 (not verified).
- BMAD-METHOD: MIT, 56.4k stars; v7 current, v6.12 frozen [8]. Chain brief/PRD -> architecture -> epics/stories -> dev -> QA. Formats and paths not stated; no automated doc/code check, relies on agent workflows [8].
- Agent OS: MIT, 5.7k stars; standards, Shape Spec, standards index; no compliance check described [9].
- Task Master: MIT with Commons Clause (no resale or hosting) [10]. 28.6k stars. PRD -> tasks; no task-to-commit link described; storage format not named; needs an API key unless used via Claude Code or Codex CLI [10]. Last-commit date not shown.
- AGENTS.md: open Markdown, no required fields, no validation; "README for agents"; stewarded by the Agentic AI Foundation under the Linux Foundation [7]. No spec version. The "60k projects" figure comes from OpenAI's 9 Dec 2025 post and is not verified.

Traceability and older traditions:
- OpenFastTrace: GPL-3.0 [15]. Requirements as req~id~version in Markdown, RST, ReqM2, Gherkin. Coverage tags are imported from source; broken links are "orphaned"; cycles detected; exit code reflects the trace result; plain-text and HTML reports [15]. Full tag syntax not verified (user_guide returned 404; system_requirements used instead).
- Doorstop: LGPLv3, 710 stars, "active development", no release date shown [16]. Requirements as YAML files; bare `doorstop` runs integrity checks; code linking not described [16].
- sphinx-needs 9.4.0: `.. req::` with `:id:` checked against needs_id_regex (mismatch stops the build); `:links:`; conditional links warn [17][21]. No coverage check documented; licence not verified.
- StrictDoc: own SDoc grammar and Markdown; source-code markers; cycle detection; coverage reports; "fail on broken link" not confirmed; licence not on the fetched page [14].
- ADR (Fowler, 24 Mar 2026): one file per decision; proposed / accepted / superseded; accepted ADRs are not edited but superseded [18]. No code-sync mechanism [18].
- Gherkin: .feature files; examples are both executable specification and tests; Feature descriptions are ignored at run time [19].
- Contracts (Pact): page returned 404, not verified.

2. Measured vs opinion
Measured:
- AGENTS.md study (arXiv 2602.11988; v1 12 Feb 2026, v3 29 Sep 2026): context files generally do not improve task success, and raise inference cost by over 20% on average; repo overviews do not help; agents follow the instructions well [12]. Task count not in the abstract. This concerns AGENTS.md, not full SDD.
- Asana (16 Sep 2026), uncontrolled: 7 engineers, 524 PRs over 4 months; PRs per week +38%; code additions 2.66x (66% without one outlier window); revert rate 1.2% vs 1.66% [20]. Spec creation took 30 minutes to several days (observed) [20]. Migration case: ~150 agent runs, 91% needed no revision [20].
- Asana guidance evals: 8 of 9 comparisons surfaced a useful extra question; implementation speed not measured [20].
Not measured (estimates and self-reports):
- arXiv 2602.00180 is a practitioner guide with no data of its own. "Up to 50% fewer errors" is cited from others (method not checked). "75% shorter cycle time" is one unnamed company's self-report with no baseline [13].
- Fowler: "I'd rather review code than all these markdown files" is opinion [1].
- Asana: specs grow and repeat code; finished specs become unowned; shared blind spots of agents (qualitative) [20].
- From search snippets only, not opened: InfoQ reports a spec baseline did not improve bug finding in review; Thoughtworks reports experiments with Spec Kit, mostly brownfield. No token-cost data for SDD workflows was found.

3. Sync: what is machine-checked
No SDD tool checks machine-wise that spec and code agree. Only traceability tools (OFT, Doorstop, sphinx-needs, StrictDoc) check machine-wise, but only links, cycles and coverage, not meaning. Everything else is discipline or agent-driven.

Recommendation: build a thin own core, borrow ideas, do not adopt a full SDD framework.
- No tool covers our chain: ТЗ -> spec -> plan -> tasks -> commits -> tests, with a viewer.
- Their sync is agent-driven or undocumented; Tessl is closed; Spec Kit, OpenSpec and Kiro are tied to agents or an IDE.
- Heavy document chains cost time and show doubtful returns (Asana, arXiv).
- OpenFastTrace (GPL-3.0) and Doorstop (LGPL) work as references or export targets; licence review is needed before product use (not a legal opinion).

5 ideas to borrow
1. Stable IDs with type and version, typed links; build fails on broken link, cycles detected (OFT, sphinx-needs) [15][17].
2. Coverage tags in code and tests that cite requirement IDs; report of uncovered requirements with non-zero exit code [15].
3. Acceptance criteria as executable tests (Gherkin-style); Feature text is documentation only [19].
4. ADR: one decision per file; accepted records are not edited, only superseded [18].
5. Short agent entry file (AGENTS.md) plus path-scoped context (Kiro fileMatch / manual) instead of large generated specs; shrink specs after implementation [7][5][12][20].

Not verified / open
- Pact (404); full OFT tag syntax; InfoQ, Thoughtworks, codemyspec seen only in search results.
- Licences of StrictDoc and sphinx-needs; Kiro pricing; Tessl current status; BMAD last release date; star dates.
- Year of Spec Kit 1.4.8 release.
- Token cost of SDD workflows: no measurements found.
- EARS in Kiro: sources conflict.

Sources (all fetched in this run)
[1] https://www.martinfowler.com/articles/exploring-gen-ai/sdd-3-tools.html
[2] https://github.com/github/spec-kit
[3] https://github.com/github/spec-kit/releases
[4] https://kiro.dev/docs/specs/
[5] https://kiro.dev/docs/steering/
[6] https://github.com/Fission-AI/OpenSpec
[7] https://agents.md/
[8] https://github.com/bmad-code-org/BMAD-METHOD
[9] https://github.com/buildermethods/agent-os
[10] https://github.com/eyaltoledano/claude-task-master
[11] https://www.tessl.io/blog/tessl-launches-spec-driven-framework-and-registry/
[12] https://arxiv.org/abs/2602.11988
[13] https://arxiv.org/html/2602.00180v1
[14] https://strictdoc.readthedocs.io/en/latest/traceability_matrix.html
[15] https://github.com/itsallcode/openfasttrace/blob/main/doc/spec/system_requirements.md ; https://github.com/itsallcode/openfasttrace
[16] https://github.com/doorstop-dev/doorstop
[17] https://sphinx-needs.readthedocs.io/en/latest/directives/need.html
[18] https://martinfowler.com/bliki/ArchitectureDecisionRecord.html
[19] https://cucumber.io/docs/gherkin/reference/
[20] https://asana.com/inside-asana/spec-driven-development
[21] https://sphinx-needs.readthedocs.io/en/latest/

---

STATUS: DONE_WITH_CONCERNS

Отчёт не записан в файл: среда запрещает .md-отчёты, поэтому он возвращён целиком (лимит 1200 слов). Использовано 39 из 40 вызовов. Ссылки [n] ведут к списку Sources.

**1. Инструменты: цепочка, формат, синхронизация, лицензия, зрелость**

- **GitHub Spec Kit**: constitution → spec → plan → tasks → implement → converge, шаги запускаются slash-командами в чате агента [2]. Шаг `/speckit-converge` повторяется до «Converged»; механизм проверки не описан, вероятно это суждение агента (не проверено) [2]. MIT, ~154.5k звёзд, дата не показана [2]. Последний релиз 1.4.8 от «04 Dec», год на странице не показан [3]. Fowler: для средней фичи «overkill», агент дублировал существующие классы [1].
- **Kiro (AWS)**: requirements.md, design.md, tasks.md [4]. Steering в `.kiro/steering/*.md`, режимы always / fileMatch / manual / auto [5]. Синхронизация не описана; steering обновляется вручную, и страница советует относиться к его изменениям как к коду [5]. Про EARS источники противоречат друг другу: в выдаче поиска он есть, на странице нет (не проверено) [4]. Закрытый продукт, цены не проверены.
- **OpenSpec**: `openspec/specs` и `openspec/changes/<change>/` с proposal.md, specs/, design.md, tasks.md; требования в формате `### Requirement:` и `#### Scenario:` WHEN/THEN [6]. Механизм слияния дельт при archive и команда validate не описаны (не проверено) [6]. MIT, 76.7k звёзд, без даты [6]. Заявлено 30+ агентов; телеметрия включена, отключается [6].
- **Tessl**: `@generate` генерирует код из spec, `@describe` описывает уже существующий код; связь с тестами через capability [11]. Фреймворк в закрытой бете, реестр в открытой; лицензия фреймворка не найдена [11]. Fowler (окт. 2025): одна и та же spec давала разный вывод, и spec приходилось уточнять [1]. Вторичный обзор пишет, что GA ещё нет на середину 2026 (не проверено).
- **BMAD-METHOD**: MIT, 56.4k звёзд; v7 текущая, v6.12 заморожена [8]. Цепочка brief/PRD → architecture → epics/stories → dev → QA; форматы и пути не указаны; автоматической проверки синхронизации нет, опора на agent-driven процесс [8].
- **Agent OS**: MIT, 5.7k звёзд; standards, Shape Spec, индекс стандартов; проверки соответствия кода стандартам не описано [9].
- **Task Master**: MIT с Commons Clause, запрещены перепродажа и хостинг [10]. 28.6k звёзд. PRD → задачи; связи задач с коммитами не описаны; формат хранения не назван; нужен API-ключ, кроме Claude Code и Codex CLI [10]. Дата последнего коммита не показана.
- **AGENTS.md**: открытый Markdown без обязательных полей и без валидации, «README для агентов»; находится под Agentic AI Foundation (Linux Foundation) [7]. Версии спецификации нет. Цифра «60k проектов» взята из поста OpenAI от 9 Dec 2025 и не проверена [7].

Традиции трассировки:
- **OpenFastTrace**: GPL-3.0 [15]. Требования `req~id~version` в Markdown, RST, ReqM2, Gherkin. Coverage-теги импортируются из исходников; битая ссылка становится «orphaned», циклы детектируются, exit code отражает результат трассировки; отчёт в plain text и HTML [15]. Полный синтаксис тегов на user_guide не открылся (404), опираюсь на system_requirements.
- **Doorstop**: LGPLv3, 710 звёзд, «active development», дата релиза не показана [16]. Требования YAML-файлами; запуск `doorstop` без подкоманды проверяет целостность дерева; связь с кодом не описана [16].
- **sphinx-needs** 9.4.0: `.. req::` с `:id:`, которое валидируется regex (несовпадение останавливает сборку), и `:links:` [17][21]. Проверок покрытия на странице нет; лицензия не проверена.
- **StrictDoc**: текстовая грамматика SDoc и Markdown, связи с исходниками, детект циклов, отчёт покрытия; «fail on broken link» не подтверждено; лицензия на проверенной странице не указана [14].
- **ADR** (Fowler, 24 Mar 2026): один файл на решение; статусы proposed / accepted / superseded; принятый ADR не правится, а заменяется [18]. Синхронизации с кодом не предусмотрено [18].
- **Gherkin**: `.feature`; примеры одновременно исполняемая спецификация и тест; описание Feature игнорируется при запуске [19].
- **Контракты (Pact)**: страница вернула 404, не проверено.

**2. Измерено и мнения (разделено)**

Измерено:
- AGENTS.md-исследование (arXiv 2602.11988, v1 12 Feb 2026, v3 29 Sep 2026): context-файлы в среднем не повышают успех задач, но увеличивают стоимость инференса более чем на 20%; обзоры репозитория не помогают [12]. Число задач в аннотации не указано. Этот результат касается AGENTS.md, а не SDD целиком.
- Asana (16 Sep 2026), без контрольной группы: 7 инженеров, 524 PR за 4 месяца. PR в неделю +38%; объём кода 2.66× (66% без одного выброса); доля откатов 1.2% против 1.66% [20]. Создание spec занимает от 30 минут до нескольких дней (наблюдение) [20]. Миграция: ~150 агентных запусков, 91% без правок после ревью [20].
- Asana guidance evals: 8 из 9 сравнений дали полезный вопрос; скорость реализации не измерялась [20].

Не измерено (оценки и самоотчёты):
- arXiv 2602.00180 — практическое руководство без собственных данных. «До 50% меньше ошибок» — цитата из чужих работ, методика не проверена; «75% сокращение cycle time» — самоотчёт одной компании без baseline [13].
- Fowler: «я скорее проверю код, чем все эти markdown-файлы» — мнение [1].
- Asana: спецификации растут и повторяют код; завершённые spec остаются без владельца; общие слепые пятна агента (качественно) [20].
- Из выдачи поиска, не открывал: InfoQ — baseline спецификаций не улучшил поиск багов в ревью; Thoughtworks — эксперименты со Spec Kit, в основном brownfield. Данных по token cost именно SDD-процессов не найдено.

**3. Синхронизация: что проверяется машиной**
Ни один SDD-инструмент не проверяет машинно соответствие spec и кода. Машинная проверка есть только у трассировочных инструментов (OFT, Doorstop, sphinx-needs, StrictDoc): они проверяют ссылки, циклы и покрытие, но не смысл. Остальное держится на дисциплине или на агенте.

**Рекомендация: собственное тонкое ядро, заимствовать идеи, не брать готовый SDD-фреймворк.**
- Ни один инструмент не покрывает нашу цепочку ТЗ → spec → план → задачи → коммиты → тесты с viewer.
- Их синхронизация либо агентская, либо не описана; Tessl закрыт; Spec Kit, OpenSpec и Kiro привязаны к агентам или IDE.
- Тяжёлые цепочки документов дороги и дают сомнительную отдачу (Asana, arXiv).
- OpenFastTrace (GPL-3.0) и Doorstop (LGPL) годятся как референс или для экспорта; перед использованием в продукте нужна юридическая проверка лицензий.

**5 идей для заимствования**
1. Стабильные ID с типом и версией и типизированные связи; сборка падает при битой ссылке, найден цикл (OFT, sphinx-needs) [15][17].
2. Теги покрытия в коде и тестах, ссылающиеся на ID; отчёт непокрытых требований с кодом возврата [15].
3. Критерии приёмки как исполняемые (Gherkin или тесты) [19].
4. ADR: одно решение — один файл; принятое не редактируется, заменяется superseded [18].
5. Короткий вход для агента (AGENTS.md) и контекст по путям (режимы Kiro fileMatch / manual) вместо больших сгенерированных spec; spec сжимать после реализации [7][5][12][20].

**Что не проверено / открыто**
- Pact (404); полный синтаксис тегов OFT; InfoQ, Thoughtworks, codemyspec — только выдача поиска.
- Лицензии StrictDoc и sphinx-needs; цены Kiro; текущий статус Tessl; дата последнего релиза BMAD; даты звёзд.
- Год релиза Spec Kit 1.4.8.
- Token cost SDD-процессов: измерений не найдено.
- EARS в Kiro: источники противоречат друг другу.

Sources (все открыты в этом запуске):
[1] https://www.martinfowler.com/articles/exploring-gen-ai/sdd-3-tools.html
[2] https://github.com/github/spec-kit
[3] https://github.com/github/spec-kit/releases
[4] https://kiro.dev/docs/specs/
[5] https://kiro.dev/docs/steering/
[6] https://github.com/Fission-AI/OpenSpec
[7] https://agents.md/
[8] https://github.com/bmad-code-org/BMAD-METHOD
[9] https://github.com/buildermethods/agent-os
[10] https://github.com/eyaltoledano/claude-task-master
[11] https://www.tessl.io/blog/tessl-launches-spec-driven-framework-and-registry/
[12] https://arxiv.org/abs/2602.11988
[13] https://arxiv.org/html/2602.00180v1
[14] https://strictdoc.readthedocs.io/en/latest/traceability_matrix.html
[15] https://github.com/itsallcode/openfasttrace/blob/main/doc/spec/system_requirements.md ; https://github.com/itsallcode/openfasttrace (репозиторий: GPL-3.0)
[16] https://github.com/doorstop-dev/doorstop
[17] https://sphinx-needs.readthedocs.io/en/latest/directives/need.html
[18] https://martinfowler.com/bliki/ArchitectureDecisionRecord.html
[19] https://cucumber.io/docs/gherkin/reference/
[20] https://asana.com/inside-asana/spec-driven-development
[21] https://sphinx-needs.readthedocs.io/en/latest/
