# openspec-task-batching Specification

## Purpose

Определяет дефолтный пакетный режим выполнения связанных пунктов OpenSpec в оркестраторе `llm-loop-epic`: критерии объединения и изоляции пунктов, протокол выборочных чекбоксов, структуру записки `epic.md` и ритм гейтов под пакеты и `gate_review_models`.

## Requirements

### Requirement: Пакетное выполнение связанных пунктов OpenSpec по умолчанию
Скилл `llm-loop-epic` SHALL по умолчанию группировать 2–4 последовательных связанных пункта OpenSpec (один раздел/модуль/цепочка зависимостей, ожидаемый diff ≤ ~40–60 КБ, узкий `--scope`) в один запуск `llm-loop run`, оставляя одиночными крупные пункты (> ~30–40 КБ), пункты с `--unlock`, несвязанные домены, пункты с риском `CLARIFY` и пункты «требует человека». На старте (§1) оркестратор SHALL предлагать нарезку на пакеты в единственном стартовом вопросе.

#### Scenario: Связанные мелкие пункты одного модуля объединяются в пакет, а --unlock идёт отдельно
- **WHEN** в `tasks.md` идут пункты 1.1 (типы), 1.2 (реализация), 1.3 (тесты) в одном модуле (суммарно ~35 КБ) и пункт 1.4, требующий `--unlock Cargo.toml`
- **THEN** оркестратор на старте предлагает `Пакет 1: 1.1–1.3` одним запуском `llm-loop run` и `1.4` отдельным запуском; запрет прямого вызова `/openspec-apply-change` сохраняется

### Requirement: Протокол выборочных чекбоксов, записки epic.md и коммитов пакета
Для локальных планов оркестратор SHALL переводить абсолютные пути `trackingFiles` в `<relpath>:<line>` и требовать менять только `- [ ] ` → `- [x] ` у готовых пунктов (заблокированный — с «нужно решение по пункту N: …»). На `PASS` до коммита SHALL сверять все отметки через `git show <tree>:<relpath>` (пропуская `git show` для внешних Stores/`*-plans`), коммитить лишь при полной отметке и вести `epic.md` под общим `<sha>`.

#### Scenario: Частичное выполнение пакета не уходит в коммит молча
- **WHEN** запуск пакета `2.1–2.3` (в `MAIN_ROOT` либо в `--worktree pkt-2`) завершился `PASS`, но в локальном файле трекинга (`git show <tree>:<relpath>`, переведённом из абсолютного `trackingFiles`) отмечены только `2.1` и `2.2`
- **THEN** оркестратор обнаруживает неотмеченный `2.3` до вызова `llm-loop commit`, разбирает `2.3` как `CLARIFY` (если в отчёте «нужно решение») или запускает единственный доделочный прогон на `2.3` с `--allow-dirty --base HEAD` и исходными `--scope`/`--unlock` (для слота — с `--worktree pkt-2 --allow-dirty --base HEAD`, не вызывая `--continue` на `PASS`, и коммитит новый запуск); для внешних Stores/`*-plans` (read-only для исполнителя) шаг `git show <tree>:<relpath>` пропускается

### Requirement: Ритм гейтов под пакеты и gate_review_models
Скилл `llm-loop-epic` (§4 и §5) и `llm-loop` SHALL привязывать промежуточные гейты (`--review-only --after`) к **3–4 пакетам** либо к **~200 КБ** diff **при ≥ 2 закоммиченных пакетах с прошлого гейта**, документировать `gate_review_models` и `LLM_LOOP_GATE_REVIEW_MODELS=""`. Стоп на 2-м `OPEN` гейта SHALL требоваться при повторе находки или ≥ 2 проваленных циклах правок (допуская 2-й цикл, если прошлые находки закрыты и осталась одна узкая новая `major`-находка).

#### Scenario: Крупный одиночный пакет не вызывает дублирующий промежуточный dual-гейт
- **WHEN** в эпике закоммичен 1 пакет размером 180 КБ (после которого ещё остаются пакеты)
- **THEN** промежуточный `--review-only --after` не запускается сразу после этого единственного пакета; гейт выполняется после накопления ≥ 2 пакетов (либо как финальный гейт ветки)

