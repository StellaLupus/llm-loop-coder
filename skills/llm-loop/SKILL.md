---
name: llm-loop
description: Отправить одну задачу исполнителю (OpenCode, Antigravity CLI или Claude Code), прогнать результат через независимое ревью (Claude, OpenCode или Antigravity CLI), вернуть ревью исполнителю (receiving-code-review) и провалидировать. Используй, когда пользователь просит сделать задачу через конвейер llm-loop, opencode+claude или «через ревью другой моделью». Для нескольких пунктов подряд с коммитами и PR — skill llm-loop-epic.
---

# llm-loop

Команда `llm-loop` (ставится `make install`, настройки проекта — `.llm-loop.toml` в корне репозитория).
Она сама делает все шаги; ты формулируешь задачу и разбираешь итог.

## Подготовка проекта (один раз)

`llm-loop -C <repo> init` создаёт `.llm-loop.toml` (команду проверок `check_cmd` угадывает по файлам проекта,
а для Rust-проектов на Btrfs/XFS автоматически прописывает `worktree_reflink_dirs = ["target"]`) и
добавляет `.llm-loop/` в `.gitignore` (там только записки оркестратора: `epic.md`, `pr.md`). Без `check_cmd` запуск
откажет (код 64). Проверить эффективный конфиг, `forbidden` и CoW-подсказку можно командой
`llm-loop -C <repo> config [--json]`. Журнал запусков лежит вне проекта: его каталог печатает `llm-loop -C <repo> home`.
Глобальный флаг `-C <dir>` работает перед любой подкомандой (`run`, `show`, `config`, `commit`, `leftovers`,
`stats`, `spent`, `worktree`, `home`, `init`, `epic`, `migrate`) и избавляет от `cd <dir> && llm-loop ...`.

## Запуск

1. Сформулируй задачу для исполнителя самодостаточно (он стартует без контекста): что сделать (один пункт
   или пакет из 2–4 связанных пунктов OpenSpec с выборочными чекбоксами `<relpath>:<line>`, переведёнными из
   абсолютных путей `trackingFiles`), какие
   файлы и документы читать, критерии готовности, чего не делать. Запиши в файл в scratchpad
   (образец — `docs/task-template.md` в репозитории llm-loop-coder).
