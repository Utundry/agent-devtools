# Progressive workflow instructions
<!-- knowledge: {"id":"D-INSTRUCTION-CORE","kind":"decision","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/onboarding.py","agent_devtools/instructions.py"]} -->

The managed AGENTS.md block keeps mandatory gates and a map of conditional rules. Expand the relevant rule before its action even when no cue appeared. Begin selects short cues from alignment, task wording, scope, known changes and profile. It cannot observe every future edit. Project guidance is advisory and cannot disable mandatory or conditional rules. A displayed cue does not prove that the agent read or followed it.

## Reference stability
<!-- knowledge: {"id":"D-INSTRUCTION-EXPAND","kind":"constraint","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/work/context_projection.py","agent_devtools/cli.py"]} -->

Use `workflow show --json` to discover the catalog and `context expand instruction:docs` to read the current built-in documentation rule. The instruction namespace resolves only bundled rules, independently of project configuration. A revisionRef pins the SHA-256 of the statement. A stale digest fails and requires review of the current rule. Historical bodies are not archived.

## Routing and revision feedback
<!-- knowledge: {"id":"D-CUE-ROUTING","kind":"decision","subject":"workflow.instructions.routing","status":"active","anchors":["agent_devtools/instructions.py","agent_devtools/cues.py","agent_devtools/work/knowledge.py"]} -->

Begin, check run and work complete use the task wording, available changed paths and language profile. A matching alias is a routing hint only. Use `cue scan --goal "проверь миграцию" --path db/migrations/next.php` on scope changes. Explicit paths cover planned changes before Git can see them. There is no editor watcher. Built-in triggers include database.schema.change, deployment, release, verification, docs, config and knowledge. Supply a custom event with `cue scan --trigger orders.changed`.

In a registered Markdown source place the cue on an existing active rule. For example

```markdown
## Schema updates
<!-- knowledge: {"id":"D-SQL","kind":"constraint","subject":"database.schema","status":"active","cue":{"when":["database.schema.change"],"level":"conditional"}} -->

Use the native migration runner and verify the journal on the previous schema.
```

Project cues can be conditional or advisory. They never authorize actions or replace built-ins. Expand the knowledge reference before acting. Automatic routing shows up to five project rules per scan, with conditional rules first. Once a revision has been expanded in this task, subsequent scans omit it. Use `cue scan --repeat` to restore context. Run another scan after expanding a batch to see remaining rules.

The local task report separates offered and expanded revisions from agent-reported outcomes. Use `cue feedback instruction:database used`, `irrelevant` or `late`, then `cue report`. Supply the full revision reference when multiple versions exist. A delivery count cannot establish usefulness.

## Consent for improvements
<!-- knowledge: {"id":"D-CUE-CONSENT","kind":"constraint","subject":"projects.opportunities","status":"active","anchors":["agent_devtools/cues.py","agent_devtools/projects.py"]} -->

Inspect declared, uniquely resolved development checkouts on entry. When moving to an unregistered project, run `cue scan --project gipric.v2 ../gipric_v2` with its agreed stable ID and actual local path. No directory search or installation takes place. Production and ambiguous registered links require explicit selection. An unavailable checkout is not evidence of a missing runtime.

Automatic observations are read-only. Suggest items describe improvements. Confirm items require actual user agreement before acting. Manual items require explicit selection. Group independent optional questions, continue unrelated work and never treat silence as consent. For a missing runtime, offer install with setup, install only, defer, decline or suppress. Explain that setup may change project configuration, tests and knowledge sources. After consent expand `instruction:project-initialize` and use the approved installer.

Within a task, cue history remembers displayed suggestions and confirmation requests by project ID, action and reason. A changed version pair or a new task makes the recommendation eligible again. Use `cue scan --repeat` to redisplay eligible recommendations. Explicit decisions still apply. Hidden recommendations leave project observations available in JSON and never imply consent. Manual checkout selection remains visible.

Record the response under the project ID with `cue decide gipric.v2 project.devtools.initialize accepted --choice configure --user-confirmed`. The install-only choice is `install`. Record `applied` after verification. Other decisions include `declined`, `suppressed`, `obsolete` and `deferred --reconsider YYYY-MM-DD` (UTC). A deferral without a date stays quiet until explicitly revised. The private opportunities-v1.json in the registry home follows the ID across local moves. It does not sync across machines. Decision records are attestations only. They neither execute actions nor authorize future changes.

## Architecture hints during routing
<!-- knowledge: {"id":"D-CUE-ARCHITECTURE","kind":"decision","subject":"workflow.instructions.discovery","status":"active","anchors":["agent_devtools/discovery.py","agent_devtools/cues.py","tests/test_efficiency17.py"]} -->

For storage, configuration, migration and release tasks, cue scan routes applicable active rules first. The architectureReview instruction asks the working agent to inspect the implementation and cite actual usage before choosing a mechanism. Each architecture entry includes a focused instruction and up to three leads from semantic mappings and the existing index. References can be stale or irrelevant. The agent checks them against local sources and investigates directly if the index is missing. A directory name cannot establish a migration contract. Routing creates no new index and grants no additional access.

## Предметные подсказки из знаний проекта
<!-- knowledge: {"id":"D-CUE-DOMAIN","kind":"decision","subject":"workflow.instructions.domains","status":"active","anchors":["agent_devtools/work/domain_cues.py","agent_devtools/cues.py","tests/test_contextual_cues.py"]} -->

При обычном входе `begin` использует знания, уже отобранные в основной контекст. Для `cue scan --goal` выполняется предварительный отбор без записи выдачи. Из `subject` вида `project.finance.invoice` или `finance.invoice` получается сигнал `domain.finance`, который можно указать в `cue.when`. Вывод ограничен тремя областями и тремя кандидатами на проверку для каждой. Число совпадений отражает состав выдачи. Если нужный факт не попал в неё, агент проверяет исходное знание, область, языковые соответствия и бюджет поиска.

