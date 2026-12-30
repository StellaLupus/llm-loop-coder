# Design

## Context

См. `proposal.md` (раздел Why) и результаты аудита 221 рабочего прогона + 16 сессий оркестратора. Change 2 опирается на CLI-примитивы и надёжность ядра из Change 1 (`llm-loop -C`, `llm-loop show`, `llm-loop config`, `extra_read_paths`/`--read-path`, `exec_agy` recovery, `flake_check` fast-resume).

Ключевые эмпирические и кодовые факты:
- На Btrfs (`/dev/sda5`, общий том для `~/work`, `~/work_home`, `~/.local/state/llm-loop`) `cp -a --reflink=always` на 6.1 ГБ `target/` занимает 3.41 с (0 МБ диска), а `cargo clippy`/`cargo test --no-run` отрабатывают за 7.66 с / 0.18 с с **0 перекомпилированных крейтов** (вместо 166.5 с холодной сборки). На multi-subvolume Btrfs разные subvolumes имеют разные анонимные `st_dev`, хотя `FICLONE` между ними работает (общий суперблок/источник в `/proc/self/mountinfo`).
- В `agy` поле `thinking_tokens` является подмножеством `output_tokens` (`input_tokens + output_tokens == total_tokens`), поэтому суммировать `output + reasoning` нельзя.
- В `bin/llm-loop:7361-7475` `_commit_managed_worktree()` сбрасывает `RUN` перед `checks-commit` и сохраняет только `checks_load`, теряя `timings.checks`/`checks_wait`; `_run_worktree_setup()` (`bin/llm-loop:5687`) делает ранний `return` при пустом `WORKTREE_SETUP_CMD` до `git status --porcelain`; тест `tests/test_llm_loop.py:1668` проверяет `timings["total"] >=` длительности шагов; тест `tests/test_llm_loop.py:10170` вызывает `CONFIG_TEMPLATE.format(check_line=...)` с единственным аргументом; гейты маркируются булевым полем `review_only` (`bin/llm-loop:5203,5277,7772`).
- `ledger.jsonl` является строго append-only журналом под `fcntl.flock` на inode; перезапись через `os.replace()` сломала бы инвариант блокировки.

## Goals / Non-Goals

**Goals:**
- Снизить время Rust worktree-волн на 60–80% языконезависимым и безопасным для диска способом (`worktree_reflink_dirs = []` по умолчанию + автодетект в `init` + CoW-подсказка в `config`/`run --worktree`).
- Устранить 3× деградацию проверок при межрепозиторной параллельности (`serialize_checks = "global"`).
- Сделать `stats`, `spent`, `leftovers`, `is_full_check()` и `compute_read_coverage()` точными и полезными для подписочных `agy`-прогонов, `worktree`/`checks-commit` и wrapper-скриптов `check.sh` без поломки существующих контрактов и тестов.
- Синхронизировать `skills/llm-loop-epic/SKILL.md`, `skills/llm-loop/SKILL.md` и `docs/*` с реальными практиками Antigravity, внешними read-only `*-plans`, `flake_check` fast-resume, мультирепо, Forgejo/GitLab и Change 1 CLI.

**Non-Goals:**
- Отдельный dict-ключ `worktree_env` (отклонён как избыточная сложность конфига с неполным denylist переменных; на Btrfs с `worktree_reflink_dirs` + `serialize_checks = "global"` + запретом полных сьют в `IMPL_PROMPT` конкуренция `load1 = 12.6` закрывается без новой схемы; вернуться имеет смысл только если замеры после reflink покажут деградацию именно в `impl`).
- In-place перезапись `ledger.jsonl` при `checks-commit` (нарушает `flock`-инвариант append-only файла) и перенос громоздких `review_sides`/`denied_actions` в `ledger_keys`.
- Изменение `install.sh` под конкретные языковые стеки (автодетект стека живёт в `llm-loop init` и `llm-loop config`).
- Переиспользование сессии ревьюера в валидации (отклонено по итогам A/B в Change 1).

## Decisions

