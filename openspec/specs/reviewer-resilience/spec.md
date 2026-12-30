# reviewer-resilience Specification

## Purpose

Обеспечивает устойчивое потоковое выполнение ревью и валидации (включая стороны `dual` и `gate_review_models`): актуальный read-only профиль песочницы `agy 1.6.1`, однократный повтор транзиентных сбоев без потери диагностики из-за warning-шума и живой heartbeat-поток.

## Requirements

### Requirement: Актуальный read-only профиль песочницы agy без устаревших правил
Read-only профиль ревьюера `agy` SHALL запускаться с `--sandbox`, `"allowNonWorkspaceAccess": true`, `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "request-review"`, запретами записи/MCP/сети/метасимволов и разрешениями на чтение, `git diff/log/show/status/grep/ls-files`, `rg`, `grep`, `ls` без `unsandboxed(*)`. `git ls-files` SHALL быть разрешён и в профилях `claude`/`opencode`, а промпты SHALL напоминать брать `|` в кавычки (`rg -n "a|b"`).

#### Scenario: Read-only ревью agy 1.6.1 без предупреждений и с блокировкой записи
- **WHEN** конвейер запускает ревью или валидацию через транспорт `agy` (а также `claude` или `opencode`)
- **THEN** в `--settings` `agy` отсутствуют `unsandboxed(*)`, заданы `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "request-review"`, во всех трёх транспортах ревьюера разрешён `git ls-files` (наряду с `diff/log/show/status/grep`), промпты напоминают брать `|` в кавычки, а команды модификации отклоняются

### Requirement: Потоковое чтение ревьюера agy с heartbeat
Вызов ревьюера `agy` SHALL читать NDJSON-поток построчно с немедленной записью и `flush` в `<tag>.raw.json` (сохраняя `reviewer_child_env`, `sink["mark"]`, `sink["cancelled"]` и `sink["timings"]`), вести периодический heartbeat при длительной тишине (`SILENCE_LOG`) и соблюдать `review_timeout` с зачисткой группы процессов и помеченных потомков.

#### Scenario: Длительное ревью agy пишет поток инкрементально и не теряет журнал при обрыве
- **WHEN** ревьюер `agy` работает дольше порога тишины или процесс прерывается во время работы
- **THEN** полученные к этому моменту события уже сброшены на диск в `<tag>.raw.json`, при тишине в лог выводится heartbeat, а при превышении `review_timeout` группа процессов и помеченные потомки уничтожаются с сохранением частичного `<tag>.raw.json`

### Requirement: Однократный повтор транзиентных сбоев ревьюеров
Ревьюеры (`agy`/`claude`/`opencode`/`dual`) SHALL сохранять ошибки и делать 1 повтор (`<tag>-retry.*`, `RETRY_PAUSE`, `retries += 1`) при транзиентном сбое (5xx/сеть, `FAILED_PRECONDITION`, пустой `SUCCESS`, обрыв без `NON_TRANSIENT_ERR_RE`, каталог `agy` ≤ 2 моделей или пусто при `num_turns == 0`). Квота, авторизация, бюджет, `denied_actions` и `-fmt` не повторяются; при `denied_actions` по `command` в `agy` — до 2 recovery-догонов (`<tag>-recover-N.raw.json`).

#### Scenario: Транзиентная деградация каталога моделей agy в ревью восстанавливается повтором
- **WHEN** первый вызов `review-1` на `agy` завершается с `invalid model selection ... Available models: Gemini 4 Hydrogen (High)` либо с `invalid model selection` строго при `num_turns == 0` без `Available models:` (или `FAILED_PRECONDITION (code 400)`), а повтор успешен
- **THEN** конвейер ждёт паузу повтора, увеличивает `retries`, сохраняет лог в `review-1-retry.raw.json` и продолжает конвейер без остановки в `INFRA`

#### Scenario: Восстановление agy в той же беседе после denied_actions по command
- **WHEN** ревьюер `agy` завершается с `status = "SUCCESS"`, пустым `response`, известным `conversation_id` и `denied_actions = [{"action": "command", "display_name": "Bash"}]`
- **THEN** конвейер без паузы транзиентного повтора (не увеличивая `retries`) продолжает ту же беседу (`--conversation <conversation_id>`, до 2 попыток `<tag>-recover-N.raw.json`), передаёт отклонённую команду из `step_update`, учитывает дельту токенов и объединяет `read_coverage` по всем логам попытки

