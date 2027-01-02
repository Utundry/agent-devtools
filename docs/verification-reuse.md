# Read-only development tasks
<!-- knowledge: {"id":"D-CHECK-NO-CHANGE","kind":"constraint","subject":"verification.no-change","status":"active","anchors":["agent_devtools/work/state.py","agent_devtools/work/completion.py","agent.py","tests/test_cli_shortcuts.py"]} -->

For consultation or inspection only, add --no-change to work complete with the usual review flags. Development completion still checks alignment, blockers, semantic closeout and knowledge. No suite runs and no test PASS is recorded. Do not use this flag for a requested test, certification, deployment or any task requiring execution evidence.

The explicit read-only route compares boundary fingerprints and requires no recorded task changes. In Git this includes branch and HEAD, staged identity, dirty file bytes, modes and nonignored untracked files. Existing local changes may stay intact. Without Git, regular files outside root .agent-work and .agent-cache are compared. Source implementation is agent_devtools/work/read_only.py. Unsupported entries, unavailable baselines, or over 50,000 sampled files or 256 MiB disable this shortcut. Git-ignored inputs and external systems are outside this comparison. Missing baselines, a failed latest check, unsuccessful current verification or explicit verification options prevent this route. Retry ordinary work complete for verification.

В рабочей копии без Git запуск через `agent.py` отключает запись байткода Python в процессе CLI. Иначе отложенный импорт модуля после `begin` может создать файлы `__pycache__` и помешать завершению с `--no-change`. Проверка снимка остаётся прежней и учитывает реальные изменения файлов.

## Cross-task report reuse
<!-- knowledge: {"id":"D-CHECK-CROSS-TASK","kind":"constraint","subject":"verification.cross-task","status":"active","anchors":["agent_devtools/check/config.py","agent_devtools/check/runner.py","agent_devtools/check/freshness.py"]} -->

Default reuseAcrossTasksSeconds is zero. For deterministic local suites with complete input declarations, set cache to false and reuseAcrossTasksSeconds to a positive integer in each applicable check.commands entry. This avoids an independent stage cache hit after expiry. Chunked suites are unsupported. Leave external, stateful and time-sensitive checks disabled for reuse and disable their stage cache.

Ordinary development completion considers only the latest native affected report from the default configuration. Each reused suite must opt in, have a physical PASS with stable nonempty inputs and remain within its own lifetime measured from suite start. Reuse never extends the lifetime. The full report must pass integrity, engine, configuration, coverage, execution environment, declared input and output checks. A clean or unknown change set needs full suite coverage. If the entire report is ineligible, the affected runner checks each suite independently. A mixed report records crossTaskReuse pointing to the original physical report. Changed or expired suites run normally. Matching keys with reuse disabled produce an advisory hint, never a policy change. Explicit --no-cache and --resume bypass this shortcut. Existing same-task and stage cache rules remain independent.

Use work report --json to inspect completionVerification. Its action, reason, source and executedSuites distinguish actual suite runs during closeout from a previous report or cache hit.


## External build evidence
<!-- knowledge: {"id":"D-CHECK-EXTERNAL-REPORT","kind":"constraint","subject":"verification.external","status":"active","anchors":["agent_devtools/work/verification.py","agent_devtools/work/cli.py"]} -->

Record observed builder output with verify record --external-tool and --artifact. Work report shows task-local external attestations after later checks and compares artifact bytes with the recorded digest. Matching artifacts alone cannot establish suite coverage, execution environment or deployment success. External attestations never substitute for native checks.

## Whole reports and repeated suite diagnostics
<!-- knowledge: {"id":"D-CHECK-EXPLAIN","kind":"decision","subject":"verification.reuse.diagnostics","status":"active","anchors":["agent_devtools/check/cache.py","agent_devtools/check/freshness.py","agent_devtools/check/runner.py","tests/test_routine_completion.py"]} -->

An intact current same-task report covering the required checks can close development work even when individual suites disable reuseWithinTask. That option governs individual physical results when the complete report cannot be accepted. Stage cache and cross-task eligibility retain independent gates.

The optional versioned reuseFingerprint contains only grouped digests. taskReuseDiagnostic compares these with an integrity-checked prior report and uses the existing binding for engine and configuration. An old key without groups leaves the component unknown. Diagnostic comparison never grants reuse. work report --json exposes suiteDiagnostics in completionVerification when checks ran at closeout. A repeated key alone cannot establish input completeness or deterministic execution.