### 1. `worktree_reflink_dirs`: opt-in `[]` + строгий `--reflink=always` + безопасный автодетект/подсказка
- **Решение:**
  - В `DEFAULTS`: `worktree_reflink_dirs = []` (env `LLM_LOOP_WORKTREE_REFLINK_DIRS`, добавить в цикл `list_key` в `load_config()` и зарегистрировать `WORKTREE_REFLINK_DIRS` в `_CONFIG_GLOBALS` для `in_worktree()`). Ключ выводится в `llm-loop config` (текст и `--json`).
  - **Синтаксическая валидация в `load_config()`:** каждый элемент — непустой относительный путь; хвостовой `/` нормализуется; запрещены ведущий `/`, обратный слеш `\`, null-байты, `"."`, компонент `".."` (`".." in Path(rel).parts`, не подстрокой!) и `.git` (или `parts[0] == ".git"`) — иначе код `64`. Проверка существования и симлинков выполняется **не** в `load_config()`, а во время `run --worktree` (чтобы глобальный `~/.config/llm-loop.toml` работал для всех репозиториев).
  - **Выполнение при создании нового управляемого worktree:** строго **после** освобождения `llm-loop-wt.lock` (`bin/llm-loop:5932`, под уже захваченным `<wt-lock>`) и **внутри** транзакционного `try`-блока инициализации слота (`bin/llm-loop:5945+`), непосредственно перед `_run_worktree_setup()` (при переиспользовании слота с `--allow-dirty`/`--skip-impl` не запускается). Для каждого `rel` из `WORKTREE_REFLINK_DIRS`:
    1. Проверить `_check_no_symlink_components(src, stop_at=MAIN_ROOT)`, `src.is_dir()`, `git -C MAIN_ROOT check-ignore -q -- <rel>`, а также `_check_no_symlink_components(dst, stop_at=wt)` и `not (dst.exists() or dst.is_symlink())`. Если какое-то условие не выполнено — вывести 1-строчное предупреждение в `stderr` и пропустить (без падения запуска).
    2. Создать родительские каталоги и запустить `cp -a --reflink=always <src> <dst>` с `start_new_session=True`, таймаутом `CHECK_TIMEOUT` и обработкой через `kill_group()`.
    3. **Разделение сбоев:**
       - `rc != 0` или `FileNotFoundError` (нет GNU `cp` / не-CoW ФС): удалить частично созданный `dst` через общий безопасный хелпер `_rmtree_writable(path)` (при `chmod` пропускает симлинки `not os.path.islink(p)`, чтобы не трогать цели вне `<wt>`; этот же `_rmtree_writable()` использовать в `_remove_managed_worktree()`), вывести 1-строчную заметку в `stderr` (*«worktree_reflink_dirs: CoW reflink недоступен для `<rel>`, пропущено»*) и продолжить без падения и без полного копирования.
       - `Interrupted` (`SIGTERM`/`SIGINT`) или `TimeoutExpired`: убить группу процессов `kill_group()`, **пробросить** исключение в транзакционный `try` (`bin/llm-loop:5950`) с полным откатом слота и `EXIT_INFRA` (2).
  - **Проверка чистоты дерева после инициализации (`_run_worktree_setup`):** вынести `git("status", "--porcelain")` (с `raise _WorktreeSetupError(...)` и откатом слота) **за пределы** раннего `if not WORKTREE_SETUP_CMD.strip(): return` и выполнять её всегда, когда реально отработал хотя бы один из шагов (`did_reflink or WORKTREE_SETUP_CMD.strip()`).
  - **Автодетект в `llm-loop init` без побочных эффектов в `$HOME`:**
    - Сохранить единственный плейсхолдер `{check_line}` в `CONFIG_TEMPLATE` (чтобы не сломать `tests/test_llm_loop.py:10170`); в `init()` при успешной пробе заменять закомментированную строку `# worktree_reflink_dirs = []` на `worktree_reflink_dirs = ["target"]`.
    - Если `(MAIN_ROOT / "Cargo.toml").is_file()` и не симлинк, вызвать `_supports_cow_reflink(MAIN_ROOT, state_home())`:
      1. Найти ближайшего существующего предка `state_home()` (не создавая каталоги в `$HOME`!). Проверить совпадение устройства: `os.stat(MAIN_ROOT).st_dev == os.stat(ancestor).st_dev`, а на Linux при разных `st_dev` выполнить read-only fallback по `/proc/self/mountinfo` (сравнить, что оба пути на `fstype == "btrfs"` с одинаковым устройством-источником — покрывает multi-subvolume Btrfs вроде `@home`/`@work`). Если тома разные — вернуть `False`.
      2. На одном томе выполнить пробу: `cp --reflink=always <MAIN_ROOT/Cargo.toml> <tmp>` во временном файле внутри `git_common_dir()`, удалить `<tmp>` в `finally`; при любом `OSError`/`FileNotFoundError`/`rc != 0` вернуть `False`.
  - **CoW-осознанная подсказка в `llm-loop config` и `run --worktree`:** если `not WORKTREE_REFLINK_DIRS` и `(MAIN_ROOT / "Cargo.toml").is_file()` и `(MAIN_ROOT / "target").is_dir()`, и ФС поддерживает CoW (в `run --worktree` — через `_supports_cow_reflink(MAIN_ROOT, state_home())`, в read-only `config` — через `/proc/self/mountinfo`: `fstype in ("btrfs", "xfs")` на общем устройстве, без записи на диск), вывести 1 строку в **`stderr`** (пропуская её при `llm-loop config --json`): `tip: для ускорения Rust worktree добавьте worktree_reflink_dirs = ["target"] в .llm-loop.toml или ~/.config/llm-loop.toml`. На ext4/не-CoW ФС подсказка не спамит.

