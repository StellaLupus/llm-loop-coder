<div align="center">

# llm-loop-coder

**Один ИИ пишет код — другой независимо ревьюит — первый правит — второй валидирует.**

Работает в любом git-репозитории. Управляется из Claude Code, OpenCode, Google Antigravity или терминала.

<p align="center">
  <img src="https://img.shields.io/badge/Python-%E2%89%A5%203.11-3776AB?style=flat-square&logo=python&logoColor=white" height="20" alt="Python 3.11+">&nbsp;
  <img src="https://img.shields.io/badge/dependencies-stdlib%20only-2EA44F?style=flat-square" height="20" alt="Zero Dependencies">&nbsp;
  <img src="https://img.shields.io/badge/clients-Claude%20%7C%20OpenCode%20%7C%20Antigravity-6E5494?style=flat-square" height="20" alt="Clients">
</p>

[Быстрый старт](#быстрый-старт) · [Команды](#основные-команды) · [Конфигурация](#конфигурация) · [Коды возврата](#коды-возврата) · [Безопасность](#безопасность) · [Документация](#документация)

</div>

---

## Как это работает

```mermaid
flowchart LR
    Task["Задание"] --> Impl["Исполнитель"]
    Impl --> Checks{"check_cmd"}
    Checks -- "красные (до N ходов)" --> Impl
    Checks -- "зелёные" --> Review["Ревьюер (read-only)"]
    Review -- "PASS" --> Pass(["PASS → commit"])
    Review -- "CHANGES_REQUESTED" --> Respond["Ответ на ревью"]
    Respond --> Checks2{"check_cmd"}
    Checks2 -- "зелёные" --> Val{"Валидация"}
    Checks2 -- "красные" --> Open(["OPEN"])
    Val -- "PASS" --> Pass
    Val -- "не закрыто" --> Open
```

| Компонент | Клиенты / механизм | Что делает |
|---|---|---|
| **Исполнитель** | [OpenCode](https://opencode.ai), `agy`, `claude -p` | Все ходы идут в одной сессии; при эскалации или смене транспорта задача, `git diff --stat` и прошлые отчёты передаются в новую сессию |
| **Ревьюер и валидатор** | `claude`, `opencode`, `agy`, **`dual`** | Строгий read-only режим без наследования прав проекта; `dual` запускает двух независимых ревьюеров параллельно (слияние по OR) |
| **Проверки** | `check_cmd` (lint + тесты) | `PASS` невозможен при красных проверках; ошибки правятся до ревью, а зелёный результат на том же дереве переиспользуется |
| **Атомарный коммит** | `llm-loop commit` | Коммитит ровно файлы запуска и только если дерево не изменилось после ревью; журнал хранится вне проекта |
| **Оркестратор** | `llm-loop epic` | Проводит серию задач по плану, коммитит каждый `PASS`, прогоняет финальный гейт ветки и открывает PR |

---

## Установка

**Требования:** Python ≥ 3.11 (stdlib), `git` (для параллельных управляемых worktree `--worktree` требуется `git >= 2.40`), хотя бы один клиент в `PATH` (`opencode`, `claude` или `agy`), для PR — `gh`.

### Из релиза (рекомендуется)

```sh
curl -fsSL https://github.com/StellaLupus/llm-loop-coder/releases/latest/download/install.sh | sh
```

Установщик скачивает релизный архив, проверяет `SHA256SUMS`, раскладывает версию в `~/.local/share/llm-loop-coder/releases/<tag>` с атомарным симлинком `current`, создаёт симлинки `~/.local/bin/llm-loop` и skills `llm-loop`, `llm-loop-epic` в `~/.claude/skills` и `~/.config/opencode/skills`, а в `~/.gemini/config/skills` ставит управляемые копии (Antigravity блокирует `read_file` по симлинкам за пределы воркспейса и `~/.gemini`; при `llm-loop update` копии обновляются автоматически).

- **Проверка и обновление:** `llm-loop update --check`, `llm-loop update`, откат или пиннинг: `llm-loop update --version v1.0.0`.
- **Удаление:** `~/.local/share/llm-loop-coder/current/install.sh --uninstall`.
- **Переопределение путей:** `LLM_LOOP_BIN_DIR`, `LLM_LOOP_SKILLS_DIR`, `LLM_LOOP_INSTALL_DIR`, `LLM_LOOP_VERSION`.

### Из git-клона (для разработки)

```sh
git clone https://github.com/StellaLupus/llm-loop-coder.git ~/llm-loop-coder
cd ~/llm-loop-coder && make install
```

В этом режиме `~/.local/bin/llm-loop`, `~/.claude/skills` и `~/.config/opencode/skills` ведут симлинками напрямую в клон, а в `~/.gemini/config/skills` ставятся управляемые копии — после `git pull` выполните `make install` для их обновления (удаление — `make uninstall`).

> [!NOTE]
> Глобальные skills **`code-review-and-quality`** (ревью) и **`receiving-code-review`** (ответ на ревью) не входят в репозиторий и должны лежать в каталоге skills вашего клиента. Имена переопределяются ключами `review_skill` и `respond_skill`.

*Проверено на: opencode 2.2.5, Claude Code 2.1.314, agy 1.5.27, git 2.56, Python 3.14.*

---

## Быстрый старт

### 1. Одна задача из терминала

```sh
cd ваш-проект
llm-loop init                         # создаст .llm-loop.toml и добавит .llm-loop/ в .gitignore
llm-loop run -f задание.md            # образец задания: docs/task-template.md
cat "$(llm-loop home)"/*/result.json  # посмотреть итог запуска
llm-loop commit -m "Сообщение"        # закоммитить, если PASS
```

### 2. Через ИИ-агента (skills и эпики)

- **Одна задача:** вызовите `/llm-loop` в Claude Code, OpenCode или Antigravity.
- **Серия задач по плану:** запускайте оркестратор из терминала — он сам откроет нужный клиент с доступом к журналу и автосжатием контекста:
  ```sh
  llm-loop epic "прогони пункты 3.1–3.5 из docs/plan.md"
  llm-loop epic -- --continue         # продолжить прерванную сессию
  ```

---

## Основные команды

| Команда | Назначение |
|---|---|
| `llm-loop --version` | Показать установленную версию `llm-loop` |
| `llm-loop update [--check\|--version TAG]` | Проверить или установить обновление из GitHub Releases (с проверкой `SHA256SUMS` и откатом) |
| `llm-loop init` | Создать `.llm-loop.toml` (угадывает `check_cmd`) и добавить `.llm-loop/` в `.gitignore` |
| `llm-loop run -f task.md` | Запустить полный цикл реализации, проверок и ревью |
| `llm-loop run --worktree <name> -f task.md` | Запустить задачу параллельно в изолированном управляемом `git worktree` (требует `git >= 2.40`) |
| `llm-loop run --continue <id\|name>` | Продолжить остановленный запуск (`INFRA`, `OPEN`, `SAFETY`, `SIGKILL`) по ID или короткому имени слота (автопереключается в его worktree); принимает `--note`, `--scope`, `--unlock` |
| `llm-loop run --review-only --base <ref>` | Гейт ветки: ревью + проверки, без правок и коммита |
| `llm-loop run --review-only --base <ref> --after <id>` | Повторный гейт: только новые изменения и проверка прошлых находок (`--note` фиксирует решения) |
| `llm-loop commit [id\|name] -m "..."` | Закоммитить файлы `PASS`-запуска (в т.ч. по короткому имени слота; для `OPEN` — `--accept-open --reason "..."`) |
| `llm-loop worktree [list\|rm <name\|id>]` | Показать управляемые worktree с живым статусом и удалить неактивный слот |
| `llm-loop epic "задание"` | Интерактивная сессия оркестратора (`epic_transport` или `--transport`) |
| `llm-loop stats` · `spent` · `leftovers` | Время по шагам и причины остановок · расходы в `$`/токенах · отложенные находки (`--since ISO`) |

---

## Конфигурация

Приоритет слоёв: **умолчания** `<` **глобальный `~/.config/llm-loop.toml`** `<` **`.llm-loop.toml` проекта** `<` **`LLM_LOOP_<КЛЮЧ>`**.

> [!TIP]
> Подписки, модели и ревьюера удобно вынести один раз в глобальный `~/.config/llm-loop.toml`, а в каждом проекте хранить только `check_cmd` и `forbidden_extra`.

```toml
# ~/.config/llm-loop.toml — подписки + парное ревью (в проекте достаточно check_cmd)
impl_model = "alibaba-token-plan/qwen4-max"
epic_endpoint = "token-plan"
review_transport = "dual"
review_models = ["kimi-code-plan-global/k3.1-pro", "alibaba-token-plan/glm-5.3"]
impl_rules = ["Для изменения поведения сначала тест (skill test-driven-development)."]
```

<details>
<summary><b>Другие готовые пресеты (.llm-loop.toml)</b></summary>

**Полный цикл на Antigravity CLI:**
```toml
check_cmd = "make lint && make test"
impl_model = "agy"
review_transport = "agy"
epic_transport = "agy"
```

**Полный цикл на Claude Code с эскалацией на Opus со 2-го раунда:**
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

Полный справочник всех ключей, транспортов, парного ревью и настройки `token-plan` — в [docs/configuration.md](docs/configuration.md).

---

## Коды возврата

| Код | Статус | Значение и дальнейшее действие |
|---:|---|---|
| `0` | 🟢 **PASS** | Проверки зелёные, ревью пройдено — можно коммитить (`llm-loop commit`) |
| `1` | 🟡 **OPEN** | Остались находки, красные проверки, `COVERAGE: partial` или правки вне `--scope` — `run --continue` или `commit --accept-open --reason "..."` |
| `2` | 🟠 **INFRA** | Сбой клиента, проверок или таймаут — повторить через `run --continue` (при неизменном дереве `impl` пропустится) |
| `3` | 🔴 **SAFETY** | Самовольный commit, правка защищённых/запрещённых файлов без `--unlock` или грязное дерево — требуется человек |
| `64` | ⚪ **CONFIG** | Неверные аргументы, опечатка в конфиге или битый JSON MCP-конфига (`result.json` не создаётся) |

---

## Безопасность

Защита не полагается на промпт: превентивные запреты клиента всегда дублируются пост-проверкой `check_guards`.

- **Целостность дерева и `HEAD`** — самовольный `git commit` или изменение защищённых путей (`.env*`, `.git/hooks`, `.claude`, конфиги клиентов, сам `llm-loop`, журнал) по SHA-256 → `SAFETY`.
- **Границы правок** — правка `forbidden` без `--unlock` → `SAFETY`; выход за `--scope` → `OPEN` на усмотрение ревьюера и автора задачи.
- **Изоляция MCP (fail-closed)** — по умолчанию исполнителю запрещены **все** MCP-серверы на всех трёх клиентах (белый список задаётся через `executor_mcp_allow`).
- **Read-only ревьюер** — только чтение и защищённая обёртка над `git` (`diff/log/show/status` без `--output`, пайпов, редиректов и внешних хелперов).

> [!IMPORTANT]
> Песочницы ОС (`agy_sandbox`, `claude_sandbox`) по умолчанию выключены. Без них (и всегда для `opencode`) исполнитель работает под вашим пользователем — для недоверенного кода используйте контейнер или VM. Подробнее — в [docs/security.md](docs/security.md).

---

## Документация

| Документ | Что внутри |
|---|---|
| [docs/configuration.md](docs/configuration.md) | Все ключи `.llm-loop.toml`, глобальный конфиг, транспорты (`claude`, `opencode`, `agy`, `dual`), `llm-loop epic` и Alibaba Token Plan |
| [docs/security.md](docs/security.md) | Модель безопасности, `check_guards`, песочницы, изоляция MCP, read-only `git`, очистка окружения и ограничения |
| [docs/artifacts.md](docs/artifacts.md) | Внешний журнал, файлы запуска, поля `result.json`, механика `--continue`, повторных гейтов (`--after`/`--note`) и миграции |
| [docs/ab-replay.md](docs/ab-replay.md) | A/B-сравнение моделей исполнителя с помощью `tools/ab_replay.py` |
| [docs/task-template.md](docs/task-template.md) | Образец самодостаточного задания для исполнителя |

---

## Разработка

```sh
make test   # тесты без реальных моделей: opencode, claude и agy подменены заглушками
```

Весь инструмент — один файл [`bin/llm-loop`](bin/llm-loop) без внешних зависимостей. Логика безопасности построена на чистых функциях и защитных проверках; любые правки в ней сопровождайте тестами.