#### Scenario: Второй OPEN гейта после закрытия прежних находок допускает ещё один узкий цикл правок
- **WHEN** после 1-го `OPEN` гейта все прежние `major`-находки закрыты, а на повторном гейте осталась 1 новая узкая `major`-находка (против случая, когда повторилась прежняя находка или провалились ≥ 2 цикла правок)
- **THEN** в первом случае инструкции (§4 и §5 согласованно) разрешают выполнить ещё один целевой цикл правок без прерывания эпика, а во втором требуют остановиться и эскалировать человеку

#### Scenario: Типовой OpenSpec change из 3 пакетов проходит одним финальным гейтом
- **WHEN** эпик выполнен 3 коммитами-пакетами суммарно ~150 КБ
- **THEN** промежуточные гейты не запускаются, а в финале выполняется один `--review-only --base <старт>` с эскалацией `gate_review_models`

### Requirement: Параллельный запуск независимых пакетов через управляемые worktree
При наличии `git >= 2.40` и 2+ независимых пакетов с дизъюнктными кодовыми `--scope` (кроме общего `tasks.md` строго с переключениями `- [ ] ` → `- [x] ` без лишних строк), без `--unlock` и без общей БД/портов в точечных тестах, `llm-loop-epic` SHALL предлагать параллельные волны (по умолчанию по 2 ASCII-слота `llm-loop run --worktree <name>`) и сажать готовые пакеты поочерёдно через `llm-loop commit <RUN|name>` из `MAIN_ROOT`.

#### Scenario: Оркестратор проводит волну из двух независимых пакетов и сажает их в основную ветку
- **WHEN** пакеты `2.1–2.2` (`src/auth/**`) и `3.1–3.2` (`src/billing/**`) не зависят друг от друга и не имеют общих точек входа
- **THEN** оркестратор готовит отдельные файлы заданий в scratchpad, запускает оба пакета в фоне с ASCII-именами `--worktree` (не вызывая `EnterWorktree`), сразу коммитит или продолжает через `--continue <RUN|name>` быстрее завершившийся слот без запуска одиночного `run`/`--review-only` до финиша всей волны и сажает оба `PASS`-запуска линейными коммитами из `MAIN_ROOT`

### Requirement: Эргономика оркестратора в Antigravity, мультирепозиторных эпиках и Forgejo/GitLab
Скиллы `llm-loop-epic` и `llm-loop` SHALL предписывать `-C`/`show`/`config`, запрет `>`/`2>&1`/`$(...)`/`&&`/`;`, `BypassSandbox` (вкл. `openspec`), `WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 2700`/`1800`, `--scope 'dir/**'`, read-only внешние планы/Stores/`references`, `--continue` без `--note` при `flake_check`, `ask_question`, перечитывание `SKILL.md`, `/compact` перед аудитом и Forgejo/GitLab; `docs/task-template.md` SHALL совпадать с `IMPL_PROMPT`.

#### Scenario: Оркестратор на старте, с внешним *-plans и после flake_check не ломает автоодобрение и не падает на write_file
- **WHEN** оркестратор читает `skills/llm-loop-epic/SKILL.md` и `skills/llm-loop/SKILL.md` при работе с OpenSpec Store, внешними `references` или `../plant-plans/.../tasks.md` либо после остановки `OPEN` с `short_circuit = "flake_check"` (`rounds = 0`)
- **THEN** инструкции предписывают `llm-loop -C <repo> config` и команды `openspec` с `BypassSandbox: true`, одиночные команды без `cd &&`/`> log 2>&1`/`$(...)`, кавычки `--scope '...'`, `NotificationTimeoutSeconds: 2700`, передачу внешних планов/Stores/`references` строго через `--read-path`/`extra_read_paths` (без включения `trackingFiles` в `--scope`, без правки чекбоксов исполнителем и без `git show <tree>:<relpath>`), `--continue` без `--note` при `flake_check` и Forgejo/GitLab по `origin` в §5.2

### Requirement: Обнаружение OpenSpec-проекта, Stores, статуса и прав запуска
`llm-loop-epic` SHALL предписывать Project Check (`openspec list --json`: разбор `status[]`/`recovery` при любом `root`, без `openspec init`), Store Selection (sticky `--store <id>` лишь для root-scoped команд, не `store list`) и `openspec status --json` (`planningHome`, `changeRoot`, `actionContext`, `skipped`). Права в скиллах и `docs/configuration.md` SHALL задавать `Bash(openspec:*)`/`command(openspec)`/`permission.bash` + `BypassSandbox: true`.