## Вид доказательства, исполнение и приёмка
<!-- knowledge: {"id":"D-CHECK-EVIDENCE-TYPES","kind":"decision","subject":"verification.evidence.types","status":"active","anchors":["agent_devtools/check/config.py","agent_devtools/work/verification.py","agent_devtools/work/cli.py","tests/test_contextual_cues.py","tests/test_routine_completion.py"]} -->

Вид доказательства задаётся списком `evidenceTypes` в команде проверки или повторяемым параметром `--evidence-type` у `verify run` и `verify record`. Для браузерной проверки с программной отправкой события уместны `browser` и `dom-event`. Метка `pointer` требует отдельного основания. Агент сверяет способ взаимодействия с кодом и наблюдениями. Имя теста и успешный статус сами по себе не подтверждают покрытие сценария.

В `work report` поле `verification.latest` относится только к текущей задаче. При живом процессе проверки рабочего каталога выводится `RUNNING`, в JSON — `running: true` и `latest: null`. Если видна отметка запуска, но недоступен процесс, выводится `UNKNOWN` и `running: null`. Причиной может быть изоляция процессов или устаревшая отметка. При отсутствии записей задачи результат остаётся пустым. Повторное использование при завершении отражено отдельно в `completionVerification`.

В `work report --json` раздел `evidenceReview` показывает до 32 последних записей задачи. Поле `source` различает декларацию команды, свидетельство агента и отсутствие классификации. Поле `execution` отражает запуск или происхождение повторно использованного результата. Для пустого набора файлов предусмотрено `empty`, для полностью и частично возобновлённых этапов — `resumed` и `mixed`. История не заменяет проверку актуальности. Приёмка фиксируется отдельно в `completionReview`, метки не меняют условия завершения.

## Вложенные проверки в одном запуске
<!-- knowledge: {"id":"D-CHECK-NESTED","kind":"constraint","subject":"verification.nested","status":"active","anchors":["agent_devtools/check/config.py","agent_devtools/check/nested.py","agent_devtools/check/runner.py","agent_devtools/check/freshness.py","tests/test_routine_completion.py"]} -->

В доверенном проекте агент может связать две детерминированные команды через `check.commands.PARENT.nestedSuites`. Сначала сверьте реальный вызов, целевой каталог, тесты, зависимости, конфигурацию и версию приложения. Включите все влияющие файлы в `inputs`. Проверки внешнего состояния, установки и приёмки оставляйте независимыми.

В профиле `affected` обе команды должны попасть в план, причём родитель должен выполняться первым. Инструмент не переставляет команды. Поддерживается один уровень вложенности и один родитель на дочернюю команду. У обеих команд нужны непустые `inputs`, `cache: false`, отключённое повторное использование между запусками отдельных команд, отсутствие `fileSet` и `chunks`. Для дочерней команды обязательны `tool`, адаптер `exit-code` и полное окружение без `cacheEnv`. Объявленные выходные файлы и тайм-аут бездействия дочерней команды не поддерживаются.

Пример фрагмента `check.commands`:

```json
{
  "preflight": {
    "argv": ["{python}", "scripts/preflight.py"],
    "inputs": ["scripts/preflight.py", "scripts/check-php.py", "*.php", "app/**/*.php"],
    "cache": false,
    "nestedSuites": ["php-lint"]
  },
  "php-lint": {
    "argv": ["python3", "scripts/check-php.py"],
    "inputs": ["scripts/check-php.py", "*.php", "app/**/*.php"],
    "tool": "php",
    "cache": false
  }
}
```

В родительском скрипте оберните существующий вызов. Сохраните прямой запуск при отсутствии переменной окружения и передавайте код ошибки родителю.

```python
import os
import subprocess
import sys

argv = ["python3", "scripts/check-php.py"]
helper = os.environ.get("ADT_NESTED_RUNNER")
if helper:
    argv = [sys.executable, helper, "php-lint", *argv]
subprocess.run(argv, check=True)
```

Помощник сам выполняет команду, убирает из её окружения обе служебные переменные и сохраняет во временном каталоге идентификатор вызова, отпечатки входов и параметров, код выхода и длительность. Родитель и его код входят в доверенную границу. Это не защита от злонамеренного проекта. Данные произвольного вывода, внешний отчёт и сам по себе PASS родителя не дают права на пропуск.

Для зачёта нужен ровно один успешный вызов в рамках этого запуска, успешный родитель, совпадение аргументов, рабочего каталога, переменных окружения, ключа команды и непустых входов до и после выполнения. Время вызова должно укладываться в лимит дочерней команды. В отчёте родителя хранится `nestedEvidence`, в строке дочерней команды — `nestedReuse` или причина отдельного запуска `nestedFallback`. Длительность вложенного вызова уже входит во время родителя. В `completionVerification.nestedSuiteSources` указаны источники, в `executedSuites` отдельно выполненные команды.

