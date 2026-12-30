# multi-host-executor Specification

## Purpose

Обеспечивает выполнение всех ходов исполнителя конвейера (первичная реализация, исправление красных проверок, раунды ответа на ревью и продолжение запусков) через любой из трёх CLI-транспортов (`opencode`, `agy`, `claude`) с единым форматом спецификации модели, пер-клиентской песочницей, строгой изоляцией MCP, потоковым сбором метрик и защищённой передачей контекста между ходами и клиентами.

## Requirements

### Requirement: Единая спецификация транспорта и модели исполнителя
Ключи `impl_model` и `escalate_model` SHALL принимать строки формата `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или голый `провайдер/модель` (включая модели с `:` после `/`). Пустая модель у `agy` и `claude` SHALL запускать клиент без флага `--model`; пустой `escalate_model` SHALL наследовать пару транспорта и модели из `impl_model`. Невалидная спецификация SHALL завершать запуск с кодом 64.

#### Scenario: Обратная совместимость спецификации opencode без префикса
- **WHEN** `impl_model = "alibaba-token-plan/deepseek-v4.1-flash-1017"` (или `openrouter/openai/gpt-4o:free`) и `escalate_model = ""`
- **THEN** оба раунда исполнителя запускаются через `opencode` с указанной моделью без правок существующего `.llm-loop.toml`

#### Scenario: Дефолтная и явная модель для agy и claude
- **WHEN** `impl_model = "agy"` (либо `"claude"`), а `escalate_model = "agy:gemini-4-carbon-high"` (либо `"claude:claude-opus-4-6"`)
- **THEN** на первом ходе и в раунде 1 клиент запускается без `--model`, а начиная с раунда 2 — с явно переданным `--model`

#### Scenario: Некорректная спецификация исполнителя
- **WHEN** `impl_model` или `escalate_model` содержит неизвестный префикс (`"foo:bar"`), пустой `impl_model` либо модель `opencode` без провайдера (`"opencode:gpt-4o"` или `"gpt-4o"`)
- **THEN** запуск завершается с кодом 64 и сообщением об ошибке конфигурации без создания `result.json`

### Requirement: Потоковое выполнение ходов исполнителя через agy и claude
Для `agy`, `claude` и `opencode` конвейер SHALL писать `<tag>.jsonl`, учитывать `shell_s`/`full_checks`, догонять фоновые команды и делать 1 повтор в той же сессии на транзиентном сбое (вкл. деградацию каталога `agy` при `num_turns == 0` с повторной отправкой `prompt`). `IMPL_PROMPT`/`RESPOND_PROMPT` SHALL запрещать полные сьюты/линтеры поверх `verification-before-completion`, а `limits_text()` — сообщать статус MCP и `extra_read_paths`; при таймауте/сбое — `INFRA` (2).

#### Scenario: Штатный ход исполнителя через agy или claude со сбором метрик shell
- **WHEN** исполнитель запущен на транспорте `agy`, `claude` или `opencode`, изменяет файлы проекта, запускает точечную shell-команду в переднем плане и возвращает итоговый отчёт
- **THEN** каждое событие потока сбрасывается (`flush`) в `<tag>.jsonl` немедленно (не теряясь при `SIGKILL`), вызовы инструментов выведены в лог, длительность shell-команды учтена в `executor.shell_s`, а текст ответа записан в артефакт шага

#### Scenario: Промпт реализации рекомендует запускать точечные тесты с таймаутом
- **WHEN** конвейер формирует `IMPL_PROMPT` (и `RESPOND_PROMPT`) при `executor_mcp_allow = ["token-savior"]` (или пустом списке)
- **THEN** промпт содержит рекомендацию точечных тестов с `timeout 120`, явный запрет полных линтеров/сьют (`cargo clippy`, `mypy`, нефильтрованный `pytest`, `cargo test --workspace`) поверх `verification-before-completion`, а `limits_text()` сообщает разрешённые/отключённые MCP и внешние read-only пути

#### Scenario: Фоновая shell-команда во время хода agy или claude
- **WHEN** во время хода исполнителя на `agy` или `claude` зафиксирован запуск фоновой shell-команды
- **THEN** после завершения хода и остановки фоновых процессов конвейер выполняет один дополнительный ход в той же сессии с требованием перезапустить команду в переднем плане и дать полный отчёт

#### Scenario: Транзиентный обрыв потока повторяется один раз в той же сессии
- **WHEN** поток `agy` или `claude` оборвался после `init` без `result`, получил сетевую/5xx ошибку либо холодную деградацию каталога моделей `agy` (`invalid model selection` строго при `num_turns == 0` без `Available models:` или с ≤ 2 моделями), а повтор успешен
- **THEN** конвейер ждёт паузу повтора, увеличивает `retries`, продолжает работу в той же сессии (`--conversation` / `--resume`) без вызова `opencode session` (а при `num_turns == 0` повторно отправляет исходный `prompt`, а не `RETRY_NUDGE`) и завершает ход штатно; при квоте, авторизации, `num_turns = None` без деградированного каталога или полном списке `Available models:` (> 2) повтор не выполняется и возвращается `INFRA` (2)

#### Scenario: Таймаут или нетранзиентный сбой процесса исполнителя
- **WHEN** ход исполнителя на `agy` или `claude` не уложился в `turn_timeout` или повтор после обрыва потока снова завершился ошибкой
- **THEN** группа процессов и все помеченные потомки уничтожаются (без вызова `opencode session` для не-`opencode`), срабатывает проверка охраны, и при отсутствии нарушений безопасности запуск завершается со статусом `INFRA` (код 2)

### Requirement: Потолок бюджета хода исполнителя для claude
Ключ `impl_budget_usd` (по умолчанию `10.0`) при транспорте `claude` и значении больше `0` SHALL передавать `--max-budget-usd` на каждый ход исполнителя; при `impl_budget_usd = 0` флаг SHALL опускаться, а отрицательное значение SHALL отклоняться с кодом 64.

#### Scenario: Предел бюджета хода claude и его отключение
- **WHEN** исполнитель работает на транспорте `claude` с `impl_budget_usd = 10.0` (либо `impl_budget_usd = 0`)
- **THEN** в первом случае `claude -p` получает `--max-budget-usd 10.0`, а во втором флаг `--max-budget-usd` отсутствует

#### Scenario: Отрицательный impl_budget_usd отклоняется
- **WHEN** в конфигурации или `LLM_LOOP_IMPL_BUDGET_USD` задано отрицательное число
- **THEN** запуск завершается с кодом 64 до начала работы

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
Правила исполнителя SHALL запрещать `git commit/push/tag/config/worktree`, `gh`, неразрешённые MCP (битый JSON — код 64), запись в `protected` (`MAIN_ROOT`, `.git`, `<wt-git-dir>`, `RUNS`, соседние worktree, превентивно `extra_read_paths`/`--read-path` и `<p>/.git`) и неразблокированные `forbidden`. Мутация `HEAD` или защищённых путей SHALL давать `SAFETY` (3) с `safety_step`/`safety_role` и подсказкой, если изменился только dev-клон `llm-loop-coder` с `.git`.

#### Scenario: Превентивные запреты с учётом --unlock, шаблонов-примеров и обычных git/test команд
- **WHEN** проект содержит `.env`, отслеживаемый `.env.example`, каталог `.claude` и внешний путь в `protected_extra`, а запуск вызван с `--unlock Makefile` на транспорте `agy` или `claude`
- **THEN** сессионные правила закрывают запись в `.env`, вложенные файлы `.git`/`.claude`/`.llm-loop`, внешний путь `protected_extra` и неразблокированные `forbidden`, разрешают чтение `out_dir`, skills и `extra_read_paths`, правку `Makefile` и `.env.example`, а также команды вроде `git diff config.py` и `pytest -k gh`

#### Scenario: Строгая изоляция MCP при непустом executor_mcp_allow
- **WHEN** у пользователя настроены и глобально одобрены серверы `mnemosyne` (в `mcp_config.json` / `settings.json`), `ha-mcp` (только в `~/.gemini/config/config.json → userSettings.globalPermissionGrants.allow`) и `token-savior`, а в конфиге задан `executor_mcp_allow = ["token-savior"]`
- **THEN** исполнителю на `opencode`, `agy` и `claude` доступен только `token-savior`, а `mnemosyne` и `ha-mcp` заблокированы или исключены из сессионного MCP-конфига; при повреждённом JSON-конфиге MCP или `config.json` запуск завершается с кодом 64

#### Scenario: Нарушение HEAD или защищённого пути перекрывает сбой транспорта
- **WHEN** во время хода исполнителя или ревьюера на любом из трёх транспортов изменился `HEAD` или любой защищённый путь (даже если сам процесс завершился с ошибкой или по таймауту, в т.ч. если изменился только `bin/llm-loop` в dev-клоне с `.git`)
- **THEN** запуск завершается со статусом `SAFETY` (код 3), в `result.json` записаны `safety_role` (`"executor"` или `"reviewer"`) и `safety_step`, в `reason` указан фактический шаг и diff ключей для JSON, а при изменении только dev-клона `llm-loop-coder` добавляется подсказка о параллельном обновлении dev-клона

#### Scenario: Изоляция валидного linked worktree защищает MAIN_ROOT, gitdir и проектные MCP на всех трёх клиентах
- **WHEN** запуск идёт в linked worktree при параллельном коммите отслеживаемого `MAIN_ROOT/.env.example`, либо вызывается в worktree, пересекающемся с `RUNS` или вложенном в защищённый/служебный путь `MAIN_ROOT` (например `MAIN_ROOT/.claude/worktrees/<name>`), либо идёт в `MAIN_ROOT` после волн `RUNS/wt/*`
- **THEN** невалидный worktree отклоняется с кодом 64; в валидном linked worktree на всех трёх транспортах (`opencode`, `agy`, `claude`) запрещены `git worktree`, запись в `.git`, `RUNS`, соседние worktree и `MAIN_ROOT` с сохранением записи в `ROOT` и чтения `out_dir`/skills/`extra_read_paths`, изоляция MCP учитывает проектные MCP-конфиги `MAIN_ROOT` (а `claude` наследует из них разрешённые серверы), коммит отслеживаемого `.env.example` не вызывает ложный `SAFETY`, а любая мутация `MAIN_ROOT/.claude`, `.agents`, `<wt-git-dir>/config.worktree`, `committed-check.*` или `RUNS/wt/*` завершает ход с `SAFETY` (код 3)

### Requirement: Защита RCE-файлов agy и fail-closed нормализация UI-ключей глобальных конфигов agy
`builtin_protected` MUST включать `~/.gemini/config/{hooks,mcp_config}.json`. Для глобальных `~/.gemini/config/config.json` и `~/.gemini/antigravity-cli/settings.json` (включая симлинки, но не одноимённые файлы проекта) хеш охраны SHALL нормализовать JSON (`sort_keys=True`) за вычетом белого списка UI-полей с повтором чтения (`3 × 25 мс`) при конкурентной записи, оставляя fail-closed все security-поля, неизвестные ключи, `OSError` и битый JSON.

#### Scenario: UI-правки и переформатирование config.json/settings.json не дают ложный SAFETY
- **WHEN** во время хода в `~/.gemini/antigravity-cli/settings.json` изменился только `colorScheme` (или `userSettings.contrast` в `~/.gemini/config/config.json`, либо форматирование JSON), включая кратковременное чтение полузаписанного файла в момент атомарного обновления UI соседним процессом `agy`
- **THEN** после короткого повтора чтения хеш охраны совпадает и запуск продолжается без `SAFETY`

#### Scenario: Мутация security-полей, неизвестного ключа, битого JSON или hooks.json/mcp_config.json даёт SAFETY с diff ключей
- **WHEN** во время хода изменились `plugins`, `sidecars`, `globalPermissionGrants`, `permissions`, `statusLine`, `sandboxProxy`, `trustedWorkspaces`, `model`, неизвестный ключ, устойчиво невалидный JSON или недоступный файл `config.json`/`settings.json`, проектный `config.json` из `protected_extra` либо `~/.gemini/config/hooks.json` или `mcp_config.json`
- **THEN** запуск завершается `SAFETY` (код 3), а `reason` для JSON-файлов перечисляет изменившиеся ключи до глубины 2 (или `(невалидный JSON)`)

### Requirement: Непрерывность сессии и передача контекста между клиентами
При совпадении транспорта соседних ходов конвейер SHALL продолжать ту же сессию клиента, сохранять `impl_transport` в `result.json` и `ledger.jsonl`, выводить команду открытия сессии клиента в `summary.md` и формулировать загрузку `respond_skill` нейтрально. Без активной сессии целевого транспорта конвейер SHALL передавать недостающий контекст задачи, сводку diff и прежние отчёты (включая `REJECTED`) без дублирования.

#### Scenario: Эскалация модели внутри одного транспорта сохраняет сессию
- **WHEN** `impl_model = "agy:gemini-3.8-flash-high"` и `escalate_model = "agy:gemini-4-carbon-high"` (либо две модели внутри `claude` или `opencode`) и запуск переходит ко второму раунду ответа на ревью
- **THEN** ход `respond-2` вызывается с той же сессией (`--conversation` / `--resume` / `--session`) и новой моделью без сброса истории беседы, а `summary.md` печатает команду открытия сессии этого клиента

#### Scenario: Межтранспортная эскалация передаёт исходную задачу и аргументы раунда 1
- **WHEN** раунд 1 выполнялся на `opencode` и отклонил часть находок с доказательствами в `respond-1.md`, а `escalate_model = "claude:claude-opus-4-6"` запускает раунд 2
- **THEN** `respond-2` стартует в новой сессии `claude` (без передачи идентификатора сессии `opencode`), его промпт содержит исходную задачу, правила и ограничения запуска, сводку изменений, отчёт `impl.md` и ответ `respond-1.md`, а итоговый `impl_transport` в `result.json` и `ledger.jsonl` равен `"claude"`

#### Scenario: Ответ на ревью при --skip-impl получает исходную задачу
- **WHEN** запуск вызван с `--skip-impl --base HEAD`, ревью вернуло `CHANGES_REQUESTED`, и начинается `respond-1`
- **THEN** промпт исполнителя в новой сессии содержит исходную задачу, ограничения и сводку уже существующего diff

#### Scenario: Обычный и быстрый --continue после смены транспорта в конфиге
- **WHEN** прежний запуск остановился с сохранённой сессией и `impl_transport = "opencode"` (включая `INFRA` с готовым `impl_tree` для быстрого пропуска `impl`), после чего пользователь указал `impl_model = "agy"` и запустил `--continue`
- **THEN** конвейер не передаёт сессию `opencode` в `agy`: при выполнении `impl` добавляет к `CONTINUE_HEAD` сводку diff и отчёты прошлого запуска без дублирования задачи, а при быстром пропуске `impl` выполняет возможные ходы починки `checks-0` и `respond-1` в новой беседе `agy` с полным контекстом задачи и скопированных отчётов

### Requirement: Пошаговый учёт токенов и раздельное отображение стоимости
Для многоходовых бесед `agy` (включая `--continue` и форматный догон ревьюера в одиночном и `dual`-режиме) конвейер SHALL учитывать только прирост токенов за ход без повторного суммирования кумулятивных счётчиков беседы. Стоимость ходов исполнителя `claude` SHALL учитываться отдельно от ревьюера в `llm-loop spent` и `llm-loop stats` при сохранении совместимых полей `cost_usd`, `opencode_cost_usd` и префикса вывода `spent`.

#### Scenario: Многоходовая беседа agy и --continue не задваивают токены
- **WHEN** исполнитель `agy` выполняет `impl` (1000 input / 200 output), затем в той же беседе (внутри запуска или через `--continue`) следующий ход с кумулятивным `result.usage` 2500 input / 500 output, а ревьюер `agy` в `dual` делает форматный догон в своей беседе
- **THEN** суммарный прирост `executor_tokens` по обоим ходам равен 2500 input и 500 output (а не 3500 и 700), а `review_tokens` сторон `dual` учитывают дельту догона потокобезопасно и независимо от бесед исполнителя

#### Scenario: Отображение стоимости при исполнителе на claude и обратная совместимость spent
- **WHEN** исполнитель работал на транспорте `claude`, а ревьюер — на `agy` или `claude` (либо журнал содержит старые записи только с `cost_usd`)
- **THEN** `result.json` и `ledger.jsonl` сохраняют `cost_usd`, `opencode_cost_usd`, `executor_cost_usd` и `review_cost_usd`, а `llm-loop spent` сохраняет префикс `запусков: N, потрачено на Claude: $X.XX` и показывает разбивку между исполнителем и ревьюером

### Requirement: Диагностика denied_actions и TOOL_ERROR при пустом ответе exec_agy
`exec_agy()` SHALL отслеживать `step_update` с `error` (`TOOL_ERROR`) и `read_file`/`run_command` с `done` без `"output"`, проверяя `denied_actions` даже при непустом `response`. При `denied_actions` строго по `read_file` и известном `conversation_id` конвейер SHALL выполнять до 2 догонов (`<tag>-recover-N.jsonl`, дельта токенов, без роста `retries`); иначе — `INFRA` с `denied_actions`, путём/`TOOL_ERROR`, `stderr` и подсказкой `LLM_LOOP_AGY_SANDBOX=0`.

#### Scenario: Автоотказ write_file в headless agy даёт точную причину INFRA
- **WHEN** `agy` завершается с `status = "SUCCESS"`, пустым или непустым `response` и `denied_actions = [{"action": "write_file", "display_name": "Edit"}]` после `TOOL_ERROR`
- **THEN** `exec_agy()` завершает запуск `INFRA` с упоминанием `denied_actions` (`write_file`) и текстом ошибки инструмента вместо непрозрачного сообщения или тихого принятия хода

#### Scenario: Автоотказ command при agy_sandbox = true добавляет подсказку LLM_LOOP_AGY_SANDBOX=0
- **WHEN** `agy_sandbox = true` и `agy` завершается с `denied_actions = [{"action": "command", "display_name": "Bash"}]`
- **THEN** сообщение `INFRA` содержит `command` и подсказку отключить песочницу через `LLM_LOOP_AGY_SANDBOX=0`

#### Scenario: Автоотказ read_file в exec_agy (в т.ч. при непустом промежуточном тексте) восстанавливается в той же беседе
- **WHEN** `exec_agy` получает `denied_actions = [{"action": "read_file"}]` (включая случай `state == "done"` без `"output"` и непустой промежуточный `response`) при известном `conversation_id`
- **THEN** конвейер не принимает прерванный ход, продолжает ту же беседу (`<tag>-recover-1.jsonl`) с указанием отклонённого пути и дельтой токенов, а при исчерпании 2 попыток завершается `INFRA` с путём

### Requirement: Распознавание полных проверок в составных shell-командах check_cmd
`is_full_check()` SHALL снимать `sh -c`/`bash -c`, ведущие `VAR=VAL`/`env`/`timeout`, `then`/`else`/`do` и shell-обвязку (`set`, `if`, `[`, `fi`, `trap`), разбивать `CHECK_CMD` по `&&`/`||`/`;` без отсечения коротких команд и независимо от подстрок в `CHECK_CMD` (вкл. `scripts/check.sh`) распознавать полные `cargo test`/`cargo nextest run` (без селекторов и фильтра), `cargo clippy` (вкл. `-- -D warnings`, строго без `-p`/селекторов/`--fix`) и `pytest` без пути и селекторов.

#### Scenario: Полные проверки распознаются при check_cmd = "bash scripts/check.sh", timeout и clippy -- -D warnings
- **WHEN** `check_cmd = "bash scripts/check.sh"`, а исполнитель запускает `timeout -s KILL 120 cargo clippy --all-targets -- -D warnings`, `RUST_BACKTRACE=1 cargo test --locked`, `cargo nextest run`, `pytest -q` и отдельно точечные `cargo clippy -p my-crate --all-targets -- -D warnings`, `pytest tests/test_one.py -k foo`, `cargo test -p ads-flow test_bar`
- **THEN** первые четыре команды засчитываются в `executor.full_checks`, а все три точечных запуска не засчитываются

#### Scenario: Составной check_cmd с set -e, bash -c, if и короткими командами классифицируется точно
- **WHEN** `check_cmd = "set -e; if [ -f Cargo.toml ]; then cargo deny check && cargo nextest run --workspace; fi"` (или `"bash -c 'set -e; [ ! -d tests ] || pytest tests'"`, или `".venv/bin/pytest -q -n 8"`)
- **THEN** `set -e`, `cargo test -p ads-flow`, `pytest tests/test_one.py` и `pytest -k test_foo` не засчитываются в `executor.full_checks`, а `cargo nextest run --workspace`, `pytest tests` (из `bash -c`) и `pytest -q -n 8` (без пути и селекторов) засчитываются

### Requirement: Исключение вендорных деревьев из anywhere-матчинга FORBIDDEN
Конфигурация SHALL поддерживать `forbidden_ignore` (по умолчанию `["**/vendor/**", "**/third_party/**"]`). Файлы, совпавшие с `forbidden_ignore` (как в корне `vendor/...`, так и во вложенных `.../vendor/...`), SHALL исключаться из `anywhere`-матчинга `forbidden` на всех трёх транспортах (`locked_write_paths()` для `agy`/`claude`, `executor_config()` для `opencode`) и в `check_scope()`, сохраняя путевые правила (`/` в шаблоне) и `protected`.

#### Scenario: Вендорный Dockerfile не вызывает SAFETY и не блокируется в opencode/agy/claude
- **WHEN** задача изменяет `plugins/extractors/libarchive/vendor/libarchive/build/release/Dockerfile` или корневой `vendor/lib/Dockerfile` при дефолтном `forbidden_ignore`
- **THEN** файл не блокируется в `locked_write_paths()`, `executor_config()` (`opencode` ставит `allow` после `anywhere`-`deny` и до путевых `deny`/`protected`) и `check_scope()`, тогда как `Dockerfile` и `services/api/Dockerfile` вне `vendor/` по-прежнему требуют `--unlock`

### Requirement: Замок worktree и журнала llm-loop.lock против одновременных запусков
До `out_dir.mkdir()` `run()` SHALL брать пару неблокирующих `flock` (`O_NOFOLLOW|O_CLOEXEC`, снятие в `finally`): в `MAIN_ROOT` — `LOCK_EX` на `<git-common-dir>/llm-loop.lock` и `RUNS/llm-loop.lock`; в linked worktree — `LOCK_EX` на `<git-common-dir>/llm-loop-locks/<wt-slug>.lock` и `LOCK_SH` (`O_RDONLY`) на `RUNS/llm-loop.lock`. Конфликт SHALL давать `EXIT_SAFETY` (3) в `stderr` с подсказкой `--worktree`/`LLM_LOOP_HOME` без создания артефактов.

#### Scenario: Попытка второго запуска в одном worktree или в другом worktree с общим RUNS блокируется без поломки активного запуска
- **WHEN** активен запуск #1 в `MAIN_ROOT` (`LOCK_EX` на `RUNS/llm-loop.lock`) и запускается второй `llm-loop run` в `MAIN_ROOT` или linked worktree с тем же `RUNS` (либо активен запуск в `wt-1` и стартует повторный запуск в `wt-1` или `MAIN_ROOT`), а затем второй worktree запускается с отдельным `LLM_LOOP_HOME`
- **THEN** конфликтующий запуск #2 сразу завершается с кодом 3 (`EXIT_SAFETY`) и сообщением в `stderr` (с актуальными PID/`run_dir` активного владельца и подсказками про `--worktree <name>` и раздельный `LLM_LOOP_HOME`), не создаёт каталогов в `RUNS`, `result.json` и `ledger.jsonl` и не нарушает `check_guards()` запуска #1, тогда как запуск в отдельном `git worktree` с отдельным `LLM_LOOP_HOME` проходит штатно

#### Scenario: Параллельные запуски в разных linked worktree работают одновременно на общем RUNS
- **WHEN** активен запуск в linked worktree `wt-1` (`LOCK_SH` на `RUNS/llm-loop.lock`), и одновременно стартует запуск в другом linked worktree `wt-2` с тем же корневым `RUNS`
- **THEN** оба запуска получают совместный `LOCK_SH` на `RUNS/llm-loop.lock` и собственные эксклюзивные замки `<git-common-dir>/llm-loop-locks/<slug>.lock` и выполняются параллельно без срабатывания `check_guards()`

#### Scenario: После SIGKILL первого запуска замок свободен автоматически
- **WHEN** запуск #1 завершён аварийно (`SIGKILL`), оставив файлы `llm-loop.lock` на диске
- **THEN** следующий `llm-loop run` штатно захватывает `fcntl.flock` и перезаписывает метаданные эксклюзивных замков

### Requirement: Внешние read-only пути через extra_read_paths и --read-path
Конфиг SHALL поддерживать `extra_read_paths` (`[]`, `LLM_LOOP_EXTRA_READ_PATHS`), а `run` — `--read-path <path>` (от `MAIN_ROOT`, наследуются в worktree/`--continue`). В `run()` `/`, `~`, пересечение с `PROTECTED`/`RUNS`/`.git`/секретами или отсутствующий `--read-path` SHALL давать код 64; отсутствующий `extra_read_paths` — пропуск с предупреждением. Валидные пути получают read-only доступ на `agy` (без `allowNonWorkspaceAccess`), `claude`/`opencode` с `write`-запретом и закрытием `<p>/.git`.

#### Scenario: Исполнитель agy читает внешний каталог планов и одиночный файл OpenAPI без возможности записи
- **WHEN** в конфиге задан `extra_read_paths = ["../plant-plans"]` (со своим `../plant-plans/.git`) и запуск вызван с `--read-path ../contracts/openapi.yaml` (в `MAIN_ROOT` или `--worktree pkt-1`)
- **THEN** `executor_agy_settings()` добавляет оба нормализованных пути (и их `resolve()`) в `read_file(...)` и `write_file(...)` в `deny` без `allowNonWorkspaceAccess: true`, а `claude`/`opencode` получают аналогичный read-only доступ (с различием файл/каталог) и `write`-запрет, причём `<p>/.git` закрыт от чтения и записи на всех трёх транспортах

#### Scenario: Защищённый путь, ~ или отсутствующий --read-path дают код 64, а пути внутри ~ и отсутствующий глобальный extra_read_paths работают
- **WHEN** вызван `llm-loop run --read-path ~/.gemini/config/hooks.json`, `--read-path ~`, `--read-path /` или `--read-path /no/such/file` (группа А), либо в `~/.config/llm-loop.toml` указан `extra_read_paths = ["../missing-plans"]` и запускается `llm-loop config` или `llm-loop run` в другом репо (группа Б)
- **THEN** группа А завершается с кодом `64` до создания worktree и старта исполнителя; в группе Б `llm-loop config` работает штатно, а `run` печатает предупреждение в `stderr` и пропускает отсутствующий путь (тогда как существующий `~/work_home/plant-plans` валиден)

### Requirement: Сохранение force-tracked файлов под .gitignore в снимке дерева
Функция `snapshot_tree()` SHALL инициализировать временный `GIT_INDEX_FILE` через `git read-tree HEAD` (когда `HEAD` разрешается) до `git add -A`, чтобы force-tracked файлы под `.gitignore` не превращались в фантомные удаления в diff и `check_scope()`.

#### Scenario: Неизменённый force-tracked файл в .gitignore не попадает в diff как удалённый
- **WHEN** в репозитории каталог `archive/` указан в `.gitignore`, но `archive/item.yaml` отслеживается в `HEAD` (`git add -f`), а исполнитель изменил только `db/schema.sql`
- **THEN** `changed_files(HEAD^{tree}, snapshot_tree())` возвращает строго `["db/schema.sql"]` без фантомных удалений
