# Design

## Context

См. `proposal.md` (раздел Why) и результаты аудита 221 рабочего прогона + 16 оркестраторских сессий, а также три эмпирических эксперимента:
1. **A/B-тест `warm` против `cold` `validate-1` на 9 реальных кейсах (`agy:gemini-helium-xhigh`):** тёплая сессия дала 0% recall по `FAIL` (0/3 `major`-блокеров, пропустив `env -- - curl` и `head_or_empty_tree`, уронив `thinking_tokens` в 3.4×); холодный `validate-1` с выровненным `VALIDATE_PROMPT` поймал 3/3 `major`, убрал 2/2 ложных `minor_only` `FAIL` и снизил время на 15.4%.
2. **Проба `agy 1.6.5` вне `/tmp` (в `~/.cache`):** `read_file(<abs_dir>)` открывает строго каталог, `read_file(<abs_file>)` — строго одиночный файл без `allowNonWorkspaceAccess: true`, а `write_file(<abs_path>)` в `deny` блокирует запись с `TOOL_ERROR` без обрыва хода.
3. **Кодовая база `bin/llm-loop`:** репо-глобали (`ROOT`, `MAIN_ROOT`, `RUNS`, `LEGACY_RUNS`, `CONFIG_FILE`, `_IN_GIT_REPO`) вычисляются при импорте, `tests/test_llm_loop.py` monkeypatch'ит их напрямую до вызова `main()`, `argparse` выходит с кодом `2`, а `snapshot_tree()` стартует с пустым `GIT_INDEX_FILE`.

## Goals / Non-Goals

**Goals:**
- Устранить 100% наблюдаемых `INFRA`-сбоев (`extra_read_paths`/`--read-path`, `exec_agy` `denied_actions` recovery, общий `_agy_transient_model_error`).
- Убрать системные ложные `OPEN`/r2-эскалации (`snapshot_tree`, `VALIDATE_PROMPT` + `NONBLOCKING` → `leftover_findings`, безопасные парсеры `[A-Z]{1,3}\d+`, `--unlock` и `[...]` в `check_scope`).
- Поднять долю префиксно-автоодобряемых команд оркестратора с 39.7% до ~95%+ (`-C`, `show [--json]`, `config [--json]`, автовывод `--base` из `--after`, `--task-file`, `argparse` → `64`).
- Сохранить строгие инварианты безопасности (`check_guards`, `green_checks`, запрет обхода `SAFETY` на `respond-N`).

**Non-Goals:**
- Переиспользование сессии `review-1` для `validate-N` (отклонено по итогам A/B-теста).
- Автоматический перезапуск `check_cmd` на `flake_check` внутри `green_checks()` (маскирование флейков запрещено).
- Телепортация `--continue` внутрь раундов `rounds >= 1` и обход `SAFETY` на `respond-N` (отклонено: высокий риск регрессии `pipeline()`, `respond-N.md` не пишется при `SAFETY`, и исполнитель с `Bash` не отличим от внешней правки).
- Отдельные флаги `--review`/`--validate`/`--checks`/`--diff-stat` в `show` (`read_file` оркестратора свободно читает `RUNS`; дайджест `show` печатает точные пути к артефактам).
- Оптимизация Rust `target/` (`worktree_reflink_dirs`), `serialize_checks = "global"`, расширение `stats`/`spent`/`leftovers` и обновление скиллов `SKILL.md` — вынесены в Change 2 (`worktree-perf-telemetry-and-epic-ux`).

## Decisions

