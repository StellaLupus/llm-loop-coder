# run-telemetry Specification

## Purpose

Обеспечивает полную наблюдаемость запусков конвейера: фиксацию фактической модели и транспорта ревьюера, ранних остановок и метрик покрытия в `result.json` и `ledger.jsonl`, корректный `summary.md` для гейтов и обычных запусков, расширенную сводку `llm-loop stats` и сокращение холостых вызовов MCP в ревью и валидации.

## Requirements

### Requirement: Запись ревьюера и расширенных метрик в result.json, ledger.jsonl и summary.md
`finish()` SHALL писать в `result.json` фактические `reviewer`, `review_transport` (`None` до ревью; для 1-модельного `gate_review_models` — её транспорт) и компактный `read_coverage` (`ratio`/`context_reads`/`git_diff_calls` из `verdicts[0]` | `None`), а в `ledger.jsonl` — их плюс `short_circuit`, `raw_diff_bytes`, `collapsed_files`. В `summary.md` вместо `opencode сессия: -` при `impl_transport is None` (и дополнительно при выполненном ревью) SHALL выводиться `ревьюер: <reviewer>`.

#### Scenario: Гейт на agy и 1-модельный gate_review_models поверх dual записывают фактический транспорт
- **WHEN** завершается `--review-only` гейт при `review_transport = "dual"` и `gate_review_models = ["claude:claude-opus-5-5-high"]`
- **THEN** в `result.json` и `ledger.jsonl` записаны `reviewer = "claude:claude-opus-5-5-high"` и `review_transport = "claude"` (не `"dual"`), а `summary.md` содержит `ревьюер: claude:claude-opus-5-5-high` и не содержит `opencode сессия: -`

#### Scenario: Обычный запуск с исполнителем печатает и сессию, и ревьюера
- **WHEN** обычный запуск с `impl_transport = "agy"` прошёл `review-1` на `agy:gemini-helium-xhigh`
- **THEN** `summary.md` содержит строку `agy сессия: ...` и строку `ревьюер: agy:gemini-helium-xhigh`

#### Scenario: Остановка до ревью оставляет reviewer и review_transport равными null
- **WHEN** запуск завершился `OPEN`/`INFRA`/`SAFETY` на шаге `impl` или `checks-0` до вызова `review-1`
- **THEN** в `result.json` и `ledger.jsonl` поля `reviewer`, `review_transport` и `read_coverage` равны `null`

### Requirement: Сводка по моделям ревью, ранним остановкам и read_coverage в llm-loop stats
Команда `llm-loop stats` SHALL выводить разбивку по моделям ревью (только по записям с непустым `reviewer`, не загрязняя её доревьюшными остановками), счётчики `short_circuit` (`clarify`, `noop`, `flake_check`) и медианы `read_coverage.ratio` / `context_reads` по записям, где эти поля присутствуют, не падая на старых строках `ledger.jsonl`.

#### Scenario: llm-loop stats обрабатывает смешанный ledger и отфильтровывает доревьюшные остановки
- **WHEN** `ledger.jsonl` содержит старые записи без новых полей, доревьюшный останов (`reviewer = null`) и новые записи с `reviewer`, `short_circuit` и `read_coverage`
- **THEN** `llm-loop stats` завершается с кодом 0, выводит секции по моделям ревью (без `null`), счётчики ранних остановок и медианы покрытия чтения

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
