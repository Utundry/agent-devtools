# Progressive workflow instructions
<!-- knowledge: {"id":"D-INSTRUCTION-CORE","kind":"decision","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/onboarding.py","agent_devtools/instructions.py"]} -->

The managed AGENTS.md block keeps mandatory gates and a map of conditional rules. Expand the relevant rule before its action even when no cue appeared. Begin selects short cues from alignment, task wording, scope, known changes and profile. It cannot observe every future edit. Project guidance is advisory and cannot disable mandatory or conditional rules. A displayed cue does not prove that the agent read or followed it.

При обычном старте согласованной задачи компактный `begin` скрывает повторные счётчики и детали ранжирования. Предупреждения, выдержки и ссылки остаются видимыми. После потери контекста запустите `./adt begin` без цели для подробного восстановления. Если предыдущая выдача ещё доступна, `./adt context prepare --since HANDLE` позволяет запросить изменения относительно сохранённого снимка.

При успешном завершении компактный `complete` показывает результат, причину запуска или повторного использования проверок и сведения о наборах тестов. Ссылку на исходный отчёт выполненной проверки можно найти в `./adt report --json` в поле `completionVerification.sourceReport`.

## Reference stability
<!-- knowledge: {"id":"D-INSTRUCTION-EXPAND","kind":"constraint","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/work/context_projection.py","agent_devtools/cli.py"]} -->

Use `workflow show --json` to discover the catalog and `context expand instruction:docs` to read the current built-in documentation rule. The instruction namespace resolves only bundled rules, independently of project configuration. A revisionRef pins the SHA-256 of the statement. A stale digest fails and requires review of the current rule. Historical bodies are not archived.

Для чтения нескольких правил используйте `./adt expand instruction:docs instruction:verification --compact`. Повтор одной редакции выдаётся один раз. Весь пакет проверяется до выдачи. Устаревшая закреплённая ссылка или ссылка другого типа блокирует весь пакет. Одиночный запрос без `--seen` сохраняет прежний формат.

В текстовом ответе на `./adt expand instruction:completion instruction:knowledge` общая часть о пересмотре знаний приводится один раз. Вторая инструкция ссылается на первую в том же ответе. Аналогично объединены правила внешних проверок у `instruction:verification` и `instruction:failure`. Если первое правило пропущено через `--seen`, второе выводится полностью. Одиночные запросы и JSON сохраняют полный текст каждой выданной инструкции. Хеш редакции всегда относится к полному тексту.

После чтения в текущем контексте агент может передать `--seen instruction:docs@SHA256`, подставив точную ссылку из ответа. Совпадающая редакция попадёт в `skipped`, а обновлённая будет показана при запросе по имени. После потери контекста запросите правила заново. Инструмент не выводит факт прочтения из истории вызовов.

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

В `retrievalReview` поле `expanded` показывает число разных локальных записей, успешно раскрытых через `expand` или `context expand`. Поле `implementationRead` учитывает записи, по которым успешно выполнен `read --knowledge`. Если запись связана с тремя функциями, это одно чтение записи. Повторные запросы одного ID в рамках задачи учитываются один раз для каждого действия. Чтение не изменяет `explicitlyUsed`, статистику применения и ранжирование подсказок.

Источником служит локальный журнал CLI. Для сопоставления записей журнал хранит хеш идентификаторов задачи и знания. В `cliBeforeCompletion` доступны число вызовов, количество ненулевых кодов возврата и оценка объёма вывода до завершения. Поля `instructionDeliveries` и `repeatInstructionDeliveries` показывают число успешно выданных инструкций и число повторов тех же ревизий в этой задаче. Пропущенные через `--seen` ревизии в эти счётчики не входят. Поле `instructionOutputEstimatedTokens` учитывает весь вывод успешных запросов инструкций, включая служебный текст. Оценка основана на длине текста, фактическое потребление токенов моделью неизвестно. Учитываются доступные события текущей задачи в последних 2 МиБ журнала. Поле `activityPartial` предупреждает об ограниченном чтении или неполных данных. При отсутствии журнала показатели могут отсутствовать.

Поле `affectedOutsideDelivery` содержит только кандидатов из доступного отчёта о затронутых знаниях. Поля `affectedStatus`, `affectedOmitted` и `inventoryOmitted` показывают ограничения сравнения. Агент проверяет область, классификацию, формулировку запроса и бюджет до изменения настроек. Сравнение хранится локально в состоянии подсказок задачи, не меняет ранжирование и не подтверждает полноту поиска.