### 1. Разрешение и охрана `extra_read_paths` + `--read-path`
- **Решение:**
  - В `DEFAULTS`: `extra_read_paths = []`; env `LLM_LOOP_EXTRA_READ_PATHS` разбирается как JSON-массив (если начинается с `[`) либо список через запятую (пустая строка сбрасывает в `[]`); `EXTRA_READ_PATHS` добавляется в `_CONFIG_GLOBALS` для `in_worktree()`. В `run()` читать `getattr(args, "read_path", [])` для совместимости с тестовым хелпером `ns()`.
  - Единый хелпер `resolve_extra_read_paths(cfg_paths, cli_paths)` вызывается **строго в `run()`** (а не в `load_config()`), чтобы `show`/`config`/`commit`/`stats` никогда не падали из-за пути из глобального конфига. В `run()` при `--worktree` проверять `resolve_extra_read_paths()` fail-fast **до** `_enter_run_worktree()` (не создавая слот при битом `--read-path`), а затем повторно вычислять внутри `in_worktree()` и передавать валидированный кортеж `extra_read_paths=()` явно (аналогично `unlock=()`) в генераторы настроек и `limits_text()`, не оставляя мутированных глобалов между тестами.
  - Относительные пути разрешаются от `MAIN_ROOT` (автонаследование в worktree), `~` раскрывается через `expanduser()`, затем лексическая нормализация `p_norm = Path(os.path.abspath(p))` (сворачивает `..` без разыменования симлинков) и пара `(p_norm, p_norm.resolve())`.
  - **Политика отсутствующих путей:** несуществующий путь из явного `--read-path` → код `64`; несуществующий путь из конфига `extra_read_paths` → 1-строчное предупреждение в `stderr` и пропуск (безопасно для `~/.config/llm-loop.toml` между репозиториями).
  - **Fail-closed охрана границ (всегда код `64` и для конфига, и для CLI, проверяются оба `p_norm` и `p_norm.resolve()`):**
    1. **Запрет корня и домашнего каталога (односторонняя проверка):** для `banned in (Path("/"), Path.home().resolve())` запрещать `cand == banned or banned.is_relative_to(cand)` (отклоняет `/`, `~` и предков `~`, но разрешает пути внутри `~` вроде `~/work_home/plant-plans`).
    2. **Запрет защищённых/секретных областей (двусторонняя проверка `cand.is_relative_to(b) or b.is_relative_to(cand)`):** `builtin_protected()`, `_relative_protected_paths(ROOT, PROTECTED)`, `_relative_protected_paths(MAIN_ROOT, PROTECTED)`, абсолютные записи `PROTECTED`, `RUNS`, `ROOT / ".git"`, `MAIN_ROOT / ".git"`, `git_common_dir()`, `~/.ssh`, `~/.aws`, `~/.gnupg`.
    - Чужой `.git` внутри внешнего репозитория планов (`../plant-plans/.git`) не блокирует `../plant-plans`, но превентивно закрывается от чтения и записи на всех 3 транспортах.
  - Пути `extra_read_paths` **не** добавляются в `protected_state()` (чтобы правки человека в `../plant-plans` не вызывали ложный `SAFETY`), но закрываются от записи (и `<p>/.git` от чтения и записи) превентивно:
    - `agy` (`executor_agy_settings`): `read_file(<p>)` в `allow` и `write_file(<p>)` в `deny` (для `p_norm` и `p_norm.resolve()`), плюс для каталогов `read_file(<p>/.git)` и `write_file(<p>/.git)` в `deny`, **без** `allowNonWorkspaceAccess: true`.
    - `claude` (`executor_claude_tools`): `Read(//<p>/**)` (каталог) или `Read(//<p>)` (файл) в `allowed`, `claude_tool_patterns()` для **обоих** `p_norm` и `p_norm.resolve()` в `disallowed`, плюс для каталогов `Read`/`Edit`/`Write` по `<p>/.git/**` в `disallowed`.
    - `opencode` (`executor_config`): различать файл и каталог — для файла `ext_dir[str(p)] = "allow"`, для каталога `ext_dir[str(p)] = "allow"` и `ext_dir[f"{p}/**"] = "allow"` (для `p_norm` и `p_norm.resolve()`); для каталогов `_emit_ext_deny(p / ".git", True)` после `ext_dir` allow; `edit` deny для `p_norm`/`p_norm.resolve()` ставить **до** `.git/**` и `.llm-loop/**` (сохраняя `tests/test_llm_loop.py:8787`).
  - В `args` (и `state.json`/`result.json`) сохраняется `"read_paths": list(cli_read_paths)`; `--continue` объединяет прежние и новые `--read-path`.