В JSON поле `basis` объясняет связь. Значение `impact` указывает на компонент из области знания или привязки файла с учётом политики влияния. Значение `input` означает совпадение привязанного пути со входами проверки. Более слабое `input-name` означает совпадение названия области со словом в имени существующего входного файла. Агент раскрывает ссылку через `context expand`, проверяет команду и фактические действия теста. Подсказка не запускает проверку и не меняет обязательный набор.

## Поиск пользовательских сценариев в тестах
<!-- knowledge: {"id":"D-CUE-SCENARIOS","kind":"decision","subject":"workflow.instructions.scenarios","status":"active","anchors":["agent_devtools/work/scenario_cues.py","agent_devtools/cues.py","tests/test_contextual_cues.py"]} -->

Вход в задачу предлагает `cue scan --scenarios`, если в привязках знаний или явных входах связанных проверок найдены файлы с признаками тестов в пути. В `scenarioPaths` попадает до пяти путей на область. Приоритет получают прямые привязки, затем совпадения имени файла с областью. Для самостоятельного запроса повторите исходный `--goal`. Параметр `--path` ограничивает разбор явно указанными тестовыми файлами и позволяет проверить файлы, скрытые за шаблонами входов.

Команда `cue scan --scenarios --json` читает до 128 КиБ каждого из восьми файлов без исполнения кода. В `scenarioReview.files` поле `inputOf` перечисляет совпадения со входами проверок. В `calls` и `assertions` приводятся первые текстовые вхождения имён с номерами строк в порядке исходного текста. Краткий вывод для нескольких файлов показывает первые восемь имён каждой группы. Для подробностей используйте `--path` или JSON.

Эвристика учитывает вызовы внутри строк и селекторов. Возможны совпадения с объявлениями функций и комментариями, пропуски динамических вызовов и проверок без скобок. Агент проверяет по исходникам, как тест подключён к запуску, какие действия выполняются через интерфейс и что именно проверяют утверждения. Для подтверждения исполнения нужны отдельные результаты проверки.

## Разбор возможных пропусков знаний
<!-- knowledge: {"id":"D-RETRIEVAL-REVIEW","kind":"decision","subject":"context.retrieval.review","status":"active","anchors":["agent_devtools/work/retrieval_review.py","agent_devtools/work/guidance.py","agent_devtools/work/cli.py","tests/test_contextual_cues.py"]} -->

При завершении задачи агент может добавить к `work complete` один или несколько параметров `--used-knowledge REF`, указав фактически применённые знания. Поддерживаются ID, ссылка `knowledge:ID` с необязательной ревизией и короткая ссылка текущей задачи. Ссылки проверяются до запуска проверок. Повторные отметки одного ID учитываются один раз. Чтение файла, раскрытие знания и изменение компонента не доказывают использования.

Раздел `retrievalReview` в результатах завершения и `work report --json` сравнивает отметки с первым `begin` задачи. Возобновление и последующий поиск сохраняют исходную точку сравнения. В `possibleGaps` попадают применённые знания, которые существовали в той же активной редакции на входе и отсутствовали во всех трёх группах выдачи. Поле `gapOutcomes` передаёт доступную причину отбора или `unknown`. Слабые совпадения и каталог учитываются в `usedOutsidePrimary`. Отсутствие сопоставимой редакции отмечается в `unassessedUse`. При отсутствии исходного снимка, включая вход с `--no-context`, сравнение недоступно.

Поле `affectedOutsideDelivery` содержит только кандидатов из доступного отчёта о затронутых знаниях. Поля `affectedStatus`, `affectedOmitted` и `inventoryOmitted` показывают ограничения сравнения. Агент проверяет область, классификацию, формулировку запроса и бюджет до изменения настроек. Сравнение хранится локально в состоянии подсказок задачи, не меняет ранжирование и не подтверждает полноту поиска.

## Адаптивный порядок предметных подсказок
<!-- knowledge: {"id":"D-CUE-ADAPTIVE","kind":"decision","subject":"workflow.instructions.ranking","status":"active","anchors":["agent_devtools/work/adaptive_ranking.py","agent_devtools/work/domain_cues.py","agent_devtools/work/cli.py","tests/test_contextual_cues.py"]} -->

После успешного завершения задачи локальная статистика учитывает явно применённые знания из `--used-knowledge` и отметки `cue feedback` со значением `used` для точной редакции знания. Отметка `irrelevant` для той же редакции исключает голос этой задачи. Показ, раскрытие и отметка `late` сами по себе голоса не дают. Одна задача учитывается один раз. В локальной базе учёта контекста сохраняются идентификаторы последних 128 задач с голосами и хеши до 24 терминов цели и 64 редакций на задачу.

При одинаковом числе совпадений среди уже отобранных трёх областей приоритет получает область с наиболее частым совместным появлением термина запроса и использованной редакции знания. Учитывается одна наиболее сильная пара, начиная с трёх разных задач. Замена редакции сбрасывает её влияние. В поле `feedback` видны термин, знание и число задач. Совместное появление даёт повод проверить связь. Оно не подтверждает синонимию или полезность каждого слова запроса.

Для сравнения повторите `cue scan` с теми же параметрами и флагом `--no-adaptation`. Состав областей, сигналы инструкций, основной поиск знаний и обязательные проверки сохраняются. Агент проверяет уместность связи на нескольких запросах перед изменением постоянных правил с учётом блокировок проекта. Статистика не записывает настройки проекта.
