# run-telemetry Specification

## Purpose

Обеспечивает полную наблюдаемость запусков конвейера: фиксацию фактической модели и транспорта ревьюера, ранних остановок и метрик покрытия в `result.json` и `ledger.jsonl`, корректный `summary.md` для гейтов и обычных запусков, расширенную сводку `llm-loop stats` и сокращение холостых вызовов MCP в ревью и валидации.

## Requirements

### Requirement: Запись ревьюера и расширенных метрик в result.json, ledger.jsonl и summary.md
`finish()` SHALL писать в `result.json` и `ledger.jsonl` фактические `reviewer`, `review_transport` (`None` до ревью; для 1-модельного `gate_review_models` — её транспорт), компактный `read_coverage` и `recover_count` (потокобезопасно в `dual`), а в `ledger.jsonl` — также `short_circuit`, `raw_diff_bytes`, `collapsed_files`. В `summary.md` SHALL выводиться `ревьюер: <reviewer>` (без `opencode сессия: -` при `impl_transport is None`). Мгновенный pre-flight `SAFETY` не искажает медианы `stats`.

#### Scenario: Гейт на agy и 1-модельный gate_review_models поверх dual записывают фактический транспорт
- **WHEN** завершается `--review-only` гейт при `review_transport = "dual"` и `gate_review_models = ["claude:claude-opus-5-5-high"]`
- **THEN** в `result.json` и `ledger.jsonl` записаны `reviewer = "claude:claude-opus-5-5-high"` и `review_transport = "claude"` (не `"dual"`), а `summary.md` содержит `ревьюер: claude:claude-opus-5-5-high` и не содержит `opencode сессия: -`

#### Scenario: Обычный запуск с исполнителем печатает и сессию, и ревьюера
- **WHEN** обычный запуск с `impl_transport = "agy"` прошёл `review-1` на `agy:gemini-helium-xhigh`
- **THEN** `summary.md` содержит строку `agy сессия: ...` и строку `ревьюер: agy:gemini-helium-xhigh`

#### Scenario: Счётчик recover_count записывается в result.json и ledger.jsonl
- **WHEN** запуск прошёл `worktree_setup` и 1 восстановительный догон `recover` (в `exec_agy` или `review_agy` / стороне `dual`)
- **THEN** в `result.json` и `ledger.jsonl` зафиксированы `timings.worktree_setup` и `recover_count = 1`

#### Scenario: Мгновенный pre-flight отказ на грязном дереве сохраняет result.json и не искажает медианы stats
- **WHEN** запуск завершился мгновенным `SAFETY` на грязном дереве (`set(timings) == {"total"}` и `timings["total"] <= 2.0`)
- **THEN** `result.json` по-прежнему записывается, а `llm-loop stats` исключает такую строку из медиан длительности `timed_rows`

#### Scenario: Остановка до ревью оставляет reviewer и review_transport равными null
- **WHEN** запуск завершился `OPEN`/`INFRA`/`SAFETY` на шаге `impl` или `checks-0` до вызова `review-1`
- **THEN** в `result.json` и `ledger.jsonl` поля `reviewer`, `review_transport` и `read_coverage` равны `null`

### Requirement: Сводка по моделям ревью, ранним остановкам и read_coverage в llm-loop stats
`spent` и `stats` SHALL сохранять префикс `spent` и строки `opencode`/`токены output`, дополнительно выводя разбивку токенов (`input`, `output` с `thinking` без сложения для `agy`, `cache_read`) по ролям и задачам/гейтам (`review_only`) с фактическими транспортами. `stats` SHALL выводить сводки по моделям ревью (без `null`), `worktree`/`worktree_setup`/`checks_commit` (из `result.json` слота без мутации `ledger.jsonl`), `recover_count`, `short_circuit` и `read_coverage`.