### 2. `exec_agy` `denied_actions` tracking & recovery
- **Решение:** вынести одиночный запуск в `_exec_agy_once()`, а сверху оставить тонкий цикл восстановления `exec_agy()`:
  - В `on_event` сравнивать `state` регистронезависимо (`state.lower() == "error"` и `state.lower() == "done"`): отслеживать `TOOL_ERROR` и `state.lower() == "done" and tname in ("read_file", "run_command", "shell", "bash") and "output" not in tinfo`, сохраняя `last_denied_path` / `last_denied_cmd` (и сбрасывая их на `step_type == "agent_response"`, как в `_agy_raw:3977-3979`).
  - В `RUN["background"]` записывать внешний `tag` (не `<tag>-recover-N`), чтобы `turn()` (`bin/llm-loop:3698`) не пропустил `BACKGROUND_NUDGE`.
  - Проверять `result.get("denied_actions")` **до** проверки `if not text.strip():`.
  - При `denied_actions` строго по `read_file` и известном `sid` выполнять до `AGY_DENIED_READ_RECOVERIES = 2` догонов `--conversation <sid>` (`<tag>-recover-N.jsonl`) с указанием отклонённого пути и запретом обхода через shell, с дельтовым учётом токенов через `_agy_usage_by_conv[sid]`.
  - При иных `denied_actions` или исчерпании догонов — `Stop(EXIT_INFRA, ...)` с полным диагнозом (не принимая промежуточный текст за готовый отчёт).

### 3. Общий `_agy_transient_model_error()` и сохранность `prompt` при `num_turns == 0`
- **Решение:** общая функция `_agy_transient_model_error(text, *, num_turns=None)` для `exec_agy` и `is_transient_review_error`:
  - Возвращает `True` при `invalid model|not recognized` AND (`_agy_degraded_model_catalog(text)` с `0 < len <= 2` **ИЛИ** строка `Available models:` отсутствует и строго `num_turns == 0`). Значение `num_turns is None` без деградированного каталога **не** ретраится (сохраняет `test_exec_agy_transient_vs_immediate_infra_on_result_error`).
  - В `Stop.__init__` добавить опциональный атрибут `num_turns: int | None = None`: `review_agy` (`response_of()`) передаёт `num_turns=data.get("num_turns")` в `Stop(EXIT_INFRA, reason, num_turns=...)`, а `_with_review_retry()` передаёт `num_turns=e.num_turns` в `is_transient_review_error(e.reason, agent, num_turns=e.num_turns)`.
  - В `Transient.__init__` добавить `resend_prompt: bool = False`: когда в `exec_agy` срабатывает `_agy_transient_model_error()` при `num_turns == 0` (или `not got_init`), откатить `RUN["session"]` к исходному `session` (если `session is None`) и поднять `Transient(..., sid=session, resend_prompt=True)`, чтобы `turn()` повторно отправил исходный `prompt` (а не пустой `RETRY_NUDGE` в неначатую беседу!).
  - В `exec_agy` на ветке `result is None` (при `not got_init`) вызывать `_agy_transient_model_error(stderr_text, num_turns=None)` — так ретраится строго деградированный каталог (`0 < len <= 2`), а реальная опечатка модели без `Available models:` сразу даёт `INFRA`.

### 4. `snapshot_tree()` с `git read-tree HEAD`
- **Решение:** в `snapshot_tree()` перед `git("add", "-A", env=env)` проверять `git rev-parse --verify -q HEAD` и при успехе выполнять `git("read-tree", "HEAD", env=env)` во временном `GIT_INDEX_FILE`. Для пустого репозитория (unborn `HEAD`) шаг пропускается.

