# Proposal

## Why

Оркестратор (`epic`) и ревьюер/валидатор уже работают на всех трёх CLI-клиентах (`claude`, `opencode`, `agy`), но роль исполнителя (`impl`, починка красных проверок, раунды ответа на ревью) жёстко привязана к `opencode run`. Чтобы конвейер мог работать целиком на любом доступном клиенте и подписке (например, полностью на `agy` или `claude`, либо с эскалацией между разными клиентами), исполнитель должен поддерживать все три транспорта без потери контекста, превентивных запретов и гарантий `check_guards`. Изменение внедряется поверх `pipeline-fast-resume` и сохраняет полную совместимость с быстрым `--continue`.

## What Changes

- **Единый формат спецификации исполнителя (`impl_model`, `escalate_model`)**:
  - `impl_model` и `escalate_model` принимают единый формат `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или голый `провайдер/модель` (полная обратная совместимость с существующими `.llm-loop.toml`).
  - Пустой `"agy"` или `"claude"` запускает клиент с моделью пользователя по умолчанию (без `--model`); пустой `escalate_model` означает ту же пару `(transport, model)`, что и `impl_model`.
- **Потоковые адаптеры исполнителя для `agy` и `claude` наряду с `opencode`**:
  - Все три транспорта работают через потоковый NDJSON (`stream-json` у `agy` и `claude -p --verbose`, `--format json` у `opencode`) с живым логом вызовов инструментов, пульсом тишины (`SILENCE_LOG`), замером `executor.shell_s` и `executor.full_checks`, детекцией фоновых команд с догоном `BACKGROUND_NUDGE`, одним повтором в той же сессии при транзиентном обрыве потока и точной дельтовой записью токенов (без кратного пересчёта кумулятивного `result.usage` в многоходовых беседах `agy`, включая `--continue` и форматный догон `review_agy`).
  - Для `claude`-исполнителя добавляется ключ `impl_budget_usd = 10.0` (`0` — без потолка `--max-budget-usd`), а учёт USD-стоимости разделяется между исполнителем и ревьюером (`executor_cost_usd`, `review_cost_usd`) при сохранении обратной совместимости `cost_usd`, `opencode_cost_usd` и формата `llm-loop spent`.
- **Пер-клиентская песочница и строгие превентивные запреты**:
  - Новые булевы ключи `agy_sandbox = false` (`LLM_LOOP_AGY_SANDBOX=1` → `--sandbox` и `unsandboxed(*)` в `permissions.deny`) и `claude_sandbox = false` (`LLM_LOOP_CLAUDE_SANDBOX=1` → `sandbox.enabled = true`, `allowUnsandboxedCommands = false` в `--settings`). Ключа песочницы для `opencode` нет (неизвестные ключи режутся strict-валидацией конфига с кодом 64), что позволяет держать пер-клиентские флаги в глобальном `~/.config/llm-loop.toml` и сочетать их с `opencode`.
  - Строгие превентивные запреты на всех трёх клиентах: блокировка `git commit/push/tag/config`, `gh`, записи в относительные и абсолютные `protected` и заблокированные `forbidden` (с учётом `--unlock` и `TEMPLATE_SUFFIXES`), fail-closed изоляция MCP даже при непустом `executor_mcp_allow` (фильтрация во временный `--mcp-config` под `--strict-mcp-config` для `claude` и явный `deny` всех остальных обнаруженных серверов для `agy`), доступ только на чтение к `out_dir` и каталогам skills, плюс пост-проверка `check_guards` и `check_scope`.
- **Непрерывность сессии и передача контекста между клиентами**:
  - При совпадении транспорта между ходами (`impl` → `fix` → `respond`, эскалация модели внутри одного CLI, `--continue` на том же транспорте) продолжается та же сессия (`--session` / `--conversation` / `--resume`).
  - Когда ход исполнителя стартует без активной сессии целевого транспорта, он получает недостающий контекст без дублирования: для `respond-{rnd}` и `fix`-ходов (межтранспортная эскалация, `--skip-impl`, быстрый `--continue` после смены транспорта) подкладывается `HANDOFF_HEAD` с исходным `{task}`, `{limits}`, `{impl_rules}`, `git diff --stat`, прежними отчётами (включая `REJECTED`) и анти-соглашательской установкой; для обычного `--continue` на шаге `impl` со сменой транспорта к `CONTINUE_HEAD` добавляются `git diff --stat` и отчёты прошлого запуска.
  - В `result.json` и `ledger.jsonl` сохраняется `impl_transport` (а в `summary.md` печатается команда открытия сессии соответствующего клиента).

## Capabilities

### New Capabilities
- `multi-host-executor`: выполнение всех ходов исполнителя через транспорты `opencode`, `agy` и `claude` с единым форматом спецификации модели, пер-клиентской песочницей, строгой изоляцией MCP, потоковым сбором метрик, сохранением сессии внутри транспорта и передачей контекста при смене транспорта или отсутствии сессии.

### Modified Capabilities
<!-- существующих спек эти правила не меняют -->

## Impact

- `bin/llm-loop`: ключи `agy_sandbox`, `claude_sandbox`, `impl_budget_usd`, `parse_executor_spec`, `locked_write_paths`, строгая изоляция MCP для `agy`/`claude`, потоковые `exec_agy` и `exec_claude`, диспетчеризация в `turn()` с сохранением сигнатуры `opencode(...)`, связка `(session_transport, session)` с `green_checks` и быстрым `--continue`, `HANDOFF_HEAD`, `impl_transport` и `impl_agy_usage` в артефактах запуска, раздельный учёт стоимости, нейтральная формулировка `RESPOND_PROMPT` и `check_guards`, формат сессии в `summary.md`.
- `skills/llm-loop/SKILL.md`, `skills/llm-loop-epic/SKILL.md`, `README.md`, `CONFIG_TEMPLATE`: описание спецификаций `impl_model`/`escalate_model`, `agy_sandbox`/`claude_sandbox`, `impl_budget_usd` и межтранспортной эскалации.
- `tests/test_llm_loop.py`: юнит- и интеграционные тесты парсинга конфига, запретов (включая негативные проверки `git`-регулярок, пути `claude` с `//` и `/**`, строгую фильтрацию MCP), fake-бинарей `agy` и `claude`, дельты токенов `agy` в `dual` и `--continue`, межтранспортной эскалации, `--skip-impl` и быстрого `--continue` при смене транспорта.
- Внешних зависимостей нет (Python stdlib); все существующие `.llm-loop.toml` и 17 точек `monkeypatch.setattr(dl, "opencode", ...)` (включая `stub()` с 41 вызовом) в тестах полностью обратно совместимы.