2. Дерево должно быть чистым (иначе код 3). Запусти в фоне (цикл идёт десятки минут):
   `llm-loop -C <repo> run -f <файл> [--rounds 2] [--scope 'GLOB'] [--read-path <путь>] [--unlock 'GLOB']`
   (для задания из файла можно использовать `-f` или `--task-file`).
   Glob-маски в `--scope` и `--unlock` всегда оборачивай в одинарные кавычки (`--scope 'dir/**'`), чтобы shell
   не разворачивал их до передачи в CLI. Для чтения внешних read-only спецификаций, OpenSpec Stores (включая
   dedicated checkout `openspec/.local/<id>`), `references[]` (`entry.root`) или `*-plans/tasks.md`
   вне репозитория используй `--read-path <путь>` (повторяемый флаг) или `extra_read_paths` в `.llm-loop.toml`
   (в `--scope` внешние `trackingFiles` не добавляй и отмечать в них чекбоксы исполнителю не поручай).
   В сессии Antigravity запускай **все** вызовы `llm-loop` с `BypassSandbox: true`, для фоновых запусков задавай
   `WaitMsBeforeAsync: 500` и `NotificationTimeoutSeconds: 2700` (для `run` пакетов) / `1800` (для `--review-only`
   гейтов), и **не** используй редиректы (`>`, `2>&1`, `2>/dev/null`), командные подстановки (`$(...)`) и
   сцепки команд (`&&`, `;`, `|`) с `llm-loop` — они ломают автоодобрение `command(llm-loop)`.
   Порядок шагов: ход исполнителя → проверки проекта (красные исполнитель чинит в той же сессии, до ревью) →
   ревью → при замечаниях ответ исполнителя, проверки и валидация (если проверки после ответа остались красными,
   запуск останавливается в OPEN без вызова валидатора). Полные проверки исполнителю не поручай. При
   `reuse_green_checks = true` любой режим запуска (`--review-only`, `--skip-impl`, `--continue`, обычный `run`)
   переиспользует прошлые зелёные проверки на том же дереве и той же `check_cmd`.
   Продолжение остановленного запуска (OPEN, INFRA, SAFETY после решения пользователя; правки остались в
   дереве): `llm-loop -C <repo> run --continue <RUN|name> [--note "пояснение"]` — продолжается в той же
   сессии (если транспорт исполнителя не менялся), с той же задачей, базой, `--scope` и `--unlock`.
   Короткое имя управляемого слота `<name>` автоматически разрешается в его последний запуск, а `--continue`
   сам переключается в worktree запуска до сверки `HEAD` и `check_cmd` (включая аварийный `SIGKILL` по `state.json`).
   При смене транспорта в конфиге (или при межтранспортной эскалации) стартует новая сессия целевого
   клиента с передачей контекста (исходная задача, ограничения, `git diff --stat` и прежние отчёты,
   включая `REJECTED`, без дублирования). Для `INFRA`, для `OPEN` с `short_circuit == "flake_check"` (подтверждённый
   флейк, когда правка кода не нужна) либо для `SAFETY` строго на `review-1` с `safety_role == "reviewer"`,
   `checks_rc == 0` и `impl_tree == checks_tree` (после проверки изменившихся ключей в `reason`) при `rounds == 0`,
   **без `--note`** и при неизменившемся дереве повторный ход `impl` пропускается: для `flake_check` сразу
   перезапускается `checks-0`, а при уже зелёных проверках на этом дереве конвейер сразу переходит к ревью.
   Если продолжить нельзя (код 64) — новый запуск с `--allow-dirty --base HEAD`.
   Реализация уже в дереве — `--skip-impl --base HEAD`. Только ревью и проверки ветки —
   `--review-only --base <коммит>` (merge-base с main или начало серии; ревьюер получит
   список коммитов и `--stat`). Гейт идёт только на чистом дереве: сначала закоммить пункты, иначе SAFETY;
   его запуск не коммитят (после гейта коммит пункта — с позиционным аргументом: `llm-loop -C <repo> commit <RUN|name> -m "..."`).
   Если ревьюер просмотрел diff не целиком (`COVERAGE: partial` или строки
   нет), итог — OPEN: задача или ветка слишком велики для одного ревью, решает пользователь.
   Повторный гейт той же ветки после исправлений — `--review-only --after <каталог прошлого гейта>`
   (`--base` выводится автоматически из прошлого гейта; при явной передаче проверяется совпадение): ревьюер
   проверит закрытие прошлых находок и только новые изменения.
   Для параллельной работы над независимыми задачами используй управляемые worktree:
   `llm-loop -C <repo> run --worktree <name> -f <файл> [--scope 'GLOB' ...]` (см. ниже).
3. Не поллить. По завершении посмотри сводку через `llm-loop -C <repo> show [RUN|name] [--json]` или прочитай
   `result.json` из каталога запуска (путь печатает сам запуск; журнал — `llm-loop -C <repo> home`): текстовый
   `show` печатает статус, причину, общее время, стоимость (`cost_usd` с разбивкой exec/review), токены,
   `open_findings`, `leftover_findings`, пути к артефактам и следующую команду, а полные поля (включая
   `responses`, `impl_transport`, пошаговые `timings`, `recover_count` — число восстановительных догонов `agy`)
   выводятся в `--json` / `result.json`; при необходимости читай `review-*.md` / `validate-*.md`. В `summary.md` печатается клиентская команда открытия
   сессии (`opencode -s <id>`, `agy --conversation <id>` или `claude --resume <id>`).
   Коды: 0 PASS, 1 не закрыто, 2 сбой opencode/claude/agy или таймаут, 3 нарушение безопасности,
   64 неверные аргументы или конфиг.
