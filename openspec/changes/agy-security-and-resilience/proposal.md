# Proposal

## Why

Разбор 699 декабрьских прогонов `llm-loop` на `agy` по 12 проектам выявил три системных источника ложных остановок и потерь работы: (1) 12 из 15 `SAFETY` были ложными — 9 из-за глобальных конфигов `agy` (`config.json` / `settings.json`, причём 6 на read-only `review-1` с ошибочным обвинением исполнителя), одновременно в `builtin_protected()` отсутствуют RCE-критичные `hooks.json`/`mcp_config.json`, `agy_mcp_deny()` не читает `config.json`, а в `agy 1.6.1` устаревшее `unsandboxed(*)` игнорируется и `allow: ["command(*)"]` фактически пробивает `--sandbox` (подтверждено живым тестом); (2) 5 из 7 `INFRA` случились на `review-1` без единого повтора (что критично для нового dual-гейта `gate_review_models`, где сбой любой стороны роняет пару); (3) 7 зависших/убитых по `SIGKILL` прогонов остались без `result.json` и с обнулённым буфером `impl.jsonl`, делая `--continue` невозможным.

## What Changes

- **Fail-closed нормализация JSON-хеша глобальных конфигов `agy`**: в `file_digest()` / `protected_digest()` для точных путей `~/.gemini/config/config.json` и `~/.gemini/antigravity-cli/settings.json` (включая симлинки с соблюдением `limit`) игнорировать только белый список чисто UI-ключей и хешировать канонический JSON (`sort_keys=True`); все security-поля (`plugins`, `sidecars`, `globalPermissionGrants`, `permissions`, `statusLine`, `sandboxProxy`, `trustedWorkspaces`, `model`), неизвестные будущие ключи и битый JSON остаются под строгим fail-closed хешом.
- **Закрытие пробелов охраны `agy`**: добавить `~/.gemini/config/hooks.json` и `~/.gemini/config/mcp_config.json` в `builtin_protected()`; в `agy_mcp_deny()` дополнительно сканировать `config.json → userSettings.globalPermissionGrants.allow` (fail-closed код 64 при битом JSON).
- **Атрибуция шага и diff JSON-ключей в `check_guards()`**: передавать `step` и `role` (`executor`/`reviewer`), сохранять `safety_step`/`safety_role` в `result.json`, печатать корректный шаг и список изменившихся JSON-ключей до глубины 2 в `reason`.
- **Безопасный fast-resume после `review-1` `SAFETY`**: расширить `can_skip_impl_on_continue()` так, чтобы пропускать `impl` строго при `status == "SAFETY"`, `safety_role == "reviewer"`, `safety_step == "review-1"`, `rounds == 0`, `checks_rc == 0`, `impl_tree == checks_tree == cur_tree` и без `--note`.
- **Актуальный профиль песочницы `agy 1.6.1` без `unsandboxed(*)`**:
  - убрать устаревшее `unsandboxed(*)` из `executor_agy_settings()`, `reviewer_agy_settings()`, `CONFIG_TEMPLATE`, документации и skills (заменив в инструкциях оркестратора `unsandboxed(...)` на `command(...)` + `BypassSandbox: true`);
  - при `agy_sandbox = true` задавать `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "proceed-in-sandbox"` и **не добавлять `"command(*)"` в `permissions.allow`** (живой тест на `agy 1.6.1` подтвердил: правки в workspace и команды внутри песочницы работают, а попытка выхода из песочницы жёстко блокируется);
  - при `agy_sandbox = false` задавать `"agentMode": ""`, `"enableTerminalSandbox": false`, `"toolPermission": "request-review"` с `"command(*)"` в `allow` (живой тест на `agy 1.6.1` подтвердил: правки в workspace и `run_command` работают, `write_file(...)` из `deny` блокируется, а глобальный `enableTerminalSandbox: true` переопределяется);
  - в `reviewer_agy_settings()` задавать `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "request-review"` без `unsandboxed(*)`.