При отсутствии подтверждения дочерняя проверка выполняется штатно. Ошибка родителя прерывает план. Флаги `--no-cache` и `--resume` отключают этот механизм, как и другие профили проверки. Новый отчёт проверяется целиком по обычным правилам актуальности. Самостоятельной записи в кэше дочернего результата нет.

## Диагностика изменений конфигурации и затрат CLI
<!-- knowledge: {"id":"D-CHECK-CONFIG-IMPACT","kind":"decision","subject":"check configuration impact baseline agent-tools.json task origin CLI cost","status":"active","anchors":["agent_devtools/check/config_impact.py#symbol:explain","agent_devtools/check/config_impact.py#symbol:scoped_plan","agent_devtools/work/state.py#symbol:start_task","agent_devtools/work/retrieval_review.py#symbol:activity","agent_devtools/core/maiden_insights.py#symbol:source_review","tests/test_routine_completion.py"]} -->

При глобальном влиянии `agent-tools.json` в обычном сравнении с HEAD команда `check plan` показывает изменённые разделы без значений и сравнивает содержимое файла с началом задачи. В JSON диагностика доступна в `configurationImpact`. Значение `unchanged-since-begin` означает совпадение текущего содержимого с исходным снимком. При отсутствии снимка выводится `unknown`. Сравнение не устанавливает автора и не даёт права отменить проверки. Действующая политика проекта сохраняет приоритет.

Чтобы проверять унаследованные изменения связей отдельно, задайте в корне политики проверок `"relatedProjectsImpact": ["docs"]`, заменив `docs` реальным признаком проверок связей. По умолчанию сохраняется полный прогон. Правило применяется только в `affected` при сравнении с HEAD, если весь файл `agent-tools.json` совпадает со снимком активной задачи, изменён только раздел `relatedProjects`, структура связей корректна и исходная классификация файла ровно `global`. Требуется хотя бы одна проверка по указанным признакам. Явный список путей пользователя, другой конфиг, смешанные изменения или неоднозначный JSON исключают сужение. Остальные файлы и обязательные проверки учитываются как прежде.

Если связи используются исключительно для навигации и не влияют на приложение, после проверки зависимостей согласуйте с пользователем `"relatedProjectsImpact": "navigation-only"` в политике проверок. В режиме `affected` при сравнении с HEAD унаследованная правка только `relatedProjects` тогда не расширяет набор проверок остальных файлов. Проверки остальных изменений, обязательные проверки и защитные правила сохраняются. Если выбор оказался бы пустым, остаётся полный прогон. Неизвестная исходная конфигурация, изменение связей во время задачи или правка других разделов сохраняют глобальную классификацию. Без явного правила ADT только предлагает пересмотреть настройку.

В `work report` видны три команды с наибольшим объёмом вывода до завершения задачи. В JSON доступна разбивка `retrievalReview.cliBeforeCompletion.byCommand`. Оценка по числу символов включает оба потока CLI. Это приближённая величина, расход токенов конкретной модели не измеряется.

При завершении задачи одинаковые результаты успешных проверок группируются с сохранением имён. Для повторного предложения той же редакции условной инструкции достаточно ссылки. Полная инструкция доступна через `context expand`. Локальная подсказка `Source review` выделяет неизменённые знания с изменившимся символом либо недоступной привязкой. Совпадения только на уровне файла недостаточно для вывода об изменении функции. Код в модель не отправляется.

## Делегирование проверок и выпуска
<!-- knowledge: {"id":"D-DELEGATE-CHECK","kind":"decision","subject":"delegate check background lazy orchestrator notifications stale evidence failure triage release","status":"active","anchors":["agent_devtools/delegate.py#symbol:_run","agent_devtools/delegate.py#symbol:_result","agent_devtools/core/delegate_triage.py#symbol:triage","agent_devtools/core/delegate_release.py#symbol:release","tests/test_delegate.py","tests/test_routine_completion.py"]} -->

После `begin` в профиле разработки запустите `adt delegate check --background` и продолжайте работу. Без флага команда дождётся итога. Для просмотра используйте `adt delegate status [ID]` или `--json` с этой командой. Код 0 у `queued` и `running` означает, что поручение принято или выполняется. Доказательством успеха служит проверенный `pass`. При изменении входных данных результат получает `stale`, а при замене актуальным отчётом другой проверки — `superseded`. Границы проверки определяют объявленные входы, выходы и политика проекта. Завершайте задачу обычным `work complete`, который самостоятельно проверяет возможность повторного использования.