### 2. `serialize_checks = "global"`
- **Решение:**
  - `serialize_checks` принимает `bool` (`True`/`False`) или строку `"global"`. В `load_config()` обработать явным спецслучаем **оба** места с `isinstance(default, bool)` (`bin/llm-loop:1721` для env и `bin/llm-loop:1745` для TOML): в TOML допускаются строго `bool` или `"global"` (строки `"true"`/`"1"` → код 64), в `LLM_LOOP_SERIALIZE_CHECKS` — `1`/`true`/`0`/`false`/`global` (`.strip().lower()`), иное → код 64.
  - При `"global"` путь замка в `checks_once()`: `state_home() / "checks.lock"` (создать `state_home()` при отсутствии; проверка `O_NOFOLLOW | O_CLOEXEC`, симлинк или ошибка открытия → `EXIT_SAFETY`).

### 3. Сохранение `timings.worktree_setup` и `timings.checks_commit`
- **Решение:**
  - `_enter_run_worktree()` измеряет суммарную длительность `worktree_reflink_dirs` + `worktree_setup_cmd` (`setup_s`) и переносит её после `fresh_run()` в `RUN["timings"]["worktree_setup"] = round(setup_s, 1)` **только если реально выполнялся хотя бы один reflink или непустой `worktree_setup_cmd`** (чтобы не писать `0.0` в каждый пустой слот), одновременно сдвигая `RUN["started"] -= setup_s` — это гарантирует инвариант `timings["total"] >= timings["worktree_setup"]` (сохраняя `tests/test_llm_loop.py:1668`).
  - В `_commit_managed_worktree()`: после успешного `checks-commit` переносить `RUN["timings"].get("checks")` → `timings["checks_commit"]` и `RUN["timings"].get("checks_wait")` → `timings["checks_commit_wait"]` (через `timings = dict(result.get("timings") or {})`) при уже существующем атомарном обновлении `result.json` (`bin/llm-loop:7473`). `ledger.jsonl` при коммите **не** модифицируется (остаётся строго append-only под `flock`).
  - В `stats()`: для строк `ledger.jsonl` с непустым `r.get("worktree")` и существующим `r["run_dir"] / "result.json"` (читается через `_read_text_nofollow()`, игнорируя `OSError`/битый JSON) дочитывать `timings.checks_commit` и `timings.checks_commit_wait`, чтобы сводка времени шагов в `llm-loop stats` показывала фактические затраты `checks-commit` без мутации `ledger.jsonl`.

### 4. Починка `is_full_check()` и `compute_read_coverage()`
- **`is_full_check()` (`bin/llm-loop:2100-2120`):**
  - Перед разбором каждого сегмента циклически снимать ведущие `VAR=VAL`, `env` (с value-флагами `-u`/`--unset`/`-C`/`--chdir`/`-S` и `--`) и `timeout` (с value-флагами `-k`/`--kill-after`/`-s`/`--signal`, прочие флаги и аргумент `<dur>`).
  - Убрать жёсткую проверку `if not (has_cargo or has_pytest): return False` — запускать `_is_full_cargo_seg(s)` и `_is_full_pytest_seg(s)` всегда (независимо от того, завёрнут ли `CHECK_CMD` в `scripts/check.sh`).
  - В `_is_full_cargo_seg(s)`:
    - Для `cargo clippy`: остановиться на `--` (`break`, аргументы после `--` вроде `-- -D warnings` — это флаги rustc/clippy и не дисквалифицируют команду); считается полной проверкой **тогда и только тогда**, когда до `--` **нет** селекторов пакета/цели (`_CARGO_REJECT_FLAGS` / `_CARGO_REJECT_PREFIXES`, вкл. `-p`/`--package`/`--bin`/`--lib`/`--test`/`--example`) и `--fix`, независимо от наличия `--workspace`/`--all-targets`.
    - Для `cargo test` и `cargo nextest run`: помимо `--workspace`, однопакетный запуск без селекторов `-p`/`--package`/`--test`/`--bin`/`--lib`/`--example`/`--doc` и без позиционного фильтра имени теста (и без фильтра после `--` кроме флагов вроде `--nocapture`) считается полной проверкой.
