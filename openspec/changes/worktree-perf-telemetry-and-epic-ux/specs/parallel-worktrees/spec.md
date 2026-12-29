# Spec Delta

## ADDED Requirements

### Requirement: CoW reflink-клонирование игнорируемых каталогов сборки через worktree_reflink_dirs
Конфиг SHALL поддерживать `worktree_reflink_dirs` (`[]`, `LLM_LOOP_WORKTREE_REFLINK_DIRS`; `/`, `\`, `.`, `..`, `.git` — код 64). При создании worktree (после `llm-loop-wt.lock`, в транзакции) для не-симлинковых `src`/`dst` игнорируемых каталогов SHALL зваться `cp -a --reflink=always` без fallback (сбой/не-CoW — очистка и заметка; `SIGTERM`/таймаут — откат и `EXIT_INFRA`). `init` SHALL автодобавлять `["target"]` на CoW без записи в `$HOME`, а `config`/`run --worktree` — давать CoW-подсказку.

#### Scenario: Клонирование target/ на Btrfs ускоряет новый worktree и не падает на не-CoW ФС
- **WHEN** задан `worktree_reflink_dirs = ["target"]`, в `MAIN_ROOT` есть игнорируемый каталог `target/`, и запускается `llm-loop run --worktree pkt-1`
- **THEN** на Btrfs/XFS каталог клонируется через `cp -a --reflink=always` с чистым `git status`, при сбое `--reflink=always` или отсутствии `cp` неполный `dst` удаляется через `_rmtree_writable` (без `chmod` по симлинкам), выводится заметка в `stderr` и запуск продолжается; при `SIGTERM`/таймауте слот откатывается с `EXIT_INFRA` (2)

#### Scenario: Автодетект в init без побочных эффектов в HOME и CoW-подсказка в config / run --worktree
- **WHEN** в Rust-репозитории с `Cargo.toml` вызывается `llm-loop init` на Btrfs (в т.ч. multi-subvolume с разными `st_dev` на одном разделе) либо `llm-loop config` / `llm-loop config --json` / `run --worktree` при пустом `worktree_reflink_dirs` и `target/` (против ext4)
- **THEN** `init` проверяет `st_dev` (с read-only fallback по `/proc/self/mountinfo` для Btrfs) и пробует `cp --reflink=always` внутри `git_common_dir()` без создания каталогов в `$HOME`, прописывая `worktree_reflink_dirs = ["target"]`; на CoW ФС `config` и `run --worktree` печатают подсказку в `stderr`, а `config --json` и ext4 не печатают подсказку

#### Scenario: Невалидный, симлинковый или неигнорируемый путь в worktree_reflink_dirs безопасен
- **WHEN** в `worktree_reflink_dirs` передан `../escape`, `/tmp/x`, `a\b` или `.git` (группа А), либо симлинк в `src`/`dst`, уже существующий `dst` или путь вне `.gitignore` (группа Б; путь `foo..bar` валиден)
- **THEN** группа А отклоняется с кодом 64 на этапе валидации конфига, а группа Б пропускается при создании worktree без копирования с предупреждением в `stderr`

## MODIFIED Requirements

### Requirement: Инициализация окружения worktree через worktree_setup_cmd и переменные слота
При создании worktree конвейер SHALL брать `<wt-lock>` до снятия `llm-loop-wt.lock`, выполнять `worktree_reflink_dirs` и `worktree_setup_cmd` (`child_env`, `LLM_LOOP_MAIN_ROOT`, `LLM_LOOP_WORKTREE`, `check_timeout`), проверять `git status` после любого из них и писать `timings.worktree_setup` со сдвигом `started` (сбой/сигнал/грязь — откат и `EXIT_INFRA`; на переиспользовании оба пропускаются). `checks-commit` SHALL писать `timings.checks_commit`/`checks_commit_wait` в `result.json`.

#### Scenario: Параллельная инициализация окружения и проброс переменных слота во все шаги
- **WHEN** заданы `worktree_reflink_dirs` / `worktree_setup_cmd` (где `.env.test` в `.gitignore`) и запускается `run --worktree pkt-1` (либо запуск в ручном linked worktree, либо кросс-worktree `llm-loop commit` с `checks-commit`)
- **THEN** `worktree_setup_cmd` выполняется с `PWD=<wt>` без утечки сессионных переменных оркестратора, в дочерних процессах linked worktree заданы `GIT_OPTIONAL_LOCKS=0` и `LLM_LOOP_WORKTREE` (`pkt-1` или `<wt-slug>`, а в `MAIN_ROOT` `LLM_LOOP_WORKTREE` удалена), `timings.worktree_setup` сохраняется в `result.json` и `ledger.jsonl` только при фактическом setup при `total >= worktree_setup`, а `timings.checks_commit`/`checks_commit_wait` пишутся в `result.json` без перезаписи `ledger.jsonl`

#### Scenario: Сбой, сигнал или загрязнение дерева в worktree_setup_cmd откатывает создание слота
- **WHEN** `worktree_setup_cmd` завершается с ненулевым кодом, таймаутом, прерывается `SIGTERM`/`SIGINT` или любой из шагов `worktree_reflink_dirs`/`worktree_setup_cmd` оставляет неигнорируемый файл в новом управляемом worktree (в т.ч. при пустом `worktree_setup_cmd`)
- **THEN** группа процессов уничтожается, хвост вывода или список грязных путей печатается в `stderr`, созданный worktree и его каталог полностью удаляются под `llm-loop-wt.lock` (включая read-only файлы), `out_dir` не создаётся, и команда возвращает `EXIT_INFRA` (2); при переиспользовании слота с `--allow-dirty`/`--skip-impl` ни `worktree_reflink_dirs`, ни `worktree_setup_cmd` не запускаются

### Requirement: Очередь проверок serialize_checks на общем замке репозитория
Ключ `serialize_checks` (по умолчанию `true`, env `LLM_LOOP_SERIALIZE_CHECKS`, допустимые `true`, `false`, `"global"`, иное — код 64) SHALL сериализовать `checks_once()` через `fcntl.flock` (`O_NOFOLLOW | O_CLOEXEC`, симлинк/ошибка открытия — `EXIT_SAFETY`) до `host_load()`/`timings.checks`/`check_timeout`, снимая замок после остановки группы процессов проверок: при `true` — на `<git-common-dir>/llm-loop-checks.lock`, при `"global"` — на `<state_home>/checks.lock`.

#### Scenario: Режим serialize_checks = "global" разводит тяжёлые проверки разных репозиториев
- **WHEN** задан `serialize_checks = "global"`, и одновременно стартуют `checks_once()` в репозитории A и репозитории B
- **THEN** оба запуска берут эксклюзивный `flock` на общем `<state_home>/checks.lock` (второй ждёт с записью `timings.checks_wait` без расходования `check_timeout`), а при симлинке или ошибке открытия возвращается `EXIT_SAFETY` (3)

#### Scenario: Ожидание очереди проверок не расходует check_timeout и симлинк замка блокируется
- **WHEN** при `serialize_checks = true` слот A выполняет `check_cmd`, а слот B одновременно входит в `checks_once()` (либо на месте `llm-loop-checks.lock` создан симлинк)
- **THEN** слот B логирует ожидание и ждёт освобождения замка с записью `timings.checks_wait` без уменьшения своего `check_timeout` и без искажения `checks_load` (при `serialize_checks = false` проверки идут параллельно), а при симлинке замка запуск завершается с `EXIT_SAFETY` (3)