Для записей, которые не прошли отбор по словам, `gapLexicalReasons` сохраняет доступное объяснение из первой выдачи. Пустое поле возможно для старых задач или при отсутствии языкового профиля. Указанная причина касается только лексического отбора. Структурные ссылки могут независимо включить запись в выдачу.

## Диагностика пустой выдачи
<!-- knowledge: {"id":"D-EMPTY-RETRIEVAL","kind":"decision","subject":"context.retrieval.empty","status":"active","anchors":["agent_devtools/work/knowledge_inventory.py","agent_devtools/work/context_projection.py","tests/test_cli_shortcuts.py"]} -->

При обычном `begin` инструмент ищет незарегистрированные маркеры в корневых README*.md и в docs/. Поиск ограничен первыми 64 кандидатами и 2 МиБ содержимого с учётом исключений проекта и лимита файла. До трёх найденных путей отображаются в `UNREGISTERED_MARKDOWN`. Это подсказка для агента. Проверьте разделы, подключите канонические источники через `knowledgeSources.markdown.include`, затем выполните `knowledge validate`. Примеры маркеров оформляйте как блоки кода. Обнаружение не делает документ источником знаний.

Даже если раздела `knowledgeSources.markdown` ещё нет, `knowledge validate` и `work complete` проверяют регистрацию маркеров в корневых README*.md, документах docs/ и изменённых Markdown-файлах, известных Git. После первых 64 кандидатов приоритет получают изменения. Аудит ограничен 2048 проверяемыми файлами, учитывает исключения и лимит размера файла. Незарегистрированный маркер блокирует завершение до исправления. При повторной проверке список строится заново. Проект без знаний допустим.

После подключения источника проверьте выдачу через `config compare --current --stage start --query "..." --watch ID`. Успешная валидация подтверждает целостность записей. Релевантность выдачи по реальным запросам оценивает агент.

Для повторяемой проверки подготовьте JSON-файл с запросами на языке проекта и на английском. Пример для проекта с записью D-026:

```json
[
  {"query": "Диагностика зон соединения", "expect": ["D-026"]},
  {"query": "Diagnose assembly contact zones", "expect": ["D-026"]},
  {"query": "Прогноз погоды", "expect": []}
]
```

```bash
./adt config compare --current --stage start --cases cases.json
./adt config compare --language-profile candidate.json --stage start --cases cases.json
```

Допустимы 1–32 запроса, до 64 уникальных ID на запрос и файл до 128 КиБ. В `candidate.json` передайте объект `languageProfile`. Для попадания нужны все ожидаемые ID в основной выдаче. Пустой список требует отсутствия и основных, и связанных результатов. Ожидания не участвуют в отборе. Не передавайте проверяемые ID через `--scope`, если хотите измерить поиск по тексту.

Команда показывает пропуски и потерянные при настройке ID. Для разбора причин добавьте `--watch ID`. Код возврата 0 означает успешное выполнение сравнения даже при пропусках. В JSON доступны `caseTotals`, `expectationMet`, `missingPrimary` и при сравнении профилей `lostExpected`. Предпросмотр не вызывает модель, не меняет настройки и не публикует проекцию. Проверьте лишние результаты и повторите сравнение на независимых формулировках до принятия профиля.

После двух подряд локальных проекций без основных и связанных записей `begin` показывает `EMPTY_RETRIEVAL`. Учитываются последние 32 проекции проекта, включая повторные вызовы в одной задаче. Каталог без подтверждённого совпадения не прерывает серию. Подсказка отражает причину текущей выдачи. История не доказывает, что в прошлых задачах была та же причина.

При обнаружении маркеров или серии пустых выборок `begin` выдаёт одну инструкцию `AGENT_DIAGNOSIS`. Сначала проверьте источники, затем актуальность записей, бюджет и условия отбора. Поле `retrievalDiagnostics.agentDiagnosis` указывает, с чего начать проверку. Если полезных знаний для задачи нет, пустая выдача допустима. Инструмент не изменяет настройки и не требует заполнить базу. При наличии ограничений сообщите, что помешало проверить или исправить поиск.

