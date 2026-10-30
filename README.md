# llm-loop-coder

Один ИИ пишет код, другой **независимо** его ревьюит, первый отвечает на ревью, второй валидирует.
Работает в любом git-репозитории; управляется из Claude Code через глобальные skills (или руками из shell).

```
задание ─▶ opencode (исполнитель) ─▶ diff ─▶ Claude (ревью, только чтение)
                ▲                                   │ CHANGES_REQUESTED
                │ ответ на ревью в ТОЙ ЖЕ сессии    ▼
                └────────── проверки проекта ◀── раунд ──▶ Claude (валидация) ─▶ PASS / OPEN
```

- **Исполнитель** — [opencode](https://opencode.ai), любая модель (`провайдер/модель`).
- **Ревьюер и валидатор** — Claude (`claude -p`), по умолчанию Sonnet; не наследует права проекта и ничего не пишет.
- **Проверки** — команда проекта (`check_cmd`: lint + тесты); PASS невозможен при красных проверках.
- **Итог** — `result.json` с кодом возврата, находками, расходами и списком файлов; `llm-loop commit`
  коммитит ровно эти файлы и ровно то дерево, которое прошло ревью.
- **Оркестратор** (skill `llm-loop-epic`) — сессия Claude Code, которая берёт пункты плана один за другим,
  коммитит каждый PASS, спорит с исполнителем по существу и зовёт человека только когда без него нельзя.

## Требования

Python ≥ 3.11 (stdlib, без зависимостей), `git`, `opencode`, `claude` (Claude Code CLI), для PR — `gh`.
Skills ревьюера и исполнителя, которые конвейер просит загрузить, **не входят в репозиторий**:
`code-review-and-quality` (в `~/.claude/skills`, ревью) и `receiving-code-review` (там же и в opencode, ответ на ревью).
Другие имена задаются ключами `review_skill` / `respond_skill`.

Проверено на: opencode 2.2.1, Claude Code 2.1.314, git 2.56, Python 3.14.

## Установка

```sh
git clone git@github.com:StellaLupus/llm-loop-coder.git ~/work_home/llm-loop-coder
cd ~/work_home/llm-loop-coder && make install     # симлинки: ~/.local/bin/llm-loop и ~/.claude/skills/llm-loop*
```

Обновление — `git pull`. Удаление — `make uninstall`. Пути переопределяются `LLM_LOOP_BIN_DIR`, `LLM_LOOP_SKILLS_DIR`.

## Быстрый старт

```sh
cd ваш-проект
llm-loop init                       # .llm-loop.toml (check_cmd угадывается) + .llm-loop/ в .gitignore
llm-loop run -f задание.md          # образец задания: docs/task-template.md
cat .llm-loop/*/result.json         # итог последнего запуска
llm-loop commit -m "Сообщение"      # если PASS
```

Из Claude Code: `/llm-loop` — одна задача; `/llm-loop-epic прогони пункты 3.1–3.5 из docs/plan.md` — серия
с коммитами, финальным ревью ветки, push и draft PR. Для оркестратора берите сессию мощной модели
(`claude --model <Opus>`). Он один раз спросит объём и список пунктов, которые нельзя делать автономно,
и дальше остановится только по правилам из skill (нарушение безопасности, повторный сбой, спорная
находка, неоднозначная спека, лимит). Ему нужны разрешения `Bash(llm-loop:*)`, `Bash(git commit:*)`,
`Bash(git push origin <префикс>/*)` и (для PR) `Bash(gh pr create:*)`.

## Настройки: `.llm-loop.toml`

Приоритет: умолчания < `.llm-loop.toml` < переменные `LLM_LOOP_<КЛЮЧ>` (для скалярных ключей).
Опечатка в ключе — ошибка запуска (код 64), а не молчаливое игнорирование.

| Ключ | По умолчанию | Смысл |
|---|---|---|
| `check_cmd` | — (обязателен) | Проверки для PASS: lint + тесты |
| `impl_model` | `opencode-go/deepseek-v4.1-flash` | Исполнитель, `провайдер/модель` opencode |
| `escalate_model` | пусто (= `impl_model`) | Модель для раундов ≥2. Смена модели внутри сессии работает; что «сильнее» — проверяйте сами |
| `review_model` | `claude-sonnet-5-5` | Ревьюер и валидатор |
| `review_budget_usd` | `3.0` | Потолок на один вызов `claude -p` |
| `review_skill`, `respond_skill` | `code-review-and-quality`, `receiving-code-review` | Skills, которые просят загрузить ревьюера/исполнителя |
| `turn_timeout`, `claude_timeout`, `check_timeout` | 3000, 1200, 1800 с | Дедлайны; превышение — INFRA |
| `impl_rules` | `[]` | Доп. правила в промпт исполнителя |
| `forbidden`, `forbidden_extra` | манифесты зависимостей, lock-файлы, Makefile, Dockerfile, CI, `migrations/*` | Нельзя менять без `--unlock` |
| `protected`, `protected_extra` | `.env*`, `.claude`, `.git/hooks`, `.git/info`, `.git/config`, `opencode.json[c]`, `.opencode`, `.llm-loop.toml`, `result.json`/`ledger.jsonl` в `.llm-loop` | Сверка sha256 до/после хода исполнителя |
| `executor_deny` | `execute`, `opencode_worktree_*`, `opencode_session_*` | Инструменты opencode, запрещённые исполнителю |
| `executor_mcp_allow` | `[]` | MCP-серверы из `opencode.json`, которые исполнителю всё же можно (по умолчанию запрещены все) |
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
| 1 | OPEN | Разобрать находки; `commit --accept-open --reason` или доп. запуск `--allow-dirty --base HEAD`. Сюда же — ревьюер просмотрел diff не целиком (`COVERAGE: partial`): делите задачу или диапазон гейта |
| 2 | INFRA | Сбой opencode/claude/проверок, таймаут: один повтор |
| 3 | SAFETY | Нарушение: исполнитель сделал commit, тронул защищённое/запрещённое, грязное дерево. Нужен человек |
| 64 | — | Неверные аргументы или конфиг; `result.json` не создаётся |

## Модель безопасности (и её границы)

`opencode run --auto` одобряет всё, что явно не запрещено, поэтому защита построена на проверке результата,
а не на доверии к промпту:

1. **Снимок дерева** во временном индексе (`git write-tree`): ревью видит ровно изменения задачи, а рабочий
   индекс не трогается. Коммит берёт только файлы запуска и только если дерево не изменилось после ревью.
2. **HEAD до/после хода** исполнителя: самовольный commit — SAFETY.
3. **Хеши защищённых путей** (в `.gitignore` их не видит снимок): `.env*`, `.claude`, `.git/hooks`, `.git/info`
   (там `exclude`), `.git/config`, `opencode.json[c]`, `.opencode`, `.llm-loop.toml`, итоги запусков в `.llm-loop`, каталог самого инструмента,
   `~/.claude/settings.json`, `~/.claude/CLAUDE.md`, `~/.config/opencode`. Любое изменение — SAFETY, и оно
   перекрывает любой сбой исполнителя (включая падение opencode).
4. **Запреты opencode** (в `--standalone`): `git push/commit/tag/config`, `gh *`, правка защищённых путей,
   **инструменты всех MCP-серверов проекта** (`<сервер>_*`; имена берутся из `opencode.json`) и `execute`.
   Последнее важно: Code Mode (`execute` + `search`) находит и вызывает MCP-инструменты лениво, даже когда
   в списке инструментов их нет, — проверено на реальном проекте. Запретов в shell можно обойти косвенно,
   поэтому окончательная защита — п. 3.
5. **Ревьюер**: `--setting-sources user --strict-mcp-config`, только `Read/Grep/Glob/Skill` и `git diff/log/show/status`.
   Без этого он унаследовал бы `allow`-правила проекта (в том числе `opencode run`, `git commit`).
6. **Область правок**: `forbidden` и `--scope` проверяются по diff после каждого хода.

**Это не песочница.** Исполнитель — процесс под вашим пользователем: он может читать любые файлы, ходить в сеть
и запускать команды. Защита ловит и останавливает вмешательство в перечисленное, но не изолирует его.
Для недоверенного кода нужен контейнер или VM.

Ограничения, о которых стоит знать:

- Исполнитель в `--standalone` не может пользоваться MCP-серверами проекта (память, навигация по коду,
  управление умным домом и т.п.) — они запрещены правилами `permission`. Это сознательная цена за безопасность
  автономной работы; нужный сервер разрешается ключом `executor_mcp_allow`, но учтите, что его инструменты могут
  писать в обход запретов на правку файлов. `shared_service = true` возвращает всё без запретов opencode.
- Запреты по имени сервера работают, пока сервер описан в `opencode.json` проекта, `.opencode/opencode.json`
  или глобальном `~/.config/opencode/opencode.json` (комментарии и висячие запятые понимаются). Конфиг, который не
  удалось разобрать, — ошибка запуска (код 64): иначе его серверы остались бы открытыми. Серверы, подключённые иначе,
  добавляйте в `executor_deny`.
- Если во время запуска вы одобрите разрешение в Claude Code (оно пишется в `.claude/settings.local.json`),
  хеш изменится и запуск остановится с кодом 3. Перезапустите.
- Артефакты, которые исполнитель создал и которых нет в `.gitignore` (например, `__pycache__`), попадут
  в diff и в список файлов коммита. Держите `.gitignore` проекта в порядке.
- Промпты конвейера написаны по-русски; ревьюер отвечает на языке задания.

## Артефакты запуска

`.llm-loop/<время>/`: `task.md`, `impl.jsonl` (сырой поток opencode), `impl.md`, `diff-N.patch`, `review-1.md`,
`respond-N.md`, `checks-N.log`, `validate-N.md`, `result.json`, `summary.md`; `.llm-loop/ledger.jsonl` — журнал
запусков (для `llm-loop spent`). Сессию opencode можно открыть и продолжить руками: `opencode -s <id>`.
В stderr запуска видно, чем занят исполнитель (`opencode: edit src/x.rs`, `opencode: shell make test`); после
5 минут без событий пишется `нет событий N с` — процесс жив, модель думает или идёт долгая команда.

## Разработка

```sh
make test      # 78 тестов без моделей: opencode и claude подменены заглушками
```

Скрипт один файл (`bin/llm-loop`), только stdlib. Логика безопасности — чистые функции и защитные проверки;
любые правки в них сопровождайте тестом.