#### Scenario: Выбор change во внешнем OpenSpec Store и sticky-проброс --store
- **WHEN** целевой change находится в зарегистрированном OpenSpec Store либо локальный `openspec list --json` возвращает `root: null` (сломанная декларация store, сломанный глобальный `defaultStore` или неинициализированный репо) или ненулевой код возврата с ошибкой в `status[]` при ненулевом `root`
- **THEN** оркестратор разбирает `status[]` (`recovery`/`code`/`message`/`fix`) без автовызова `openspec init`, использует уже разрешённый `root.store_id` (при `root.source` `"declared"`/`"global_default"`) или выбирает store через `openspec store list --json` (без `--store`), фиксирует sticky `--store <id>` только для root-scoped команд, читает `planningHome`/`changeRoot`/`actionContext` (не трактуя `[<storeRoot>]` в `allowedEditRoots` standalone-стора как запрет правок `<repo>` и подтверждая целевой `<repo>` в §1) и `artifacts[].status` из `openspec status`, запускает `openspec` с `BypassSandbox: true` в Antigravity и подключает каталог store через `--read-path`/`extra_read_paths`

### Requirement: Разбор openspec instructions apply 2.5+, lifecycle и архивация
`llm-loop-epic` SHALL разбирать `instructions apply --json` (`2.5+`): `state` (`blocked`/`all_done`/`ready`), `warnings`, `contextFiles` (`Record<id, string[]>`), `trackingFiles`, `references[]`, `context`, `operationGuidance`, `lifecycleError` и one-shot `lifecycle` (`before`/`completed`/`handling` только с 1-го вызова; на повторах игнорировать `lifecycle`/`lifecycleError`). `docs/task-template.md` SHALL включать `context`, §5 — `/openspec-archive-change`.

#### Scenario: Обработка blocked, стартового all_done, contextFiles, trackingFiles, references, lifecycle и архивации
- **WHEN** `openspec instructions apply --json` возвращает `state == "blocked"` или `lifecycleError` (`message`/`issues`/`fix`), либо стартовый `state == "all_done"`, либо `state == "ready"` с `contextFiles` как массивами путей, `trackingFiles`, `references[]`, `context`, `operationGuidance` и `lifecycle: {before, completed, handling}`
- **THEN** при `"blocked"` или `lifecycleError` оркестратор останавливается без запуска lifecycle-действий и сообщает пользователю (`missingArtifacts`/`message`/`issues`/`fix`); при стартовом `"all_done"` пропускает `lifecycle.before`, читает `contextFiles` и выполняет `lifecycle.completed` по `lifecycle.handling` (`suggest` — предложить и ждать, `auto` — выполнить без запроса в пределах прав); при `"ready"` раскрывает `contextFiles`, опирается на `trackingFiles` и `references[]` (`entry.root` в `--read-path`/`extra_read_paths`, предупреждения `status`), переносит краткий `context` в задание (при конфликтах побеждают контролирующие значения; advisory-пункты `operationGuidance` про `./scripts/check.sh` не копируются в задания `llm-loop run`), выполняет `lifecycle.before` один раз до первого пакета, после каждого `PASS`-коммита сам обновляет чекбоксы в writable store из `allowedEditRoots` (для read-only внешнего плана/store — сообщает пользователю в §5 без запуска `lifecycle.completed`), подтверждает `state == "all_done"` финальным `instructions apply` (игнорируя оба `lifecycle` и `lifecycleError` на повторах), выполняет `lifecycle.completed` один раз на `all_done`, а в §5 рекомендует `/openspec-archive-change`

### Requirement: Конфигурация OpenSpec 2.5+, .gitignore и чистота openspec validate --all --strict
Репозиторий SHALL содержать в `openspec/config.yaml` секции `rules.specs` (лимит ≤ 500 символов на требование) и `operations.apply.guidance`, в `.gitignore` — `.opencode/skills/openspec*`, архивировать завершённый `multi-host-agents` без синка устаревших дельт (`--skip-specs`, сохраняя актуальный `dual-review`) и проходить `openspec validate --all --strict` с нулём ошибок и предупреждений.

#### Scenario: Полная валидация OpenSpec репозитория проходит без ошибок и предупреждений
- **WHEN** в репозитории применены обновления `openspec/config.yaml`, `.gitignore`, спецификаций и выполнена архивация `multi-host-agents` без перезаписи `dual-review`
- **THEN** команда `openspec validate --all --strict` завершается с кодом 0 без ошибок и предупреждений, а `openspec/specs/dual-review/spec.md` сохраняет актуальные требования `gate_review_models` и `LLM_LOOP_REVIEW_MODELS`