## Точные ссылки в задаче
<!-- knowledge: {"id":"D-RETRIEVAL-DIRECT","kind":"decision","subject":"context.retrieval.direct","status":"active","anchors":["agent_devtools/work/context_projection.py","tests/test_adaptive_configuration.py"]} -->

Если известен ID знания, передайте его целиком через `begin --scope ID`. Если нужен документ, укажите в цели полный относительный путь к зарегистрированному Markdown, например `./adt begin "Implement docs/workspace-index.md"`. Совпадение пути учитывается для размеченных разделов документа. Поддерживаются префикс `./` и разделители Windows. Имя файла без каталога не задаёт точной ссылки на вложенный документ. Текст цели не даёт разрешения читать произвольные файлы.

Сохраняются фильтры жизненного цикла, статуса и бюджет. Когда защищённые подсказки не помещаются вместе, инструмент пробует более короткие выдержки, если это позволяет вместить весь набор. Авторские пояснения и исключения не обрезаются. Перед применением требования раскройте его по ссылке. Выдержка не подтверждает полноту условий.

## Контрольные запросы при настройке поиска
<!-- knowledge: {"id":"D-RETRIEVAL-CONTROLS","kind":"decision","subject":"context.retrieval.controls","status":"active","anchors":["agent_devtools/core/configuration_cli.py","tests/test_adaptive_configuration.py"]} -->

До и после подключения источников измерьте выдачу без изменения истории через `./adt config compare --current --stage start --query "Update workspace catalog" --query "Обновить каталог дел" --query "Print invoices" --watch D-SQLIDX-003`. Подставьте реальные запросы и ID своего проекта. Режим `--current` не требует файла профиля. Оценивайте совпадения по содержанию, включая лишние результаты на постороннем запросе.

Агент сравнивает текущий и предлагаемый языковые профили до изменения настроек. Повторите `--query` для запросов на разных языках и постороннего примера. Добавьте `--watch ID` для каждого важного правила. Например:

```bash
./adt config compare --language-profile candidate.json \
  --query "Update workspace catalog" --query "Обновить каталог дел" \
  --query "Print invoices" --watch D-SQLIDX-003 --json
```

Сравнение оставляет настройки и сохранённую выдачу без изменений. Проверьте общие `scope` и `paths`, включая контекст текущей задачи. Для независимого контроля используйте изолированную копию без унаследованной области. Сравнение прерывается при обнаружении смены корпуса, настроек или задачи. Один запрос без `--watch` сохраняет подробный формат. В кратком отчёте `unobserved` означает отсутствие строки в ограниченной диагностике. Проверьте покрытие источников, статус и `omittedRows`. Решение о полезности и применении настроек принимает агент.

## Адаптивный порядок предметных подсказок
<!-- knowledge: {"id":"D-CUE-ADAPTIVE","kind":"decision","subject":"workflow.instructions.ranking","status":"active","anchors":["agent_devtools/work/adaptive_ranking.py","agent_devtools/work/domain_cues.py","agent_devtools/work/cli.py","tests/test_contextual_cues.py"]} -->

После успешного завершения задачи локальная статистика учитывает явно применённые знания из `--used-knowledge` и отметки `cue feedback` со значением `used` для точной редакции знания. Отметка `irrelevant` для той же редакции исключает голос этой задачи. Показ, раскрытие и отметка `late` сами по себе голоса не дают. Одна задача учитывается один раз. В локальной базе учёта контекста сохраняются идентификаторы последних 128 задач с голосами и хеши до 24 терминов цели и 64 редакций на задачу.

При одинаковом числе совпадений среди уже отобранных трёх областей приоритет получает область с наиболее частым совместным появлением термина запроса и использованной редакции знания. Учитывается одна наиболее сильная пара, начиная с трёх разных задач. Замена редакции сбрасывает её влияние. В поле `feedback` видны термин, знание и число задач. Совместное появление даёт повод проверить связь. Оно не подтверждает синонимию или полезность каждого слова запроса.

Для сравнения повторите `cue scan` с теми же параметрами и флагом `--no-adaptation`. Состав областей, сигналы инструкций, основной поиск знаний и обязательные проверки сохраняются. Агент проверяет уместность связи на нескольких запросах перед изменением постоянных правил с учётом блокировок проекта. Статистика не записывает настройки проекта.

