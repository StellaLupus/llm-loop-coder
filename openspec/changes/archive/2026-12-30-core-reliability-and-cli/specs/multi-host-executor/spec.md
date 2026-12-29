# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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