- **Ретраи и потоковый запуск ревьюеров**: сохранять реальный текст `error`/`denied_actions` в `review_agy()` и `subtype`/`errors` в `review_claude()`; добавить 1 повтор через `RETRY_PAUSE` (`retries += 1`, артефакты `<tag>-retry.*`, прерываемое ожидание в `dual`) в `review_agy`, `review_claude`, `review_opencode` (только первичный вызов, не `-fmt` с удалённой сессией) на транзиентных сбоях (`FAILED_PRECONDITION`, 5xx/сеть, пустой ответ `status="SUCCESS"` без `denied_actions`/`error`, отсутствие события `result` без `NON_TRANSIENT_ERR_RE`, деградация `Available models:` ≤ 2 моделей); вырезать `warning:`-блоки из stderr перед обрезкой `reason`; перевести `_agy_raw()` на потоковое чтение с heartbeat и немедленной записью в `<tag>.raw.json`.
- **Живучесть логов и чекпоинт `state.json` для `--continue` после `SIGKILL`**: построчный `flush()` на всех `*.jsonl`, атомарная запись/обновление `state.json` (`run_dir`, `head`, `base_tree`, `args`, `review_only`, `rounds`, `session`, `impl_transport`, `impl_models`, `impl_tree`, `impl_agy_usage`) по ходу запуска и поддержка подхвата незавершённого запуска по `state.json` (при `FileNotFoundError` на `result.json`) в `continue_source()`; рекомендация в `IMPL_PROMPT` запускать точечные тесты с `timeout 120 ...`.

## Capabilities

### New Capabilities
- `reviewer-resilience`: потоковое выполнение `review_agy` с heartbeat, актуальный read-only профиль `agy 1.6.1` без `unsandboxed(*)`, однократный повтор транзиентных сбоев ревьюеров (включая стороны `dual`) с сохранением реальных кодов ошибок и очисткой stderr-предупреждений.

### Modified Capabilities
- `multi-host-executor`: актуальный профиль песочницы `agy 1.6.1` (без `unsandboxed(*)` и без `command(*)` при `agy_sandbox = true`), защита `hooks.json`/`mcp_config.json`, чтение `config.json` в `agy_mcp_deny()`, fail-closed нормализация UI-ключей `config.json`/`settings.json`, атрибуция шага и diff JSON-ключей в `check_guards()`, построчный `flush` `*.jsonl` и подсказка по таймаутам в `IMPL_PROMPT`.
- `pipeline-fast-resume`: безопасный пропуск `impl` в `can_skip_impl_on_continue()` после верифицированного `review-1` `SAFETY` и восстановление убитого (`SIGKILL`) запуска через `state.json` в `--continue`.

## Impact

- Код: `bin/llm-loop` (`fresh_run`, `metric_sink`, `executor_agy_settings`, `reviewer_agy_settings`, `agy_mcp_deny`, `builtin_protected`, `file_digest`, `protected_digest`, `protected_state`, `check_guards`, `_stream_ndjson_turn`, `opencode`, `exec_agy`, `exec_claude`, `turn`, `_agy_raw`, `review_agy`, `review_claude`, `review_opencode`, `review_dual`, `is_transient_error`, `green_checks`, `can_skip_impl_on_continue`, `read_result`, `continue_source`, `pipeline`, `finish`, `IMPL_PROMPT`, `CONFIG_TEMPLATE`).
- Тесты: `tests/test_llm_loop.py` (обновление 3 ассертов `unsandboxed(*)` и 1 ассерта `command(*)` в 3 тестах `3505/4034/4036/4406`, обновление `test_review_opencode_transient_retires_session` под 1 ретрай + новые тесты на нормализацию JSON, `hooks.json`/`mcp_config.json`, `agy_mcp_deny(config.json)`, атрибуцию `check_guards`, матрицу `SAFETY` fast-resume, ретраи ревьюера, `state.json` recovery).
- Документация и skills: `docs/security.md`, `docs/configuration.md`, `docs/artifacts.md`, `skills/llm-loop/SKILL.md`, `skills/llm-loop-epic/SKILL.md`.
- Порядок внедрения: это **1-й из 3 последовательных changes** (`agy-security-and-resilience` → `review-cohesion-and-fast-loop` → `telemetry-and-ergonomics`); должен применяться и архивироваться первым.