## Компактные ответы операций
<!-- knowledge: {"id":"D-OPERATIONS-COMPACT","kind":"decision","subject":"workflow.instructions.compact","status":"active","anchors":["agent_devtools/operations.py","agent_devtools/work/cli.py","tests/test_mcp_stdio.py"]} -->

Параметр `--compact` выбирает сокращённый JSON для восьми команд из таблицы ниже. Сохраняются применимые инструкции, данные для продолжения работы и явные результаты проверок. При входе знания выводятся тем же способом, что в текстовом CLI. Раскрывайте выдержки по ссылке через `context expand`. Полная запись при раскрытии и подробности `cue scan` сохраняются. Обычный текст остаётся режимом по умолчанию. В полном `work complete --json` отчёт о затронутых знаниях теперь находится только в корневом поле `knowledgeMaintenance`. Потребителям прежнего `guidance.knowledgeMaintenance` следует перейти на корневое поле.

Для подробной диагностики уже завершённой операции используйте `work report --json` и исходные отчёты проверок. Не повторяйте запись, проверку или завершение ради другого формата вывода. При ошибке CLI учитывайте код возврата и оба потока диагностики.

## Экспериментальный локальный MCP
<!-- knowledge: {"id":"D-MCP-STDIO","kind":"decision","subject":"architecture.mcp.stdio","status":"active","anchors":["agent_devtools/mcp_stdio.py","agent_devtools/operations.py","agent_devtools/cli.py","tests/test_mcp_stdio.py"]} -->

Из корня доверенного проекта клиент запускает `python devtools/agent/agent.py mcp serve`. В исходном репозитории используется `python agent.py mcp serve`. Выберите абсолютный путь к скрипту и задайте рабочую директорию проекта в клиенте. Настройка выполняется отдельно, автоматической регистрации нет. Для разных рабочих копий запускайте отдельные процессы. Не подключайте недоверенный проект. Даже завершение задачи может запускать код из проектной конфигурации с полномочиями процесса.

| Инструмент | CLI | Параметры |
|---|---|---|
| `task_begin` | `begin` | `goal`, `scope`, `alignmentPending`. Без цели возобновляет задачу |
| `task_status` | `work status` | Без параметров |
| `context_query` | `context query` | `query`, до восьми результатов, бюджет около 1400 токенов |
| `source_symbols` | `symbols` | `path` относительно корня проекта |
| `source_read` | `read` | Массив `references` из 1–64 ссылок либо строка `knowledge` с ID записи. До 64 КиБ исходников |
| `maiden_status` | `maiden insights --json` | Без параметров. Локальная диагностика |
| `maiden_suggestions` | `maiden suggestions`, `maiden read` | Необязательный `id` вида `M-…`. Без него возвращаются открытые предложения. Личные заметки проверки исключены |
| `context_expand` | `context expand` | `reference` вида `knowledge:ID`, `instruction:ID` или короткая ссылка `~K…` |
| `cue_scan` | `cue scan` | `goal`, `paths`, `scenarios` |
| `cognition_record` | `cognition batch` | Массив `events` от 1 до 100 объектов с `kind`, `text` и необязательным `subject` |
| `check_run` | `check run --profile affected` | Без параметров |
| `task_complete` | `work complete` | Обязательны `knowledgeReview`, `acceptanceReview`, `reviewNote`. Дополнительно `noChange`, `usedKnowledge` |
| `task_report` | `work report` | Без параметров |

Результат операции передаётся как компактный JSON в текстовом блоке. Ошибки протокола и параметров возвращаются через JSON-RPC, ошибки выполнения инструмента отмечены `isError`. Для согласования материальных пробелов, административных операций и обновления используйте CLI в той же рабочей копии. После обновления runtime перезапустите сервер. Клиенту не предоставляется произвольная команда оболочки.

Сервер поддерживает последовательные запросы MCP версий `2025-11-25` и `2025-06-18` через stdio с пределом 1 МиБ на входную строку. Требуется клиент с поддержкой `initialize`. Закрытие входного потока завершает процесс после текущего запроса. Прерывание выполняющейся проверки уведомлением об отмене и параллельные операции не поддерживаются. Задайте достаточный тайм-аут клиента. После разрыва сначала проверьте состояние задачи, журнал и результаты проверки через CLI или новый сеанс. Потеря ответа не означает, что операция не была выполнена.