- **`compute_read_coverage()` (`bin/llm-loop:4505-4541`):**
  - Парсить в целевом патче секции только **обычных текстовых** новых файлов (`new file mode 100\d{3}` — симлинки `120000` и gitlink `160000` пропускаются), извлекая `rel` строго из строки `+++ b/<rel>` (корректно при пробелах в имени файла; `core.quotePath=false`) и поддерживая 1-строчный заголовок `@@ -0,0 \+1(?:,(\d+))? @@`.
  - Бинарные новые файлы (`Binary files ...` / `GIT binary patch`) и 0-строчные новые файлы безопасно пропускаются.
  - Для любого транспорта из `read_calls` (`Read`/`read`/`read_file`), читающего `(root_resolved / rel)` с диапазоном `[s, e]`:
    - Переводить `[s, e]` в соответствующий интервал строк патча и добавлять в `intervals` (при `s == 1` засчитывать и заголовочные строки файла от `diff --git` до `@@ ... @@`, а при чтении до EOF — хвостовую строку `\ No newline at end of file`, если она есть).
    - НЕ засчитывать такой `read_file` нового файла из диффа в `context_reads` (это чтение самого патча, а не стороннего контекстного файла).

### 5. `recover_count`, pre-flight `SAFETY` в `stats`, формат `spent`/`stats` и `leftovers`
- **`recover_count`:**
  - Записывается как целое `recover_count` (по умолчанию `0`) в `result.json` и `ledger_keys` в `ledger.jsonl`.
  - Увеличивается при каждом догоне `exec_agy` (при отказе `read_file`) и `review_agy` (при отказе `command`); в `review_dual()` передаётся потокобезопасно через `metric_sink()`.
- **Pre-flight `SAFETY` на грязном дереве в `stats`:**
  - `finish()` продолжает писать `result.json` (сохраняя `test_review_only_refuses_dirty_tree` в `tests/test_llm_loop.py:522-527`).
  - `stats()` исключает из `timed_rows` (медиан длительности) строки, у которых `status == "SAFETY"`, `isinstance(timings, dict)`, `set(timings) == {"total"}`, `isinstance(timings["total"], (int, float))` (не `bool`) и `timings["total"] <= 2.0` (достаточно для медленного `git status` под нагрузкой; реальный `SAFETY` на шаге всегда содержит ключ шага в `timings`).
- **Токены и обратная совместимость `spent`/`stats`:**
  - Функция `full_token_breakdown(rows)` собирает `{input, output, reasoning, cache_read}` раздельно по `tokens`, `executor_tokens`, `review_tokens` и по категории `tasks` vs `gates` (по `bool(r.get("review_only"))`, **не** по `mode`).
  - Хелпер `_fmt_tok(n)` форматирует числа (`1.2M`, `340K`, `850`). `reasoning` выводится в скобках при `output` (`85.0M in · 17.6M out (10.8M think) · 939.5M cache`) без сложения `output + reasoning`.
  - **Совместимость существующих тестов (`tests/test_llm_loop.py:3945,3948,5267,5271`):** сохраняются существующий префикс `запусков: N, потрачено на Claude: $X.XX`, строка `opencode: $0.00` и строка `токены output: N — исполнитель X, ревьюер Y, до разделения Z`; новая полная строка подписочной разбивки (`токены всего: ... — исполнитель ..., ревьюер ..., гейты ...`) и сводки по транспортам (`agy` и др.), `worktree` (`worktree_setup`, `checks_commit`) и `recover_count` выводятся дополнительно.
