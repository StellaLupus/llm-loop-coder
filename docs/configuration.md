[← README](../README.md) · **Конфигурация** · [Безопасность](security.md) · [Артефакты](artifacts.md) · [A/B](ab-replay.md) · [Шаблон задания](task-template.md)

# Конфигурация, транспорты и оркестратор

[Слои конфига](#приоритет-и-слои-конфига) · [CLI-инспекция (`-C`, `config`, `show`)](#cli-инспекция--c-config-show) · [Ключи `.llm-loop.toml`](#все-ключи-llm-looptoml) · [Транспорты](#выбор-транспортов) · [Парное ревью](#парное-ревью-dual) · [Оркестратор (`epic`)](#оркестратор-llm-loop-epic) · [Alibaba Token Plan](#оркестратор-на-alibaba-token-plan)

---

## Приоритет и слои конфига

```text
умолчания  <  ~/.config/llm-loop.toml (глобальный)  <  .llm-loop.toml (проект)  <  LLM_LOOP_<КЛЮЧ>
```

- Опечатка в имени ключа завершает запуск с кодом `64` (а не молча игнорируется).
- Переменные окружения `LLM_LOOP_<КЛЮЧ>` перекрывают скалярные ключи обоих конфигов, а списковые переменные `LLM_LOOP_REVIEW_MODELS`, `LLM_LOOP_GATE_REVIEW_MODELS`, `LLM_LOOP_WORKTREE_REFLINK_DIRS` и `LLM_LOOP_EXTRA_READ_PATHS` принимают список через запятую или JSON-массив (пустая строка сбрасывает).
- В `git worktree` используется локальный `.llm-loop.toml` самого worktree (если он есть и отличается от основного репозитория), иначе проектный `.llm-loop.toml` берётся из `MAIN_ROOT`.

> [!TIP]
> Подписки, модели, таймауты и общие `impl_rules` удобно вынести один раз в `~/.config/llm-loop.toml` (или `$XDG_CONFIG_HOME/llm-loop.toml`). Тогда в репозитории достаточно оставить только `check_cmd` и проектные ограничения.

**Глобальный `~/.config/llm-loop.toml`:**
```toml
impl_model = "alibaba-token-plan/qwen4-max"
epic_endpoint = "token-plan"
review_transport = "dual"
review_models = ["kimi-code-plan-global/k3.1-pro", "alibaba-token-plan/glm-5.3"]
claude_timeout = 2400
impl_rules = ["Для изменения поведения сначала тест (skill test-driven-development)."]
```

**Проектный `.llm-loop.toml` (пример для Rust + OpenSpec):**
```toml
check_cmd = "make lint && make test"
worktree_reflink_dirs = ["target"]
impl_rules = ["Для изменения поведения сначала тест (skill test-driven-development)."]
forbidden_extra = ["openspec/specs/*"]
```

---

## CLI-инспекция (`-C`, `config`, `show`)

- **`llm-loop -C <dir> <подкоманда> ...`** — глобальный флаг рабочей директории перед любой подкомандой (`run`, `config`, `show`, `commit`, `leftovers`, `stats`, `spent`, `worktree`, `home`, `init`, `epic`, `migrate`); избавляет от `cd <dir> && llm-loop ...` и сохраняет автоодобрение `command(llm-loop)` в Antigravity.
- **`llm-loop config [--json]`** — read-only вывод эффективного конфига (умолчания + `~/.config/llm-loop.toml` + `.llm-loop.toml` + `LLM_LOOP_*`), активных списков `forbidden`/`forbidden_ignore`/`extra_read_paths`/`worktree_reflink_dirs`/`executor_mcp_allow` и `serialize_checks`. В текстовом режиме на Btrfs/XFS в Rust-репозитории с `Cargo.toml` и существующим каталогом `target/` без `worktree_reflink_dirs` печатает 1-строчную CoW-подсказку в `stderr` (в `--json` и на ext4 не выводится).
- **`llm-loop show [RUN|name] [--json]`** — компактная сводка последнего (или указанного) запуска из `result.json` (или `state.json` для прерванного запуска; превью оставшихся находок дочитывается из `validate-*.md`/`review-1.md`) без ручного поиска каталога в журнале. Текстовый режим печатает статус, причину, общее время, стоимость, токены, открытые/оставшиеся находки, пути к артефактам и следующую команду; `--json` выводит сырой `result.json`/`state.json` (включая пошаговые `timings`, `responses`, `recover_count`).

---

## Все ключи `.llm-loop.toml`

### Основные и проверки

| Ключ | По умолчанию | Описание |
|---|---|---|
| `check_cmd` | *(обязателен)* | Команда проверок для `PASS` (lint + тесты) |
| `check_fix_turns` | `2` | Число ходов исполнителя на исправление красных проверок (с логом, без ревьюера); `0` — сразу `OPEN` |
| `check_timeout_retries` | `1` | Повторов проверок после таймаута до `INFRA`; при таймауте пишутся `checks-N.timeout.txt` (снимок процессов) и `checks-N.timeout1.log`; `0` — сразу `INFRA` |
| `reuse_green_checks` | `true` | Переиспользовать результат `checks-0` из прошлого запуска при совпадении дерева и `check_cmd` (`run`, `--review-only`, `--skip-impl`, `--continue`); `false` — всегда гонять заново |
| `serialize_checks` | `true` | Сериализовать `check_cmd` между параллельными worktree одного репозитория через `<git-common-dir>/llm-loop-checks.lock`, либо `"global"` — глобальный замок `<state_home>/checks.lock` между всеми репозиториями на хосте (`LLM_LOOP_SERIALIZE_CHECKS`: `1`/`true`/`0`/`false`/`global`; иное — код `64`); время ожидания пишется в `timings.checks_wait` / `checks_commit_wait` и не расходует `check_timeout`; `false` — запускать параллельно |
| `worktree_reflink_dirs` | `[]` | Относительные пути игнорируемых каталогов сборки (например `["target"]`, env `LLM_LOOP_WORKTREE_REFLINK_DIRS`) для мгновенного CoW-клонирования (`cp -a --reflink=always`) в новый управляемый worktree до `worktree_setup_cmd`. При недоступности CoW пропускается с заметкой в `stderr` без полного копирования. `llm-loop init` автоматически прописывает `["target"]` в Rust-репозиториях (`Cargo.toml`) на поддерживаемой CoW ФС (без записи в `$HOME`); `llm-loop config` и `run --worktree` выводят CoW-подсказку в `stderr` для Rust-репозиториев с `Cargo.toml` и существующим каталогом `target/`, если ключ не задан |
| `worktree_setup_cmd` | `""` | Команда инициализации окружения нового управляемого worktree (`run --worktree <name>`): запускается в `<wt>` с `LLM_LOOP_MAIN_ROOT`, `LLM_LOOP_WORKTREE`, `GIT_OPTIONAL_LOCKS=0` и таймаутом `check_timeout`. При ошибке, таймауте, сигнале или незакоммиченных/неигнорируемых файлах слот откатывается (`EXIT_INFRA`). Рецепты: `uv sync --frozen`, `pnpm install --prefer-offline` / `npm ci --prefer-offline`, `cp "$LLM_LOOP_MAIN_ROOT/.env.test" .env.test` (если `.env.test` в `.gitignore`). Не делайте симлинки на editable `.venv` или `node_modules` из `MAIN_ROOT` — они ломают `.pth`/workspace-резолвинг и песочницы |
| `turn_timeout` | `3000` с | Дедлайн одного хода исполнителя; превышение — `INFRA` |
| `review_timeout` | `1200` с | Дедлайн ревью/валидации; превышение — `INFRA`. Синоним — `claude_timeout` (на каждом слое важнее `review_timeout`, приоритет слоёв: глобальный < репо < env) |
| `check_timeout` | `1800` с | Дедлайн `check_cmd`; превышение — `INFRA` |

### Исполнитель

| Ключ | По умолчанию | Описание |
|---|---|---|
| `impl_model` | `alibaba-token-plan/deepseek-v4.1-flash-1017` | Формат: `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или голый `провайдер/модель` (как `opencode`). Пустая модель у `claude`/`agy` — модель клиента по умолчанию |
| `escalate_model` | *(как `impl_model`)* | Модель для раундов ≥ 2 в том же формате; при смене транспорта стартует новая сессия с передачей контекста |
| `impl_budget_usd` | `10.0` | Потолок на один ход исполнителя `claude -p`; `0` — без `--max-budget-usd`, отрицательное — ошибка `64` |
| `impl_rules` | `[]` | Дополнительные правила в промпт исполнителя |
| `respond_skill` | `receiving-code-review` | Имя skill для ответа на замечания ревьюера |

### Ревьюер и валидатор

| Ключ | По умолчанию | Описание |
|---|---|---|
| `review_transport` | `claude` | Транспорт ревьюера: `claude`, `opencode`, `agy` или `dual` (два независимых ревьюера параллельно) |
| `review_model` | *(по транспорту)* | `claude` → `claude-sonnet-5-5`, `agy` → модель клиента по умолчанию, `opencode` → обязательный `провайдер/модель` |
| `review_models` | `[]` | Для `review_transport = "dual"`: ровно две различные спецификации (`claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или `провайдер/модель`); допускаются гибридные пары (`LLM_LOOP_REVIEW_MODELS`) |
| `gate_review_models` | `[]` | Эскалация ревьюера для финального гейта ветки (`--review-only`): 1 спецификация (одиночный ревьюер) или 2 различные спецификации (автоматический `dual`); перекрывается `LLM_LOOP_GATE_REVIEW_MODELS`. Пусто — используется обычный ревьюер |
| `review_budget_usd` | `3.0` | Потолок на один вызов `claude -p` (только для `claude`; у `opencode` и `agy` действует `review_timeout`) |
| `review_skill` | `code-review-and-quality` | Имя skill для ревью |
| `diff_collapse`, `diff_collapse_extra` | lock-файлы (`Cargo.lock`, `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `poetry.lock`, `uv.lock`, `go.sum`) | Шаблоны путей/имён файлов, чьи крупные diff сворачиваются в заголовок со статистикой (`--numstat --no-renames -z`) |
| `diff_collapse_min_bytes` | `8192` | Порог размера diff файла (в байтах, целое `>= 0`), начиная с которого срабатывает `diff_collapse`; мелкие правки остаются инлайн |

### Оркестратор (`llm-loop epic`)

| Ключ | По умолчанию | Описание |
|---|---|---|
| `epic_transport` | `claude` | Клиент оркестратора: `claude`, `opencode` (TUI) или `agy` (перекрывается флагом `--transport`) |
| `epic_model` | *(по умолчанию)* | Модель сессии оркестратора; пусто — модель клиента по умолчанию |
| `epic_compact_window` | `300k` | Порог автосжатия сессии `claude` (`CLAUDE_CODE_AUTO_COMPACT_WINDOW`, `100k`–`1M`); `""` — не задавать |
| `epic_endpoint` | *(пусто)* | `token-plan` — Alibaba Token Plan через Anthropic-совместимый эндпоинт (только при `epic_transport = "claude"`) |

### Безопасность и изоляция

| Ключ | По умолчанию | Описание |
|---|---|---|
| `forbidden`, `forbidden_extra` | манифесты, lock-файлы, Makefile, Dockerfile, CI, `migrations/*` | Пути, которые нельзя менять без `--unlock` |
| `forbidden_ignore` | `["**/vendor/**", "**/third_party/**"]` | Исключения из `anywhere`-матчинга `forbidden` (шаблоны без `/` вроде `Dockerfile`/`Makefile`) на всех трёх транспортах и в `check_scope()`; путевые правила (`/` в шаблоне) и `protected` сохраняются |
| `protected`, `protected_extra` | `.env*`, `.claude`, `.agents`, `.mcp.json`, `.git/hooks`, `.git/info`, `.git/config`, `opencode.json[c]`, `.opencode`, `.llm-loop.toml` | Пути под контролем SHA-256 до/после хода; отслеживаемые шаблоны (`.env.example`, `*.sample` и др.) не защищаются |
| `extra_read_paths` | `[]` | Дополнительные пути вне репозитория (например внешние OpenSpec Stores, `references`, `../project-plans/openspec`; env `LLM_LOOP_EXTRA_READ_PATHS`, CLI-флаг `--read-path <путь>`). В `llm-loop run` пробрасываются строго **на чтение** во все 3 транспорта исполнителя; в `llm-loop epic` также пробрасываются в интерактивную сессию оркестратора (одиночные файлы и симлинки расширяются до `.parent` с fail-closed проверкой всей записи, при этом во всех интерактивных транспортах оркестратора — `claude` `--add-dir`, `opencode` `external_directory` без `edit`-deny, `agy` `allowNonWorkspaceAccess: true` — проброшенные каталоги открыты на **чтение и запись без вложенных `<dir>/.git`/`.env*` deny-правил**, в отличие от read-only `llm-loop run`). Отсутствующий `--read-path` завершает запуск с кодом `64`, отсутствующая запись из конфига `extra_read_paths` пропускается с предупреждением в `stderr`; не-шаблонные `.env*`, `.git`, `/`, `~` и защищённые пути отклоняются с кодом `64` |
| `executor_deny` | `execute`, `opencode_worktree_*`, `opencode_session_*` | Инструменты `opencode`, запрещённые исполнителю |
| `executor_mcp_allow` | `[]` | Строгий белый список MCP-серверов исполнителя для всех трёх клиентов (по умолчанию запрещены все) |
| `agy_sandbox` | `false` | ОС-песочница для исполнителя `agy` (`--sandbox`, `enableTerminalSandbox: true`, `proceed-in-sandbox` без `command(*)`); разовое отключение: `LLM_LOOP_AGY_SANDBOX=0` |
| `claude_sandbox` | `false` | ОС-песочница для исполнителя `claude` (`sandbox.enabled = true`, `allowUnsandboxedCommands = false`); разовое отключение: `LLM_LOOP_CLAUDE_SANDBOX=0` |
| `shared_service` | `false` | Общий фоновый сервис `opencode` вместо `--standalone` (превентивные запреты `opencode` не действуют) |

---

## Выбор транспортов

Весь цикл (`epic` + исполнитель + ревьюер) можно вести на одном клиенте (`agy`, `claude` или `opencode`) либо комбинировать клиенты, включая межтранспортную эскалацию.

| Транспорт ревьюера | Как запускается | Формат `review_model` | Особенности |
|---|---|---|---|
| **`claude`** | `claude -p --setting-sources user --strict-mcp-config` | пусто (`claude-sonnet-5-5`) или имя модели | Лимит `review_budget_usd`, учёт стоимости в `$` |
| **`opencode`** | `opencode run --standalone` с read-only конфигом | обязателен `провайдер/модель` | Один догон за форматом при пропуске итога; у подписок `cost = 0` (видны токены) |
| **`agy`** | `agy --input-format stream-json --output-format stream-json --sandbox` | пусто (по умолчанию) или модель `agy` | Промпт с diff через `stdin` (обход лимита `argv` ~128 КБ); diff читается через `allowNonWorkspaceAccess`; догон через `--conversation` |
| **`dual`** | Два независимых ревьюера параллельно | задаётся через `review_models = [A, B]` | Гибридные пары (`agy` + `opencode`, `claude` + `opencode` и т.д.); слияние по OR |

> [!TIP]
> Для ревьюера на не-Claude моделях выбирайте **другое семейство**, чем у исполнителя (например, Qwen-исполнитель + GLM-ревьюер): модели одного семейства делят слепые зоны. Перед боевым эпиком проверяйте качество через [A/B-переигровку](ab-replay.md).

<details>
<summary><b>Готовые пресеты: один клиент и межтранспортная эскалация</b></summary>

**Полный цикл на Antigravity CLI (подписочный пресет `agy` с эскалацией и глобальным замком проверок):**
```toml
check_cmd = "make lint && make test"
impl_model = "agy:gemini-4-neon-medium"
escalate_model = "agy:gemini-4-neon-high"
review_transport = "agy"
review_model = "gemini-4-neon-medium"
gate_review_models = ["agy:gemini-helium-xhigh", "agy:gemini-4-neon-high"]
epic_transport = "agy"
serialize_checks = "global"
worktree_reflink_dirs = ["target"]
```

**Минимальный цикл на Antigravity CLI (модели клиента по умолчанию):**
```toml
check_cmd = "make lint && make test"
impl_model = "agy"
review_transport = "agy"
epic_transport = "agy"
```

**Полный цикл на Claude Code с эскалацией на Opus в раунде ≥ 2:**
```toml
check_cmd = "make lint && make test"
impl_model = "claude"
escalate_model = "claude:claude-opus-4-6"
impl_budget_usd = 10.0
review_transport = "claude"
epic_transport = "claude"
```

**Межтранспортная эскалация (`agy` → `claude`):**
```toml
check_cmd = "make lint && make test"
impl_model = "agy"
escalate_model = "claude:claude-opus-4-6"
```

</details>

<details>
<summary><b>Технические детали транспортов opencode и agy</b></summary>

- **`opencode`:** если не-Claude модель забыла итоговые строки, конвейер один раз догоняет её в той же сессии (честный `COVERAGE: partial` догона не получает). Прерванная сессия удаляется.
- **`agy`:** флаг `--add-dir` намеренно не используется (иначе `agy` сдвинул бы корень workspace к общему предку репозитория и журнала, уведя `git` из проекта). Сырой поток сохраняется в `<tag>.raw.json`, `usage` идёт в `review_tokens`. Если при пропуске итоговых строк отсутствует `conversation_id`, запуск завершается `INFRA` с сохранённым сырым ответом. Таймаут или сбой убивает группу процессов и помеченных потомков.

</details>

---

## Парное ревью (`dual`)

Два независимых ревьюера параллельно анализируют один и тот же diff — «снайпер» ловит spec-major, второй даёт поток minor.

```mermaid
flowchart LR
    Diff["Diff задачи"] --> A["Ревьюер A"]
    Diff --> B["Ревьюер B"]
    A --> Merge["Детерминированное слияние"]
    B --> Merge
    Merge --> Out["review-1.md + review_sides"]
```

- **Вердикт по OR:** `CHANGES_REQUESTED`, если завернул любой из двух.
- **Покрытие:** берётся худшее (`partial` любого → `OPEN`).
- **Находки:** сквозная нумерация с пометкой *«подтверждено двумя»* при совпадении по `file:line`; `NONBLOCKING` объединяются.
- **Парная валидация:** `PASS` только если оба валидатора подтвердили `PASS`.
- **Отказ любой стороны** (сеть, таймаут, квота) → `INFRA` всего запуска с именем стороны; тихой деградации до одного ревьюера нет. `--continue` переигрывает пару целиком.
- **Время и расход:** время = `max(сторон)`, расход кредитов/квот ×2. Квотный `INFRA` (например, 5-часовое окно Kimi) — технический перерыв: оркестратор ждёт сброса и продолжает.
- **Артефакты:** `review-1-a.md`, `review-1-b.md`, объединённый `review-1.md`, разбивка в `result.json` → `review_sides`.

---

## Оркестратор (`llm-loop epic`)

```sh
llm-loop epic "прогони пункты 3.1–3.5 из docs/plan.md"
```

Команда открывает интерактивную сессию выбранного клиента (`epic_transport` или `--transport`) в корне репозитория со skill `llm-loop-epic`, доступом к журналу (`--add-dir` у `claude`, `external_directory` у `opencode`, `allowNonWorkspaceAccess` у `agy`) и пробросом каталогов из `extra_read_paths` (например внешних OpenSpec Stores и `references`).

- **Проброс `extra_read_paths` в `llm-loop epic`:**
  - До создания `RUNS` и ветвления по транспорту выполняются fail-closed валидация (код `64` на `.git`, не-шаблонные `.env*`, `/`, `~` и защищённые пути; отсутствующие записи из конфига пропускаются с предупреждением в `stderr`) и сбор каталогов: пути внутри `ROOT` пропускаются тихо, а одиночные файлы и симлинки расширяются до `.parent` (если любой производный `.parent` нарушает инварианты, вся запись отклоняется fail-closed с предупреждением в `stderr`).
  - В `claude` каждый каталог передаётся как `--add-dir=<dir>`, в `opencode` — обе записи `<dir>` и `<dir>/**` в `permission.external_directory`, в `agy` используется существующий `allowNonWorkspaceAccess: true` (без `--add-dir`).
  - В отличие от read-only `llm-loop run`, во всех интерактивных транспортах оркестратора (`claude` `--add-dir`, `opencode` `external_directory` без `edit`-deny, `agy` `allowNonWorkspaceAccess: true`) проброшенные каталоги открываются на **чтение и запись без вложенных `<dir>/.git`/`.env*` deny-правил**.
- **Автосжатие контекста:**
  - `claude` — выставляются порог `epic_compact_window` (`300k`) и `--settings '{"autoCompactEnabled": true}'` только для этой сессии (без порога контекст за эпик дорастает до ~500 тыс. токенов);
  - `opencode` — включается `compaction.auto` в `OPENCODE_CONFIG_CONTENT`;
  - `agy` — порог не задаётся.
- **Аргументы после `--` передаются клиенту как есть:**
  - `llm-loop epic -- --continue` — продолжить прерванную сессию;
  - `llm-loop epic -- --resume=<id>` / `--session=<id>` / `--conversation=<id>` — открыть конкретную сессию (новое сообщение без задания не отправляется);
  - `llm-loop epic -- --permission-mode …` — режим разрешений Claude.

### Разрешения для автономной работы

| Клиент | Необходимые разрешения | Пояснение |
|---|---|---|
| **Claude Code** | `Bash(llm-loop:*)`, `Bash(openspec:*)`, `Bash(git commit:*)`, `Bash(git push origin <префикс>/*)` | Для PR также `Bash(gh pr create:*)`, `Bash(gh pr edit:*)`, `Bash(gh pr list:*)`. Из обычной сессии (не `llm-loop epic`) добавьте `Read(~/.local/state/llm-loop/**)`. |
| **OpenCode** | `permission.bash` (включая `llm-loop`, `openspec`, `git commit`, `git push`, `gh pr`/`glab`) и `external_directory` | В `llm-loop epic` доступ к журналу и каталогам `extra_read_paths` передаётся через `OPENCODE_CONFIG_CONTENT["permission"]["external_directory"]` автоматически; из обычной сессии добавьте правила в конфиг OpenCode вручную. |
| **Antigravity CLI (`agy`)** | `command(llm-loop)`, `command(openspec)`, `command(git commit)`, `command(git push)`, `command(gh pr)` + `BypassSandbox: true` | В `agy 1.6.1` устаревшее `unsandboxed(...)` заменено на `command(...)` вместе с `BypassSandbox: true`; терминальная песочница `agy` монтирует домашние каталоги read-only и режет сеть (поэтому `openspec` с OpenSpec Stores и глобальным конфигом вне workspace тоже требует `BypassSandbox: true`), чтение `git status`/`diff`/`log` остаётся в песочнице. |

---

## Оркестратор на Alibaba Token Plan

Включается ключом `epic_endpoint = "token-plan"` (только при `epic_transport = "claude"`; с `opencode`/`agy` — код `64`, там модель задаётся напрямую через `epic_model`/`--model`).

- Сессия оркестратора идёт на модели Token Plan (по умолчанию `qwen4-max`, иначе `epic_model`) через официальный Anthropic-совместимый эндпоинт Alibaba без прокси.
- Ключ берётся из `TOKEN_PLAN_API_KEY` (предпочтительно) или из хранилища `opencode` (доступно на запись процессам вашего пользователя, включая исполнителя).
- Профиль получает **только оркестратор**: с дочерних процессов (ревьюера, исполнителя, проверок) профиль снимается автоматически, включая `worktree` без ключа в конфиге. Ревьюер остаётся на подписке Claude пользователя.

> [!WARNING]
> **Важные ограничения `epic_endpoint = "token-plan"`:**
> - **Не задавайте** профиль через `env`-блок `~/.claude/settings.json` — Claude применяет его внутри себя мимо снятия.
> - Конфигурация не поддерживается Anthropic и может сломаться при обновлении Claude Code.
> - `CLAUDE_CODE_USE_BEDROCK` / `CLAUDE_CODE_USE_VERTEX` конфликтуют с эндпоинтом (код `64`).
> - Собственный `ANTHROPIC_API_KEY` тоже снимается с дочерних процессов (предполагается подписка Claude у ревьюера); ключи провайдеров исполнителя храните в `opencode`. При `shared_service = true` запускайте общий сервис `opencode` вне сессии оркестратора.
> - Профиль отключает beta `mid-conversation-tool-changes` через `CLAUDE_CODE_MODEL_CAPABILITIES` (иначе эндпоинт Alibaba отвечает `400` на `tool_addition`), поэтому оркестратору доступны только инструменты, бывшие при старте сессии.
> - Телефонный `PushNotification` недоступен (используйте Notification hook с ntfy/desktop).
> - `/usage` показывает фантомные `$` — реальный расход смотрите в консоли Token Plan (GA-модель `qwen4-max` тратит кредиты по полной ставке).
> - Если `qwen4-max` ещё нет в каталоге `models.dev`, объявите её для исполнителя в `~/.config/opencode/opencode.json` → `providers["alibaba-token-plan"].models` (лимиты `1M` / `262144`).
