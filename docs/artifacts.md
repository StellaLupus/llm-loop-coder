[← README](../README.md) · [Конфигурация](configuration.md) · [Безопасность](security.md) · **Артефакты** · [A/B](ab-replay.md) · [Шаблон задания](task-template.md)

# Артефакты запуска, журнал и механика конвейера

[Журнал и worktree](#где-хранится-журнал) · [Файлы запуска](#файлы-внутри-каталога-запуска) · [Поля `result.json`](#поля-resultjson-и-учёт-расходов) · [`--continue`](#продолжение-запуска---continue) · [Кэш проверок](#проверки-до-ревью-и-reuse_green_checks) · [Повторные гейты](#повторные-гейты-ветки---after-и---note)

---

## Где хранится журнал

Артефакты лежат **вне репозитория** — они не попадают в снимки дерева и diff, а исполнитель не видит чужих ревью:

```text
<состояние>/
└── <имя-репозитория>-<хеш-пути>/
    ├── ledger.jsonl                        # сводный журнал запусков MAIN_ROOT
    ├── committed-check.json / .log         # кэш зелёных проверок последнего кросс-worktree коммита
    ├── <время>/                            # каталог запуска в MAIN_ROOT
    │   ├── task.md
    │   ├── impl.jsonl / impl.md
    │   ├── checks-0.log
    │   ├── diff-0.patch
    │   ├── review-1.md
    │   ├── result.json
    │   └── summary.md
    └── wt/
        └── <wt-slug>/                      # иммутабельный поджурнал linked worktree
            ├── ledger.jsonl                # журнал слота (агрегируется в stats и spent)
            └── <время>-<wt-slug>/          # каталог конкретного запуска в слоте
                └── ...
```

Базовый каталог `<состояние>` выбирается по порядку: `$LLM_LOOP_HOME` → `$XDG_STATE_HOME/llm-loop` → `~/.local/state/llm-loop`. Узнать путь для текущего репозитория: `llm-loop -C <repo> home` (всегда печатает корневой `RUNS`). Посмотреть компактную сводку последнего или указанного запуска: `llm-loop -C <repo> show [RUN|name] [--json]`.

- **Поджурналы для `git worktree`:** запуски в `MAIN_ROOT` пишутся в `RUNS/<время>/` и `RUNS/ledger.jsonl`; запуски в linked worktree сразу создаются на постоянном пути `RUNS/wt/<wt-slug>/<время>-<wt-slug>[-n]/` и пишут в `RUNS/wt/<wt-slug>/ledger.jsonl` (в `result.json` сохраняются `worktree` и `worktree_name`). Каталоги запусков не перемещаются, а `stats` и `spent` агрегируют все `ledger.jsonl`.
- **Миграция старых запусков:** `llm-loop migrate` переносит запуски из `.llm-loop/` проекта во внешний журнал (переписывает `run_dir`, архивирует `ledger.jsonl` → `ledger.jsonl.migrated`). Записки оркестратора (`epic.md`, `pr.md`) остаются в `.llm-loop/`, поэтому каталог по-прежнему добавляется в `.gitignore`.
- Аргумент `<запуск>` в CLI принимает имя каталога из журнала (`RUNS/*` или `RUNS/wt/*/*`), короткое имя слота `<name>` (разрешается в последний запуск не-симлинкового поджурнала `RUNS/wt/<name>/` без коллизии с одноимённой папкой в `cwd`), полный путь или legacy-префикс `.llm-loop/<запуск>`.

---

## Файлы внутри каталога запуска

| Файл | Назначение |
|---|---|
| `task.md` | Исходная постановка задачи |
| `impl.jsonl` / `impl.md` | Сырой поток исполнителя (`opencode`, `agy` или `claude`) и итоговый отчёт; при догоне `exec_agy` после отказа `read_file` пишутся `impl-recover-N.jsonl` |
| `checks-N.log` / `checks-commit.log` | Лог выполнения `check_cmd` (`checks-commit.log` — лог проверки стыка при кросс-worktree `llm-loop commit`) |
| `checks-N-fixK.jsonl` / `.md` / `.log` | Ход исправления красных проверок и их повторный прогон |
| `prev-checks-0-fixK.md` | Отчёты доревьюшных исправлений, перенесённые при быстром `--continue` |
| `diff-N.patch` | Diff задачи (`git diff -D`: удалённые файлы одним заголовком; крупные файлы из `diff_collapse` свёрнуты со статистикой) |
| `delta-0.patch` / `delta-N.patch` | Повторный гейт (`--after`): изменения после прошлого гейта (`delta-0.patch`); в раундах ответа: дельта правок раунда для валидации (`delta-N.patch`) |
| `review-1.md` | Текст ревью (при `dual`: `review-1-a.md`, `review-1-b.md` + объединённый `review-1.md`) |
| `review-1.raw.json` / `review-1.jsonl` | Сырой ответ ревьюера (`raw.json` пишется потоково с `flush` для `claude` и `agy`, `jsonl` для `opencode`; при повторе — `<tag>-retry.*`, при догоне `agy` после `denied_actions` по `command` — `<tag>-recover-N.raw.json`) |
| `state.json` | Атомарный чекпоинт незавершённого запуска (`SIGKILL`-восстановление для `--continue`; удаляется в `finish()`) |
| `respond-N.md` / `validate-N.md` | Ответ исполнителя на ревью и валидация раунда |
| `result.json` | Структурированный итог запуска (статус, находки, файлы, метрики, расходы) |
| `summary.md` | Краткая сводка, команда открытия сессии (`opencode -s <id>`, `agy --conversation <id>`, `claude --resume <id>`) и фактический `ревьюер: <reviewer>` (для гейтов без исполнителя строка сессии не выводится; для запусков в linked worktree также выводятся строки `worktree:` и `next:`) |
| `<ход>.session.json` | Экспорт прерванной сессии `opencode` (автоимпорт при `--continue`) |

**Дополнительные автоходы (не больше одного на ход):**
- `<ход>-retry.jsonl` — повтор в той же сессии после обрыва связи с моделью;
- `<ход>-bg.jsonl` — повтор, если ход завершился, пока исполнитель «ждал» фоновую команду (перечислены в `background_turns`);
- `respond-N-fmt.jsonl` — догон за форматом при отсутствии списка `FINDING`.

> [!NOTE]
> В `stderr` запуска в реальном времени выводится текущее действие исполнителя (`opencode: edit src/x.rs`, `agy: write_file src/x.rs`, `claude: Bash make test`). После 5 минут без событий печатается `нет событий N с` — процесс жив, модель думает или идёт долгая команда.

---

## Поля `result.json` и учёт расходов

`llm-loop stats` и `llm-loop spent` агрегируют `RUNS/ledger.jsonl` и все поджурналы `RUNS/wt/*/ledger.jsonl`.

| Группа | Поля | Описание |
|---|---|---|
| **Тайминги и проверки** | `timings`, `executor`, `check_fixes`, `retries`, `recover_count`, `check_timeouts`, `diff_bytes`, `raw_diff_bytes`, `collapsed_files`, `checks_reused_from`, `short_circuit`, `read_coverage` | Секунды по шагам (`worktree_setup` при реальном reflink или `worktree_setup_cmd`, `impl`, `fix`, `checks`, `checks_wait` при ожидании `serialize_checks`, `checks_commit` / `checks_commit_wait` при кросс-worktree коммите (пишутся в `result.json` без мутации append-only `ledger.jsonl` и дочитываются в `stats`), `review`, `respond`, `validate`, `total`), время shell-команд исполнителя, число восстановительных догонов `agy` (`recover_count`), размер патча до/после `diff_collapse`, список свёрнутых файлов, причина короткого замыкания в `OPEN` (`"clarify"`, `"noop"`, `"flake_check"` или `null`) и компактное покрытие чтения первого ревью (`ratio`, `context_reads`, `git_diff_calls` или `null`) |
| **Нагрузка машины** | `checks_load` | По прогону проверок: длительность, ожидание памяти/диска по PSI, load average и swap до/после — позволяет отличить медленные тесты от перегруженного хоста (сводка в `stats`) |
| **Модели и продолжение** | `impl_models`, `impl_transport`, `reviewer`, `review_transport`, `impl_agy_usage`, `impl_tree`, `review_sides`, `safety_step`, `safety_role`, `head`, `args`, `note`, `worktree`, `worktree_name`, `background_turns` | Реально работавшие модели исполнителя и ревьюера (`stats` сводит по ним; `reviewer`/`review_transport` равны `null` при остановке до ревью), транспорт (`"opencode"`/`"agy"`/`"claude"`/`"dual"`/`null`), кумулятивный `usage` для дельт `agy`, снимок дерева для быстрого `--continue`, разбивка сторон `dual`, атрибуция `SAFETY` (`step`/`role`) |
| **Расходы и токены** | `cost_usd`, `executor_cost_usd`, `review_cost_usd`, `opencode_cost_usd`, `executor_tokens`, `review_tokens`, `tokens` | `cost_usd = executor_cost_usd + review_cost_usd` (Claude); токены `input`/`output`/`reasoning`/`cache` раздельно и суммой (с дельтовым учётом многоходовых бесед `agy`, `--continue` и форматного догона `dual`) |

`llm-loop spent` и `stats` показывают общий итог, разбивку по ролям (при ненулевом `executor_cost_usd` — `(исполнитель $X.XX, ревьюер $Y.YY)`), неразнесённый остаток старых строк `ledger.jsonl`, полную подписочную разбивку токенов (`input` / `output` (`thinking`) / `cache_read` — без сложения `output + thinking`, поскольку в `agy` `thinking_tokens` является подмножеством `output_tokens`) по ролям и по категориям «задачи / гейты» (`review_only`), а также сводки по фактическим транспортам (`agy`, `opencode`, `claude`). Дополнительно `stats` выводит сводки по `worktree` (`worktree_setup`, `checks_commit`) и `recover_count`. Мгновенные pre-flight `SAFETY` (`set(timings) == {"total"}` и `total <= 2.0`) исключаются из медиан `stats` (при сохранении `result.json`). У подписочных провайдеров `cost = 0` — реальный расход смотрите в токенах и консоли провайдера.

Для обзора оставшихся находок по серии запусков команда `llm-loop leftovers` поддерживает флаги `--summary` (1 компактная строка на запуск + итог; при отсутствии находок — `оставшихся находок нет`), `--committed-only` (только закоммиченные запуски) и `--no-gates` (исключить `--review-only` гейты).

---

## Продолжение запуска (`--continue`)

`--continue <RUN|name>` подхватывает задачу, базу diff, `--scope` и `--unlock` (новые добавляются), чтобы ревью и коммит охватывали пункт целиком. Короткое имя слота `<name>` разрешается в последний запуск поджурнала `RUNS/wt/<name>/`, а `--continue <RUN|name>` автоматически переключается в целевой worktree запуска до проверки `HEAD` и `check_cmd`.

```mermaid
flowchart LR
    Start["run --continue"] --> CheckHead{"HEAD сдвинулся?"}
    CheckHead -- "да" --> Err64(["Код 64 → --allow-dirty --base HEAD"])
    CheckHead -- "нет" --> Fast{"INFRA / flake_check / review-1 SAFETY, rounds=0, без --note, дерево то же?"}
    Fast -- "да" --> SkipImpl["Пропуск impl → проверки / ревью"]
    Fast -- "нет" --> SameTr{"Тот же транспорт?"}
    SameTr -- "да" --> Resume["Та же сессия клиента"]
    SameTr -- "нет" --> Handoff["Новая сессия + diff --stat и отчёты"]
```

- **Тот же транспорт:** исполнитель продолжает в своей сессии без перечитывания кода с нуля (прерванная сессия `opencode` импортируется из `<ход>.session.json`).
- **Смена транспорта** (изменился `impl_transport` в конфиге или сработала межтранспортная эскалация): стартует новая сессия целевого клиента с `git diff --stat` и прошлыми отчётами (включая `REJECTED`) без дублирования задачи; при пропуске `impl` шапка `build_handoff_head` подкладывается в `checks-0-fix` / `respond-1`.
- **Быстрый пропуск `impl` после `INFRA`, `flake_check` или `review-1` `SAFETY`:** если `rounds == 0`, не передан `--note`, нет файла прерванной сессии `opencode` и дерево не изменилось (сверка по `impl_tree`, для старых `INFRA`-запусков — по `checks_tree`; для `OPEN` с `short_circuit == "flake_check"` — повторный запуск `checks-0` без нового хода `impl`; для `SAFETY` строго при `safety_role == "reviewer"`, `safety_step == "review-1"`, `checks_rc == 0` и `impl_tree == checks_tree`), конвейер переносит `impl.md`, `prev-checks-0-fix*`, `impl_transport` и `impl_agy_usage` и сразу идёт к проверкам (а если дерево уже зелёное — сразу к ревью).
- **Восстановление после `SIGKILL` (`state.json`):** пока запуск выполняется, конвейер атомарно обновляет `state.json` (`run_dir`, `head`, `base_tree`, `args`, `review_only`, `rounds`, `session`, `impl_transport`, `impl_models`, `impl_tree`, `impl_agy_usage`, `worktree`, `worktree_name`) и удаляет его в `finish()`. При `FileNotFoundError` на `result.json` команда `--continue` читает `state.json` с теми же проверками `HEAD`, `base_tree` и запретом `--review-only` (битый `result.json` по-прежнему даёт код `64`).

---

## Проверки до ревью и `reuse_green_checks`

- Конвейер сам запускает `check_cmd` сразу после хода исполнителя: при красных проверках лог возвращается исполнителю в ту же сессию (до `check_fix_turns` ходов, без вызова ревьюера), а ревьюер смотрит уже зелёное дерево. Исполнителю достаточно запускать точечные тесты. Если в ходе исправления `checks-*-fixK` дерево не изменилось или в ответе есть `нужно решение:`, конвейер немедленно останавливается в `OPEN` (`short_circuit = "flake_check"`) без повторного прогона проверок (чтобы не маскировать флейк).
- В `--review-only` и `--skip-impl` сессии исполнителя нет, поэтому красные проверки уходят в раунд вместе с ревью (для ответа и последующих исправлений в новой сессии подкладывается `build_handoff_head`).
- При `reuse_green_checks = true` любой запуск не повторяет `checks-0`, если ровно это дерево уже прошло ту же `check_cmd` в прошлом запуске — результат и лог переиспользуются (`checks_reused_from` в `result.json` указывает на первоисточник проверок без дублирования шапки). В `MAIN_ROOT` кандидаты ищутся среди `RUNS/*/result.json` и кэша `RUNS/committed-check.{json,log}` (ранжируется по `source_run`), в linked worktree — также в собственном `RUNS/wt/<wt-slug>/*/result.json`. Чужие `RUNS/wt/<other>/*`, активный `out_dir`, незавершённые каталоги со `state.json`, симлинки, несовпадающий `run_dir` и path traversal в `checks_log` игнорируются.

---

## Повторные гейты ветки (`--after` и `--note`)

- **`--after <гейт>`** передаёт ревьюеру прошлое ревью и `delta-0.patch` (только изменения после прошлого гейта; полный diff лежит рядом). Ревьюер проверяет закрытие прошлых находок, новое целиком и стыки с остальной веткой. Базу `--base` можно не указывать — CLI автоматически выводит её из прошлого гейта (а при явной передаче `--base` проверяет совпадение); прошлый гейт должен иметь `COVERAGE: full`.
- **`--note "F3: не делать — причина"`** фиксирует решения по находкам, чтобы гейт не повторял их повторно (если новые правки их не касаются).

> [!TIP]
> В цепочке `--after` заметки из `--note` переносятся в следующий гейт автоматически через поле `note` в `result.json` — повторять их руками не нужно. Запуск финального гейта не коммитится.