4. Отчёт пользователю: вердикт, что нашёл ревьюер, что исполнитель исправил и что отклонил, состояние
   проверок. Текст находок, оставшихся после PASS, — `llm-loop -C <repo> leftovers <RUN|name>` (для сводки по
   серии запусков: `llm-loop -C <repo> leftovers --summary [--committed-only] [--no-gates] [--since ...]`).
   Если не PASS — перечисли оставшееся и не дорабатывай сам без запроса. Коммит —
   `llm-loop -C <repo> commit [<RUN|name>] -m "..."` (только по просьбе пользователя), без `Co-Authored-By`;
   для OPEN по решению пользователя — `llm-loop -C <repo> commit [<RUN|name>] --accept-open --reason "..." -m "..."`.
   Правки вне `--scope` — OPEN со списком файлов (`out_of_scope`), а не SAFETY. Покажи пользователю их diff
   и оценку ревьюера; по его решению — `llm-loop -C <repo> commit [<RUN|name>] --accept-open --reason "..." -m "..."` или
   `llm-loop -C <repo> run --continue <RUN|name> --note "верни …"`.

## Что нужно знать

- **Транспорты и модели исполнителя (`impl_model`, `escalate_model`):** поддержаны `opencode`, `agy` и `claude`.
  Единый формат спецификации: `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или голый
  `провайдер/модель` (для `opencode`, включая модели с `:` после `/`). Пустая модель у `agy` и `claude`
  запускает клиент с моделью по умолчанию (без `--model`); пустой `escalate_model` равен `impl_model`.
  Полный цикл (`epic_transport`, `impl_model`, `review_transport`) можно вести целиком на `agy`
  (`impl_model = "agy"`, `review_transport = "agy"`, `epic_transport = "agy"`) или целиком на `claude`
  (`impl_model = "claude"`, `review_transport = "claude"`, `epic_transport = "claude"`), либо задать
  межтранспортную эскалацию (например `impl_model = "agy"`, `escalate_model = "claude:claude-opus-4-6"`).
  Внутри одного транспорта все ходы продолжают ту же сессию (`--session` / `--conversation` / `--resume`);
  при межтранспортной эскалации или `--continue` со сменой транспорта запускается новая сессия целевого
  клиента с передачей контекста (исходная задача, ограничения, `git diff --stat` и прежние отчёты,
  включая `REJECTED`) без дублирования.
- **Профили, песочница и MCP исполнителя:** на всех трёх клиентах (`opencode`, `agy`, `claude`) до запуска и после хода действуют
  запреты `git commit/push/tag/config/worktree`, `git -c`, `git --config-env`, `gh` и правки защищённых и неразблокированных `forbidden`
  путей (кроме отслеживаемых шаблонов вроде `.env.example`):
  - `opencode`: `opencode run --standalone` с запретом `execute` (Code Mode); `shared_service = true`
    возвращает общий сервис opencode без запретов.
  - `agy`: запускается без `--dangerously-skip-permissions` (`permissions.deny`, `write_file(<ROOT>)` и чтение `out_dir` и
    глобальных skills); при `agy_sandbox = true` задаются `--sandbox`, `"agentMode": ""`, `"enableTerminalSandbox": true`,
    `"toolPermission": "proceed-in-sandbox"` без `"command(*)"` (в `agy 1.5.5+/1.6+` на хостах без Linux namespaces
    `proceed-in-sandbox` откатывается на `request-review` — тогда разово `LLM_LOOP_AGY_SANDBOX=0`); при
    `agy_sandbox = false` задаются `"agentMode": ""`, `"enableTerminalSandbox": false`, `"toolPermission": "request-review"`
    с `"command(*)"`. `permissions.deny` и `check_guards` продолжают действовать.
  - `claude`: `claude -p --permission-mode dontAsk --strict-mcp-config`, `--disallowedTools` на
    `git`/`gh`/сеть/защищённые и запрещённые пути; `claude_sandbox = true` включает `sandbox.enabled = true`
    и `allowUnsandboxedCommands = false`; `impl_budget_usd` (по умолчанию `10.0`, `0` — без `--max-budget-usd`,
    отрицательное значение — код 64) задаёт потолок хода.
  - **Строгая fail-closed изоляция `executor_mcp_allow`:** по умолчанию запрещены все MCP-серверы; при
    непустом списке на всех трёх клиентах разрешаются только перечисленные (в `opencode` остальные `<сервер>_*`
    и `execute` в `deny`, в `agy` остальные серверы из `mcp_config.json`/плагинов/`settings.json`/
    `~/.gemini/config/config.json` (`userSettings.globalPermissionGrants.allow`) попадают в
    `permissions.deny`, в `claude` только разрешённые передаются во временном `0600` `--mcp-config` под
    `--strict-mcp-config`). Битый JSON MCP-конфига или `config.json` завершает запуск с кодом 64 до создания `out_dir`.
  - **Разовое управление песочницей:** `LLM_LOOP_AGY_SANDBOX=0` / `LLM_LOOP_CLAUDE_SANDBOX=0` отключает
    песочницу на один запуск (и `=1` — включает), не меняя `.llm-loop.toml`.
- Ревьюер видит только чтение, `git diff/log/show/status` (у `agy` также read-only поиск `git grep`, `rg`, `grep`, `ls`
  через защитные обёртки, поскольку у `agy` нет встроенного Grep/Glob) и не наследует разрешения проекта.
  Транспорт — `claude -p` (`review_transport = "claude"`), opencode с read-only конфигом
  (`review_transport = "opencode"`, `review_model = провайдер/модель`, например `alibaba-token-plan/glm-5.3` —
  другое семейство, чем исполнитель), Antigravity CLI в песочнице (`review_transport = "agy"`,
  `review_model` пусто — модель клиента) или парное ревью (`review_transport = "dual"`,
  `review_models = [спецификация1, спецификация2]` другого семейства, чем исполнитель; спецификации
  `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или голый `провайдер/модель`): два
  независимых ревьюера параллельно, вердикт по OR, покрытие худшее, находки сквозняком с пометкой
  «подтверждено двумя»; валидация PASS = оба PASS. Отказ стороны — INFRA с именем стороны, без тихой
  деградации до одного ревьюера. Исполнитель получает merged-ревью (`review-1.md`); стороны — `review-1-a/b.md`,
  `review_sides` в result.json.
  Для эскалации гейтов без смены конфига используется `gate_review_models` (1 спецификация или пара различных
  для `dual`): применяется на всех `--review-only` запусках (включая цепочки `--after`), не влияя на обычные
  задачи. Разово отключить эскалацию гейта можно через `LLM_LOOP_GATE_REVIEW_MODELS=""`.