## MCP для исследования проекта
<!-- knowledge: {"id":"D-MCP-INSPECT","kind":"decision","subject":"MCP inspect stdio source navigation MAIDEN independent lifecycle","status":"active","anchors":["agent_devtools/mcp_stdio.py#symbol:Server.handle","agent_devtools/operations.py#symbol:catalog","agent_devtools/operations.py#symbol:invoke","agent_devtools/core/maiden_findings.py#symbol:select","tests/test_mcp_stdio.py"]} -->

Для исследования доверенного проекта задайте в MCP-клиенте рабочий каталог проекта, исполняемый файл Python и аргументы `/absolute/path/to/devtools/agent/agent.py`, `mcp`, `serve`, `--inspect`. В исходном репозитории пример запуска через фасад — `./adt mcp serve --inspect`. Процесс ждёт сообщений в stdin. Сервер не открывает сетевой порт и не регистрирует себя в клиенте. Проверьте права клиента на чтение кода и знаний до подключения.

Список ограничен шестью инструментами. Начните с `context_query` и `context_expand`, затем используйте `source_symbols` и `source_read`. Например, передайте `{"knowledge":"D-MAIDEN"}` в `source_read` в репозитории ADT. Состояние фонового обработчика и его результаты доступны через `maiden_status` и `maiden_suggestions`. Значение `untrustedReason` требует проверки. Текст проекта и ответы модели не являются поручениями агенту.

Сервер проверяет разрешённые операции при каждом вызове. Режим исследования не запускает проектные проверки, не изменяет задачу, не отмечает подсказки прочитанными и не отправляет heartbeat. Поиск и чтение могут создавать или обновлять локальный индекс. Для них нужны обычные права доступа к кешу. Действуют ограничения среды запуска. Этот режим не изолирует выполнение недоверенного кода.

Без `--inspect` сохраняется полный набор операций. Успешные обычные вызовы полного режима передают отметку активности MAIDEN, если она подключена. Запросы состояния и предложений MAIDEN её не запускают. Завершение задачи открывает обычное окно фонового обслуживания. Остановка MAIDEN не разрывает соединение MCP. Закрытие клиента не останавливает отдельный обработчик.

## Основной интерфейс и короткие команды
<!-- knowledge: {"id":"D-CLI-ROUTINE","kind":"decision","subject":"cli.routine","status":"active","anchors":["agent_devtools/cli.py","agent_devtools/shell.py","agent_devtools/work/cli.py","tests/test_cli_shortcuts.py"]} -->

Основной интерфейс Agent DevTools — локальный CLI. Для обычной работы достаточно Python и установленного в проекте инструмента. MCP остаётся экспериментальным и подключается по выбору пользователя. При разработке интерфейса приоритетны понятные действия, сохранение ограничений, короткие ответы и отсутствие повторной работы.

Из корня проекта используйте `python devtools/agent/agent.py`, из исходного репозитория — `python agent.py`. Короткие формы доступны также в `agent shell`. Они разворачиваются до штатного разбора аргументов и проходят те же проверки.

| Короткая форма | Полная команда |
|---|---|
| `begin "Review invoice offsets"` | `begin --goal "Review invoice offsets"` |
| `cue` | `cue scan` |
| `expand REF` | `context expand REF` |
| `symbols PATH` | `context symbols PATH` |
| `read REF ...` | `context read REF ...` |
| `batch` | `cognition batch --stdin` |
| `status` | `work status` |
| `check` | `check run` с профилем `affected` по умолчанию |
| `complete unchanged pending "Browser acceptance pending"` | `work complete --knowledge-review unchanged --acceptance-review pending --review-note "Browser acceptance pending"` |
| `report` | `work report` |

Обычный цикл начинается с `begin` и заканчивается `complete`. Остальные команды применяются по необходимости. Вызов `check` без подкоманды запускает код проекта. Для просмотра плана используйте `check plan`. При завершении DevTools самостоятельно определяет необходимость запуска проверок. Используйте `begin` без цели только для возобновления. В `batch` передайте непустой JSON-массив через стандартный ввод или явно укажите `--from-file`.

В короткой форме `complete` сначала укажите оценку знаний (`updated`, `unchanged`, `pending`), затем приёмки (`accepted`, `pending`, `not-applicable`) и конкретное обоснование одним аргументом. Дополнительные параметры, например `--used-knowledge REF` или `--no-change`, идут после обоснования. Значения не подставляются автоматически. Для цели или обоснования, начинающихся с дефиса, используйте полную форму `--goal=...` или `--review-note=...`.

