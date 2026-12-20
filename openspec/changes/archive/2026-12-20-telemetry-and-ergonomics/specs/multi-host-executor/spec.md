# Spec Delta

## ADDED Requirements

### Requirement: Диагностика denied_actions и TOOL_ERROR при пустом ответе exec_agy
`exec_agy()` SHALL отслеживать последний `step_update` инструмента со `state == "ERROR"` (`tool_info.error.type == "TOOL_ERROR"`). При `status == "SUCCESS"` и пустом `response` ошибка `INFRA` SHALL включать `result.denied_actions`, текст `TOOL_ERROR` и очищенный `stderr`, а при `agy_sandbox = true` и отказе `action == "command"` — подсказку про `LLM_LOOP_AGY_SANDBOX=0`.

#### Scenario: Автоотказ write_file в headless agy даёт точную причину INFRA
- **WHEN** `agy` завершается с `status = "SUCCESS"`, пустым `response`, `denied_actions = [{"action": "write_file", "display_name": "Edit"}]` после `step_update` с `TOOL_ERROR`
- **THEN** `exec_agy()` завершает запуск `INFRA` с упоминанием `denied_actions` (`write_file`) и текстом ошибки инструмента вместо непрозрачного «agy не вернул текст ответа»

#### Scenario: Автоотказ command при agy_sandbox = true добавляет подсказку LLM_LOOP_AGY_SANDBOX=0
- **WHEN** `agy_sandbox = true` и `agy` завершается с пустым `response` и `denied_actions = [{"action": "command", "display_name": "Bash"}]`
- **THEN** сообщение `INFRA` содержит `command` и подсказку отключить песочницу через `LLM_LOOP_AGY_SANDBOX=0`

### Requirement: Распознавание полных проверок в составных shell-командах check_cmd
Функция `is_full_check()` SHALL снимать обёртку `sh -c`/`bash -c`, разбивать `CHECK_CMD` по `&&`, `||`, `;`, снимать ведущие `then`/`else`/`do` и отсеивать shell-обвязку (`set`, `if`, `[`, `fi`, `trap`, `VAR=...`) без отсечения коротких команд (`pytest`, `go test`, `make ci`), а также распознавать `cargo test --workspace`, `cargo nextest run --workspace` и `pytest` без пути и без селекторов `-k`/`-m`/`--lf`/`--ff`.

#### Scenario: Составной check_cmd с set -e, bash -c, if и короткими командами классифицируется точно
- **WHEN** `check_cmd = "set -e; if [ -f Cargo.toml ]; then cargo deny check && cargo nextest run --workspace; fi"` (или `"bash -c 'set -e; [ ! -d tests ] || pytest tests'"`, или `".venv/bin/pytest -q -n 8"`)
- **THEN** `set -e`, `cargo test -p ads-flow`, `pytest tests/test_one.py` и `pytest -k test_foo` не засчитываются в `executor.full_checks`, а `cargo nextest run --workspace`, `pytest tests` (из `bash -c`) и `pytest -q -n 8` (без пути и селекторов) засчитываются

### Requirement: Исключение вендорных деревьев из anywhere-матчинга FORBIDDEN
Конфигурация SHALL поддерживать `forbidden_ignore` (по умолчанию `["**/vendor/**", "**/third_party/**"]`). Файлы, совпавшие с `forbidden_ignore` (как в корне `vendor/...`, так и во вложенных `.../vendor/...`), SHALL исключаться из `anywhere`-матчинга `forbidden` на всех трёх транспортах (`locked_write_paths()` для `agy`/`claude`, `executor_config()` для `opencode`) и в `check_scope()`, сохраняя путевые правила (`/` в шаблоне) и `protected`.

#### Scenario: Вендорный Dockerfile не вызывает SAFETY и не блокируется в opencode/agy/claude
- **WHEN** задача изменяет `plugins/extractors/libarchive/vendor/libarchive/build/release/Dockerfile` или корневой `vendor/lib/Dockerfile` при дефолтном `forbidden_ignore`
- **THEN** файл не блокируется в `locked_write_paths()`, `executor_config()` (`opencode` ставит `allow` после `anywhere`-`deny` и до путевых `deny`/`protected`) и `check_scope()`, тогда как `Dockerfile` и `services/api/Dockerfile` вне `vendor/` по-прежнему требуют `--unlock`

### Requirement: Замок worktree и журнала llm-loop.lock против одновременных запусков
В `run()` строго **до** `out_dir.mkdir()` конвейер SHALL захватывать неблокирующий `fcntl.flock(LOCK_EX | LOCK_NB)` на `<git-dir>/llm-loop.lock` и `RUNS / "llm-loop.lock"`, освобождая их в `finally`. При занятости любого замка второй запуск SHALL завершаться кодом `EXIT_SAFETY` (3) с диагностикой в `stderr` **без** создания `out_dir`/`result.json` и без записи в `ledger.jsonl`, не нарушая `protected_state()` активного запуска.

#### Scenario: Попытка второго запуска в одном worktree или в другом worktree с общим RUNS блокируется без поломки активного запуска
- **WHEN** активен запуск #1 с удержанными `fcntl.flock`, и запускается второй `llm-loop run` в том же worktree либо в другом `git worktree` с тем же общим каталогом `RUNS`
- **THEN** запуск #2 сразу завершается с кодом 3 (`EXIT_SAFETY`) и сообщением в `stderr` (с PID/`run_dir` и подсказкой про раздельный `LLM_LOOP_HOME`), не создаёт `out_dir`/`result.json` и не трогает `ledger.jsonl`, поэтому `check_guards()` запуска #1 не срабатывает; параллельный запуск в отдельном `git worktree` с отдельным `LLM_LOOP_HOME` получает свои замки и проходит штатно

#### Scenario: После SIGKILL первого запуска замок свободен автоматически
- **WHEN** запуск #1 завершён аварийно (`SIGKILL`), оставив файлы `llm-loop.lock` на диске
- **THEN** следующий `llm-loop run` штатно захватывает оба `fcntl.flock` и перезаписывает метаданные замков
