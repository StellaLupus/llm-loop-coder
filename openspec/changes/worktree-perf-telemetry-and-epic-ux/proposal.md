# Proposal

## Why

В 221 рабочем прогоне и 16 оркестраторских сессиях `/llm-loop-epic` на `v1.0.0`/`v1.0.1` три системных источника потерь времени, токенов и наблюдаемости остались за пределами багов ядра из Change 1:
1. **Холодная сборка Rust `target/` и конкуренция хоста в worktree:** слоты в `angryscan` и `agent-quality-gate` тратили до 36–41% времени запуска (166–570 с) на холодную перекомпиляцию зависимостей и ожидание очереди, а параллельные эпики в разных репо поднимали `load1` до 12.6 с 3× деградацией проверок. Эмпирический замер на Btrfs подтвердил, что `cp -a --reflink=always` на 6.1 ГБ `target/` занимает 3.41 с (0 МБ диска) и снижает `clippy`/`test` со 166.5 с до 8 с (**0 перекомпилированных крейтов**).
2. **Слепые зоны телеметрии для подписочных прогонов и wrapper-скриптов:** `is_full_check()` пропускал 125/126 прогонов из-за `scripts/check.sh`, `timings` терял время `worktree_setup` и 16 прогонов `checks-commit`, pre-flight отказы `SAFETY` на грязном дереве засоряли медианы `stats`, `stats`/`spent` печатали `$0.00` и только `output`-токены (скрывая 85M `input`, 10.8M `thinking`, 939.5M `cache_read` и разбивку задачи/гейты), `read_coverage` ложно ругался на `new file mode`, а `leftovers` ломался на `"вне --scope: ..."` / `"нет правок в раунде N"` и выгружал 607 сырых записей без фильтрации.
3. **Устаревшие правила скиллов и документации:** `skills/llm-loop-epic/SKILL.md` провоцировал 57 редиректов `> log 2>&1` (ломавших автоодобрение и глотавших `stderr`), однокоммитные цепочки до 13 `dual`-гейтов (42.9% всех токенов ревьюера), 1.5–5 ч простои на 2-м `OPEN` гейта, стартовые `rc=127`/`128` в sandbox и `bg_timeouts`, а `docs/task-template.md` прямо противоречил `IMPL_PROMPT`.

## What Changes

- **Оптимизация worktree и нагрузки хоста (языконезависимый opt-in + автодетект/подсказка):**
  - Ключ `worktree_reflink_dirs = []` (строгий `cp -a --reflink=always` без fallback на полное копирование, только для реальных не-симлинковых каталогов `src` и `dst`, подтверждённых `git check-ignore -q`, с обязательной проверкой чистоты дерева даже при пустом `worktree_setup_cmd`).
  - Автодетект в `llm-loop init` без побочных эффектов в `$HOME` (проверка совпадения `st_dev` или общего устройства Btrfs через `/proc/self/mountinfo` + проба `cp --reflink=always` для `Cargo.toml` внутри `git_common_dir()` → активный `worktree_reflink_dirs = ["target"]`, иначе закомментировано) и 1-строчная CoW-осознанная подсказка в `stderr` в `llm-loop config` (не в `--json` и не на ext4) и `run --worktree` для существующих Rust-репо с `Cargo.toml` и `target/` при пустом `worktree_reflink_dirs`.
  - Режим `serialize_checks = "global"` (замок `<state_home>/checks.lock` между всеми репозиториями на хосте, в дополнение к `true`/`false`).
  - Запись `timings.worktree_setup` в `result.json` и `ledger.jsonl` (только когда выполнялись reflink или `worktree_setup_cmd`, со сдвигом `RUN["started"] -= setup_s`) и запись `timings.checks_commit` / `checks_commit_wait` в `result.json` (без мутации append-only `ledger.jsonl`, с чтением этих двух полей в `llm-loop stats` из `result.json` для `worktree`-строк).
- **Точная телеметрия и подписочный UX в `stats`, `spent`, `leftovers`:**
  - Починка `is_full_check()` для wrapper-скриптов (`scripts/check.sh`), `cargo clippy` (включая `-- -D warnings`, строго без `-p`/таргет-селекторов), однопакетных `cargo test` / `cargo nextest run` и циклического снятия префиксов `VAR=VAL` / `timeout` / `env`.
  - Починка `compute_read_coverage()` для текстовых обычных файлов `new file mode 100xxx` (зачёт чтения новых файлов из `ROOT` в `read_lines`, включая 1-строчные ханки и заголовочные строки, с пропуском пустых/бинарных/симлинков и без учёта новых файлов в `context_reads`).
  - Фиксация `recover_count` в `result.json` и `ledger.jsonl` (сумма восстановительных догонов `exec_agy`/`review_agy`, потокобезопасно в `dual`).
  - Исключение мгновенных pre-flight отказов `SAFETY` на грязном дереве (`set(timings) == {"total"}` и `timings["total"] <= 2.0`) из медиан `stats` при сохранении записи `result.json`.
  - Обновление `llm-loop spent` и `llm-loop stats`: полная человекочитаемая разбивка токенов (`input`, `output` с пометкой `thinking` без двойного счёта для `agy`, `cache_read`), разделение исполнитель/ревьюер и задачи/гейты (по `bool(r.get("review_only"))`), отображение фактических транспортов (`agy` и др.) и сводок по `worktree` (`worktree_setup`, `checks_commit`) и `recover_count` при сохранении обратной совместимости формата `spent` и `stats`.
  - Исправление `llm-loop leftovers` (позитивная проверка формата ID `[A-Z]{1,3}\d+`, объединение с `accepted_open.open_findings` без затенения) + флаги `--summary`, `--committed-only`, `--no-gates`.