На проект выделено одно место для активной проверки. Параллельное поручение и завершение до получения результата блокируются. Временный процесс завершает работу после проверки. Реестр поручений в `.agent-work/delegate` можно восстановить только новым запуском. Если процесс не начал исполнение за 30 секунд или оборвался, следующий запрос обнаружит `interrupted`. Проверьте состояние штатного запуска перед повтором. Полные доказательства остаются в штатных отчётах проверок.

Во время работы `delegate status` показывает возраст сигнала активности. Исполнитель обновляет его каждые 5 секунд. Задержка от 15 секунд служит предупреждением. При занятой блокировке повторно запускать проверку нельзя. На POSIX блокировка `run.lock` сохраняет активный запуск и при невидимом из песочницы PID. После выхода процесса блокировки освобождает ОС.

Поле `timeouts` в `delegate status --json` подтверждает регистрацию таймаута в локальном реестре. Дублировать его через `cognition tool-failure` не требуется. После двух одинаковых таймаутов остановитесь и выясните причину. Поле `recovered` отмечает успешный повтор этапа при совпадении задачи, имени этапа и ключа входов. Требуются новый запуск, нулевой код выхода и общий PASS. Кеш, заключение модели и прежние результаты не снимают блокировки. Автоматических повторов нет.

Фоновое уведомление о сбое содержит короткую команду просмотра. `adt delegate status ID --json` возвращает полный список этапов со сбоями и путь к отчёту. Для уведомлений только об исключениях используйте `--notify escalate`. Команда `adt delegate stats [--json]` читает локальные счётчики завершённых поручений за время хранения реестра без обращения к сети. Исторический PASS не подтверждает текущую задачу. Старые записи без разметки таймаутов учитываются только в доступных категориях.

В `agent-tools.json` можно добавить раздел:

```json
{
  "delegate": {
    "notify": "summary",
    "triage": false,
    "scenarios": {
      "quick": {"operation": "check", "background": true, "notify": "escalate"}
    }
  }
}
```

Команда `adt delegate run quick` применит именованный сценарий. Разрешена только операция `check` с профилем `affected`. Команды и пороги берутся из штатной политики. Для отдельной проверки укажите `--notify summary`, `escalate` или `silent`. В режиме `summary` следующий обычный текстовый вызов `begin`, `context`, `work` (кроме отчёта), `cue`, `verify` или `cognition` получает одну строку в stderr. `escalate` скрывает успешные результаты, `silent` отключает уведомления. Явное чтение завершённого поручения через `delegate status` также отмечает его доставленным. Обычные JSON-ответы, MCP и `report` не потребляют уведомления.

### Вспомогательная модель

По умолчанию передача отключена. Для анализа первой неуспешной проверки требуются `delegate.triage: true` и отдельное разрешение пользователя на диагностические выдержки. Разрешения MAIDEN и поиска не подходят. После согласования создайте в пользовательском каталоге ADT файл `extensions/delegate-triage.v1.json`. Пример для локального сервера с интерфейсом OpenAI:

```json
{"version":1,"projects":{"/absolute/project":{"zone":"local","url":"http://127.0.0.1:1234/v1","models":{"generate":"model-id"}}}}
```

Для LAN требуется HTTPS с `apiKeyEnv` или `apiKeyFile`. Явный список зон проекта сохраняет приоритет. Модель получает до трёх диагностических сообщений по 200 символов. Фильтр исключает некоторые признаки секретов, но не гарантирует обезличивания. Не включайте передачу для чувствительных сообщений. Принимаются только категория из закрытого списка и номер переданного сообщения. Гипотезу проверяет основной агент по `checks[имя].diagnostics` в отчёте, нумерация с единицы. Модель не исполняет команды и не меняет статус проверки.

Обработчик запрашивает строгий JSON Schema с полями `category` и `evidence`. Допустимы только номера фактически переданных строк. Ответ повторно проверяется локально. При ошибке сервера, неподдерживаемой схеме или некорректном ответе гипотеза недоступна. Автоматической повторной передачи без схемы нет.

### Выпуск исходного проекта ADT

`adt delegate release X.Y.Z` выводит план для ветки main репозитория Utundry/agent-devtools. Проверьте источник, версию и разрешение пользователя. После отдельного согласия на публикацию добавьте `--publish --approved-head SHA` с полным хешем согласованного коммита. Публикуются зафиксированные изменения. Команда выполняется синхронно через `scripts/update_release.py` и сверяет удалённые ветку и тег с результатом сборщика и файлом VERSION. При `unconfirmed` сначала изучите `builder.log`, результат и удалённые ссылки. Автоматического повтора и глобальной установки нет.

