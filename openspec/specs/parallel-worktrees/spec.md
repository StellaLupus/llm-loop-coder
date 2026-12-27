# parallel-worktrees Specification

## Purpose

Обеспечивает безопасный параллельный запуск независимых задач конвейера в изолированных `git worktree` с иммутабельным поджурналом в рамках единого `RUNS`, сериализацией тяжёлых проверок `check_cmd` и атомарной кросс-worktree посадкой коммитов с проверкой стыка внутри worktree.

## Requirements

### Requirement: Жизненный цикл управляемых worktree в run --worktree и подкоманде worktree
Флаг `llm-loop run --worktree <name>` (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, из `MAIN_ROOT`, без `--continue`/`--review-only`, `git >= 2.40`) SHALL проверять `LOCK_SH` на `RUNS/llm-loop.lock` и создавать detached слот `<state_home>/worktrees/<repo-slug>/<name>/<repo-name>` под `llm-loop-wt.lock`. Повтор на существующем `<name>` SHALL требовать `--allow-dirty --base` или `--skip-impl`. `llm-loop worktree [list|rm <name|RUN>]` SHALL управлять только этими слотами.

#### Scenario: Создание двух параллельных управляемых worktree сохраняет имя папки проекта
- **WHEN** из чистого `MAIN_ROOT` репозитория `my-app` параллельно запускаются `llm-loop run --worktree pkt-1 -f t1.md` и `llm-loop run --worktree pkt-2 -f t2.md` (включая допустимое имя `--worktree main`)
- **THEN** оба запуска создают отдельные detached worktree `.../worktrees/<repo-slug>/pkt-1/my-app` и `.../pkt-2/my-app` на текущем `HEAD`, помечают параллельные `stderr`-логи именем слота и выводят `worktree:`/`next:` в итоговом `summary.md`

#### Scenario: Отказ на невалидном имени, старом git, активном или грязном MAIN_ROOT либо существующем слоте без --allow-dirty
- **WHEN** `run --worktree` вызван с именем `../evil`, вместе с `--continue`/`--review-only`, с `--skip-impl` на несуществующем слоте или из linked worktree (группа А), при `git < 2.40` (группа Б), либо при `--allow-dirty` без `--base`, активном запуске в `MAIN_ROOT`, грязном `MAIN_ROOT`, симлинке или уже существующем `pkt-1` без `--allow-dirty`/`--skip-impl` (группа В)
- **THEN** в группе А команда завершается с кодом 64, в группе Б — с кодом 2 (`EXIT_INFRA`), а в группе В — с кодом 3 (`EXIT_SAFETY`, печатая для существующего слота статус последнего запуска и готовые команды продолжения/удаления) до создания нового worktree и `out_dir`

#### Scenario: Просмотр живого статуса и безопасное удаление управляемого worktree без затрагивания ручных
- **WHEN** вызывается `llm-loop worktree` (или `worktree list`), затем `llm-loop worktree rm <name|RUN>` для неактивного управляемого слота (включая слот после `OPEN`/`INFRA`/`SIGKILL`), а также попытка `worktree rm` для активного слота, `cwd` внутри слота либо ручного/несуществующего worktree
- **THEN** `list` определяет живость пробным `LOCK_SH | LOCK_NB` на `<wt-lock>` (не залипая в `ACTIVE` после `SIGKILL`) и выводит статус последнего запуска и следующую команду, неактивный управляемый слот удаляется под `llm-loop-wt.lock` и `<wt-lock>` без перехода по симлинкам вместе с пустым родителем и `git worktree prune`, отказ на активном слоте или `cwd` внутри слота возвращает код 3 (`EXIT_SAFETY`), а на ручном или несуществующем пути — код 64

### Requirement: Инициализация окружения worktree через worktree_setup_cmd и переменные слота
При создании управляемого worktree конвейер SHALL захватывать `<wt-lock>` до снятия `llm-loop-wt.lock`, логировать старт/время и выполнять `worktree_setup_cmd` (по умолчанию `""`) в `<wt>` с `child_env`, `LLM_LOOP_MAIN_ROOT`, `LLM_LOOP_WORKTREE=<name>` и таймаутом `check_timeout`. При `rc != 0`, таймауте, сигнале или грязном `git status --porcelain` конвейер SHALL выводить причину в `stderr`, удалять слот и возвращать `EXIT_INFRA` (2) до создания `out_dir`.

#### Scenario: Параллельная инициализация окружения и проброс переменных слота во все шаги
- **WHEN** задан `worktree_setup_cmd = "ln -s \"$LLM_LOOP_MAIN_ROOT/.env.test\" .env.test"` (где `.env.test` в `.gitignore`) и запускается `run --worktree pkt-1` (либо запуск в ручном linked worktree)
- **THEN** `worktree_setup_cmd` выполняется с `PWD=<wt>` без утечки сессионных переменных оркестратора, во всех дочерних процессах linked worktree заданы `GIT_OPTIONAL_LOCKS=0` и `LLM_LOOP_WORKTREE` (`pkt-1` или `<wt-slug>`), а при запуске в `MAIN_ROOT` переменная `LLM_LOOP_WORKTREE` удаляется из окружения