### 5. `REVIEW_PROMPT` / `VALIDATE_PROMPT`, `NONBLOCKING` → `leftover_findings` и безопасные парсеры ID
- **Решение:**
  - Обновить **оба** промпта (`REVIEW_PROMPT` и `VALIDATE_PROMPT`): явный фактический `ROOT` (в worktree), требование `EndLine >= StartLine`, отказ от дублирующих `git status`/`git diff --stat`/`git log`; в `VALIDATE_PROMPT` дополнительно — критерий `VERDICT: PASS` (только `blocker`/`major` блокируют; оставшиеся/новые `minor`/`nit` уходят в `NONBLOCKING:`), нумерация новых находок `F<n>` и чтение `delta-N.patch` первым. Единый порядок итоговых строк валидации: `NONBLOCKING:` / `OPEN_FINDINGS:` / `VERDICT:`. При правке промптов сохранить подстроку `"git diff/log/show/status/grep"` (`tests/test_llm_loop.py:7892`, пишем `git diff/log/show/status/grep/ls-files`) и не добавлять новых обязательных плейсхолдеров в `RESPOND_PROMPT` (`tests/test_llm_loop.py:5333`).
  - В `pipeline()`: при `PASS` на валидации раунда извлекать `val_nonblocking = parse_ids(val_text, "NONBLOCKING")` и вычислять `RUN["leftover_findings"] = sorted(((set(nonblocking) - fixed_ids) | set(val_nonblocking) | set(RUN["open_findings"])))` — `fixed_ids` вычитаются **только** из `review-1`, а не из `val_nonblocking`.
  - В `merge_reviews(..., mode="validate")`: сливать `NONBLOCKING` сторон `A` и `B` (как `OPEN_FINDINGS`), добавляя итоговую строку `NONBLOCKING: ...` в merged-текст; в `REVIEW_FMT_NUDGE` упомянуть `NONBLOCKING:` для валидации.
  - **Разделённые паттерны парсеров ID:**
    - `parse_responses()`: разрешить `[A-Z]{1,3}\d+` (строка заякорена на `FINDING <ID>: (FIXED|REJECTED|CLARIFY)`, ложных совпадений с `SHA256`/`UTF8`/`HTTP2` быть не может, при этом принимаются `F1`, `N1`, `R1`, `NF1`, `BL1`, `CR1`).
    - `finding_ids()` и `finding_text()`: для `F\d+` сохранить текущий мягкий матч `^{F_HEAD_DECOR}(F\d+)\b`, а для прочих `[A-Z]{1,3}\d+` требовать признак заголовка находки сразу после ID (`[\s`*_\]\)]*(?:\(|[:·—–-]|\b(?:blocker|major|minor|nit)\b)`), чтобы маркированные пункты `- S3 клиент...`, `- V2 endpoint...`, `- L2 кэш...` в теле находки не обрывали `finding_text()` и не плодили фантомные ID.
    - В `merge_reviews(mode="review")` считать `shift` строго по `re.fullmatch(r"F\d+", f)`.
    - На строке `pipeline:6819` заменить `re.search(r"\bF\d+\b", review)` на `bool(finding_ids(review) or parse_ids(review, "OPEN_FINDINGS"))`.

### 6. Глобальный `-C <dir>`, `_UsageArgumentParser`, `show`, `config` и `--after` без `--base`
- **Решение:**
  - Вынести инициализацию репо-глобалей в `_init_repo_context()`; вызывать её в `main()` **только если передан `-C <dir>`** (чтобы не ломать юнит-тесты, monkeypatch'ащие `m.ROOT`/`m.MAIN_ROOT`/`m.RUNS` до вызова `main()`). Разбор `epic ... -- ...` пропускает ведущие `-C <dir>`, `-C=<dir>` и слитную форму `-C<dir>` перед `epic`.
  - Подкласс `_UsageArgumentParser(argparse.ArgumentParser)` переопределяет `error(self, message)` вызовом `usage(message)` (код `64`).
  - В `run`: алиас `--task-file` для `-f`/`--file`; при `--review-only --after <RUN>` без `--base` подставлять `args.base = prev.get("args", {}).get("base")` **до** проверки `if not args.base: usage(...)` (последующая проверка `base_tree` в `gate_source()` остаётся fail-closed).
  - **`llm-loop show [RUN|NAME] [--json]`:** использует `resolve_run_dir(run, allow_state=True)` и `latest_run(allow_state=True)` (находит незавершённые каталоги с одним `state.json` после `SIGKILL` как по имени слота, так и без аргументов). Симлинки в каталоге запуска (`is_symlink()` или `errno.ELOOP` из `_read_text_nofollow()`) завершают команду с кодом `3` (`EXIT_SAFETY`, а не `64`). По умолчанию печатает ~15-строчный дайджест: статус, причина, `worktree`, `head`/`tree`, `checks_rc`, `diff_bytes`, число файлов (и первые 10), `open_findings`, `leftover_findings` (ID + 1-я строка), токены/стоимость, пути к `review-1.md`, последнему `validate-N.md` (числовая сортировка по `int(m.group(1))` из `validate-(\d+).md`, исключая `-a`/`-b`/`-fmt`) и логу проверок (`result.get("checks_log")`, а если он `None` на красном запуске — последний не-симлинковый `checks-*.log` в `out_dir`), следующая команда.
  - **`llm-loop config [--json]`:** печатает итоговую слитую конфигурацию (без секретов) с `check_cmd`, `forbidden`, `forbidden_ignore`, `extra_read_paths`, моделями, `serialize_checks`, `worktree_setup_cmd`, `executor_mcp_allow`.

### 7. `check_scope()`, `reviewer` `git ls-files`, `review_dual()` cancel, `GATE_DELTA` и `check_guards()`
- **`check_scope()`:** файл считается в области `--scope`, если `args.unlock` и `matches(f, args.unlock, anywhere=False)` (точное совпадение или путь со слешем, без ослабления `--scope` на одноимённые файлы в других подкаталогах). Существующий тест `test_check_scope` (`tests/test_llm_loop.py:255-256`) явно обновляется под этот новый контракт (проверка `out_of_scope` переводится на не-unlocked файл вроде `b.txt` + негативный тест на `crates/other/Cargo.toml` при `--unlock Cargo.toml`). Для шаблонов с `[` или `]` в `--scope` проверять также вариант с экранированием только квадратных скобок `re.sub(r"([\[\]])", r"[\1]", p)` (сохраняя `*`/`?`, работая и для новых маршрутов).
- **`git ls-files` на всех ревьюерах:** добавить `command(git ls-files)` в `reviewer_agy_settings()`, `Bash(git ls-files:*)` в `REVIEWER_TOOLS` (`claude`) и `"git ls-files*": "allow"` в `reviewer_config()` (`opencode`), а также напоминание брать `|` в кавычки (`rg -n "a|b"`).
- **`review_dual()`:** добавить опциональный `sink=None` в `_run_ndjson_stream()` (пробросив из `_agy_raw` и `review_claude`). Под `threading.Lock` фиксировать `first_failed_idx` и выставлять `sinks[other]["cancelled"] = True`, а `kill_marked(sinks[other]["mark"])` вызывать уже вне lock. В `_run_ndjson_stream` и `opencode` проверять `sink.get("cancelled")` **внутри `try:`** сразу после `Popen` (гарантируя, что `finally` убьёт `proc` и корректно закроет/уберёт сессию `opencode`). Поднимать `Stop` строго по `errors[first_failed_idx]`.
- **`GATE_DELTA`:** если `len(prev_review_text.encode("utf-8")) <= 12288` — вставлять целиком. Если `> 12288`:
  - при `prev_verdict == "APPROVE"` использовать `_clip_report(prev_dir / "review-1.md", max_bytes=12288)` (все прошлые замечания неблокирующие);
  - при `prev_verdict != "APPROVE"` (в т.ч. `CHANGES_REQUESTED`) не вырезать середину молча: вставлять компактный индекс **всех** находок (ID + 1-я строка заголовка с severity и `file:line`, обычно 1.5–2 КБ) + финальные `COVERAGE`/`NONBLOCKING`/`VERDICT` + явную директиву прочитать полный `<prev>/review-1.md` через `read_file` для проверки деталей находок перед вердиктом.
- **`check_guards()` (подсказка про dev-клон):** проверять через `_resolve_protected_key(k).resolve().is_relative_to(tool)`, чтобы диагностика срабатывала и при запуске внутри самого `llm-loop-coder` (относительный ключ `"bin/llm-loop"`), не ослабляя сам `SAFETY`.

### 8. Быстрое продолжение `--continue` после `flake_check` (`rounds == 0`)
- В `can_skip_impl_on_continue()` добавить ветку: `status == "OPEN" and prev.get("short_circuit") == "flake_check"` при `rounds == 0` и `cur_tree == prev.get("impl_tree")` (без `--note`, при наличии `session` и `impl.md` и без `*.session.json`). Строгий fail-closed `green_checks()` сохраняется полностью.

## Risks / Trade-offs

- **[Риск] Unsandboxed `Bash` и `extra_read_paths` без `protected_state()`:** когда `agy_sandbox = false` / `claude_sandbox = false` / `opencode`, `Bash` технически имеет доступ к ФС вне `ROOT` (это базовая граница модели угроз конвейера без OS-песочницы); превентивные `write`-запреты закрывают файловые инструменты, `<p>/.git` закрывается от чтения и записи, `limits_text()` явно помечает пути как строго read-only, а при включённой OS-песочнице `Bash` изолирован ядром.
- **[Риск] `exec_agy` recovery по `read_file` зациклится** → лимит `AGY_DENIED_READ_RECOVERIES = 2`, явный путь в фидбеке, `EXIT_INFRA` при исчерпании.
- **[Риск] `git read-tree HEAD` в `snapshot_tree()`** → +5–15 мс на вызов, пропуск на unborn `HEAD`.