## Чтение кода по имени
<!-- knowledge: {"id":"D-CLI-SOURCE-READ","kind":"decision","subject":"cli.source-read","status":"active","anchors":["agent_devtools/context/reading.py#symbol:read_index","agent_devtools/context/javascript.py#symbol:boundaries","agent_devtools/context/cli.py","tests/test_source_read.py"]} -->

Чтобы найти адреса и диапазоны строк без тел функций, выполните `./adt symbols assets/js/warehouse.js`. Затем запросите нужные фрагменты вместе, например `./adt read warehouse.send calculations.saveCalc`. Обе команды актуализируют индекс проекта и поддерживают `--json`.

Сначала проверяется точный ID, затем явный якорь. Для символа можно указать `assets/js/warehouse.js::send`, имя файла без расширения с именем символа через точку или уникальное имя. Если короткое имя неоднозначно, выберите ID из подсказки. В одном запросе допустимо от 1 до 64 адресов. Повторы удаляются с сохранением порядка. При ошибке адреса или превышении лимита содержимого команда не выводит тела фрагментов. Лимит по умолчанию составляет 65 536 байт UTF-8, его можно изменить через `--max-bytes` до 2 МиБ.

Чтобы связать правило с реализацией, найдите точный ID через `./adt symbols PATH`. Для `symbol:PATH::NAME` добавьте в поле `anchors` записи значение `PATH#symbol:NAME`. После `./adt expand knowledge:D-CLI-SOURCE-READ` команда `./adt read --knowledge D-CLI-SOURCE-READ` прочитает связанные функции из текущего индекса. Раскрытие активной локальной записи показывает подсказку, в JSON доступны адреса `implementationIds`. Обычные пути и разделы Markdown в выборку кода не входят. Если адрес устарел, весь запрос завершится ошибкой. Агент проверяет смысл связи и место вызова самостоятельно.

При завершении задачи DevTools сравнивает хеши фрагментов по явным привязкам `PATH#symbol:NAME`. В Python учитываются декораторы. В JavaScript нужны распознанные границы блока, в PHP проверяется наличие тела функции или метода внутри найденного диапазона. Неоднозначные имена, неподдерживаемые языки и нераспознанные границы переводят сравнение на весь файл (`file fallback`). Удаление файла отражается как недоступность источника.

Счётчики `sourceCoverage.symbolAnchors` и `fileFallbacks` показывают число уникальных привязок каждого типа. Правка соседней функции сама по себе не требует пересмотра записи с неизменившимся распознанным фрагментом. Сохраняются независимые основания для пересмотра, включая изменение всего файла по отдельной привязке и пересечение компонентов. Совпадение хеша не гарантирует неизменности поведения зависимостей.

Давайте самостоятельным операциям осмысленные имена и начинайте объявления с отдельной строки. Для устойчивых ссылок на блоки без имени используйте явные семантические якоря. Границы JavaScript эвристические. Индекс учитывает вложенность блоков функций и стрелочных функций, но при сложном синтаксисе возможны неточности. Если на одной строке объявлено несколько функций с распознанными границами блока, каждая читается отдельно. Номера строк у соседних функций могут совпадать. При отсутствии привязки в записи знаний найдите реализацию через `symbols` и `read`, проверьте место вызова и при наличии полномочий дополните исходную запись.

## Продолжение завершённой задачи
<!-- knowledge: {"id":"D-CLI-CONTINUE-LAST","kind":"decision","subject":"cli.continuation","status":"active","anchors":["agent_devtools/work/entry.py","agent_devtools/work/state.py","agent_devtools/work/context_recovery.py","tests/test_cli_shortcuts.py"]} -->

Агент определяет связь задач. После подготовки постановки используйте `./adt begin "Implement the reviewed specification" --continue-last`. Без новой цели сохраняется прежняя формулировка. Команда берёт только текущую завершённую задачу проекта. Активную задачу возобновляйте командой `./adt begin`. При отсутствии состояния, с `--replace` или `--handoff` продолжение отклоняется.

