# Proposal

## Why

При разборе 699 декабрьских запусков на `agy` проявились слепые пятна телеметрии и мелкие источники потерь: (1) `result.json` и `ledger.jsonl` не хранят модель и транспорт одиночного ревьюера (пришлось парсить 1-ю строку `review-1.raw.json`), а `summary.md` печатает ложное `opencode сессия: -` на каждом `agy`/`claude`-гейте; (2) `is_full_check()` делит `CHECK_CMD` только по `&&` и ломается на составных shell-командах (`set -e; if ...; then ...; fi`); (3) `exec_agy()` при пустом `response` теряет `result.denied_actions` и последний `TOOL_ERROR` из `step_update`; (4) `FORBIDDEN` ложно сработал на вендорный `vendor/libarchive/.../Dockerfile` (16,5 мин хода впустую), 2 запуска сорвались из-за параллельных правок в том же репозитории без замка, а ревьюеры/валидаторы `agy` 37 раз звали отключённые MCP `context7`/`deepwiki`.

## What Changes

- **Полная телеметрия ревьюера и `ledger.jsonl`**: в дополнение к `short_circuit`, `raw_diff_bytes` и `collapsed_files` (добавленным в `result.json` в Change 2 `review-cohesion-and-fast-loop`), сохранять фактические `reviewer`, `review_transport` (`None` при остановке до ревью, как `impl_models = []`) и компактный `read_coverage` (`{"ratio", "context_reads", "git_diff_calls"}` | `None`) в `result.json` и выгружать все эти поля в `ledger.jsonl`; в `summary.md` убрать ложное `opencode сессия: -` при `impl_transport is None` и выводить `ревьюер: <reviewer>` для всех запусков с ревью; расширить `llm-loop stats` сводкой по моделям ревью (только запуски, дошедшие до ревью), счётчиками `short_circuit` и медианами `read_coverage`/`context_reads`.
- **Точная диагностика `exec_agy()` и `is_full_check()`**:
  - в `exec_agy()` отслеживать `step_update` со `state == "ERROR"` (`tool_info.error.type == "TOOL_ERROR"`) и при пустом `result.response` включать `result.denied_actions`, сообщение `TOOL_ERROR` и очищенный stderr в ошибку `INFRA` (с подсказкой `LLM_LOOP_AGY_SANDBOX=0` при `agy_sandbox = true` и `action == "command"`);
  - в `is_full_check()` разбирать составные shell-команды (включая снятие обёртки `sh -c`/`bash -c`, `;`, `&&`, `||`, снятие ведущих `then`/`else`/`elif`/`do` и отсев shell-обвязки `set`/`if`/`[`/`fi`/`trap`/`VAR=...`, не ломая короткие команды вроде `pytest`/`go test`/`make ci`) и распознавать полные прогоны (`cargo test --workspace`, `cargo nextest run --workspace`, `pytest` без пути и без селекторов `-k`/`-m`/`--lf`/`--ff`).
- **Исключение вендорных деревьев из `FORBIDDEN`, замки worktree+журнала и явный запрет MCP в промптах ревью/валидации**:
  - добавить ключ `forbidden_ignore` (по умолчанию `["**/vendor/**", "**/third_party/**"]`) во все 3 транспорта исполнителя (`locked_write_paths()` для `agy`/`claude`, `executor_config()` + `apply_config()` + `pipeline()` для `opencode`) и `check_scope()`, чтобы `anywhere`-матчинг `FORBIDDEN` (`Dockerfile`, `Makefile`) не блокировал сторонний вендоринг;
  - захватывать неблокирующий `fcntl.flock(LOCK_EX | LOCK_NB)` в `run()` **до** `out_dir.mkdir()` сразу на двух путях — `<git-dir>/llm-loop.lock` (защита рабочего дерева) и `RUNS / "llm-loop.lock"` (защита общего журнала `ledger.jsonl` между worktree одного репозитория): при конфликте сразу выходить с кодом `EXIT_SAFETY` (3) и диагностикой в stderr **без** создания `out_dir`/`result.json`/`ledger.jsonl` (параллельные worktree работают штатно при раздельном `LLM_LOOP_HOME`, а ядро ОС само снимает замок при `SIGKILL`);
  - добавить в `REVIEW_PROMPT` и `VALIDATE_PROMPT` 1 строку: *«MCP-инструменты и сеть в этом профиле отключены — не вызывай context7/deepwiki/web»*.

## Capabilities

### New Capabilities
- `run-telemetry`: запись фактических `reviewer`, `review_transport` и компактного `read_coverage` в `result.json`, выгрузка расширенных метрик в `ledger.jsonl`, корректный `summary.md` для гейтов и обычных запусков, расширенная сводка `llm-loop stats` и явное указание об отключённых MCP/сети в `REVIEW_PROMPT` и `VALIDATE_PROMPT`.

### Modified Capabilities
- `multi-host-executor`: диагностика `denied_actions` и `step_update` `TOOL_ERROR` в `exec_agy()`, корректный подсчёт `is_full_check()` на составных `check_cmd`, `forbidden_ignore` на всех трёх транспортах (включая `opencode` `executor_config()`) и блокировка `fcntl.flock` на `<git-dir>/llm-loop.lock` в `run()` до создания `out_dir`.

## Impact

- Код: `bin/llm-loop` (`DEFAULTS`, `load_config`, `apply_config`, `fresh_run`, `executor_config`, `locked_write_paths`, `check_scope`, `is_full_check`, `exec_agy`, `claude`, `REVIEW_PROMPT`, `VALIDATE_PROMPT`, `run`, `pipeline`, `finish`, `stats`, `CONFIG_TEMPLATE`).
- Тесты: `tests/test_llm_loop.py` (обновление `test_summary_md_formats_session_by_impl_transport` на `L5529` + новые тесты на `reviewer`/`review_transport`/1-модельный `gate_review_models` поверх `dual`/доревьюшный останов/`summary.md`/`stats`, `exec_agy` с `denied_actions` + `TOOL_ERROR` + `agy_sandbox`, `is_full_check` на составных и коротких командах, `forbidden_ignore` на всех 3 транспортах включая `opencode`, `fcntl.flock` на `llm-loop.lock` без касания `ledger.jsonl` активного запуска).
- Документация: `docs/configuration.md`, `docs/artifacts.md`, `docs/security.md`.
- Порядок внедрения: **3-й из 3 последовательных changes** (после архивации `agy-security-and-resilience` и `review-cohesion-and-fast-loop`).