- **Управляемые worktree (`llm-loop run --worktree <name>` и `llm-loop worktree`):**
  - Требуется `git >= 2.40` (проверяется на старте до траты токенов, иначе код 2). Из чистого основного
    репозитория `llm-loop -C <repo> run --worktree <name> -f <файл> [--scope 'GLOB' ...]` (ASCII-имя по `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`,
    несовместимо с `--continue`/`--review-only`) создаёт detached worktree вне репозитория и вне журнала:
    `<state_home>/worktrees/<repo-slug>/<name>/<repo-name>`, при создании выполняет CoW-клонирование
    игнорируемых каталогов сборки из `worktree_reflink_dirs` (`cp -a --reflink=always`, например `["target"]`
    на Btrfs/XFS; при недоступности CoW пропускает без падения) и `worktree_setup_cmd`
    (если задан; с `LLM_LOOP_MAIN_ROOT` и `LLM_LOOP_WORKTREE=<name>`, при ошибке или грязном дереве откатывает
    слот с кодом 2) и пишет артефакты в иммутабельный поджурнал `RUNS/wt/<name>/<stamp>-<name>/`.
    Тяжёлые проверки `check_cmd` между параллельными слотами сериализуются через `serialize_checks = true`
    (внутри репозитория) или `serialize_checks = "global"` (глобальный замок `<state_home>/checks.lock` между
    всеми репозиториями; ожидание очереди пишется в `timings.checks_wait` / `checks_commit_wait` и `llm-loop stats`).
  - Подкоманда `llm-loop -C <repo> worktree [list|rm <name|RUN>]` показывает живой статус управляемых слотов
    (`ACTIVE`/`IDLE`), последний запуск и готовую следующую команду, а `worktree rm <name|RUN>` безопасно
    удаляет неактивный управляемый слот (ручные worktree не трогает, активный слот → код 3).
  - Короткое имя слота `<name>` разрешается в его последний запуск в `show <RUN|name>`, `run --continue <RUN|name>` (с
    автоматическим переключением в worktree слота до сверки `HEAD` и `check_cmd`), `commit <RUN|name>`,
    `leftovers <RUN|name>` и `worktree rm <name|RUN>`.
  - **Кросс-worktree посадка («Verify-in-Worktree, Apply-to-Main»):** управляемые слоты коммитятся строго из
    чистого основного репозитория командой `llm-loop -C <repo> commit <RUN|name> -m "..."` (вызов изнутри слота → код 64).
    Первый слот сажается без повтора проверок; последующие при сдвинувшемся `HEAD` собирают объединённое
    дерево через `git merge-tree --write-tree` (с детерминированным сведением монотонных чекбоксов
    `- [ ] ` → `- [x] ` в `*.md` и отказом `OPEN` на пересечениях кода), прогоняют `checks-commit` внутри
    тёплого worktree без загрязнения основного репозитория, атомарно коммитят в основную ветку, удаляют
    управляемый слот и при свободном замке `RUNS` обновляют кэш `RUNS/committed-check.{json,log}` (его
    переиспользует финальный гейт). Ручные пользовательские worktree коммитятся строго локально внутри себя.
