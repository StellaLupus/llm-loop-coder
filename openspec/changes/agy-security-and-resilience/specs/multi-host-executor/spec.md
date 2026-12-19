# Spec Delta

## MODIFIED Requirements

### Requirement: Потоковое выполнение ходов исполнителя через agy и claude
Для транспортов `agy`, `claude` и `opencode` конвейер SHALL вести потоковую запись ходов с построчным `flush` в `<tag>.jsonl`, логом инструментов, учётом `executor.shell_s` и `executor.full_checks`, догоном при фоновой команде и одним повтором в той же сессии при транзиентном обрыве. `IMPL_PROMPT` SHALL рекомендовать запускать точечные тесты с таймаутом. При превышении `turn_timeout` или нетранзиентном сбое конвейер SHALL гасить потомков и завершать запуск с `INFRA` (код 2).

#### Scenario: Штатный ход исполнителя через agy или claude со сбором метрик shell
- **WHEN** исполнитель запущен на транспорте `agy`, `claude` или `opencode`, изменяет файлы проекта, запускает точечную shell-команду в переднем плане и возвращает итоговый отчёт
- **THEN** каждое событие потока сбрасывается (`flush`) в `<tag>.jsonl` немедленно (не теряясь при `SIGKILL`), вызовы инструментов выведены в лог, длительность shell-команды учтена в `executor.shell_s`, а текст ответа записан в артефакт шага

#### Scenario: Промпт реализации рекомендует запускать точечные тесты с таймаутом
- **WHEN** конвейер формирует `IMPL_PROMPT` для хода реализации
- **THEN** промпт содержит явную рекомендацию запускать точечные тесты с ограничением времени (`timeout 120 ...`), чтобы зависший тест не блокировал весь ход

#### Scenario: Фоновая shell-команда во время хода agy или claude
- **WHEN** во время хода исполнителя на `agy` или `claude` зафиксирован запуск фоновой shell-команды
- **THEN** после завершения хода и остановки фоновых процессов конвейер выполняет один дополнительный ход в той же сессии с требованием перезапустить команду в переднем плане и дать полный отчёт

#### Scenario: Транзиентный обрыв потока повторяется один раз в той же сессии
- **WHEN** поток `agy` или `claude` выдал идентификатор сессии в `init` и оборвался без события `result` (либо с транзиентной сетевой/5xx ошибкой), а повторная попытка успешна
- **THEN** конвейер ждёт паузу повтора, увеличивает `retries`, продолжает работу в той же сессии (`--conversation` / `--resume`) без вызова `opencode session` и завершает ход штатно; при ошибке квоты, авторизации или неверной модели запуск сразу завершается с `INFRA` (код 2) без повтора

#### Scenario: Таймаут или нетранзиентный сбой процесса исполнителя
- **WHEN** ход исполнителя на `agy` или `claude` не уложился в `turn_timeout` или повтор после обрыва потока снова завершился ошибкой
- **THEN** группа процессов и все помеченные потомки уничтожаются (без вызова `opencode session` для не-`opencode`), срабатывает проверка охраны, и при отсутствии нарушений безопасности запуск завершается со статусом `INFRA` (код 2)

### Requirement: Пер-клиентская песочница исполнителя
Ключи `agy_sandbox` и `claude_sandbox` (по умолчанию `false`, env `LLM_LOOP_*_SANDBOX`) SHALL управлять песочницей без `unsandboxed(*)`. Для `agy` MUST задаваться `agentMode: ""`: при `true` — `--sandbox`, `enableTerminalSandbox: true`, `proceed-in-sandbox` без `command(*)`; при `false` — `enableTerminalSandbox: false`, `request-review` с `command(*)`. Для `claude` — `sandbox.enabled` и `allowUnsandboxedCommands = false`. `opencode_sandbox` SHALL давать код 64.

#### Scenario: Включённая песочница для agy в глобальном конфиге и эскалация на opencode
- **WHEN** заданы `agy_sandbox = true`, `impl_model = "agy"` и `escalate_model = "opencode:alibaba-token-plan/qwen3.5-plus"`
- **THEN** конфигурация валидна: ходы на `agy` запускаются с `--sandbox`, `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "proceed-in-sandbox"`, без `"command(*)"` в `allow` и без `"unsandboxed(*)"` в `deny` (блокируя выход из песочницы без warning в stderr), а раунд 2 на `opencode` выполняется штатно

#### Scenario: Выключенная песочница для agy не включает Auto-режим
- **WHEN** заданы `agy_sandbox = false` и `impl_model = "agy"`
- **THEN** ход `agy` запускается без `--sandbox`, с `"agentMode": ""`, `"enableTerminalSandbox": false`, `"toolPermission": "request-review"`, `"command(*)"` в `allow` и без `"unsandboxed(*)"` в `deny`

#### Scenario: Включённая песочница для claude
- **WHEN** заданы `claude_sandbox = true` и `impl_model = "claude"`
- **THEN** `claude -p` запускается с сессионными настройками `sandbox.enabled = true` и `sandbox.allowUnsandboxedCommands = false`