#### Scenario: Сбой, сигнал или загрязнение дерева в worktree_setup_cmd откатывает создание слота
- **WHEN** `worktree_setup_cmd` завершается с ненулевым кодом, таймаутом, прерывается `SIGTERM`/`SIGINT` или оставляет неигнорируемый файл в новом управляемом worktree
- **THEN** группа процессов `worktree_setup_cmd` уничтожается, хвост вывода или список грязных путей печатается в `stderr`, созданный worktree и его каталог полностью удаляются под `llm-loop-wt.lock`, `out_dir` не создаётся, и команда возвращает `EXIT_INFRA` (2); при переиспользовании слота с `--allow-dirty`/`--skip-impl` `worktree_setup_cmd` не запускается

### Requirement: Иммутабельный поджурнал RUNS/wt/<wt-slug> без переноса каталогов
Запуски в валидном linked worktree (вложенные в `RUNS` или защищённые пути `MAIN_ROOT` — код 64) SHALL сразу писаться в `RUNS/wt/<wt-slug>/<stamp>-<wt-slug>[-n]/` и `RUNS/wt/<wt-slug>/ledger.jsonl` без переноса каталогов. `llm-loop home` SHALL печатать `RUNS`, `latest_run()` — фильтровать по `ROOT`, а `run_path()` и `leftovers()` — обходить `RUNS/*` и `RUNS/wt/*/*` без симлинков в хронологическом порядке, разрешая и имя слота `<name>` в его последний запуск (неоднозначность — код 64).

#### Scenario: Путь запуска остаётся неизменным до и после кросс-worktree коммита и находится по имени слота
- **WHEN** запуск в `--worktree pkt-1` завершился `PASS` с каталогом `RUNS/wt/pkt-1/<stamp>-pkt-1`, после чего из `MAIN_ROOT` вызывается `llm-loop commit -m "..."` без `<RUN>`, а затем `llm-loop commit pkt-1 -m "..."`
- **THEN** вызов без `<RUN>` не захватывает чужой слот и подсказывает незакоммиченный запуск в worktree, коммит по короткому имени `pkt-1` (или `<stamp>-pkt-1`) сажает изменения без перемещения `run_dir`, а `llm-loop leftovers pkt-1` находит запуск и по имени слота, и по имени/пути каталога

### Requirement: Очередь проверок serialize_checks на общем замке репозитория
Ключ `serialize_checks` (по умолчанию `true`, env `LLM_LOOP_SERIALIZE_CHECKS`) SHALL сериализовать `checks_once()` между всеми worktree репозитория через блокирующий `fcntl.flock` (`O_NOFOLLOW | O_CLOEXEC`; симлинк или ошибка открытия — `EXIT_SAFETY` = 3) на `<git-common-dir>/llm-loop-checks.lock` строго до замера `host_load()`, `timings.checks` и старта `check_timeout`, освобождая замок после остановки группы процессов проверок.

#### Scenario: Ожидание очереди проверок не расходует check_timeout и симлинк замка блокируется
- **WHEN** при `serialize_checks = true` слот A выполняет `check_cmd`, а слот B одновременно входит в `checks_once()` (либо на месте `llm-loop-checks.lock` создан симлинк)
- **THEN** слот B логирует ожидание и ждёт освобождения замка с записью `timings.checks_wait` без уменьшения своего `check_timeout` и без искажения `checks_load` (при `serialize_checks = false` проверки идут параллельно), а при симлинке замка запуск завершается с `EXIT_SAFETY` (3)

### Requirement: Кросс-worktree посадка llm-loop commit с проверкой стыка внутри worktree
Управляемые слоты SHALL коммититься только из чистого `MAIN_ROOT` через `llm-loop commit <RUN|name>` (и `--accept-open`; вызов внутри слота или кросс-коммит ручного worktree — код 64; локальный `commit` берёт `_acquire_run_locks()`). Кросс-worktree `commit` SHALL лочить только `MAIN_ROOT` и `<wt>`: на быстром пути без повтора проверок, а при сдвиге `HEAD` или смене `check_cmd` — через слияние и `checks-commit` в `<wt>` до мутации `MAIN_ROOT` с автоудалением `<wt>`.