- **`leftovers`:**
  - Позитивная проверка ID находок (согласована с Change 1): только `re.fullmatch(r"[A-Z]{1,3}\d+", fid)` передаётся в `finding_text()`; любая иная запись (`"вне --scope: ..."`, `"нет правок в раунде N"`, `"см. review-1.md"`, `"проверки красные"`) печатается напрямую как заметка статуса.
  - Объединение `list(dict.fromkeys(leftover_findings + accepted_open.open_findings))` без взаимного затенения.
  - Флаги `--summary`, `--committed-only`, `--no-gates` читаются через `getattr(args, ..., False)` (совместимость с `SimpleNamespace` в `tests/test_llm_loop.py:1700`). При передаче явных `args.runs` флаги `--committed-only`/`--no-gates` фильтруют этот выбранный список, а без флагов поведение явных `args.runs` не меняется.
  - **Формат `--summary`:** 1 компактная строка на запуск (`<run_id> [<status>/<commit|uncommitted>[/gate]]: N шт. (<IDs>)`) + итоговая строка `всего: M запусков, K находок`; при 0 находок — `"оставшихся находок нет"`.

### 6. Обновление скиллов и документации
- В `skills/llm-loop-epic/SKILL.md` и `skills/llm-loop/SKILL.md`:
  - Обновить §1: `llm-loop -C <repo> config` (с `BypassSandbox: true`), проверка `forbidden` и подсказки `worktree_reflink_dirs`, `ask_question` для стартового вопроса, убрать шумный шаблон про отсутствие автосжатия в IDE, добавить правило перечитывать `SKILL.md` + `epic.md` после сжатия контекста.
  - Обновить §2:
    - Внешние read-only `*-plans/tasks.md`: передавать через `--read-path` / `extra_read_paths`, **не** добавлять `sourcePath` в `--scope`, прямо указывать исполнителю **не** отмечать чекбоксы во внешнем `tasks.md` и пропускать проверку `git show <tree>:<sourcePath>` для внешних планов (чекбоксы во внешнем репо планов ведёт оркестратор/пользователь отдельно).
    - Кавычки `--scope 'dir/**'`, запрет `>`/`2>&1`, `$(...)`/`2>/dev/null` (вычистить шаблоны в `SKILL.md:122,137,163,280` и `llm-loop/SKILL.md:49`) и сцепок `&&`/`;` с `llm-loop` в Antigravity, `WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 2700`/`1800`, использование `llm-loop show`.
  - Обновить правила `--continue` (в обоих скиллах): после подтверждённого флейка (`short_circuit == "flake_check"`, `rounds == 0`) вызывать `llm-loop run --continue <RUN|name>` **без `--note`**, чтобы пропустить `impl` и сразу перезапустить `checks-0`.
  - Синхронизировать **оба** раздела §4 (`SKILL.md:298`) и §5 (`SKILL.md:338`): гейт по объёму `~200 КБ` только при `≥ 2` пакетах после прошлого гейта; 2-й `OPEN` гейта — стоп только при повторе находки или ≥ 2 проваленных циклах правок (допуская 2-й цикл при закрытых прошлых находках и 1 узкой новой `major`-находке); §5.2 — определение хостинга по `origin` (GitHub vs Forgejo/GitLab) и мультирепо; рекомендация `/compact` или нового треда перед пост-эпик аудитом; убрать устаревшее упоминание «симлинков» скиллов (`SKILL.md:361`).
- В `docs/task-template.md`: убрать `<команда проверок проекта> зелёная` и `opencode`-only формулировку; синхронизировать `docs/configuration.md`, `docs/artifacts.md`, `docs/security.md`.

## Risks / Trade-offs

- **[Риск] `is_full_check()` без проверки подстрок в `CHECK_CMD` может ошибочно пометить точечный тест** → сохраняются строгие исключения для селекторов (`-p`, `--package`, `--test`, `--bin`, `--lib`, `--example`, `--doc`, `--fix`, позиционное имя теста; `-k`, `-m`, `--lf`, `--ff`, конкретный путь в `pytest`), поэтому точечные тесты по-прежнему не засчитываются.
- **[Риск] Чтение `result.json` в `stats()` для `worktree`-строк** → ограничено только строками с непустым `worktree`, использует `_read_text_nofollow()`, ошибки чтения тихо пропускаются (единицы миллисекунд на десятки слотов), при этом append-only `flock`-инвариант `ledger.jsonl` не нарушается.
- **[Риск] Поломка существующих тестов на формат `CONFIG_TEMPLATE`, `spent`/`stats` или `leftovers(SimpleNamespace(...))`** → сохранён единственный плейсхолдер `{check_line}` в `CONFIG_TEMPLATE`, старые строки `spent`/`stats` и `getattr(args, ..., False)` в `leftovers`.