### Проверка затронутых знаний
<!-- knowledge: {"id":"D-DELEGATE-REVIEW","kind":"decision","subject":"delegate review MAIDEN task priority affected knowledge symbol conflict","status":"active","anchors":["agent_devtools/core/delegate_review.py#symbol:attach","agent_devtools/core/delegate_review.py#symbol:prioritize","agent_devtools/maiden.py#symbol:step","tests/test_maiden.py"]} -->

После изменения кода выполните `adt delegate review`. Сводка показывает до четырёх записей и до трёх актуальных рекомендаций MAIDEN. `--json` раскрывает кандидатов в пределах исходного лимита наблюдения. Поле `omitted` показывает, сколько записей не попало в выдачу. Команда возвращает код 1 при отсутствии наблюдений и код 0 при выполненном сравнении, включая пустую выборку. Это диагностика, решение об актуальности принимает основной агент.

Сначала проверьте возможные противоречия через `maiden read ID` и полные тексты записей. Далее идут недоступные ссылки, изменения символов или разделов, файлов и связанных компонентов. При равном основании первыми идут записи без изменений. Изменение файла само по себе не доказывает изменения функции. При завершении задачи `work complete` возвращает краткий список в `delegateReview` и сохраняет исходные основания в `knowledgeMaintenance`.

Включённый MAIDEN отдаёт приоритет уже отобранным парам по локальным привязкам текущей задачи. Для этого обработчик не запускает Git, поэтому изменения, видимые только через Git, могут учитываться лишь в итоговой сводке. Состав пар, выдержки и разрешения остаются прежними. Обработчик сравнивает знания между собой. Содержимое исходных файлов и журналов в запрос не добавляется. Команда не ждёт модели и работает без неё. Следующий вызов может показать новые результаты.

### Сравнение моделей на синтетических ошибках
<!-- knowledge: {"id":"D-DELEGATE-BENCHMARK","kind":"decision","subject":"delegate benchmark synthetic generation permissions JSON Schema exact evidence scoring","status":"active","anchors":["agent_devtools/core/delegate_benchmark.py#symbol:benchmark","agent_devtools/core/delegate_triage.py#symbol:classify","tests/test_delegate.py"]} -->

`adt delegate benchmark --provider bench` выполняет 24 запроса набора `delegate-v1` с JSON Schema. Для сравнения повторите с `--native` на той же модели и оборудовании. Один запуск соответствует одному режиму. Вариант `--json` возвращает оценки и проверенные ответы по каждому примеру. При отказе провайдера эксперимент прерывается. Нулевой код завершения означает завершённое измерение, а не пригодность модели.

Требуются зона сервера и `synthetic` в списках `inference.allowZones` и `inference.allowData` проекта и разрешение в пользовательском `inference.json`. Для уже описанного поставщика `bench` с моделью `models.generate` пример элемента `grants` — `{"root":"/absolute/project","provider":"bench","operation":"generate","data":"synthetic"}`. Разрешение на диагностику реальных журналов отдельно. Включать `delegate.triage` для эксперимента не требуется.

Счётчик `valid` показывает ответы допустимой структуры, `category` — правильную категорию, `exact` — совпадение категории и номера доказательства. Медиана учитывает также отклонённые ответы. Сравнивайте долю точных ответов по полному набору. Эталонные ответы хранятся локально. Набор не содержит журналов проектов и не доказывает точность на реальных данных.

### Завершение с уже запущенной делегированной проверкой
<!-- knowledge: {"id":"D-DELEGATE-COMPLETION-WAIT","kind":"requirement","subject":"delegate completion bounded waiting current task freshness receipt timeout no automatic retry","status":"active"} -->

Обычный complete ожидает текущую фоновую проверку до 60 секунд, затем применяет прежние правила валидации доказательств. Промежуточный delegate status для этого не обязателен. Ожидание не запускает новую работу и не делает queued или running доказательством PASS.

Сбой проверки возвращается с имеющейся причиной без автоматического повторного запуска. Таймаут ожидания оставляет worker и задачу открытыми. Смена задачи, замена задания или недоступность результата не принимаются за успех. Политика актуальности и охвата остаётся обязательной после ожидания. Finish и complete --no-change сохраняют прежний запрет завершения при активной делегированной проверке.

После успешного завершения повторное уведомление о той же актуальной PASS-проверке поглощается. Уведомления о FAIL, stale и других существенных исходах сохраняются. Это не отключает проверку актуальности результата.
