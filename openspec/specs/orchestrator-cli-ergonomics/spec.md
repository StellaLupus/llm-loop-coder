# orchestrator-cli-ergonomics Specification

## Purpose

Обеспечивает эргономичную и автоодобряемую CLI-поверхность `llm-loop` для автономных оркестраторов в мультирепозиторных воркспейсах: запуск без `cd &&`, компактный просмотр итогов и конфигурации, строгие коды возврата и предсказуемое сопоставление `--scope`/`--unlock`.

## Requirements

### Requirement: Глобальный флаг смены каталога репозитория -C
CLI `llm-loop` SHALL поддерживать глобальный флаг `-C <DIR>` (до имени подкоманды, по аналогии с `git -C`), выполняющий смену рабочего каталога и реинициализацию контекста репозитория (`ROOT`/`MAIN_ROOT`/`RUNS`/`CONFIG_FILE`) строго при передаче `-C` до загрузки конфигурации и проверки git-репозитория; несуществующий каталог или путь вне git-репозитория (кроме `update`) SHALL завершаться с кодом 64.

#### Scenario: Вызов подкоманд в соседнем репозитории без cd &&
- **WHEN** оркестратор вызывает `llm-loop -C ../other-repo home`, `llm-loop -C ../other-repo run -f task.md` либо `llm-loop -C ../other-repo epic "задание" -- --continue`
- **THEN** команда выполняется относительно `../other-repo` (используя его `.llm-loop.toml`, `MAIN_ROOT` и журнал `RUNS`) без оболочки `cd ... &&`

#### Scenario: Несуществующий путь в -C
- **WHEN** вызван `llm-loop -C /no/such/dir home`
- **THEN** команда завершается с кодом 64 и понятным сообщением об ошибке

### Requirement: Компактная диагностика запуска llm-loop show
Подкоманда `llm-loop show [RUN|NAME] [--json]` (по умолчанию последний запуск `ROOT`, с `allow_state=True`) SHALL выводить ~15-строчную сводку (статус, причина, `worktree`, `checks_rc`, файлы, находки, токены/стоимость, пути к `review-1.md`, последнему `validate-N.md` и `checks-*.log` даже при красных проверках, следующая команда), а с `--json` — JSON `result.json`/`state.json` без перехода по симлинкам (симлинки → `EXIT_SAFETY`).

#### Scenario: Компактная сводка и JSON по имени слота worktree, на красных проверках или после SIGKILL
- **WHEN** вызван `llm-loop show pkt-1` (в т.ч. на запуске с `checks_rc != 0` и `checks_log = null`), `llm-loop show pkt-1 --json` либо `llm-loop show` / `llm-loop show pkt-1` для каталога только со `state.json` после `SIGKILL`
- **THEN** в первом случае выводится компактный дайджест с путями к `review-1.md`, последнему `validate-N.md` и фактическому `checks-*.log`, во втором — валидный JSON, в третьем — статус незавершённого запуска по `state.json`; симлинки в каталоге запуска отклоняются с кодом 3 (`EXIT_SAFETY`)

### Requirement: Инспекция итоговой конфигурации llm-loop config
Подкоманда `llm-loop config [--json]` SHALL печатать итоговую слитую конфигурацию текущего репозитория (`check_cmd`, `forbidden`, `forbidden_ignore`, `extra_read_paths`, модели исполнителя/ревьюера/гейта, `serialize_checks`, `worktree_setup_cmd`, `executor_mcp_allow`) без раскрытия секретов окружения и без падения на отсутствующих путях `extra_read_paths`.

#### Scenario: Оркестратор проверяет forbidden и check_cmd на старте эпика
- **WHEN** в корне репозитория вызывается `llm-loop config` (или `llm-loop -C <repo> config --json`)
- **THEN** команда завершается с кодом 0 и выводит актуальные `check_cmd`, `forbidden` (с учётом `forbidden_extra`), `extra_read_paths` и модели

### Requirement: Единый код 64 для ошибок аргументов, алиас --task-file и автовывод --base из --after
Все ошибки разбора аргументов CLI (`argparse`) SHALL завершаться с кодом `64` (`EXIT_USAGE`), а не `2` (`EXIT_INFRA`). Подкоманда `run` SHALL принимать `--task-file` как алиас `-f`/`--file`. При `run --review-only --after <RUN>` без явного `--base` конвейер SHALL автоматически брать `--base` из `<RUN>/result.json` до проверки обязательности `--base` (с последующей валидацией `base_tree`; без сохранённой базы — код 64).

#### Scenario: Неизвестный флаг возвращает код 64, а --task-file работает как -f
- **WHEN** вызван `llm-loop run --unknown-flag` и отдельно `llm-loop run --task-file task.md`
- **THEN** первый вызов завершается с кодом `64` (не путаясь с `INFRA = 2`), а второй читает задачу из `task.md` идентично `-f task.md`

#### Scenario: Повторный гейт --after без --base наследует базу прошлого гейта
- **WHEN** вызван `llm-loop run --review-only --after <prev-gate>`, где в `<prev-gate>/result.json` сохранено `args.base = "abc123"`
- **THEN** конвейер автоматически использует `base = "abc123"`, валидирует совпадение `base_tree` и запускает повторный гейт без ошибки 64

### Requirement: Согласование --unlock и буквальных путей с квадратными скобками в --scope
В `check_scope()` файлы, совпавшие с `--unlock` без `anywhere`-матчинга (`anywhere=False`: точный корневой путь либо путь со слешем), SHALL считаться входящими в область `--scope` без ослабления `--scope` на одноимённые файлы в других каталогах. Шаблоны `--scope` с квадратными скобками `[...]` SHALL дополнительно сопоставляться с экранированием только `[` и `]` (сохраняя `*`/`?`), чтобы буквальные пути маршрутов вроде `src/routes/[bot_id]/**` работали и для новых файлов.

#### Scenario: Правка --unlock Cargo.toml и нового маршрута SvelteKit [bot_id] не вызывает ложный OPEN, а посторонний Cargo.toml ловится
- **WHEN** запуск выполнен с `--scope "src/routes/[bot_id]/**" --unlock Cargo.toml` и изменил новый `src/routes/[bot_id]/page.svelte` и корневой `Cargo.toml` (против правки `crates/other/Cargo.toml`)
- **THEN** `src/routes/[bot_id]/page.svelte` и корневой `Cargo.toml` признаются в области (`out_of_scope` пуст), тогда как `crates/other/Cargo.toml` по-прежнему попадает в `out_of_scope`