- **Обновление скиллов `llm-loop-epic`/`llm-loop` и документации:**
  - В `skills/llm-loop-epic/SKILL.md` и `skills/llm-loop/SKILL.md`: использовать `-C`/`show`/`config`, запретить `>`/`2>&1`, `$(...)`/`2>/dev/null` и сцепки `&&`/`;` в Antigravity, зафиксировать `BypassSandbox` на шаге 1, `WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 2700`/`1800`, кавычки `--scope 'dir/**'`, протокол внешних read-only `*-plans/tasks.md` (`--read-path` без отметки чекбоксов исполнителем и без `git show <tree>:<sourcePath>`), быстрое продолжение `--continue` без `--note` после `flake_check` (`rounds == 0`), подсказку `worktree_reflink_dirs`, правило промежуточного гейта (`≥ 2` пакетов при пороге `~200 КБ`), уточнённый стоп на 2-м `OPEN` гейта (синхронно в §4 и §5), поддержку Forgejo/GitLab и мультирепо в §5.2, `ask_question` в §1, перечитывание `SKILL.md` после сжатия, `/compact` перед пост-эпик аудитом и удаление устаревшей пометки про «симлинки» скиллов.
  - Исправление противоречия в `docs/task-template.md` (убрать `<check_cmd> зелёная` и `opencode`-only формулировки) и актуализация `docs/configuration.md`, `docs/artifacts.md`, `docs/security.md`.

## Capabilities

### New Capabilities

*(Нет — все изменения расширяют существующие спецификации.)*

### Modified Capabilities
- `parallel-worktrees`: `worktree_reflink_dirs` (opt-in `[]` + автодетект в `init` + CoW-подсказка в `config`/`run --worktree`), `serialize_checks = "global"`, запись `timings.worktree_setup` (в `result.json` и `ledger.jsonl`) и `timings.checks_commit` (в `result.json`).
- `run-telemetry`: `recover_count`, исключение мгновенных pre-flight `SAFETY` из медиан `stats`, подписочная разбивка всех типов токенов (`input`/`output`/`thinking`/`cache_read`), задач/гейтов, `agy`, `worktree`/`worktree_setup`/`checks_commit` и `recover_count` в `stats`/`spent`, а также фикс и флаги фильтрации в `leftovers`.
- `multi-host-executor`: независимое от подстрок `CHECK_CMD` распознавание полных проверок (`cargo clippy` с `-- -D warnings`, однопакетные `cargo test`/`cargo nextest run`, `pytest`, `timeout`/`env`) в `is_full_check()`.
- `review-cohesion-and-coverage`: учёт чтения новых текстовых обычных файлов (`new file mode 100xxx`) из `ROOT` в `compute_read_coverage()`.
- `openspec-task-batching`: обновлённый ритм промежуточных гейтов (`≥ 2` пакетов, `~200 КБ`), уточнённый стоп на 2-м `OPEN` гейта (в §4 и §5), протокол внешних read-only `*-plans/tasks.md`, правило `flake_check` fast-resume, а также правила работы оркестратора в Antigravity, мультирепо и Forgejo/GitLab.

## Impact

- Код: [bin/llm-loop](file:///home/stellalupus/work_home/llm-loop-coder/bin/llm-loop).
- Скиллы и документация: [skills/llm-loop-epic/SKILL.md](file:///home/stellalupus/work_home/llm-loop-coder/skills/llm-loop-epic/SKILL.md), [skills/llm-loop/SKILL.md](file:///home/stellalupus/work_home/llm-loop-coder/skills/llm-loop/SKILL.md), [docs/task-template.md](file:///home/stellalupus/work_home/llm-loop-coder/docs/task-template.md), [docs/configuration.md](file:///home/stellalupus/work_home/llm-loop-coder/docs/configuration.md), [docs/artifacts.md](file:///home/stellalupus/work_home/llm-loop-coder/docs/artifacts.md), [docs/security.md](file:///home/stellalupus/work_home/llm-loop-coder/docs/security.md).
- Тесты: [tests/test_llm_loop.py](file:///home/stellalupus/work_home/llm-loop-coder/tests/test_llm_loop.py).
- Зависимость от Change 1 (`core-reliability-and-cli`): опирается на `llm-loop config`, `-C`, `show`, `extra_read_paths`/`--read-path`, `[A-Z]{1,3}\d+`, `exec_agy` recovery и `flake_check` fast-resume из Change 1.
