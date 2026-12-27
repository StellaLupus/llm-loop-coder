# Spec Delta

## ADDED Requirements

### Requirement: Агрегация поджурналов worktree и метрики ожидания проверок checks_wait
Команды `llm-loop stats` и `llm-loop spent` SHALL агрегировать записи из `RUNS/ledger.jsonl` и всех не-симлинковых `RUNS/wt/*/ledger.jsonl` текущего репозитория (с сортировкой по `ts`), а `llm-loop leftovers` — из `RUNS/*/result.json` и `RUNS/wt/*/*/result.json` без перехода по симлинкам. По записям, содержащим ключ `checks_wait` в `timings`, команда `llm-loop stats` SHALL выводить сводку времени ожидания очереди проверок, не записывая `checks_wait` при захвате свободного замка.

#### Scenario: Расходы, статистика ожидания проверок и отложенные находки видны для worktree-запусков
- **WHEN** два параллельных запуска выполнились в `RUNS/wt/pkt-1/` (с неблокированным захватом замка проверок) и `RUNS/wt/pkt-2/` (с ожиданием замка `timings.checks_wait` и непустым `leftover_findings`)
- **THEN** `llm-loop spent`, `llm-loop stats` и `llm-loop leftovers` учитывают оба запуска до и после `llm-loop commit` (игнорируя возможные симлинки в `RUNS/wt`), а `llm-loop stats` отображает строку ожидания очереди проверок по записям с ключом `checks_wait`