#### Scenario: Квота, авторизация, бюджет, non-command denied_actions и исчерпанные recovery не повторяются
- **WHEN** ревьюер возвращает ошибку квоты, авторизации, `subtype = "error_max_budget_usd"` (в `claude`), `denied_actions` по не-`command` (или без `conversation_id`), полный список `Available models:` (> 2), либо исчерпывает лимит recovery по `command` (в `agy`)
- **THEN** конвейер не выполняет транзиентный повтор и сразу завершает запуск с `INFRA` (код 2) с фактической причиной ошибки (включая отклонённую команду и `TOOL_ERROR`, если есть)

#### Scenario: Прерывание dual во время паузы повтора отменяет повторный вызов
- **WHEN** сторона `A` в `dual` попала в паузу `RETRY_PAUSE`, и в это время приходит `KeyboardInterrupt` (`sink["cancelled"] = True`)
- **THEN** ожидание паузы прерывается без запуска нового процесса ревьюера

### Requirement: Очистка предупреждений stderr в диагностике ошибок ревьюера
Перед усечением текста `stderr` в `reason` ошибки ревьюера конвейер SHALL удалять префиксные блоки `warning:` (вместе с подсказкой `Fix:`), с fallback на исходный `stderr`, если кроме предупреждений ничего нет, чтобы в `reason` сохранялась фактическая строка `error:`.

#### Scenario: Повторный сбой стороны dual даёт INFRA с чистой причиной без warning-шума
- **WHEN** сторона `A` в `dual` (или `gate_review_models`) дважды завершается ошибкой, перед которой в `stderr` выведен длинный блок `warning:`
- **THEN** запуск завершается с `INFRA` (код 2) с указанием стороны `A` и текстом реальной ошибки `error:` в `reason`, без тихого перехода на одиночного ревьюера

### Requirement: Разрешение модели ревьюера по транспорту
По умолчанию `review_model` SHALL быть пустой строкой и разрешаться по `review_transport`: для `"claude"` пустое значение означает `"claude-sonnet-5-5"`; для `"agy"` пустое значение запускает `agy` без `--model` (модель пользователя по умолчанию), а непустое передаётся в `--model`; для `"opencode"` требуется строка формата `провайдер/модель` (иначе код 64).

#### Scenario: Разрешение пустого и явного review_model на трёх транспортах
- **WHEN** `review_model` не задан при `review_transport = "claude"` или `"agy"` (либо задан явно без `/` при `review_transport = "opencode"`)
- **THEN** `claude` использует `claude-sonnet-5-5`, `agy` запускается без `--model`, а `opencode` без `провайдер/модель` завершается с кодом 64

### Requirement: Форматный догон и нейтральная загрузка review_skill
Если ответ ревьюера на `agy` или `opencode` не содержит `VERDICT:` (а для шага ревью — также `COVERAGE:`), конвейер SHALL выполнить ровно один форматный догон в той же беседе (`--conversation <conversation_id>` / `--session`); при отсутствии `conversation_id` у `agy` запуск SHALL завершиться `INFRA` (2) с сохранением `<tag>.raw.json` и выполнением `check_guards`. Промпты ревью и валидации SHALL загружать `review_skill` без привязки к имени `Skill tool`.

#### Scenario: Пропуск итоговых строк ревьюером agy и честный partial
- **WHEN** `agy` вернул текст без `VERDICT:`/`COVERAGE:` с непустым `conversation_id` (или без `conversation_id`), либо вернул `COVERAGE: partial` вместе с `VERDICT:`
- **THEN** при непустом `conversation_id` выполняется один догон через `--conversation`, при пустом `conversation_id` возвращается `INFRA` (2) после `check_guards`, а честный `partial` не вызывает догон

### Requirement: Послойная нормализация review_timeout и claude_timeout
Конфигурация SHALL поддерживать `review_timeout` (по умолчанию 1200 с) и его алиас `claude_timeout` с послойной нормализацией (`глобальный конфиг < конфиг репозитория < env`): на одном слое приоритет у `review_timeout`, а более высокий слой перекрывает предыдущий независимо от использованного имени ключа.

#### Scenario: Репозиторный claude_timeout перекрывает глобальный review_timeout, а на одном слое побеждает review_timeout
- **WHEN** в глобальном конфиге задан `review_timeout = 1800`, а в `.llm-loop.toml` — `claude_timeout = 2400` (либо оба ключа заданы в одном файле, или задан `LLM_LOOP_REVIEW_TIMEOUT`/`LLM_LOOP_CLAUDE_TIMEOUT`)
- **THEN** в первом случае итоговый таймаут равен 2400 с, на одном слое побеждает `review_timeout`, а переменные окружения перекрывают файловые слои