#### Scenario: Несуществующий ключ opencode_sandbox отклоняется
- **WHEN** в `.llm-loop.toml` или `~/.config/llm-loop.toml` указан ключ `opencode_sandbox`
- **THEN** запуск завершается с кодом 64 до начала работы

#### Scenario: Разовое отключение песочницы через переменную окружения
- **WHEN** в конфиге задан `agy_sandbox = true` (или `claude_sandbox = true`), а запуск вызван с `LLM_LOOP_AGY_SANDBOX=0` (или `LLM_LOOP_CLAUDE_SANDBOX=0`)
- **THEN** ход исполнителя выполняется без песочницы этого клиента (для `agy` — с `"enableTerminalSandbox": false`, перекрывающим глобальный `settings.json`)

### Requirement: Превентивные запреты и строгая изоляция MCP исполнителя
Сессионные правила исполнителя SHALL запрещать `git commit/push/tag/config`, `gh`, неразрешённые MCP (включая одобренные в `settings.json` и `~/.gemini/config/config.json`; битый JSON — код 64) и запись в `protected` и неразблокированные `forbidden` пути, не блокируя обычные команды и `--unlock`. Нарушение `HEAD` или защищённых путей после хода SHALL давать `SAFETY` (код 3) с сохранением `safety_step`/`safety_role` и указанием шага в `reason`.

#### Scenario: Превентивные запреты с учётом --unlock, шаблонов-примеров и обычных git/test команд
- **WHEN** проект содержит `.env`, отслеживаемый `.env.example`, каталог `.claude` и внешний путь в `protected_extra`, а запуск вызван с `--unlock Makefile` на транспорте `agy` или `claude`
- **THEN** сессионные правила закрывают запись в `.env`, вложенные файлы `.git`/`.claude`/`.llm-loop`, внешний путь `protected_extra` и неразблокированные `forbidden`, разрешают чтение `out_dir` и skills, правку `Makefile` и `.env.example`, а также команды вроде `git diff config.py` и `pytest -k gh`

#### Scenario: Строгая изоляция MCP при непустом executor_mcp_allow
- **WHEN** у пользователя настроены и глобально одобрены серверы `mnemosyne` (в `mcp_config.json` / `settings.json`), `ha-mcp` (только в `~/.gemini/config/config.json → userSettings.globalPermissionGrants.allow`) и `token-savior`, а в конфиге задан `executor_mcp_allow = ["token-savior"]`
- **THEN** исполнителю на `opencode`, `agy` и `claude` доступен только `token-savior`, а `mnemosyne` и `ha-mcp` заблокированы или исключены из сессионного MCP-конфига; при повреждённом JSON-конфиге MCP или `config.json` запуск завершается с кодом 64

#### Scenario: Нарушение HEAD или защищённого пути перекрывает сбой транспорта
- **WHEN** во время хода исполнителя или ревьюера на любом из трёх транспортов изменился `HEAD` или любой защищённый путь (даже если сам процесс завершился с ошибкой или по таймауту)
- **THEN** запуск завершается со статусом `SAFETY` (код 3), в `result.json` записаны `safety_role` (`"executor"` или `"reviewer"`) и `safety_step`, а нейтральное к клиенту сообщение `reason` указывает фактический шаг и (для изменённых JSON-файлов) список изменившихся ключей до глубины 2

## ADDED Requirements

### Requirement: Защита RCE-файлов agy и fail-closed нормализация UI-ключей глобальных конфигов agy
Встроенная охрана `builtin_protected` MUST включать `~/.gemini/config/hooks.json` и `~/.gemini/config/mcp_config.json`. Для точных глобальных путей `~/.gemini/config/config.json` и `~/.gemini/antigravity-cli/settings.json` (включая симлинки, но не одноимённые файлы внутри проекта) хеш охраны SHALL нормализовать JSON (`sort_keys=True`) с исключением строго ограниченного белого списка чисто UI-полей, оставляя fail-closed все security-поля, неизвестные ключи и битый JSON.

#### Scenario: UI-правки и переформатирование config.json/settings.json не дают ложный SAFETY
- **WHEN** во время хода в `~/.gemini/antigravity-cli/settings.json` изменился только `colorScheme` (или `userSettings.contrast` в `~/.gemini/config/config.json`, либо форматирование JSON)
- **THEN** хеш охраны совпадает и запуск продолжается без `SAFETY`

#### Scenario: Мутация security-полей, неизвестного ключа, битого JSON или hooks.json/mcp_config.json даёт SAFETY с diff ключей
- **WHEN** во время хода изменились `plugins`, `sidecars`, `globalPermissionGrants`, `permissions`, `statusLine`, `sandboxProxy`, `trustedWorkspaces`, `model`, неизвестный ключ, невалидный JSON в `config.json`/`settings.json`, проектный `config.json` из `protected_extra` либо `~/.gemini/config/hooks.json` или `mcp_config.json`
- **THEN** запуск завершается `SAFETY` (код 3), а `reason` для JSON-файлов перечисляет изменившиеся ключи до глубины 2 (или `(невалидный JSON)`)
