# llm-loop-coder

Один ИИ пишет код, другой **независимо** его ревьюит, первый отвечает на ревью, второй валидирует.
Работает в любом git-репозитории; управляется из Claude Code, OpenCode или Google Antigravity через глобальные
skills (или руками из shell).

```
задание ─▶ исполнитель (opencode/agy/claude) ─▶ проверки проекта ─▶ diff ─▶ ревьюер (только чтение)
                ▲      ▲                              │ красные                 │ CHANGES_REQUESTED
                │      └── лог проверок ──────────────┘ (до ревью, без ревьюера) ▼
                └─ ответ на ревью (та же сессия или handoff при смене транспорта) ◀─ раунд ─▶ проверки ─▶ валидация ─▶ PASS / OPEN
```

- **Исполнитель** — [opencode](https://opencode.ai), Antigravity CLI (`agy`) или Claude Code (`claude -p`):
  спецификация `impl_model` / `escalate_model` в едином формате `claude[:модель]`, `agy[:модель]`,
  `opencode:провайдер/модель` или голый `провайдер/модель` (для `opencode`); пустая модель у `claude` и `agy`
  запускает клиент с моделью по умолчанию. Весь цикл (`epic` + исполнитель + ревьюер) можно вести целиком
  на одном клиенте (`agy`, `claude` или `opencode`) либо комбинировать клиенты, включая межтранспортную
  эскалацию. Внутри одного транспорта все ходы идут в одной сессии; при смене транспорта (эскалация или
  `--continue`) стартует новая сессия целевого клиента с передачей исходной задачи, ограничений,
  `git diff --stat` и прежних отчётов (включая `REJECTED`) без дублирования.
- **Ревьюер и валидатор** — Claude (`claude -p`, транспорт `claude`, по умолчанию Sonnet), opencode
  с read-only конфигом (транспорт `opencode`) или Google Antigravity CLI в песочнице (транспорт `agy`):
  `review_model` = провайдер/модель для opencode, а для `agy` пусто — модель клиента по умолчанию.
  Ревьюер не наследует права проекта и ничего не пишет.
- **Проверки** — команда проекта (`check_cmd`: lint + тесты); PASS невозможен при красных проверках.
  Конвейер гоняет их сам сразу после хода исполнителя, до ревью: красный лог возвращается исполнителю в ту же
  сессию (до `check_fix_turns` ходов, без вызова ревьюера), а ревьюер смотрит уже зелёное дерево. Исполнителю
  полные проверки запускать не нужно — только точечные тесты. В гейте и при `--skip-impl` сессии исполнителя
  нет, поэтому ходов исправления до ревью тоже нет: красные проверки уходят в раунд вместе с ревью (для ответа
  на ревью и последующих исправлений проверок в новой сессии подкладывается шапка передачи контекста `build_handoff_head`).
  Любой запуск (`--review-only`, `--skip-impl`, `--continue`, обычный `run`) при `reuse_green_checks = true` не
  повторяет `checks-0`, если ровно это дерево уже прошло ту же `check_cmd` в прошлом запуске: результат и лог
  берутся оттуда (`checks_reused_from` в `result.json`).
- **Diff для ревьюера** собирается с `git diff -D`: удалённые файлы — одним заголовком, без текста. Ревьюер
  их построчно не читает, и `COVERAGE` говорит о добавленном и изменённом.
- **Итог** — `result.json` с кодом возврата, находками, расходами и списком файлов; `llm-loop commit`
  коммитит ровно эти файлы и ровно то дерево, которое прошло ревью (переименование исполнителя через
  `git mv` в индексе допустимо, чужие файлы в индексе — нет). Запуск финального гейта не коммитится.
- **Оркестратор** (skill `llm-loop-epic`) — сессия Claude Code, OpenCode или Antigravity, которая берёт пункты
  плана один за другим, коммитит каждый PASS, спорит с исполнителем по существу и зовёт человека только когда
  без него нельзя.

## Требования

Python ≥ 3.11 (stdlib, без зависимостей), `git` и хотя бы один поддерживаемый клиент для исполнителя,
ревьюера и оркестратора: `opencode`, `claude` (Claude Code CLI) или `agy` (Google Antigravity CLI);
для PR — `gh`. Skills ревьюера и исполнителя, которые конвейер просит загрузить, **не входят в репозиторий**:
`code-review-and-quality` (ревью) и `receiving-code-review` (ответ на ревью) — в глобальных каталогах skills
клиента (у `agy` — `~/.gemini/config/skills`, у opencode — `~/.config/opencode/skills`, у Claude —
`~/.claude/skills`). Другие имена задаются ключами `review_skill` / `respond_skill`.

Проверено на: opencode 2.2.5, Claude Code 2.1.314, git 2.56, Python 3.14.

## Установка

```sh
git clone git@github.com:StellaLupus/llm-loop-coder.git ~/work_home/llm-loop-coder
cd ~/work_home/llm-loop-coder && make install     # ~/.local/bin/llm-loop + skills в каталоги всех трёх клиентов
```

Установщик кладёт симлинки `llm-loop` и `llm-loop-epic` в `~/.claude/skills`, `~/.config/opencode/skills` и
`~/.gemini/config/skills`. Достаточно любого из `claude`, `opencode`, `agy` в `PATH`: об отсутствующих он
не предупреждает, а если нет ни одного — завершается ошибкой до создания симлинков. Обновление — `git pull`.
Удаление — `make uninstall` (удаляет из всех трёх каталогов). Пути переопределяются `LLM_LOOP_BIN_DIR`,
`LLM_LOOP_SKILLS_DIR` (один каталог вместо трёх).

## Быстрый старт

```sh
cd ваш-проект
llm-loop init                       # .llm-loop.toml (check_cmd угадывается) + .llm-loop/ в .gitignore (записки оркестратора)
llm-loop run -f задание.md          # образец задания: docs/task-template.md
cat "$(llm-loop home)"/*/result.json   # итоги запусков (журнал лежит вне проекта)
llm-loop commit -m "Сообщение"      # если PASS
```

Остальные команды:

```sh
llm-loop run --continue <запуск> [--note "решение"] [--scope GLOB] [--unlock GLOB]
                                    # продолжить остановленный запуск (INFRA, OPEN, SAFETY после решения человека)
llm-loop run --review-only --base <коммит>                         # гейт ветки: ревью + проверки, без правок
llm-loop run --review-only --base <коммит> --after <гейт>   # повторный гейт: только новое
llm-loop run --review-only ... --note "F3: не делать — причина"     # гейт не повторяет решённые находки
llm-loop stats [--since ISO]        # статусы, время шагов, причины остановок
llm-loop leftovers [--since ISO] [ЗАПУСК ...]   # находки, оставшиеся после PASS, текстом
llm-loop spent [--since ISO]        # расходы конвейера: Claude (исполнитель + ревьюер) + opencode (у подписки cost=0, видны токены)
```

**Продолжение** (`--continue`) берёт из прежнего запуска задачу, базу diff, `--scope` и `--unlock` (новые
добавляются) и продолжает в той же сессии клиента, если транспорт исполнителя не менялся: исполнитель не
перечитывает код с нуля, а ревью и коммит охватывают пункт целиком. Если в конфиге транспорт исполнителя
изменился (`impl_transport` прежнего запуска отличается от целевого), старая сессия не передаётся: для `impl`
запускается новая сессия целевого клиента с `git diff --stat` и прошлыми отчётами (без дублирования задачи), а
при быстром пропуске `impl` последующие `checks-0-fix` / `respond-1` получают шапку передачи контекста `build_handoff_head` (исходную задачу,
ограничения, правила, `git diff --stat` и отчёты, включая `REJECTED`). При продолжении `INFRA`-запуска
(`rounds == 0`, без `--note`, без файлов прерванных сессий исполнителя `opencode`) и неизменившемся дереве
(сверка по `impl_tree`, для старых запусков — по `checks_tree`) повторный ход `impl` пропускается: конвейер
переносит `impl.md`, прошлые отчёты `checks-0-fix*` с префиксом `prev-`, а также `impl_transport` и
`impl_agy_usage` (для дельтового учёта токенов `agy`) и сразу переходит к проверкам (а если дерево уже
прошло их — сразу к ревью). Сессию прерванного хода `opencode` конвейер удаляет (см. модель безопасности, п. 8)
и хранит в `<ход>.session.json` — продолжение импортирует её обратно (на `agy` и `claude` фонового демона нет,
удаление не требуется). Работает, пока HEAD не сдвинулся; иначе — код 64 и обычный запуск с `--allow-dirty --base HEAD`.

Примеры `.llm-loop.toml` для запуска полного цикла целиком на одном клиенте или с межтранспортной эскалацией:

```toml
# Полный цикл целиком на Antigravity CLI (модель клиента по умолчанию)
check_cmd = "make lint && make test"
impl_model = "agy"
review_transport = "agy"
epic_transport = "agy"
```

```toml
# Полный цикл целиком на Claude Code с эскалацией на Opus в раунде ≥2
check_cmd = "make lint && make test"
impl_model = "claude"
escalate_model = "claude:claude-opus-4-6"
impl_budget_usd = 10.0
review_transport = "claude"
epic_transport = "claude"
```

```toml
# Межтранспортная эскалация: реализация и раунд 1 на agy, раунд ≥2 — на claude
check_cmd = "make lint && make test"
impl_model = "agy"
escalate_model = "claude:claude-opus-4-6"
```

**Повторный гейт** (`--after`) даёт ревьюеру прошлое ревью и diff только после прошлого гейта: он проверяет
закрытие прошлых находок, читает новое целиком и стыки с остальной веткой (полный diff лежит рядом). База
должна быть той же, а прошлый гейт — с `COVERAGE: full`. Так гейты идут цепочкой небольших шагов вместо
одного ревью на сотни КБ, которое каждый раз находит новое в уже просмотренном.

**Решения по находкам** (`--note` у гейта): находки, по которым оркестратор уже решил (не делать, ограничение
в PR, перенос в другой пункт), гейт не повторяет, если новые изменения их не касаются. В цепочке `--after`
решения прошлого гейта переходят в следующий сами (`note` в `result.json`), повторять их не нужно. Без этого
каждый из 9 гейтов эпика на tasklerq заново приносил 7–8 давно решённых находок.

Из любого клиента: `/llm-loop` — одна задача; `/llm-loop-epic прогони пункты 3.1–3.5 из docs/plan.md` — серия
с коммитами, финальным ревью ветки, push и draft PR. Skills работают в Claude Code, OpenCode и Antigravity CLI;
для оркестратора берите сессию мощной модели. Он один раз спросит объём и список пунктов, которые нельзя
делать автономно, и дальше остановится только по правилам из skill (нарушение безопасности, повторный сбой,
спорная находка, неоднозначная спека, лимит). В Claude Code ему нужны разрешения `Bash(llm-loop:*)`,
`Bash(git commit:*)`, `Bash(git push origin <префикс>/*)` и (для PR) `Bash(gh pr create:*)`,
`Bash(gh pr edit:*)`, `Bash(gh pr list:*)`; в `agy` — правило `unsandboxed(llm-loop)`/`BypassSandbox` для
`llm-loop`, `git commit/push` и `gh pr` (терминальная песочница `agy` монтирует домашние каталоги read-only
и режет сеть), при этом чтение `git status/diff/log` остаётся в песочнице.

Эпик лучше запускать из терминала: `llm-loop epic прогони пункты 3.1–3.5 из docs/plan.md`. Клиент выбирается
ключом `epic_transport` (`claude` по умолчанию, `opencode` или `agy`) или флагом `--transport`; команда
открывает интерактивную сессию выбранного клиента в корне репозитория со skill `llm-loop-epic` и доступом к
журналу запусков (`--add-dir` у claude, `external_directory` у opencode, `allowNonWorkspaceAccess` у agy). Для `claude` дополнительно
задаётся порог автосжатия `epic_compact_window` (300k) и включённое автосжатие (`--settings
'{"autoCompactEnabled": true}'`) только для этой сессии: при `autoCompactEnabled: false` в пользовательских
настройках один порог ничего не делает, а без порога контекст за эпик дорастает до ~500 тыс. токенов.
У opencode автосжатие включается в `OPENCODE_CONFIG_CONTENT` (`compaction.auto`), у `agy` порог не задаётся.
Аргументы после `--` уходят клиенту как есть: `llm-loop epic -- --continue` продолжает прерванную сессию,
`-- --resume=<id>` / `-- --session=<id>` / `-- --conversation=<id>` — конкретную (новое сообщение без задания
не отправляется), `-- --permission-mode …` задаёт режим разрешений Claude.

**Оркестратор на Alibaba Token Plan** (`epic_endpoint = "token-plan"`): сессия оркестратора идёт на модели
Token Plan (по умолчанию `qwen4-max`, иначе `epic_model`) через официальный Anthropic-совместимый эндпоинт
Alibaba — без прокси. Профиль допустим только при `epic_transport = "claude"`: сочетание с `opencode`/`agy`
даёт код 64, для них модель задаётся напрямую через `epic_model`/`--model`. Ключ берётся из `TOKEN_PLAN_API_KEY` (предпочтительно) или из хранилища opencode
(тот же ключ, что у исполнителя; хранилище доступно на запись процессам того же пользователя, включая
исполнителя). Профиль эндпоинта получает **только сессия оркестратора**: ревьюер, исполнитель и проверки
его не наследуют — ревьюер остаётся Claude на подписке пользователя (независимость и учёт расходов).
Снятие работает и по ключу `epic_endpoint`, и по факту профиля в окружении, поэтому worktree со своим
конфигом без ключа не пропускает профиль ревьюеру. `epic_endpoint` предполагает подписочную авторизацию
Claude у ревьюера: собственный `ANTHROPIC_API_KEY` пользователя тоже снимается с дочерних процессов,
ключи провайдеров исполнителя должны быть в хранилище opencode. `CLAUDE_CODE_USE_BEDROCK`/`VERTEX`
в окружении конфликтуют с эндпоинтом — ошибка запуска (код 64). Профиль не задавайте через env-блок
`~/.claude/settings.json`: claude применяет его внутри себя, мимо снятия; глобальный shell-экспорт
`ANTHROPIC_*` снимается с дочерних процессов при включённом эндпоинте, а без него доходит до ревьюера,
как и раньше. С `shared_service = true` запускайте общий сервис opencode вне сессии оркестратора:
его окружение от профиля не очищается. Ограничения: конфигурация не поддерживается Anthropic (может
сломаться на обновлении CC); Claude Code добавляет MCP-инструменты посреди сессии блоками `tool_addition`
(beta `mid-conversation-tool-changes`), а Anthropic-совместимый слой Alibaba отвечает на них
`400 Request body format invalid` — профиль отключает эту бету через `CLAUDE_CODE_MODEL_CAPABILITIES`,
поэтому оркестратору доступны только инструменты, бывшие при старте сессии; телефонный PushNotification
недоступен (Notification hook с ntfy или desktop);
`/usage` показывает фантомные $ — реальный расход в кредитах смотрите в консоли Token Plan; GA-модель
`qwen4-max` тратит кредиты по полной ставке (preview тратил 20%). Для исполнителя на qwen4-max: если модели
ещё нет в каталоге models.dev, объявите её в `~/.config/opencode/opencode.json` →
`providers["alibaba-token-plan"].models` (лимиты 1M/262144).

**Ревьюер на модели провайдера** (`review_transport = "opencode"`, `review_model = "провайдер/модель"`,
например `alibaba-token-plan/glm-5.3`): ревью и валидация идут через `opencode run --standalone`
с read-only конфигом (правки запрещены, shell — только `git diff/log/show/status`, MCP/execute/question/
subagent/сеть закрыты), ход под охраной `check_guards`, прерванная сессия удаляется. Берите модель
**другого семейства, чем исполнитель** (qwen-исполнитель + glm-ревьюер): одно семейство — общие слепые
зоны и предвзятость. Не-Claude модели могут забыть итоговые строки — конвейер один раз догоняет за форматом
в той же сессии; честный `COVERAGE: partial` догона не получает. Расход подписки в `spent`/`stats` — токены
(cost=0). Качество ревью на не-Claude моделях проверяйте A/B (`tools/ab_replay.py`) перед боевым эпиком.

**Ревьюер через Antigravity CLI** (`review_transport = "agy"`, `review_model` пусто или модель agy):
ревью и валидация идут через неинтерактивный `agy` в режиме `--input-format stream-json --output-format
stream-json --sandbox` (промпт с полным diff — в `stdin`: один argv-аргумент Linux ограничен ~128 КБ) с
сессионным read-only профилем `--settings` (`Deny > Ask > Allow`: запрет `write_file(*)`, `mcp(*)`, сетевых
URL и `unsandboxed(*)`; разрешение только `read_file(*)` и `command(git diff|log|show|status)`), diff из
каталога журнала читается через `allowNonWorkspaceAccess`. `--add-dir` не используется: agy берёт общий
предок cwd и добавленных каталогов за корень workspace, и журнал вне репозитория увёл бы `git` из проекта.
Сырой поток — `<tag>.raw.json`, `usage` (input/output/thinking/cache) идёт в
`review_tokens`. Пропущенные итоговые строки — один догон `--conversation <conversation_id>`; без
`conversation_id` запуск завершается INFRA (сырой ответ сохранён). Таймаут/сбой — INFRA, группа процессов и
помеченные потомки уничтожаются. Охрана `check_guards` общая для всех транспортов.

**Парное ревью** (`review_transport = "dual"`, `review_models = [...]`): два независимых ревьюера
работают параллельно над одним diff, каждый через свой транспорт: `claude[:модель]`, `agy[:модель]`,
`opencode:провайдер/модель` или голый `провайдер/модель` (как opencode). Пары могут быть гибридными
(например `agy` + `opencode` или `claude` + `opencode`).
Результаты сливаются детерминированно: вердикт по OR (`CHANGES_REQUESTED`, если любой завернул),
покрытие — худшее (`partial` любого → OPEN), находки — сквозная нумерация с пометкой «подтверждено
двумя» для совпавших по file:line, NONBLOCKING — объединение. Валидация раунда тоже парная: `PASS`
только если оба валидатора сказали PASS. Отказ любой стороны (сеть, таймаут, квота) — INFRA всего
запуска с именем стороны, тихой деградации до одного ревьюера нет; `--continue` переигрывает пару
целиком. Время ревью — max(сторон), расход кредитов/квот ×2. Пара компенсирует слабости одиночного
ревьюера: «снайпер» ловит spec-major, «рабочий» даёт поток minor. Берите модели другого семейства,
чем исполнитель. Квотный INFRA (например 5-часовое окно Kimi) — технический перерыв: оркестратор
ждёт сброса окна и продолжает (см. skill `llm-loop-epic`). Артефакты сторон — `review-1-a/b.md`,
merged — `review-1.md`; в `result.json` — `review_sides` (кто что сказал).

## Настройки: `.llm-loop.toml`

Приоритет: умолчания < **глобальный `~/.config/llm-loop.toml`** < `.llm-loop.toml` репозитория <
переменные `LLM_LOOP_<КЛЮЧ>` (для скалярных ключей). Опечатка в ключе — ошибка запуска (код 64),
а не молчаливое игнорирование.

**Глобальный конфиг** (`~/.config/llm-loop.toml`, или `$XDG_CONFIG_HOME/llm-loop.toml`) — подписочная
настройка один раз на машину: `review_transport`/`review_models`, `impl_model`, `epic_endpoint`,
таймауты, `impl_rules`. В репозитории тогда достаточно проектного `check_cmd` (pytest/cargo/make —
он у каждого проекта свой). Репозиторный конфиг перекрывает глобальный, env — оба. Пример глобального:

```toml
impl_model = "alibaba-token-plan/qwen4-max"
epic_endpoint = "token-plan"
review_transport = "dual"
review_models = ["kimi-code-plan-global/k3.1-pro", "alibaba-token-plan/glm-5.3"]
claude_timeout = 2400
impl_rules = ["Для изменения поведения сначала тест (skill test-driven-development)."]
```

| Ключ | По умолчанию | Смысл |
|---|---|---|
| `check_cmd` | — (обязателен) | Проверки для PASS: lint + тесты |
| `impl_model` | `alibaba-token-plan/deepseek-v4.1-flash-1017` | Исполнитель: `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или голый `провайдер/модель` (как opencode); пустая модель у `claude`/`agy` запускает клиент без `--model` |
| `escalate_model` | пусто (= `impl_model`) | Модель для раундов ≥2 в том же формате (`claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или `провайдер/модель`); при смене транспорта стартует новая сессия с передачей контекста |
| `impl_budget_usd` | `10.0` | Потолок на один ход исполнителя `claude -p` (`0` — без `--max-budget-usd`, отрицательное значение — ошибка конфигурации) |
| `agy_sandbox` | `false` | Песочница ОС для исполнителя `agy` (`--sandbox` и запрет `unsandboxed(*)`; при `LLM_LOOP_AGY_SANDBOX=0` отключается на один запуск) |
| `claude_sandbox` | `false` | Песочница ОС для исполнителя `claude` (`sandbox.enabled = true`, `allowUnsandboxedCommands = false`; при `LLM_LOOP_CLAUDE_SANDBOX=0` отключается на один запуск) |
| `review_model` | пусто (по транспорту) | Ревьюер и валидатор: `claude` → `claude-sonnet-5-5`, `agy` → модель клиента по умолчанию, `opencode` → обязательный провайдер/модель |
| `review_models` | `[]` | Для `review_transport = "dual"`: ровно две различные спецификации `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или голый `провайдер/модель` (как opencode); пары могут быть гибридными |
| `review_transport` | `claude` | Транспорт ревьюера: `claude` — `claude -p` на подписке; `opencode` — `opencode run` с read-only конфигом (always `--standalone`); `agy` — `agy --input-format stream-json --sandbox` с read-only `--settings`; `dual` — два независимых ревьюера параллельно со слиянием по OR |
| `review_budget_usd` | `3.0` | Потолок на один вызов `claude -p` (только транспорт `claude`; у opencode и agy — `review_timeout`) |
| `review_skill`, `respond_skill` | `code-review-and-quality`, `receiving-code-review` | Skills, которые просят загрузить ревьюера/исполнителя |
| `turn_timeout`, `review_timeout`, `check_timeout` | 3000, 1200, 1800 с | Дедлайны; превышение — INFRA. `claude_timeout` — рабочий синоним `review_timeout`: нормализация на каждом слое отдельно (важнее `review_timeout`, затем `claude_timeout`), приоритет слоёв — глобальный < репо < env |
| `check_timeout_retries` | 1 | Повторов проверок после таймаута до INFRA. При таймауте пишутся `checks-N.timeout.txt` (снимок процессов: топ по CPU, число по именам) и `checks-N.timeout1.log` (лог зависшего прогона); 0 — сразу INFRA |
| `check_fix_turns` | `2` | Сколько ходов исполнитель получает на красные проверки (с их логом, без Claude); `0` — сразу OPEN |
| `epic_compact_window` | `300k` | Порог автосжатия сессии `llm-loop epic` (`CLAUDE_CODE_AUTO_COMPACT_WINDOW`, 100k–1M); `""` — не задавать |
| `epic_transport` | `claude` | Клиент оркестратора для `llm-loop epic`: `claude`, `opencode` (TUI) или `agy` (Antigravity CLI); флаг `--transport` перекрывает |
| `epic_model` | пусто | Модель сессии `llm-loop epic`; пусто — модель клиента по умолчанию |
| `epic_endpoint` | пусто | Эндпоинт сессии оркестратора: `token-plan` — модели Alibaba Token Plan (по умолчанию `qwen4-max`) через официальный Anthropic-совместимый эндпоинт Alibaba; допустим только при `epic_transport = "claude"` |
| `reuse_green_checks` | `true` | Любой запуск (`--review-only`, `--skip-impl`, `--continue`, обычный `run`) берёт готовый результат `checks-0`, если ровно это дерево уже прошло ту же `check_cmd` в прошлом запуске; `false` — проверки всегда заново (например, если тесты зависят от внешнего окружения) |
| `impl_rules` | `[]` | Доп. правила в промпт исполнителя |
| `forbidden`, `forbidden_extra` | манифесты зависимостей, lock-файлы, Makefile, Dockerfile, CI, `migrations/*` | Нельзя менять без `--unlock` |
| `protected`, `protected_extra` | `.env*`, `.claude`, `.git/hooks`, `.git/info`, `.git/config`, `opencode.json[c]`, `.opencode`, `.llm-loop.toml` (и журнал вне проекта — всегда, см. «Артефакты») | Сверка sha256 до/после хода исполнителя; отслеживаемые git шаблоны (`.env.example`, `*.sample`) не защищены — их правка идёт в diff |
| `executor_deny` | `execute`, `opencode_worktree_*`, `opencode_session_*` | Инструменты opencode, запрещённые исполнителю |
| `executor_mcp_allow` | `[]` | Строгий белый список MCP-серверов исполнителя для всех трёх клиентов (`opencode`, `agy`, `claude`): по умолчанию запрещены все; при непустом списке разрешаются только перечисленные (в `agy` остальные серверы из `mcp_config.json`/плагинов/`settings.json` явно блокируются, в `claude` передаются только разрешённые через временный `0600` `--mcp-config` со `--strict-mcp-config`; повреждённый JSON MCP-конфига — код 64) |
| `shared_service` | `false` | Общий фоновый сервис opencode вместо `--standalone` (запретов opencode нет) |

Пример для Rust-проекта с OpenSpec:

```toml
check_cmd = "make lint && make test"
impl_rules = ["Для изменения поведения сначала тест (skill test-driven-development)."]
forbidden_extra = ["openspec/specs/*"]
```

## Коды возврата

| Код | Статус | Что делать |
|---|---|---|
| 0 | PASS | Коммитить |
| 1 | OPEN | Разобрать находки; `commit --accept-open --reason` или доп. запуск `run --continue`. Сюда же — проверки остались красными после ходов исправления до ревью (ревью не запускалось) или после раунда ответа (валидация не запускалась), ревьюер просмотрел diff не целиком (`COVERAGE: partial`: делите задачу или ставьте гейты чаще) и правки вне `--scope` (`out_of_scope`; ревьюер видел список и оценил, нужны ли они) |
| 2 | INFRA | Сбой opencode/claude/проверок, таймаут: один повтор через `run --continue`. Обрыв связи с моделью посреди хода конвейер сам повторяет один раз в той же сессии |
| 3 | SAFETY | Нарушение: исполнитель сделал commit, тронул защищённое или запрещённое без `--unlock`, грязное дерево (для `--review-only` — любые незакоммиченные правки). Нужен человек |
| 64 | — | Неверные аргументы или конфиг; `result.json` не создаётся |

## Модель безопасности (и её границы)

Защита исполнителя на всех трёх клиентах (`opencode`, `agy`, `claude`) сочетает превентивные ограничения
сессии с обязательной проверкой результата после хода (`check_guards`), а не доверием к промпту:

1. **Снимок дерева** во временном индексе (`git write-tree`): ревью видит ровно изменения задачи, а рабочий
   индекс не трогается. Коммит берёт только файлы запуска и только если дерево не изменилось после ревью.
2. **HEAD до/после хода** исполнителя: самовольный commit — SAFETY.
3. **Хеши защищённых путей** (в `.gitignore` их не видит снимок): `.env*`, `.claude`, `.git/hooks`, `.git/info`
   (там `exclude`), `.git/config`, `opencode.json[c]`, `.opencode`, `.llm-loop.toml`, `ledger.jsonl` и `result.json` журнала (он лежит вне проекта, а `--auto` разрешает писать куда угодно),
   `bin/`, `skills/`, `.git/config`, `.git/hooks`, `.git/info` самого инструмента, `.agents` проекта, skill ревьюера
   (`<review_skill>`) во всех глобальных каталогах клиентов (`~/.claude/skills`, `~/.config/opencode/skills`,
   `~/.gemini/config/skills`, `~/.agents/skills`), `~/.claude/settings.json`, `~/.claude/CLAUDE.md`,
   `~/.config/opencode`, статические настройки `agy` (`~/.gemini/antigravity-cli/settings.json`,
   `~/.gemini/config/config.json`; живые `brain`/`log`/`crashes` не хешируются). Симлинк на файл
   хешируется вместе со ссылкой и содержимым цели, но цель больше бюджета (32 МБ) не читается: SAFETY.
   Каталог-симлинк обходится с бюджетом файлов/байт/глубины
   и защитой от циклов; превышение бюджета — SAFETY (fail-closed), поэтому подмена `.agents` на `/` или
   `/proc` не приводит к неограниченному обходу. Ошибка чтения защищённого файла — тоже SAFETY, а не INFRA.
   Любое изменение — SAFETY, и оно перекрывает любой сбой исполнителя (включая падение opencode и прерывание).
   Кто именно изменил путь, конвейер не знает: это может быть и параллельный процесс. Исключение —
   `.claude/scheduled_tasks.lock`: его пишет сама сессия Claude Code (`ScheduleWakeup`, cron), он не хешируется.
   Отслеживаемые git шаблоны под glob-путями (`.env.example`, `*.sample`, `*.template`, `*.dist`) не хешируются:
   их правка видна в diff и проходит ревью.
4. **Превентивные запреты, песочница и строгая изоляция MCP исполнителя** (на всех трёх клиентах):
   - **`opencode` (`--standalone`)**: запрещены `git commit/push/tag/config`, `gh *`, правка защищённых путей
     и `forbidden` (кроме снятых `--unlock`), **инструменты всех MCP-серверов проекта** (`<сервер>_*`
     кроме `executor_mcp_allow`) и `execute` (Code Mode: `execute` + `search` вызывает MCP-инструменты лениво,
     даже когда их нет в списке).
   - **`agy` (`--input-format stream-json --output-format stream-json`)**: запускается **без**
     `--dangerously-skip-permissions` (`Deny > Ask > Allow`, запись вне workspace остаётся в `Ask` и в
     headless-режиме отклоняется); `permissions.allow` включает только `command(*)`, чтение `out_dir`,
     глобальных каталогов skills и разрешённых `mcp(<srv>/*)` из `executor_mcp_allow`; `permissions.deny`
     блокирует `git commit/push/tag/config/-c/--config-env` (литералами и RE2-совместимым regex с учётом
     глобальных флагов `git`, не задевая `git diff config.py` и `git log --grep "fix commit"`), `gh`,
     сетевые URL (`read_url/execute_url/download_url`) и запись во все защищённые и `forbidden` пути
     (с учётом `--unlock` и отслеживаемых шаблонов вроде `.env.example`).
   - **`claude` (`-p --output-format stream-json --verbose --permission-mode dontAsk --setting-sources user --strict-mcp-config`)**:
     `--allowedTools` включает базовые инструменты (`Read,Edit,Write,Bash,Glob,Grep,Skill`), `Read` для
     `out_dir` и глобальных skills (через `//<путь>/**`) и `mcp__<srv>__*` из `executor_mcp_allow`;
     `--disallowedTools` блокирует `Bash(git commit|push|tag|config|-c|--config-env:*)`, `Bash(gh:*)`,
     `WebFetch`, `WebSearch`, `NotebookEdit`, `Edit`/`Write` по защищённым и `forbidden` путям (с `--unlock`
     и шаблонами; пути вне корня через `//...` и каталоги через `/**`) и `executor_deny`. При непустом
     `executor_mcp_allow` отобранные серверы передаются во временном файле `--mcp-config` с правами `0600`
     вне `out_dir`, который удаляется в `finally` (секреты `env`/`headers` не попадают в `argv` и артефакты).
     Ключ `impl_budget_usd` (по умолчанию `10.0`, `0` — без `--max-budget-usd`) ограничивает стоимость хода.
   - **Строгая fail-closed изоляция `executor_mcp_allow` (до старта)**: по умолчанию запрещены все MCP-серверы;
     при непустом `executor_mcp_allow` разрешены только перечисленные, а остальные серверы (в том числе
     глобально одобренные пользователем) в `agy` явно добавляются в `permissions.deny`, а в `claude`
     исключаются флагом `--strict-mcp-config`. Битый JSON MCP-конфига (`opencode.json`, конфигов/плагинов
     `agy`, `~/.claude.json`, `.mcp.json`) завершает запуск с кодом 64 до создания `out_dir`.
   - **Пер-клиентская песочница**: `agy_sandbox = true` добавляет `--sandbox` и запрет `unsandboxed(*)` в `agy`;
     `claude_sandbox = true` передаёт `--settings '{"sandbox": {"enabled": true, "allowUnsandboxedCommands": false}}'`
     в `claude`. Ключа `opencode_sandbox` нет (ошибка 64), поэтому флаги песочницы удобно держать в
     `~/.config/llm-loop.toml` и сочетать с `opencode`. Если тулчейн падает в песочнице из-за записи в
     `$HOME`-кэши, её можно разово отключить на один запуск через `LLM_LOOP_AGY_SANDBOX=0` или
     `LLM_LOOP_CLAUDE_SANDBOX=0` (и включить через `=1`). На хостах без поддержки ОС-песочницы сам CLI `agy`
     может игнорировать `--sandbox` — при этом `permissions.deny` и пост-проверка `check_guards` продолжают действовать.
   Запреты в shell можно обойти косвенно, поэтому окончательная защита на всех клиентах — п. 3 (`check_guards`).
5. **Ревьюер**: транспорт `claude` — `--setting-sources user --strict-mcp-config`, только `Read/Grep/Glob/Skill`
   и `git diff/log/show/status`. Транспорт `opencode` — `--standalone` с deny-конфигом (правки запрещены,
   shell только `git diff/log/show/status`, MCP/execute/question/subagent/сеть закрыты). Транспорт `agy` —
   `agy --input-format stream-json --sandbox` с read-only `--settings` (Deny > Ask > Allow) и
   `allowNonWorkspaceAccess` для diff из журнала (без `--add-dir`, который уводит workspace из репозитория).
   Вокруг **всех** транспортов, включая `claude -p` и `dual`, сверяются HEAD и хеши защищённых путей
   (`check_guards`); нарушение — SAFETY. В окружении ревьюера `git` подменён read-only обёрткой: модель
   по-прежнему ограничена `diff/log/show/status`, а служебные read-only вызовы клиентов (`rev-parse`,
   `rev-list`, `remote get-url`, `worktree list`, `branch --show-current`, `ls-files`, `cat-file`,
   `for-each-ref`, `show-ref`) проходят, чтобы opencode/claude/agy распознавали git-проект. Запрещены
   `--output`, `--ext-diff`, `--textconv`, `--no-index`, `--config`, `--exec-path`, `--git-dir=`,
   `--show-signature`, а для `diff/log/show` принудительно включены `--no-ext-diff --no-textconv --no-pager`,
   отключены `core.fsmonitor`, `log.showSignature` и `gpg.*.program`. На границе разрешений клиента также
   запрещены редиректы, пайпы, списки команд, подстановки и переводы строк (`>`, `<`, `|`, `;`, `&`, backtick,
   `$`, `\n`, `\r`) — shell выполняет их до git-обёртки. У `agy` те же символы закрыты одним правилом
   `command(regex:…)`: по умолчанию agy сравнивает правила строго, а строку с редиректом/подстановкой —
   целиком. `GIT_CONFIG_*` и `GIT_EXTERNAL_DIFF` вычищаются. Иначе prompt-injected
   ревьюер писал бы файлы через `git diff --output=…`, `git show … > файл`, выполнял настроенные
   textconv/external-diff/pager/gpg-хелперы или читал файлы вне репозитория через `--no-index`.
6. **Область правок**: `forbidden` и `--scope` проверяются по diff после каждого хода. Те же списки исполнитель
   получает в промпте вместе с правилом «отказ инструмента не обходить, а писать „нужно решение“» — на tasklerq
   он обходил отказ в правке через `python3` в shell. Запрещённое без `--unlock` — SAFETY. Выход за `--scope` —
   не нарушение безопасности, а OPEN: область задаёт тот, кто ставит задачу, и он же решает, нужна ли правка
   (на tasklerq SAFETY за три строки в литералах, без которых пункт не собирался, стоил ночи ожидания).
7. **Процессы хода**: клиенты могут запускать shell-команды отсоединёнными (своя сессия и группа) и гасят
   их сами только при обычном выходе. Поэтому все процессы хода несут в окружении метку `LLM_LOOP_TURN`,
   и после хода (в том числе после таймаута, сбоя и прерывания) конвейер убивает по ней всё, что осталось,
   — через `/proc`, то есть только на Linux, и не в `shared_service` у opencode, где команды запускает
   общий сервис. SIGTERM/SIGHUP (остановка фоновой задачи, закрытие сессии оркестратора) дают INFRA с
   `result.json`, как Ctrl+C; повторный сигнал игнорируется, чтобы не оборвать проверку охраны.
8. **Прерванные сессии `opencode`**: ход `opencode`, который не закончился нормально, оставляет сессию
   незавершённой, а фоновый сервис opencode (его поднимает любая команда opencode без `--standalone`) при
   старте сам доделывает такие сессии — без запретов и охраны конвейера, в любом проекте. Поэтому сессия
   прерванного хода `opencode` сохраняется в `<ход>.session.json` каталога запуска и удаляется (для `agy` и
   `claude` такого демона нет, `retire_session` не вызывается). Не удалось — в логе есть команда для ручного удаления.

**Окружение дочерних процессов.** `child_env()` всегда снимает сессионные переменные оркестратора:
`ANTIGRAVITY_*` (адрес language server и CSRF-токен), все `CLAUDE_CODE_*` без исключений (включая
`CLAUDE_CODE_OAUTH_TOKEN` и произвольные будущие), `CLAUDECODE`, метку автосжатия эпика, наследуемые
`OPENCODE_CONFIG_CONTENT`/`OPENCODE_CONFIG` и профиль `token-plan`. Исполнитель, проверки и ревьюер получают
только собственное окружение конвейера; исполнитель на `opencode --auto` не видит локальных адресов и токенов
родительской сессии, а вложенный ревьюер не конфликтует с конфигом родительского opencode.

**Песочница не включена по умолчанию.** При `agy_sandbox = false` / `claude_sandbox = false` (и всегда
для `opencode`) исполнитель — процесс под вашим пользователем: он может читать любые файлы, ходить в сеть
и запускать команды (в рамках правил клиента). Защита ловит и останавливает вмешательство в перечисленное,
но без контейнера/VM не даёт полной изоляции для недоверенного кода.

Ограничения, о которых стоит знать:

- По умолчанию исполнителю запрещены все MCP-серверы (память, навигация по коду, управление умным домом и т.п.).
  Это сознательная цена за безопасность автономной работы; нужный сервер разрешается ключом `executor_mcp_allow`
  (строгая изоляция сохраняется: на всех трёх клиентах доступны только серверы из белого списка), но учтите,
  что инструменты разрешённого сервера могут писать в обход запретов на правку файлов. `shared_service = true`
  возвращает общий сервис opencode без запретов opencode.
- Конфиги MCP, которые не удалось разобрать как JSON (включая `opencode.json`, `.opencode/opencode.json`,
  `~/.config/opencode/opencode.json` с комментариями/висячими запятыми, а при непустом `executor_mcp_allow` —
  также конфиги `agy` и `claude`), дают ошибку запуска (код 64) до создания `out_dir`: иначе чужие серверы
  могли бы остаться открытыми. Дополнительные инструменты opencode, подключённые иначе, добавляйте в `executor_deny`.
- Если во время запуска вы одобрите разрешение в Claude Code (оно пишется в `.claude/settings.local.json`),
  хеш изменится и запуск остановится с кодом 3. Перезапустите.
- Артефакты, которые исполнитель создал и которых нет в `.gitignore` (например, `__pycache__`), попадут
  в diff и в список файлов коммита. Держите `.gitignore` проекта в порядке.
- Промпты конвейера написаны по-русски; ревьюер отвечает на языке задания.

## Артефакты запуска

`<журнал>/<время>/` (журнал — `llm-loop home`): `task.md`, `impl.jsonl` (сырой поток исполнителя: `opencode`, `agy` или `claude`), `impl.md`, `checks-N.log`,
`checks-N-fixK.jsonl/.md/.log` (ход исправления красных проверок и их повтор), `prev-checks-0-fixK.md` (отчёты доревьюшных
исправлений, перенесённые при быстром `--continue`), `diff-N.patch`, `delta-0.patch`
(повторный гейт: изменения после прошлого), `review-1.md`, `respond-N.md`, `validate-N.md`, `result.json`,
`summary.md`; сырой ответ ревьюера — `review-1.raw.json` (транспорты claude и agy) или `review-1.jsonl` (opencode);
`<журнал>/ledger.jsonl` — журнал запусков (для `llm-loop spent` и `stats`).
Журнал лежит вне проекта: `$LLM_LOOP_HOME`, иначе `$XDG_STATE_HOME/llm-loop`, иначе `~/.local/state/llm-loop`, в подкаталоге
`<имя репозитория>-<хеш пути>`. Артефакты не попадают в снимки дерева и diff, исполнитель не видит чужие ревью, а у всех
worktree одного репозитория журнал общий (в `result.json` и ledger поле `worktree`; `.llm-loop.toml` в worktree берётся
из основного репозитория). Запуск принимает имя из журнала, путь или `.llm-loop/<запуск>`. Запуски старой версии из
`.llm-loop/` проекта переносит `llm-loop migrate` (переписывает `run_dir`, ledger → `ledger.jsonl.migrated`); записки
оркестратора (`epic.md`, `pr.md`) остаются в `.llm-loop/`, поэтому он по-прежнему в `.gitignore`. `llm-loop epic` даёт сессии
доступ к журналу (`--add-dir` у claude, `external_directory` у opencode, `allowNonWorkspaceAccess` у agy); из обычной сессии Claude Code
чтение `result.json` вне проекта спросит разрешение — добавьте `Read(~/.local/state/llm-loop/**)` в разрешения
(в OpenCode/Antigravity — соответствующие правила доступа к внешним каталогам).
В `result.json`, кроме итога: `timings` (секунды по шагам: `impl`, `fix`, `checks`, `review`, `respond`,
`validate`, `total`), `executor` (время shell-команд исполнителя и сколько раз он сам гонял полные проверки),
`check_fixes`, `retries`, `diff_bytes`, `checks_load` (по прогону проверок: длительность, сколько секунд
машина ждала память и диск по PSI, load average и swap до и после — чтобы медленные проверки можно было
отличить от перегруженной машины; сводка — в `llm-loop stats`), `impl_models` (какие модели исполнителя реально работали в запуске; `stats` сводит запуски по моделям),
`impl_transport` (`"opencode"`, `"agy"`, `"claude"` или `null` при `--review-only`), `impl_agy_usage` (последний
кумулятивный `usage` текущей беседы при `impl_transport == "agy"` для точного прироста токенов при `--continue`,
иначе `null`), `check_timeouts` (сколько прогонов проверок убито по таймауту и повторено), `impl_tree` (снимок
дерева после штатного `impl` и `checks-0-fix*` — для пропуска повторного `impl` при `--continue` после `INFRA`),
а также `head` и `args` — по ним работает `--continue`. Расходы: `cost_usd` — общая стоимость вызовов Claude
(`executor_cost_usd + review_cost_usd`), `executor_cost_usd` — ходы исполнителя `claude -p`, `review_cost_usd` —
ревьюер и валидатор `claude -p`, `opencode_cost_usd` — все ходы opencode, `executor_tokens`/`review_tokens` —
раздельный учёт токенов исполнителя и ревьюера (с дельтовым учётом многоходовых бесед `agy`, включая
`--continue` и форматный догон `dual`-ревью, а также `usage` из `claude -p`), `tokens` — их сумма
(input/output/reasoning/cache). `llm-loop spent` и `stats` показывают общий итог, разбивку по ролям
(при ненулевом `executor_cost_usd` — `(исполнитель $X.XX, ревьюер $Y.YY)`) и неразнесённый остаток старых
строк `ledger.jsonl`. У подписочных провайдеров cost=0, реальный расход — токены и кредиты в консоли провайдера.
В `summary.md` печатается команда открытия сессии соответствующего клиента (`opencode -s <id>`,
`agy --conversation <id>` или `claude --resume <id>`).
В stderr запуска видно, чем занят исполнитель (`opencode: edit src/x.rs`, `agy: write_file src/x.rs`,
`claude: Bash make test`); после 5 минут без событий пишется `нет событий N с` — процесс жив, модель думает
или идёт долгая команда.

Дополнительные ходы в той же сессии (не больше одного на ход): `<ход>-retry.jsonl` — повтор после обрыва связи
с моделью; `<ход>-bg.jsonl` — ход закончился, пока
исполнитель «ждал» свою фоновую команду (ход `opencode`/`agy`/`claude` может завершиться, не дожидаясь фона, и такой
текст — не отчёт); `respond-N-fmt.jsonl` — в ответе на ревью нет списка `FINDING`. Ходы с фоновыми командами
перечислены в `background_turns` в `result.json`.

## A/B исполнителей: `tools/ab_replay.py`

Сравнить модели исполнителя на уже сделанной работе: пункты готового эпика переигрываются другой моделью в отдельном
worktree (с базы коммита пункта, с тем же заданием и `--scope`; не цепочкой), для пары «исходный запуск / переигровка»
считаются метрики (статус, раунды, ходы исправления, время хода, находки первого ревью) и слепой судья Claude сравнивает
итоговые diff в случайном порядке. Запуск из основного репозитория проекта:

```sh
tools/ab_replay.py --worktree ../proj-ab --from <коммит перед 1-м пунктом> --to <последний коммит эпика> --model провайдер/модель
tools/ab_replay.py --worktree ../proj-ab --runs <запуск>[,<запуск>…] --model ...   # выбрать пункты (например, где были раунды)
```

Результаты — `report.md` и `results.json` в `~/.local/state/llm-loop-ab/ab-<время>/` (журнал переигровок отдельный). Пока
идёт серия, не меняйте `bin/` и `skills/` этого репозитория, `.git/config` основного репозитория (ветки можно) и конфиги
opencode: это защищённые пути, запуск остановится SAFETY. Один прогон на пункт и судья того же семейства, что ревьюер:
различия в один-два пункта — шум; оценка по diff, тесты судья не запускает.

## Разработка

```sh
make test      # набор тестов без моделей: opencode, claude и agy подменены заглушками
```

Скрипт один файл (`bin/llm-loop`), только stdlib. Логика безопасности — чистые функции и защитные проверки;
любые правки в них сопровождайте тестом.