- **Песочница `agy`.** В сессии Antigravity терминальная песочница монтирует домашние каталоги read-only
  (`EROFS`) и режет сеть. Запускай все вызовы `llm-loop` (включая `llm-loop run --worktree <name>`,
  `llm-loop worktree`, `llm-loop commit`), `openspec` (для OpenSpec Stores и глобального конфига OpenSpec
  вне workspace), `git commit/push` и `gh pr` вне песочницы (`BypassSandbox: true`
  или правила `command(llm-loop)`, `command(openspec)`, `command(git commit)`, `command(git push)`, `command(gh pr)`); чтение
  `git status/diff/log` можно оставить в песочнице.
- Защищённые пути (`.env*`, `.claude`, `.agents`, `.mcp.json`, `.git/hooks`, `.git/info`, `opencode.json`, `.opencode`, `.llm-loop.toml`, сам инструмент, глобальные настройки
  и skills всех трёх клиентов) сверяются по sha256 до и после хода исполнителя; нарушение — код 3.
  Отслеживаемые git шаблоны под этими glob-путями (`.env.example`, `*.sample`, `*.template`, `*.dist`) не защищены:
  их правка видна в diff и проходит ревью, `--unlock` для них не нужен. Защищены `.env` и не-шаблонные `.env.*`
  (`.env.local`, `.env.production`), а также шаблон, которого нет в git (перед запуском хватит `git add`).
  Если вы сами во время запуска одобрили разрешение в клиенте (Claude Code пишет его в `.claude/settings.local.json`,
  `agy` — в свои настройки), запуск остановится с кодом 3 — перезапустите. По той же причине во время запуска
  не ставь таймеры и не создавай worktree вручную (`ScheduleWakeup`, cron, `EnterWorktree` / ручной `git worktree`
  во время хода пишут в защищённые `.claude` и `.git/info`): управляемые слоты создаются только самим CLI через
  `llm-loop run --worktree <name>`.
- Настройки: `.llm-loop.toml` и переменные `LLM_LOOP_<КЛЮЧ>` (`CHECK_CMD`, `WORKTREE_SETUP_CMD`,
  `WORKTREE_REFLINK_DIRS`, `EXTRA_READ_PATHS`, `SERIALIZE_CHECKS`, `IMPL_MODEL`, `ESCALATE_MODEL`,
  `IMPL_BUDGET_USD`, `AGY_SANDBOX`, `CLAUDE_SANDBOX`, `REVIEW_MODEL`, `REVIEW_TRANSPORT`, `GATE_REVIEW_MODELS`,
  `REVIEW_TIMEOUT`/`CLAUDE_TIMEOUT`, `REVIEW_BUDGET_USD`, `TURN_TIMEOUT`, …).
  Полный список — в `docs/configuration.md` (и шаблоне `llm-loop -C <repo> init`), эффективные значения — `llm-loop -C <repo> config [--json]`.
