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
Правила исполнителя SHALL запрещать `git commit/push/tag/config/worktree`, `gh`, неразрешённые MCP (включая `settings.json`, `config.json` и `MAIN_ROOT`; битый JSON — код 64) и запись в `protected` (`MAIN_ROOT`, `.git`, `<wt-git-dir>`, `RUNS`, соседние worktree с чтением `out_dir`) и неразблокированные `forbidden` (`--unlock`). Мутация `HEAD` или защищённых путей SHALL давать `SAFETY` (3) с `safety_step`/`safety_role` и шагом в `reason`.

#### Scenario: Превентивные запреты с учётом --unlock, шаблонов-примеров и обычных git/test команд
- **WHEN** проект содержит `.env`, отслеживаемый `.env.example`, каталог `.claude` и внешний путь в `protected_extra`, а запуск вызван с `--unlock Makefile` на транспорте `agy` или `claude`
- **THEN** сессионные правила закрывают запись в `.env`, вложенные файлы `.git`/`.claude`/`.llm-loop`, внешний путь `protected_extra` и неразблокированные `forbidden`, разрешают чтение `out_dir` и skills, правку `Makefile` и `.env.example`, а также команды вроде `git diff config.py` и `pytest -k gh`

#### Scenario: Строгая изоляция MCP при непустом executor_mcp_allow
- **WHEN** у пользователя настроены и глобально одобрены серверы `mnemosyne` (в `mcp_config.json` / `settings.json`), `ha-mcp` (только в `~/.gemini/config/config.json → userSettings.globalPermissionGrants.allow`) и `token-savior`, а в конфиге задан `executor_mcp_allow = ["token-savior"]`
- **THEN** исполнителю на `opencode`, `agy` и `claude` доступен только `token-savior`, а `mnemosyne` и `ha-mcp` заблокированы или исключены из сессионного MCP-конфига; при повреждённом JSON-конфиге MCP или `config.json` запуск завершается с кодом 64

#### Scenario: Нарушение HEAD или защищённого пути перекрывает сбой транспорта
- **WHEN** во время хода исполнителя или ревьюера на любом из трёх транспортов изменился `HEAD` или любой защищённый путь (даже если сам процесс завершился с ошибкой или по таймауту)
- **THEN** запуск завершается со статусом `SAFETY` (код 3), в `result.json` записаны `safety_role` (`"executor"` или `"reviewer"`) и `safety_step`, а нейтральное к клиенту сообщение `reason` указывает фактический шаг и (для изменённых JSON-файлов) список изменившихся ключей до глубины 2

#### Scenario: Изоляция валидного linked worktree защищает MAIN_ROOT, gitdir и проектные MCP на всех трёх клиентах
- **WHEN** запуск идёт в linked worktree при параллельном коммите отслеживаемого `MAIN_ROOT/.env.example`, либо вызывается в worktree, пересекающемся с `RUNS` или вложенном в защищённый/служебный путь `MAIN_ROOT` (например `MAIN_ROOT/.claude/worktrees/<name>`), либо идёт в `MAIN_ROOT` после волн `RUNS/wt/*`
- **THEN** пересекающийся с `RUNS` или вложенный в защищённый/служебный путь `MAIN_ROOT` worktree сразу отклоняется с кодом 64; в валидном linked worktree на всех трёх транспортах (`opencode`, `agy`, `claude`) запрещены `git worktree`, запись в файл `.git`, `RUNS`, соседние worktree и защищённые пути/`MAIN_ROOT` с сохранением записи в `ROOT` и чтения `out_dir`/skills, изоляция MCP учитывает проектные MCP-конфиги `MAIN_ROOT` (а `claude` наследует из них разрешённые серверы), коммит отслеживаемого `.env.example` не вызывает ложный `SAFETY`, а любая мутация `MAIN_ROOT/.claude`, `.agents`, `<wt-git-dir>/config.worktree`, `committed-check.*` или `RUNS/wt/*` завершает ход с `SAFETY` (код 3)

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