#### Scenario: Готовый первый слот коммитится во время работы второго, а второй проходит checks-commit и обновляет кэш гейта
- **WHEN** слоты `pkt-1` и `pkt-2` стартовали от `H0`, `pkt-1` завершился `PASS` пока `pkt-2` ещё выполняет ход `impl`, оркестратор коммитит `pkt-1` (`H0 -> H1`), а после завершения `pkt-2` коммитит `pkt-2` (`H1 -> H2`), при этом попытка закоммитить изнутри управляемого `<wt>` или из `MAIN_ROOT` для ручного worktree отклоняется
- **THEN** неправильное место вызова `commit` возвращает код 64 с готовой командой; `commit` для `pkt-1` из `MAIN_ROOT` проходит без ожидания `pkt-2`, без повтора `check_cmd` и без мутации `RUNS/committed-check.json` под активным `LOCK_SH`; `commit` для `pkt-2` прогоняет `checks-commit` внутри тёплого `pkt-2` (не трогая `MAIN_ROOT`), создаёт коммит `H2`, атомарно обновляет `result.json`, при свободном `LOCK_EX | LOCK_NB` пишет `RUNS/committed-check.{json,log}` и удаляет управляемые worktree

#### Scenario: Красный checks-commit, грязные деревья или прерывание сохраняют MAIN_ROOT чистым и дают точную команду доделки
- **WHEN** при `llm-loop commit <RUN_2>` поверх `H1` слияние прошло чисто, но `checks-commit` внутри `pkt-2` вернул `rc != 0` или прерван таймаутом/сигналом (либо `MAIN_ROOT` грязен, `<wt>` изменён после ревью или занят замком)
- **THEN** `MAIN_ROOT` остаётся чистым на `H1`, `result["commit"]` равен `null`, при `rc != 0` worktree `pkt-2` стоит на `H1` с `target_tree`, в `stderr` выводятся путь к `checks-commit.log`, хвост лога и команда доделки с сохранёнными `--scope`/`--unlock` и кодом `EXIT_OPEN` (1) (при таймауте/сигнале — `EXIT_INFRA` = 2 с подсказкой повтора `commit`, при мутации дерева/грязном `MAIN_ROOT`/занятом замке — `EXIT_SAFETY` = 3)

### Requirement: Детерминированное сведение чекбоксов Markdown и запрет пересечений кода
При кросс-worktree коммите поверх сдвинувшегося `HEAD` конвейер SHALL запрещать любое пересечение `changed_files(base_tree, HEAD^{tree}) & set(result["files"])`, кроме регулярных `*.md` файлов с одинаковым режимом `100644`/`100755` во всех трёх деревьях и строго дизъюнктными монотонными переключениями `^(\s*-\s)\[ \] ` → `\1[x] ` без изменения числа и остатка строк. Конфликт `git merge-tree` (`rc == 1`) SHALL давать `EXIT_OPEN` (1), а ошибка `rc > 1` (`git < 2.40`) — `EXIT_INFRA` (2).

#### Scenario: Смежные чекбоксы в tasks.md сводятся без конфликта, а пересечение кода, режима или старый git отклоняются
- **WHEN** `pkt-1` отметил строку 10 (`- [x] 1.1`), а `pkt-2` отметил соседнюю строку 11 (`- [x] 1.2`) в общем `openspec/changes/x/tasks.md` при непересекающихся файлах кода (против пересечения `src/lib.py`, смены `100644 -> 100755`, правки одной строки `tasks.md` или ошибки `git merge-tree rc == 129`)
- **THEN** в первом случае `commit` детерминированно объединяет обе отметки `- [x]` и завершает посадку, при пересечении файлов/режима/одной строки возвращает `EXIT_OPEN` (1) без записи конфликт-маркеров в рабочие деревья, а при `rc > 1` — `EXIT_INFRA` (2)

### Requirement: Совместимость утилит A/B-переигровки с поджурналами worktree и линейной посадкой
Утилиты `tools/ab_replay.py`, `tools/review_ab.py` и `tools/ab_matrix.py` SHALL находить запуски в `RUNS/*` и `RUNS/wt/*/*`, использовать `head` исходного запуска как базу переигровки и применения `diff-0.patch`, в fallback-статистике `review_ab.py` брать `commit^..commit`, а эталонный патч в `ab_replay.py` строить по `base_tree..tree` финального закоммиченного запуска цепочки `--continue` (с fallback на `commit^..commit`).

#### Scenario: Переигровка второго слота параллельной волны и цепочки --continue не включает diff первого слота
- **WHEN** слоты `pkt-1` (`C1`) и `pkt-2` (`C2`, включая случай `OPEN` + `--continue` до `PASS`) стартовали от `H0` и закоммичены линейно `H0 -> C1 -> C2`, после чего запускается `tools/ab_replay.py` (по диапазону `H0..C2` или `--runs`) либо `tools/review_ab.py --runs <stamp>-pkt-2`
- **THEN** оба инструмента находят запуски в `RUNS/wt/pkt-2/`, воспроизводят задачу от базы `H0` и оценивают кандидата строго против финального патча самого `pkt-2` без примеси файлов `C1`
