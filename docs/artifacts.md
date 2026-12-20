[← README](../README.md) · [Конфигурация](configuration.md) · [Безопасность](security.md) · **Артефакты** · [A/B](ab-replay.md) · [Шаблон задания](task-template.md)

# Артефакты запуска, журнал и механика конвейера

[Журнал и worktree](#где-хранится-журнал) · [Файлы запуска](#файлы-внутри-каталога-запуска) · [Поля `result.json`](#поля-resultjson-и-учёт-расходов) · [`--continue`](#продолжение-запуска---continue) · [Кэш проверок](#проверки-до-ревью-и-reuse_green_checks) · [Повторные гейты](#повторные-гейты-ветки---after-и---note)

---

## Где хранится журнал

Артефакты лежат **вне репозитория** — они не попадают в снимки дерева и diff, а исполнитель не видит чужих ревью:

```text
<состояние>/
└── <имя-репозитория>-<хеш-пути>/
    ├── ledger.jsonl              # сводный журнал для stats и spent
    └── <время>/                  # каталог конкретного запуска
        ├── task.md
        ├── impl.jsonl / impl.md
        ├── checks-0.log
        ├── diff-0.patch
        ├── review-1.md
        ├── result.json
        └── summary.md
```

Базовый каталог `<состояние>` выбирается по порядку: `$LLM_LOOP_HOME` → `$XDG_STATE_HOME/llm-loop` → `~/.local/state/llm-loop`. Узнать путь для текущего репозитория: `llm-loop home`.

- **Общий журнал для `git worktree`:** все worktree одного репозитория пишут в один каталог (в `result.json` и `ledger.jsonl` сохраняется поле `worktree`).
- **Миграция старых запусков:** `llm-loop migrate` переносит запуски из `.llm-loop/` проекта во внешний журнал (переписывает `run_dir`, архивирует `ledger.jsonl` → `ledger.jsonl.migrated`). Записки оркестратора (`epic.md`, `pr.md`) остаются в `.llm-loop/`, поэтому каталог по-прежнему добавляется в `.gitignore`.
- Аргумент `<запуск>` в CLI принимает имя каталога из журнала, полный путь или `.llm-loop/<запуск>`.

---

## Файлы внутри каталога запуска

| Файл | Назначение |
|---|---|
| `task.md` | Исходная постановка задачи |
| `impl.jsonl` / `impl.md` | Сырой поток исполнителя (`opencode`, `agy` или `claude`) и итоговый отчёт |
| `checks-N.log` | Лог выполнения `check_cmd` |
| `checks-N-fixK.jsonl` / `.md` / `.log` | Ход исправления красных проверок и их повторный прогон |
| `prev-checks-0-fixK.md` | Отчёты доревьюшных исправлений, перенесённые при быстром `--continue` |
| `diff-N.patch` | Diff задачи (`git diff -D`: удалённые файлы одним заголовком; крупные файлы из `diff_collapse` свёрнуты со статистикой) |
| `delta-0.patch` / `delta-N.patch` | Повторный гейт (`--after`): изменения после прошлого гейта (`delta-0.patch`); в раундах ответа: дельта правок раунда для валидации (`delta-N.patch`) |
| `review-1.md` | Текст ревью (при `dual`: `review-1-a.md`, `review-1-b.md` + объединённый `review-1.md`) |
| `review-1.raw.json` / `review-1.jsonl` | Сырой ответ ревьюера (`raw.json` пишется потоково с `flush` для `claude` и `agy`, `jsonl` для `opencode`; при повторе — `<tag>-retry.*`, при догоне `agy` после `denied_actions` по `command` — `<tag>-recover-N.raw.json`) |
| `state.json` | Атомарный чекпоинт незавершённого запуска (`SIGKILL`-восстановление для `--continue`; удаляется в `finish()`) |
| `respond-N.md` / `validate-N.md` | Ответ исполнителя на ревью и валидация раунда |
| `result.json` | Структурированный итог запуска (статус, находки, файлы, метрики, расходы) |
| `summary.md` | Краткая сводка, команда открытия сессии (`opencode -s <id>`, `agy --conversation <id>`, `claude --resume <id>`) и фактический `ревьюер: <reviewer>` (для гейтов без исполнителя строка сессии не выводится) |
| `<ход>.session.json` | Экспорт прерванной сессии `opencode` (автоимпорт при `--continue`) |

**Дополнительные автоходы (не больше одного на ход):**
- `<ход>-retry.jsonl` — повтор в той же сессии после обрыва связи с моделью;
- `<ход>-bg.jsonl` — повтор, если ход завершился, пока исполнитель «ждал» фоновую команду (перечислены в `background_turns`);
- `respond-N-fmt.jsonl` — догон за форматом при отсутствии списка `FINDING`.

> [!NOTE]
> В `stderr` запуска в реальном времени выводится текущее действие исполнителя (`opencode: edit src/x.rs`, `agy: write_file src/x.rs`, `claude: Bash make test`). После 5 минут без событий печатается `нет событий N с` — процесс жив, модель думает или идёт долгая команда.

---

## Поля `result.json` и учёт расходов

По `ledger.jsonl` в корне журнала работают `llm-loop stats` и `llm-loop spent`.

| Группа | Поля | Описание |
|---|---|---|
| **Тайминги и проверки** | `timings`, `executor`, `check_fixes`, `retries`, `check_timeouts`, `diff_bytes`, `raw_diff_bytes`, `collapsed_files`, `checks_reused_from`, `short_circuit`, `read_coverage` | Секунды по шагам (`impl`, `fix`, `checks`, `review`, `respond`, `validate`, `total`), время shell-команд исполнителя, размер патча до/после `diff_collapse`, список свёрнутых файлов, причина короткого замыкания в `OPEN` (`"clarify"`, `"noop"`, `"flake_check"` или `null`) и компактное покрытие чтения первого ревью (`ratio`, `context_reads`, `git_diff_calls` или `null`) |
| **Нагрузка машины** | `checks_load` | По прогону проверок: длительность, ожидание памяти/диска по PSI, load average и swap до/после — позволяет отличить медленные тесты от перегруженного хоста (сводка в `stats`) |
| **Модели и продолжение** | `impl_models`, `impl_transport`, `reviewer`, `review_transport`, `impl_agy_usage`, `impl_tree`, `review_sides`, `safety_step`, `safety_role`, `head`, `args`, `note`, `worktree`, `background_turns` | Реально работавшие модели исполнителя и ревьюера (`stats` сводит по ним; `reviewer`/`review_transport` равны `null` при остановке до ревью), транспорт (`"opencode"`/`"agy"`/`"claude"`/`"dual"`/`null`), кумулятивный `usage` для дельт `agy`, снимок дерева для быстрого `--continue`, разбивка сторон `dual`, атрибуция `SAFETY` (`step`/`role`) |
| **Расходы и токены** | `cost_usd`, `executor_cost_usd`, `review_cost_usd`, `opencode_cost_usd`, `executor_tokens`, `review_tokens`, `tokens` | `cost_usd = executor_cost_usd + review_cost_usd` (Claude); токены `input`/`output`/`reasoning`/`cache` раздельно и суммой (с дельтовым учётом многоходовых бесед `agy`, `--continue` и форматного догона `dual`) |

`llm-loop spent` и `stats` показывают общий итог, разбивку по ролям (при ненулевом `executor_cost_usd` — `(исполнитель $X.XX, ревьюер $Y.YY)`) и неразнесённый остаток старых строк `ledger.jsonl`. У подписочных провайдеров `cost = 0` — реальный расход смотрите в токенах и консоли провайдера.

---

## Продолжение запуска (`--continue`)

`--continue <запуск>` подхватывает задачу, базу diff, `--scope` и `--unlock` (новые добавляются), чтобы ревью и коммит охватывали пункт целиком.

```mermaid
flowchart LR
    Start["run --continue"] --> CheckHead{"HEAD сдвинулся?"}
    CheckHead -- "да" --> Err64(["Код 64 → --allow-dirty --base HEAD"])
    CheckHead -- "нет" --> Fast{"INFRA, rounds=0, без --note, дерево то же?"}
    Fast -- "да" --> SkipImpl["Пропуск impl → проверки / ревью"]
    Fast -- "нет" --> SameTr{"Тот же транспорт?"}
    SameTr -- "да" --> Resume["Та же сессия клиента"]
    SameTr -- "нет" --> Handoff["Новая сессия + diff --stat и отчёты"]
```

- **Тот же транспорт:** исполнитель продолжает в своей сессии без перечитывания кода с нуля (прерванная сессия `opencode` импортируется из `<ход>.session.json`).
- **Смена транспорта** (изменился `impl_transport` в конфиге или сработала межтранспортная эскалация): стартует новая сессия целевого клиента с `git diff --stat` и прошлыми отчётами (включая `REJECTED`) без дублирования задачи; при пропуске `impl` шапка `build_handoff_head` подкладывается в `checks-0-fix` / `respond-1`.
- **Быстрый пропуск `impl` после `INFRA` или `review-1` `SAFETY`:** если `rounds == 0`, не передан `--note`, нет файла прерванной сессии `opencode` и дерево не изменилось (сверка по `impl_tree`, для старых `INFRA`-запусков — по `checks_tree`; для `SAFETY` строго при `safety_role == "reviewer"`, `safety_step == "review-1"`, `checks_rc == 0` и `impl_tree == checks_tree`), конвейер переносит `impl.md`, `prev-checks-0-fix*`, `impl_transport` и `impl_agy_usage` и сразу идёт к проверкам (а если дерево уже зелёное — сразу к ревью).
- **Восстановление после `SIGKILL` (`state.json`):** пока запуск выполняется, конвейер атомарно обновляет `state.json` (`run_dir`, `head`, `base_tree`, `args`, `review_only`, `rounds`, `session`, `impl_transport`, `impl_models`, `impl_tree`, `impl_agy_usage`) и удаляет его в `finish()`. При `FileNotFoundError` на `result.json` команда `--continue` читает `state.json` с теми же проверками `HEAD`, `base_tree` и запретом `--review-only` (битый `result.json` по-прежнему даёт код `64`).

---

## Проверки до ревью и `reuse_green_checks`

- Конвейер сам запускает `check_cmd` сразу после хода исполнителя: при красных проверках лог возвращается исполнителю в ту же сессию (до `check_fix_turns` ходов, без вызова ревьюера), а ревьюер смотрит уже зелёное дерево. Исполнителю достаточно запускать точечные тесты. Если в ходе исправления `checks-*-fixK` дерево не изменилось или в ответе есть `нужно решение:`, конвейер немедленно останавливается в `OPEN` (`short_circuit = "flake_check"`) без повторного прогона проверок (чтобы не маскировать флейк).
- В `--review-only` и `--skip-impl` сессии исполнителя нет, поэтому красные проверки уходят в раунд вместе с ревью (для ответа и последующих исправлений в новой сессии подкладывается `build_handoff_head`).
- При `reuse_green_checks = true` любой запуск не повторяет `checks-0`, если ровно это дерево уже прошло ту же `check_cmd` в прошлом запуске — результат и лог переиспользуются (`checks_reused_from` в `result.json`).

---

## Повторные гейты ветки (`--after` и `--note`)

- **`--after <гейт>`** передаёт ревьюеру прошлое ревью и `delta-0.patch` (только изменения после прошлого гейта; полный diff лежит рядом). Ревьюер проверяет закрытие прошлых находок, новое целиком и стыки с остальной веткой. База (`--base`) должна совпадать, а прошлый гейт — иметь `COVERAGE: full`.
- **`--note "F3: не делать — причина"`** фиксирует решения по находкам, чтобы гейт не повторял их повторно (если новые правки их не касаются).

> [!TIP]
> В цепочке `--after` заметки из `--note` переносятся в следующий гейт автоматически через поле `note` в `result.json` — повторять их руками не нужно. Запуск финального гейта не коммитится.
