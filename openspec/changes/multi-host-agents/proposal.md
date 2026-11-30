# Proposal

## Why

Оркестратор конвейера (`llm-loop epic` и skills `llm-loop*`) сейчас жёстко привязан к Claude Code (`claude`), а ревьюер поддерживает только `claude` и `opencode` (причём парный режим `dual` умеет запускать обе стороны исключительно через `opencode`). После недоступности подписки Claude и перехода на несколько CLI-клиентов (Claude Code, OpenCode, Google Antigravity `agy`) нужно запускать и оркестратора, и независимого ревьюера из любого из трёх клиентов — включая гибридные пары разных транспортов и подписок в `dual`, без утечки переменных сессии оркестратора в дочерние процессы и без дыр в read-only изоляции.

## What Changes

- **Оркестратор на трёх хостах (`claude`, `opencode`, `agy`)**:
  - Новый ключ `epic_transport = "claude" | "opencode" | "agy"` (по умолчанию `"claude"`) и флаг `llm-loop epic --transport <хост>`: запуск интерактивной сессии выбранного клиента в корне репозитория с пробросом доступа к внешнему журналу запусков, модели `epic_model`, начального промпта `/llm-loop-epic` и флагов продолжения после `--`. `epic_endpoint = "token-plan"` разрешён только при `epic_transport = "claude"` (для остальных — код 64).
  - `install.sh` ставит симлинки `llm-loop` и `llm-loop-epic` во все три глобальных каталога skills (`~/.claude/skills`, `~/.config/opencode/skills`, `~/.gemini/config/skills`); если в `PATH` найден хотя бы один из `claude`, `opencode`, `agy`, установка проходит без предупреждений об остальных, а если не найден ни один — завершается ошибкой.
  - Skills `llm-loop` и `llm-loop-epic` очищаются от Claude-специфичных вызовов (`AskUserQuestion`, `PushNotification`, жёсткого синтаксиса `.claude/settings*.json`): добавлены правила песочницы/разрешений и компакции для `claude`, `opencode` и `agy` (включая запуск `llm-loop`, `git commit/push` и `gh pr` вне терминальной песочницы `agy`), а обязательная подпись `Generated with Claude Code` из описания PR убрана полностью.
- **Единая изоляция окружения и защищённых путей**:
  - `child_env()` счищает сессионные переменные любого родительского оркестратора (`ANTIGRAVITY_*`, `CLAUDECODE`, `CLAUDE_CODE_*`, `LLM_LOOP_EPIC_AUTOCOMPACT`, родительский `OPENCODE_CONFIG_CONTENT` и профиль `token-plan`), чтобы исполнитель не получал локальные адреса/CSRF-токены оркестратора, а вложенный ревьюер не конфликтовал с родительской сессией.
  - В `protected` добавляется `.agents`, а в `builtin_protected()` — каталоги `review_skill` во всех глобальных расположениях (`~/.claude/skills`, `~/.config/opencode/skills`, `~/.gemini/config/skills`, `~/.agents/skills`) и статические файлы глобальных настроек `agy` (без хеширования живых каталогов `brain`/`log`/`crashes` сессии `agy`).
- **Ревьюер и валидатор через `agy` и единый контур охраны**:
  - Новый одиночный транспорт `review_transport = "agy"`: неинтерактивный `agy --input-format stream-json --output-format stream-json --sandbox` с сессионным read-only профилем `--settings` (`Deny > Ask > Allow`: запрет `write_file(*)`, `mcp(*)`, `*_url(*)`, `unsandboxed(*)` и regex-класса shell-метасимволов; разрешение только `read_file(*)` и `command(git diff|log|show|status)`), доступом к `diff-N.patch` через `allowNonWorkspaceAccess` (без `--add-dir`, который уводит workspace из репозитория), передачей промпта через `stdin` user-событием stream-json, уничтожением группы/маркированных процессов по таймауту и прерыванию, и одним догоном за форматом через `--conversation <conversation_id>`.
  - `review_model = ""` по умолчанию: резолвится в `"claude-sonnet-5-5"` для `claude`, в дефолтную модель пользователя (без `--model`) для `agy`, и требует `провайдер/модель` для `opencode`.
  - Промпты `REVIEW_PROMPT` и `VALIDATE_PROMPT` больше не требуют `Skill tool` по имени (совместимо с `read_file` в `agy`).
  - `check_guards` оборачивает **все** транспорты ревьюера, включая `claude -p`.
- **Смешанный `dual`-ревьюер**:
  - Элементы `review_models` поддерживают явный префикс транспорта: `"claude[:модель]"`, `"agy[:модель]"`, `"opencode:провайдер/модель"`, а запись без префикса `"провайдер/модель"` сохраняет прежнее значение `"opencode:провайдер/модель"`. Это позволяет собирать пары из разных CLI и подписок (например, `agy` + `opencode` или `claude` + `opencode`).
- **Таймаут и раздельный учёт токенов**:
  - Ключ `review_timeout` (по умолчанию 1200 с) становится основным именем таймаута ревью/валидации; `claude_timeout` остаётся рабочим алиасом для обратной совместимости.
  - В `result.json`, `ledger.jsonl`, `spent` и `stats` добавляется раздельный учёт токенов исполнителя и ревьюера (`executor_tokens` и `review_tokens`, включая `usage` из `agy` и `claude -p`), при сохранении суммарного поля `tokens`.

## Capabilities

### New Capabilities
- `multi-host-orchestrator`: запуск оркестратора из интерактивных сессий `claude`, `opencode`, `agy` и через `llm-loop epic` (`epic_transport`), раскладка skills в `install.sh`, очистка окружения `child_env()` и защита путей всех трёх клиентов.
- `multi-host-review`: ревью и валидация через транспорты `claude`, `opencode` и `agy` с read-only изоляцией, единой проверкой `check_guards`, форматным догоном, `review_timeout` и раздельным учётом токенов исполнителя и ревьюера.

### Modified Capabilities
- `dual-review`: поддержка смешанных транспортов (`claude`, `opencode`, `agy`) в `review_models` для параллельного ревью и валидации при сохранении обратной совместимости с форматом `провайдер/модель`.

## Impact

- `bin/llm-loop`: `DEFAULTS`/`load_config`/`apply_config` (`epic_transport`, `review_transport="agy"`, `review_timeout`, разбор `review_models`), `child_env()`, `builtin_protected()`/`PROTECTED`, адаптеры ревьюера (`review_claude`, `review_opencode`, `review_agy`, обобщённый `review_dual`), `epic()`, раздельные метрики токенов в `finish`/`spent`/`stats`.
- `install.sh`: симлинки во все три каталога skills и проверка CLI.
- `skills/llm-loop/SKILL.md`, `skills/llm-loop-epic/SKILL.md`, `README.md`: инструкции под три хоста, песочница `agy`, удаление подписи PR.
- `tests/test_llm_loop.py`: юнит- и интеграционные тесты с fake-бинарями `claude`, `opencode`, `agy` (права, догон, смешанный `dual`, `epic`, `child_env`, `protected`, токены).
- Внешних зависимостей нет (только Python stdlib). Конфиги существующих проектов полностью обратно совместимы.
