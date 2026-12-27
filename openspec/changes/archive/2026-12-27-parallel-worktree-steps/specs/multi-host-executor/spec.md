# Spec Delta

## MODIFIED Requirements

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
