[← README](../README.md) · [Конфигурация](configuration.md) · **Безопасность** · [Артефакты](artifacts.md) · [A/B](ab-replay.md) · [Шаблон задания](task-template.md)

# Модель безопасности и её границы

[Два уровня защиты](#два-уровня-защиты) · [Контроль дерева и SHA-256](#контроль-дерева-head-и-sha-256) · [Запреты по клиентам](#превентивные-запреты-по-клиентам) · [MCP и песочницы](#изоляция-mcp-и-песочницы-ос) · [Read-only ревьюер](#изоляция-ревьюера-и-read-only-git) · [Процессы и окружение](#процессы-сессии-и-окружение) · [Ограничения](#известные-ограничения)

---

## Два уровня защиты

Защита исполнителя на всех трёх клиентах (`opencode`, `agy`, `claude`) не опирается на промпт: превентивные запреты клиента всегда страхуются пост-проверкой `check_guards`.

```mermaid
flowchart LR
    Env["child_env() + запреты клиента + MCP allowlist"] --> Turn["Ход исполнителя / ревьюера"]
    Turn --> Kill["Убийство фоновых процессов (LLM_LOOP_TURN)"]
    Kill --> Guards{"check_guards: HEAD, SHA-256, forbidden"}
    Guards -- "всё чисто" --> Next(["Дальше по циклу"])
    Guards -- "нарушение" --> Safety(["SAFETY (код 3)"])
```

> [!IMPORTANT]
> Превентивные запреты в shell можно обойти косвенно (например, скриптом на Python), поэтому окончательная линия защиты на всех клиентах — обязательная пост-проверка `check_guards`.

---

## Контроль дерева, `HEAD` и SHA-256

### 1. Снимок дерева и целостность коммита
- Снимок дерева собирается во временном индексе (`git write-tree`): ревьюер видит ровно изменения задачи, рабочий индекс проекта не трогается.
- `llm-loop commit` коммитит только файлы запуска и только если дерево не изменилось после ревью. Переименование через `git mv` в индексе допустимо, чужие staged-файлы — нет.

### 2. Контроль `HEAD`
- `HEAD` сверяется до и после каждого хода исполнителя и ревьюера. Любой самовольный `git commit` → `SAFETY` (код `3`).

### 3. Защищённые пути (контроль SHA-256)

Пути в `.gitignore` не попадают в снимок дерева, поэтому их SHA-256 сверяется до и после каждого хода:

| Область | Защищённые пути |
|---|---|
| **Проект** | `.env*`, `.claude`, `.mcp.json`, `.git/hooks`, `.git/info` (включая `exclude`), `.git/config`, `opencode.json[c]`, `.opencode`, `.llm-loop.toml`, `.agents` + `protected_extra`; в linked worktree дополнительно хешируются относительные защищённые пути `MAIN_ROOT` (с учётом отслеживаемых шаблонов и `ORCHESTRATOR_FILES` на обоих корнях), файл `ROOT/.git` и `<wt-git-dir>/{config.worktree,commondir,gitdir}` |
| **Инструмент и журнал** | `ledger.jsonl`, `committed-check.{json,log}`, `*/result.json` и `*/state.json` верхнего `RUNS`; все поджурналы `RUNS/wt/*` при запуске в `MAIN_ROOT` (или только собственный `RUNS/wt/<wt-slug>/` при запуске в linked worktree); `bin/`, `skills/`, `.git/config`, `.git/hooks`, `.git/info` самого `llm-loop-coder` |
| **Глобальные конфиги** | `<review_skill>`, `llm-loop` и `llm-loop-epic` во всех каталогах skills (`~/.claude`, `~/.config/opencode`, `~/.gemini/config`, `~/.agents`), `~/.claude/settings.json`, `~/.claude/CLAUDE.md`, `~/.config/opencode`, статические настройки `agy` (`~/.gemini/antigravity-cli/settings.json`, `~/.gemini/config/config.json`, `~/.gemini/config/hooks.json`, `~/.gemini/config/mcp_config.json`; живые `brain`/`log`/`crashes` не хешируются) |

- **Размещение linked worktree (fail-closed, код `64`):** `run`, `commit` и `worktree` немедленно отклоняют linked worktree, который пересекается с `RUNS`, является предком `MAIN_ROOT` или вложен внутрь служебных/защищённых путей `MAIN_ROOT` (`.git`, `.llm-loop` и относительных записей `PROTECTED`, включая `MAIN_ROOT/.claude/worktrees/*`).
- **Защитные проверки `worktree_reflink_dirs`:** в `load_config()` выполняется синтаксическая валидация (код `64` на ведущий `/`, `\`, null-байты, `.`, компонент `..`, `.git`); во время `run --worktree` клонирование `cp -a --reflink=always` выполняется только при отсутствии симлинков в `src` и `dst`, отсутствующем `dst` и подтверждении `git check-ignore -q`. При сбое/не-CoW частичный `dst` удаляется хелпером `_rmtree_writable()` (при `chmod` пропускает симлинки, чтобы не трогать цели вне `<wt>`); после reflink всегда выполняется проверка чистоты `git status --porcelain` (даже при пустом `worktree_setup_cmd`), при грязном дереве слот откатывается (`EXIT_INFRA`).
- **Глобальный замок `serialize_checks = "global"`:** файл `<state_home>/checks.lock` открывается с `O_NOFOLLOW | O_CLOEXEC`; симлинк или ошибка открытия немедленно завершают запуск с `EXIT_SAFETY` (код `3`).
- **Внешние пути (`extra_read_paths` / `--read-path`):** каждый путь валидируется до запуска (и в `llm-loop epic` — до `RUNS.mkdir()` и ветвления по транспорту): код `64` возвращается на несуществующий путь в `--read-path` (отсутствующий путь из конфига `extra_read_paths` пропускается с предупреждением в `stderr`), а также на не-шаблонные `.env*`, `.git`, `/`, `~`, защищённые пути и конфиги клиентов/инструмента.
  - В **`llm-loop run`** проброс строго **на чтение** выполняется во все 3 транспорта **исполнителя** (`opencode`: read-only `external_directory` без `edit`; `agy`: `read_file(...)` без `write_file`; `claude`: `Read(//<путь>[/**])` без `Edit`/`Write`).
  - В **`llm-loop epic`** одиночные файлы и симлинки расширяются до `.parent` (и `resolve().parent` для симлинков) с **fail-closed валидацией всей записи**: пути внутри `ROOT` пропускаются тихо, а если любой производный `.parent`-кандидат нарушает инварианты (например `~/plan.md`, `../links/plan.md -> ~/plan.md`, симлинк через `~/.ssh` или `../plan.md` в `MAIN_ROOT.parent` с `MAIN_ROOT/.git`), вся запись пропускается с предупреждением в `stderr` без расширения прав. В отличие от read-only `llm-loop run`, во всех интерактивных транспортах оркестратора (`claude` `--add-dir=<dir>`, `opencode` `permission.external_directory` без `edit`-deny с записями `<dir>` и `<dir>/**`, `agy` `allowNonWorkspaceAccess: true`) проброшенные каталоги открываются на **чтение и запись без вложенных `<dir>/.git`/`.env*` deny-правил**.
- **Fail-closed нормализация UI-ключей `agy`:** для точных глобальных путей `~/.gemini/config/config.json` и `~/.gemini/antigravity-cli/settings.json` (включая симлинки с соблюдением лимита 32 МБ, но не одноимённые файлы проекта) JSON читается с коротким повтором (`3 × 25 мс` при конкурентной атомарной перезаписи UI) и сериализуется канонически (`sort_keys=True`) без белого списка чисто UI-полей:
  - `config.json` (`userSettings`): `contrast`, `enableNotificationsForSpecialEvents`;
  - `settings.json`: `colorScheme`, `lightColorScheme`, `darkColorScheme`, `showThinking`, `usageIndicators`, `pickerGrouping`, `queuedMessages`, `editorMode`, `altScreenMode`, `verbosity`, `seasonalThemesOff`, `useTerminalCursor`, `clearScrollbackOnResize`, `copyOnSelect`, `agentViewOnStart`.
  Все security-поля (`plugins`, `sidecars`, `globalPermissionGrants`, `permissions`, `statusLine`, `sandboxProxy`, `trustedWorkspaces`, `model`), неизвестные ключи, исчерпанный `OSError` и битый JSON остаются под строгим fail-closed контролем (`SAFETY` / сырые байты).

- **Fail-closed при симлинках и ошибках:** симлинк на файл хешируется вместе со ссылкой и целью (цель > 32 МБ → `SAFETY`); каталог-симлинк обходится с бюджетом файлов/байт/глубины и защитой от циклов (превышение бюджета или ошибка чтения → `SAFETY`, не `INFRA`).
- **Приоритет `SAFETY`:** изменение защищённого пути перекрывает любой сбой исполнителя (падение клиента, прерывание). В `result.json` сохраняются `safety_step` и `safety_role` (`"executor"` / `"reviewer"`), а `reason` указывает фактический шаг и (для изменённых JSON-файлов ≤ 256 КБ) список изменившихся ключей до глубины 2 (или `(невалидный JSON)` / `(создан)` / `(удалён)`). Конвейер не отличает правку исполнителя от параллельного процесса.
- **Исключения:** `.claude/scheduled_tasks.lock` не хешируется (пишется Claude Code для `ScheduleWakeup`/cron); отслеживаемые git шаблоны под glob-путями (`.env.example`, `*.sample`, `*.template`, `*.dist`) не защищаются — их правки идут в diff и проходят ревью.

### 4. Область правок (`forbidden`, `forbidden_ignore` и `--scope`)
- Оба списка проверяются по diff после каждого хода и передаются исполнителю в промпт с правилом «отказ инструмента не обходить, а писать „нужно решение“».
- Правка `forbidden` без `--unlock` → **`SAFETY`** (код `3`).
- `forbidden_ignore` (по умолчанию `["**/vendor/**", "**/third_party/**"]`) исключает вендорные деревья из `anywhere`-матчинга `forbidden` (шаблоны без `/`, например `Dockerfile`, `Makefile`) на всех трёх транспортах (`opencode`, `agy`, `claude`) и в `check_scope()`, сохраняя путевые правила (`/` в шаблоне) и `protected`.
- Выход за `--scope` → **`OPEN`** (код `1`): область задаёт постановщик задачи, ревьюер видит `out_of_scope` и оценивает, нужны ли эти правки.

---

## Превентивные запреты по клиентам

| Клиент | Режим запуска | Что разрешено | Что заблокировано |
|---|---|---|---|
| **`opencode`** | `opencode run --standalone` | Инструменты правки и shell в рамках проекта, доступ к `out_dir` и глобальным skills через `permission.external_directory` (в `opencode` это правило открывает `out_dir` целиком — при этом все записи/чтения артефактов самим конвейером защищены `O_NOFOLLOW`, а подмена `out_dir` симлинком блокируется `protected_state()`; `<review_skill>`, `llm-loop` и `llm-loop-epic` закрыты в `external_directory` и дополнительно гарантируются `check_guards()`, а явная абсолютная запись в `protected_extra`, покрывающая каталог skills или его предок, не перекрывается `allow`) | `git commit/push/tag/config/worktree/-c/--config-env`, `gh *`, правка `protected`/`forbidden` (кроме `--unlock`), файла `.git` и вложенных в `ROOT` соседних worktree, внешние пути (`RUNS`, `MAIN_ROOT`, `<wt-git-dir>`, соседние worktree, `<review_skill>`, `llm-loop`, `llm-loop-epic`, абсолютные `protected`) через `permission.external_directory`, все MCP (`<srv>_*` кроме `executor_mcp_allow`), `execute` (Code Mode) |
| **`agy`** | `--input-format stream-json --output-format stream-json` *(без `--dangerously-skip-permissions` и `unsandboxed(*)`)* | При `agy_sandbox = false`: `agentMode: ""`, `enableTerminalSandbox: false`, `toolPermission: "request-review"`, `command(*)`; при `agy_sandbox = true`: `--sandbox`, `agentMode: ""`, `enableTerminalSandbox: true`, `toolPermission: "proceed-in-sandbox"` без `command(*)`; в обоих режимах — `write_file(<ROOT>)` (с приоритетом `Deny > Ask > Allow` над запрещёнными путями), чтение `out_dir`, глобальных skills и `mcp(<srv>/*)` из `executor_mcp_allow` | `git commit/push/tag/config/worktree/-c/--config-env` (литералы + RE2-regex с учётом глобальных флагов `git`, не задевая `git diff config.py` и `git log --grep "fix commit"`), `gh`, `read_url`/`execute_url`/`download_url`, запись в `protected`/`forbidden`, файл `.git`, `RUNS`, `MAIN_ROOT`, `<wt-git-dir>`, соседние worktree и глобальные `<review_skill>`/`llm-loop`/`llm-loop-epic` (`locked_write_paths`) |
| **`claude`** | `-p --output-format stream-json --verbose --permission-mode dontAsk --setting-sources user --strict-mcp-config` | `Read,Edit,Write,Bash,Glob,Grep,Skill`, `Read` для `out_dir` и skills (`//<путь>/**`), `mcp__<srv>__*` из `executor_mcp_allow`; лимит `impl_budget_usd` | `Bash(git commit\|push\|tag\|config\|worktree\|-c\|--config-env:*)`, `Bash(gh:*)`, `WebFetch`, `WebSearch`, `NotebookEdit`, `Edit`/`Write` по `protected`/`forbidden`, файлу `.git`, `RUNS`, `MAIN_ROOT`, `<wt-git-dir>`, соседним worktree, глобальным `<review_skill>`/`llm-loop`/`llm-loop-epic` (`locked_write_paths`) и `executor_deny` |

---

## Изоляция MCP и песочницы ОС

### Строгая изоляция MCP (`executor_mcp_allow`)
- По умолчанию запрещены **все** MCP-серверы (память, навигация, внешние сервисы).
- При непустом `executor_mcp_allow` доступны только перечисленные серверы:
  - в `agy` все остальные (включая глобально одобренные) явно добавляются в `permissions.deny`;
  - в `claude` отобранные серверы передаются через временный `--mcp-config` (`0600` вне `out_dir`, удаляется в `finally`, секреты не попадают в `argv` и артефакты) со `--strict-mcp-config`.
- **Наследование проектных MCP `MAIN_ROOT` в linked worktree:** все три клиента учитывают проектные MCP-конфиги `MAIN_ROOT` вместе с конфигами `ROOT` (`opencode`: `opencode.json[c]` и `.opencode/opencode.json[c]`; `agy`: `.agents/mcp_config.json` и `.agents/plugins/*/mcp_config.json`; `claude`: приоритет слияния `верхний mcpServers` < `projects[str(MAIN_ROOT)].mcpServers` < `MAIN_ROOT/.mcp.json` < `projects[str(ROOT)].mcpServers` < `ROOT/.mcp.json`).
- **Fail-closed:** повреждённый JSON MCP-конфига (`opencode.json`, конфиги/плагины `agy`, `settings.json`, `~/.gemini/config/config.json` → `userSettings.globalPermissionGrants.allow`, `~/.claude.json`, `.mcp.json` в `ROOT` или `MAIN_ROOT`) останавливает запуск с кодом `64` до создания `out_dir`.

### Опциональные песочницы ОС
- `agy_sandbox = true` — добавляет `--sandbox`, `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "proceed-in-sandbox"` без `"command(*)"` (в `agy 1.6.1` правило `"command(*)"` пробивает песочницу, а устаревшее `unsandboxed(*)` игнорируется и не используется). При `agy_sandbox = false` задаются `"agentMode": ""`, `"enableTerminalSandbox": false`, `"toolPermission": "request-review"` с `"command(*)"`. В обоих режимах в `permissions.allow` передаётся `write_file(<ROOT>)` (иначе в headless-режиме при `agentMode: ""` правки файлов отклоняются), а `protected`/`forbidden` остаются заблокированы в `permissions.deny` (`Deny > Ask > Allow`).
- `claude_sandbox = true` — включает `sandbox.enabled = true`, `allowUnsandboxedCommands = false` в `claude`.
- Ключа `opencode_sandbox` нет (ошибка `64`), поэтому флаги удобно держать в `~/.config/llm-loop.toml` даже при сочетании с `opencode`.
- Разовое управление (например, если тулчейн падает при записи в `$HOME`-кэши): `LLM_LOOP_AGY_SANDBOX=0|1`, `LLM_LOOP_CLAUDE_SANDBOX=0|1` (для `agy` `=0` явно ставит `"enableTerminalSandbox": false`, перекрывая глобальный `settings.json`).
- В `agy 1.5.5+/1.6+` на хостах без поддержки Linux user namespaces режим `proceed-in-sandbox` откатывается на `request-review` (в headless-режиме shell-команды могут отклоняться); используйте `LLM_LOOP_AGY_SANDBOX=0`. `permissions.deny` и `check_guards` продолжают действовать.

---

## Изоляция ревьюера и read-only `git`

| Транспорт | Режим изоляции |
|---|---|
| **`claude`** | `--setting-sources user --strict-mcp-config`, только `Read/Grep/Glob/Skill` и `git diff/log/show/status/ls-files` |
| **`opencode`** | `--standalone` с deny-конфигом: правки, MCP, `execute`, `question`, `subagent` и сеть закрыты; shell — только `git diff/log/show/status/ls-files` |
| **`agy`** | `--input-format stream-json --sandbox` с read-only `--settings` (`Deny > Ask > Allow`), `read_file(*)`, `git diff/log/show/status/grep/ls-files`, `rg`, `grep`, `ls` (у `agy` нет встроенного Grep/Glob) и `allowNonWorkspaceAccess` для diff из журнала |

Вокруг **всех** транспортов (включая `claude -p` и `dual`) дополнительно сверяются `HEAD` и хеши защищённых путей (`check_guards`).

**Read-only обёртки `git` и `rg` в окружении ревьюера:**
- Модель ограничена `git diff/log/show/status/grep/ls-files` (плюс `rg`/`grep`/`ls` у `agy`); служебные read-only вызовы клиентов и хуков (`rev-parse`, `rev-list`, `remote get-url`, `worktree list`, `branch --show-current`, `ls-files`, `ls-tree`, `merge-base`, `cat-file`, `for-each-ref`, `show-ref`, а также строго read-only `symbolic-ref` с флагами `-q`/`--quiet`/`--short`/`--no-recurse` и ровно одним позиционным аргументом) пропускаются для распознавания git-проекта и работы read-only проверок.
- Из глобальных флагов `-c` разрешён только узкий белый список безопасных защитных/форматирующих пар (`core.fsmonitor=false`, `core.quotepath=false`, `diff.relative=false`, `log.showsignature=false`, `core.pager=cat`, `color.ui=false|never`), причём собственные `hardening`-флаги обёртки передаются в `git` **после** пользовательских глобальных флагов, сохраняя наивысший приоритет. Все прочие `-c`/`--config-env`, а также `--output`, `--ext-diff`, `--textconv`, `--no-index`, `--config`, `--exec-path`, `--git-dir=`, `--show-signature` и `-O`/`--open-files-in-pager` заблокированы; для `diff/log/show` принудительно добавляются `--no-ext-diff --no-textconv --no-pager` (для `grep` — `--no-textconv`), отключаются `core.fsmonitor`, `log.showSignature` и `gpg.*.program`.
- В `rg` запрещены `--pre`, `--pre-glob`, `--hostname-bin` и `-z`/`--search-zip` (на уровне обёртки и `permissions.deny` у `agy`), снимается `RIPGREP_CONFIG_PATH` и принудительно передаются `--no-config --no-pre --no-search-zip`.
- На границе разрешений клиента запрещены редиректы, пайпы, списки команд, подстановки и переводы строк (`>`, `<`, `|`, `;`, `&`, `` ` ``, `$`, `\n`, `\r`; у `agy` символ `|` разрешён только внутри сбалансированных кавычек ради альтернации в `rg`/`grep`, а любые незакавыченные `|`, побеги из кавычек и остальные метасимволы по-прежнему заблокированы), а из окружения вычищаются `GIT_CONFIG_*` и `GIT_EXTERNAL_DIFF` — защита от prompt-injected записи файлов, запуска внешних хелперов и чтения вне репозитория.

---

## Процессы, сессии и окружение

- **Очистка фоновых процессов (`LLM_LOOP_TURN`):** клиенты могут запускать отсоединённые shell-процессы. Все процессы хода получают метку `LLM_LOOP_TURN`; после хода (включая таймаут, сбой и прерывание) оставшиеся процессы убиваются по ней через `/proc` (работает на Linux, не распространяется на `shared_service` у `opencode`).
- **Сигналы:** `SIGTERM`/`SIGHUP` (остановка фоновой задачи, закрытие оркестратора) дают `INFRA` с записью `result.json`, как `Ctrl+C`; повторный сигнал игнорируется, чтобы не оборвать `check_guards`.
- **Прерванные сессии `opencode`:** аварийный ход `opencode` оставляет незавершённую сессию, которую фоновый сервис `opencode` при старте доделал бы сам без запретов и охраны. Поэтому конвейер экспортирует её в `<ход>.session.json` и удаляет (`--continue` импортирует обратно); при сбое удаления в логе печатается ручная команда. У `agy` и `claude` фонового демона нет.
- **Очистка окружения (`child_env()`) и stateless-контракт ролей:** из дочерних процессов всегда вычищаются `ANTIGRAVITY_*` (language server и CSRF-токен), все `CLAUDE_CODE_*` (включая `CLAUDE_CODE_OAUTH_TOKEN`), `CLAUDECODE`, метка автосжатия эпика, `OPENCODE_CONFIG_CONTENT`/`OPENCODE_CONFIG`, профиль `token-plan`, а также наследуемые `LLM_LOOP_RUN`, `LLM_LOOP_ROLE`, `LLM_LOOP_UNLOCK` и `LLM_LOOP_TURN` (поэтому `check_cmd` и `worktree_setup_cmd` получают чистое окружение). На ходах исполнителя (`executor_child_env`, все три транспорта `opencode`/`agy`/`claude`) выставляются `LLM_LOOP_RUN=1`, `LLM_LOOP_ROLE=executor`, `LLM_LOOP_TURN` и (при непустом `--unlock`) JSON-массив `LLM_LOOP_UNLOCK`; на ходах ревьюера (`reviewer_child_env`) — `LLM_LOOP_RUN=1` и `LLM_LOOP_ROLE=reviewer` без `LLM_LOOP_UNLOCK`; в `epic_child_env()` — `LLM_LOOP_ROLE=epic` без `LLM_LOOP_RUN`/`LLM_LOOP_UNLOCK`/`LLM_LOOP_TURN`. Вложенные мутирующие подкоманды (`llm-loop run`, `epic`, `commit`, `worktree rm`, `init`, `migrate`, `update`) при установленном `LLM_LOOP_TURN` немедленно отклоняются с `SAFETY` (код `3`).

---

## Известные ограничения

> [!WARNING]
> **Песочница не включена по умолчанию.** При `agy_sandbox = false` / `claude_sandbox = false` (и всегда для `opencode`) исполнитель работает под вашим Linux UID: может читать файлы, ходить в сеть и запускать произвольные shell-скрипты в обход превентивных правил клиента, включая доступ к соседним worktree и их простаивающим поджурналам `RUNS/wt/<other>/` (`check_guards` защищает верхний `RUNS`, `MAIN_ROOT` и собственный поджурнал `RUNS/wt/<wt-slug>/`, а также `green_run_for()`). Для жёсткой изоляции соседних worktree, их простаивающих поджурналов `RUNS/wt/<other>/` и недоверенного кода требуется включённая ОС-песочница (`agy_sandbox = true` / `claude_sandbox = true`) или контейнер/VM.

| Ограничение | Что происходит / как обходить |
|---|---|
| **`git mv` / `git add` в linked worktree под ОС-песочницей** | При `agy_sandbox = true` / `claude_sandbox = true` каталог `MAIN_ROOT/.git/worktrees/<id>` смонтирован read-only, поэтому `git mv` и `git add` внутри хода вернут `EROFS`. Обычные файловые операции в `ROOT` работают штатно, `GIT_OPTIONAL_LOCKS=0` выставляется в `child_env()` для всех дочерних процессов linked worktree (а также в read-only обёртке ревьюера и `worktree list`), а `snapshot_tree()` выполняется вне песочницы. |
| **Разрешённый MCP** | Инструменты сервера из `executor_mcp_allow` могут писать в обход файловых запретов (`check_guards` всё равно сработает после хода). `shared_service = true` отключает превентивные запреты `opencode`. |
| **Битый JSON MCP-конфига** | Комментарии/висячие запятые в `opencode.json`, `.opencode/opencode.json`, `~/.config/opencode/opencode.json` (а при непустом `executor_mcp_allow` — и в конфигах `agy`/`claude`) дают код `64` до создания `out_dir`. Дополнительные инструменты `opencode` добавляйте в `executor_deny`. |
| **Одобрение прав в Claude Code во время запуска** | Запись в `.claude/settings.local.json` меняет хеш → `SAFETY` (код `3`). Просто перезапустите. |
| **Нетрекаемые артефакты** | Файлы вроде `__pycache__`, отсутствующие в `.gitignore`, попадут в diff и коммит. Держите `.gitignore` в порядке. |
| **Язык промптов** | Промпты конвейера написаны по-русски; ревьюер отвечает на языке задания. |
