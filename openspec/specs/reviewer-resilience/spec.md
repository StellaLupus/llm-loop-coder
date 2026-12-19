# reviewer-resilience Specification

## Purpose

Обеспечивает устойчивое потоковое выполнение ревью и валидации (включая стороны `dual` и `gate_review_models`): актуальный read-only профиль песочницы `agy 1.6.1`, однократный повтор транзиентных сбоев без потери диагностики из-за warning-шума и живой heartbeat-поток.

## Requirements

### Requirement: Актуальный read-only профиль песочницы agy без устаревших правил
Read-only профиль ревьюера `agy` SHALL запускаться с `--sandbox`, `"allowNonWorkspaceAccess": true`, `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "request-review"`, запретами записи, MCP, сети и метасимволов оболочки и разрешениями только на чтение и `git diff/log/show/status`. Устаревшее правило `unsandboxed(*)` SHALL NOT включаться в сессионные настройки `agy`.

#### Scenario: Read-only ревью agy 1.6.1 без предупреждений и с блокировкой записи
- **WHEN** конвейер запускает ревью или валидацию через транспорт `agy`
- **THEN** в `--settings` отсутствуют правила `unsandboxed(*)`, заданы `"agentMode": ""`, `"enableTerminalSandbox": true` и `"toolPermission": "request-review"`, `stderr` не содержит предупреждения об invalid `unsandboxed`, чтение diff и `git status/diff/log/show` работают, а произвольные команды модификации отклоняются

### Requirement: Потоковое чтение ревьюера agy с heartbeat
Вызов ревьюера `agy` SHALL читать NDJSON-поток построчно с немедленной записью и `flush` в `<tag>.raw.json` (сохраняя `reviewer_child_env`, `sink["mark"]`, `sink["cancelled"]` и `sink["timings"]`), вести периодический heartbeat при длительной тишине (`SILENCE_LOG`) и соблюдать `review_timeout` с зачисткой группы процессов и помеченных потомков.

#### Scenario: Длительное ревью agy пишет поток инкрементально и не теряет журнал при обрыве
- **WHEN** ревьюер `agy` работает дольше порога тишины или процесс прерывается во время работы
- **THEN** полученные к этому моменту события уже сброшены на диск в `<tag>.raw.json`, при тишине в лог выводится heartbeat, а при превышении `review_timeout` группа процессов и помеченные потомки уничтожаются с сохранением частичного `<tag>.raw.json`

### Requirement: Однократный повтор транзиентных сбоев ревьюеров
Ревьюеры (`agy`, `claude`, `opencode`, стороны `dual`) SHALL сохранять полные ошибки (`error`/`denied_actions`, `subtype`/`errors`) и делать 1 повтор (`<tag>-retry.*`, прерываемая пауза `RETRY_PAUSE`, `retries += 1`) на транзиентном сбое (5xx/сеть, `FAILED_PRECONDITION`, пустой `SUCCESS` без ошибок, отсутствие `result` без `NON_TRANSIENT_ERR_RE`, `Available models:` ≤ 2). Квота, авторизация, бюджет, `denied_actions` и `-fmt` SHALL NOT повторяться.

#### Scenario: Транзиентная деградация каталога моделей agy в ревью восстанавливается повтором
- **WHEN** первый вызов `review-1` на `agy` завершается кодом 1 с `error: invalid model selection ... Available models: Gemini 4 Hydrogen (High)` (или `FAILED_PRECONDITION (code 400)`, либо без события `result` без `NON_TRANSIENT_ERR_RE`), а повторный вызов через паузу успешен
- **THEN** конвейер ждёт паузу повтора, увеличивает `retries`, сохраняет лог повтора в `review-1-retry.raw.json` (не затирая `review-1.raw.json`) и продолжает конвейер без остановки в `INFRA`

#### Scenario: Квота, авторизация, бюджет и denied_actions не повторяются
- **WHEN** ревьюер возвращает ошибку квоты, авторизации, `subtype = "error_max_budget_usd"` (в `claude`) либо пустой ответ с непустым `denied_actions` (в `agy`)
- **THEN** конвейер не выполняет повтор и сразу завершает запуск с `INFRA` (код 2) с фактической причиной ошибки

#### Scenario: Прерывание dual во время паузы повтора отменяет повторный вызов
- **WHEN** сторона `A` в `dual` попала в паузу `RETRY_PAUSE`, и в это время приходит `KeyboardInterrupt` (`sink["cancelled"] = True`)
- **THEN** ожидание паузы прерывается без запуска нового процесса ревьюера

### Requirement: Очистка предупреждений stderr в диагностике ошибок ревьюера
Перед усечением текста `stderr` в `reason` ошибки ревьюера конвейер SHALL удалять префиксные блоки `warning:` (вместе с подсказкой `Fix:`), с fallback на исходный `stderr`, если кроме предупреждений ничего нет, чтобы в `reason` сохранялась фактическая строка `error:`.

#### Scenario: Повторный сбой стороны dual даёт INFRA с чистой причиной без warning-шума
- **WHEN** сторона `A` в `dual` (или `gate_review_models`) дважды завершается ошибкой, перед которой в `stderr` выведен длинный блок `warning:`
- **THEN** запуск завершается с `INFRA` (код 2) с указанием стороны `A` и текстом реальной ошибки `error:` в `reason`, без тихого перехода на одиночного ревьюера
