# Spec Delta

## MODIFIED Requirements

### Requirement: Актуальный read-only профиль песочницы agy без устаревших правил
Read-only профиль ревьюера `agy` SHALL запускаться с `--sandbox`, `"allowNonWorkspaceAccess": true`, `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "request-review"`, запретами записи/MCP/сети/метасимволов и разрешениями на чтение, `git diff/log/show/status/grep/ls-files`, `rg`, `grep`, `ls` без `unsandboxed(*)`. `git ls-files` SHALL быть разрешён и в профилях `claude`/`opencode`, а промпты SHALL напоминать брать `|` в кавычки (`rg -n "a|b"`).

#### Scenario: Read-only ревью agy 1.6.1 без предупреждений и с блокировкой записи
- **WHEN** конвейер запускает ревью или валидацию через транспорт `agy` (а также `claude` или `opencode`)
- **THEN** в `--settings` `agy` отсутствуют `unsandboxed(*)`, заданы `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "request-review"`, во всех трёх транспортах ревьюера разрешён `git ls-files` (наряду с `diff/log/show/status/grep`), промпты напоминают брать `|` в кавычки, а команды модификации отклоняются

### Requirement: Однократный повтор транзиентных сбоев ревьюеров
Ревьюеры (`agy`, `claude`, `opencode`, `dual`) SHALL сохранять ошибки и делать 1 повтор (`<tag>-retry.*`, `RETRY_PAUSE`, `retries += 1`) на транзиентном сбое (5xx/сеть, `FAILED_PRECONDITION`, пустой `SUCCESS`, обрыв без `NON_TRANSIENT_ERR_RE`, деградация каталога `agy`: `Available models:` ≤ 2 или их отсутствие при `num_turns == 0`). Квота, авторизация, бюджет, `denied_actions` и `-fmt` не повторяются; при `denied_actions` по `command` в `agy` SHALL идти до 2 recovery-догонов (`<tag>-recover-N.raw.json`).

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