#### Scenario: llm-loop stats обрабатывает смешанный ledger и отфильтровывает доревьюшные остановки
- **WHEN** `ledger.jsonl` содержит старые записи без новых полей, доревьюшный останов (`reviewer = null`) и новые подписочные записи `agy` (задачи и `review_only = true` гейты) с `reviewer`, `short_circuit`, `read_coverage`, `worktree`, `timings.worktree_setup`, `recover_count` и `timings.checks_commit` в `result.json` слота
- **THEN** `llm-loop stats` и `llm-loop spent` завершаются с кодом 0, сохраняют обратно совместимые строки `spent`/`токены output`, выводят полную разбивку токенов (`input`/`output`/`thinking`/`cache_read`) по ролям и задачам/гейтам, секции по моделям ревью (без `null`), `worktree`/`worktree_setup`/`checks_commit`, `recover_count`, ранним остановкам и покрытию чтения

### Requirement: Явное указание об отключённых MCP и сети в REVIEW_PROMPT и VALIDATE_PROMPT
`REVIEW_PROMPT` и `VALIDATE_PROMPT` SHALL явно сообщать ревьюеру и валидатору, что MCP-инструменты и сеть в read-only профиле отключены и не следует вызывать `context7`, `deepwiki` или веб-инструменты.

#### Scenario: Промпты ревью и валидации предупреждают об отключённых MCP
- **WHEN** конвейер формирует `REVIEW_PROMPT` или `VALIDATE_PROMPT`
- **THEN** оба промпта содержат явное правило не вызывать отключённые MCP (`context7`/`deepwiki`) и сеть

### Requirement: Агрегация поджурналов worktree и метрики ожидания проверок checks_wait
Команды `llm-loop stats` и `llm-loop spent` SHALL агрегировать записи из `RUNS/ledger.jsonl` и всех не-симлинковых `RUNS/wt/*/ledger.jsonl` текущего репозитория (с сортировкой по `ts`), а `llm-loop leftovers` — из `RUNS/*/result.json` и `RUNS/wt/*/*/result.json` без перехода по симлинкам. По записям, содержащим ключ `checks_wait` в `timings`, команда `llm-loop stats` SHALL выводить сводку времени ожидания очереди проверок, не записывая `checks_wait` при захвате свободного замка.

#### Scenario: Расходы, статистика ожидания проверок и отложенные находки видны для worktree-запусков
- **WHEN** два параллельных запуска выполнились в `RUNS/wt/pkt-1/` (с неблокированным захватом замка проверок) и `RUNS/wt/pkt-2/` (с ожиданием замка `timings.checks_wait` и непустым `leftover_findings`)
- **THEN** `llm-loop spent`, `llm-loop stats` и `llm-loop leftovers` учитывают оба запуска до и после `llm-loop commit` (игнорируя возможные симлинки в `RUNS/wt`), а `llm-loop stats` отображает строку ожидания очереди проверок по записям с ключом `checks_wait`

### Requirement: Фильтрация и очистка вывода llm-loop leftovers
Команда `llm-loop leftovers` SHALL поддерживать `--summary` (компактная сводка + итог; при 0 — `оставшихся находок нет`), `--committed-only` и `--no-gates` (фильтруя и явные `runs`, с `getattr`), объединять `leftover_findings` и `accepted_open.open_findings` без затенения и передавать в `finding_text()` только ID вида `[A-Z]{1,3}\d+`, печатая остальные служебные маркеры (`"вне --scope: ..."`, `"нет правок в раунде N"`, `"см. review-1.md"`, `"проверки красные"`) напрямую как заметки статуса.

#### Scenario: Сводка leftovers без служебных промахов и фильтрация гейтов
- **WHEN** в журнале есть `PASS`-гейт с 5 `leftover_findings` и принятый `--accept-open` коммит с `leftover_findings = ["F3", "NF1"]` и `accepted_open.open_findings = ["вне --scope: Cargo.lock", "нет правок в раунде 1"]`, и вызывается `llm-loop leftovers --committed-only --no-gates` и `llm-loop leftovers --summary`
- **THEN** первый вызов исключает гейт, выводит тексты `F3`/`NF1` и обе служебные заметки без `(текста в ревью не нашлось)`, а `--summary` выводит по 1 строке на запуск со счётчиками/ID и строку итога (либо `оставшихся находок нет` при пустом результате)