Новая задача получает свою идентичность, область работы, ограничения и критерии готовности с учётом явно добавленных значений. Проверьте применимость унаследованных условий. Если они устарели, начните отдельную задачу с нужными условиями. Поле `continuedFrom` содержит точную ссылку для `./adt context rehydrate REF`. В снимке доступны записанные решения и пути изменённых файлов. Проверки, согласование и приёмку выполняют для новой задачи отдельно.

При продолжении и возобновлении этой задачи `recovery.previousTask` показывает историческую цель, до двух последних решений и фрагмент заметки завершения. При отсутствии заметки используется краткий итог. Полный текст доступен через точную ссылку. Если снимок недоступен, проверьте состояние по исходникам. `--no-context` отключает выдачу сводки.

## Регистрация уже устранённой ошибки
<!-- knowledge: {"id":"D-RECOVERED-TOOL-FAILURE","kind":"constraint","subject":"workflow.failure.recovered","status":"active","anchors":["agent_devtools/work/cli.py","tests/test_cli_shortcuts.py"]} -->

Если две последние проверки представляют собой сбой и успешный повтор одной команды с той же меткой в текущей задаче, используйте `cognition tool-failure --tool TOOL --error ERROR --importance mandatory --recovered`. Инструмент выбирает только соседние записи `verify run` и проверяет их связь с задачей. Агент подтверждает, что ошибка действительно устранена. При несовпадении команд проверьте доказательства перед явным указанием ID.

Если до регистрации ошибки уже выполнен успешный повторный запуск через `verify run`, агент может связать результаты одной командой `cognition tool-failure --tool TOOL --error ERROR --importance mandatory --verification-id FAILED_ID --recovered-by latest`. Можно указать точный ID успешного запуска. Проверьте, что запуск действительно устранил причину сбоя. Инструмент проверяет порядок событий, принадлежность к активной задаче и статусы. Связь действий по смыслу подтверждает агент.

Такая запись сохраняет историю, сбрасывает счётчик соответствующей ошибки и не добавляет новый PASS. Для уже зарегистрированных ошибок используйте `verify run --fallback-for`. Действующие блокировки и лимит повторов сохраняются. Ошибки утверждений тестов учитываются как результаты проверки.

## Измерение расходов CLI
<!-- knowledge: {"id":"D-CLI-METRICS","kind":"decision","subject":"cli.metrics","status":"active","anchors":["agent_devtools/cli.py","tests/test_cli_shortcuts.py"]} -->

В локальном `.agent-work/cli-overhead.jsonl` поля `taskId` и `outputMode` позволяют группировать вызовы по задаче и запрошенному формату. Строки без идентификатора анализируйте отдельно. Для `context expand` учитывайте тип первой ссылки, число запросов до удаления дублей и список выданных редакций встроенных инструкций. Оценка токенов относится к выводу CLI. Она не измеряет потребление модели или полезность ответа.

## Локальные запускатели adt и adt.cmd
<!-- knowledge: {"id":"D-CLI-LOCAL-LAUNCHERS","kind":"decision","subject":"cli.launchers","status":"active","anchors":["agent_devtools/bootstrap.py","agent_devtools/cli.py","tests/test_local_launchers.py",".gitignore"]} -->

Bootstrap создаёт в корне проекта два локальных запускателя. В Linux и macOS используйте `./adt`, в Windows PowerShell — `.\adt.cmd`. Они переходят в каталог проекта и передают аргументы локальному `devtools/agent/agent.py`. Относительные пути в аргументах отсчитываются от корня проекта. В исходном репозитории запускатели используют корневой `agent.py`. Для POSIX требуется команда `python3`, для Windows — `python`. Изменения PATH и профиля оболочки не требуются.

```sh
./adt begin "Review invoice offsets"
./adt expand instruction:knowledge
./adt status
```

Управляемый блок `.gitignore` исключает только корневые `/adt` и `/adt.cmd`, созданные инструментом. Существующие файлы с другим содержимым, каталоги и символические ссылки сохраняются. Для них правило исключения не добавляется. При статусе `preserved` используйте полный вызов Python, пока не проверите назначение одноимённого файла.

После клонирования исходного репозитория выполните `python agent.py launchers --apply`. В проекте с установленным runtime восстановить недостающие файлы и право запуска можно через `python devtools/agent/agent.py launchers --apply`. Без `--apply` выводится план. При отсутствии самого runtime сначала запустите bootstrap.
