# Design

## Context

Третий и завершающий change в серии (`agy-security-and-resilience` → `review-cohesion-and-fast-loop` → `telemetry-and-ergonomics`). Устраняет слепые пятна телеметрии, неточности диагностики и мелкие ложные срабатывания, зафиксированные в 699 прогонах эпохи 3. Поля `short_circuit`, `raw_diff_bytes` и `collapsed_files` уже записываются в `fresh_run()` и `result.json` в Change 2 (`review-cohesion-and-fast-loop`).

## Goals / Non-Goals

**Goals:**
- Записывать фактические `reviewer`, `review_transport` и компактный `read_coverage` в `result.json`, выгружать все расширенные метрики в `ledger.jsonl` и визуализировать их в `llm-loop stats` без загрязнения доревьюшными остановками.
- Сделать диагностику пустых ответов `exec_agy` (`step_update` `TOOL_ERROR` + `denied_actions`) и подсчёт `is_full_check()` на составных и коротких командах точными.
- Исключить ложный `SAFETY` на `vendor/**/Dockerfile` через `forbidden_ignore` с паритетом на всех 3 транспортах (`opencode`, `agy`, `claude`), защитить один worktree от случайного двойного запуска без нарушения `protected_state()` активного запуска и убрать лишние вызовы MCP в `REVIEW_PROMPT` и `VALIDATE_PROMPT`.

**Non-Goals:**
- Сбор стоимости в `$` для подписочных провайдеров (`agy` / `opencode` Token Plan), где провайдер не отдаёт цену в API.
- Блокировка ручного `git commit` человека (замок защищает от конкурентных `llm-loop run`; внешние коммиты по-прежнему ловит `check_guards`).

## Decisions

### 1. Фактический `reviewer` / `review_transport`, компактный `read_coverage`, `summary.md` и `stats()`
- **Определение транспорта ревьюера (зеркало `claude()` на `bin/llm-loop:2491-2499`)**:
  ```python
  def resolved_review_transport():
      if RUN.get("review_only") and GATE_REVIEW_MODELS:
          return "dual" if len(GATE_REVIEW_MODELS) == 2 else parse_reviewer_spec(GATE_REVIEW_MODELS[0])[0]
      return REVIEW_TRANSPORT
  ```
- **Семантика доревьюшных остановок (аналогично `impl_models = []`)**:
  - В `fresh_run()` инициализировать `"reviewer": None`, `"review_transport": None`.
  - Внутри `claude()` при реальном запуске ревью/валидации записывать `RUN["reviewer"] = reviewer_label()` и `RUN["review_transport"] = resolved_review_transport()`. При остановке до ревью (`impl` `INFRA`/`SAFETY`, красные `checks-0`) оба поля остаются `None` и не загрязняют статистику ревьюера в `stats()`.
- **Компактный `read_coverage` и `ledger.jsonl`**:
  - В `finish()` извлекать `rcov = (RUN["verdicts"][0].get("read_coverage") if RUN["verdicts"] else None)` и формировать `compact_cov = {"ratio": rcov["ratio"], "context_reads": rcov["context_reads"], "git_diff_calls": rcov["git_diff_calls"]} if isinstance(rcov, dict) else None`.
  - В `result.json` добавить `reviewer`, `review_transport`, `read_coverage: compact_cov` (`short_circuit`, `raw_diff_bytes`, `collapsed_files` уже там из Change 2).
  - В `ledger.jsonl` добавить все 6 полей: `reviewer`, `review_transport`, `short_circuit`, `raw_diff_bytes`, `collapsed_files`, `read_coverage`.
- **`summary.md`**:
  - Если `impl_transport is not None`: строка сессии клиента + (если `result["reviewer"]`) строка `ревьюер: <reviewer>`.
  - Если `impl_transport is None` (`--review-only` / `--skip-impl`): НЕ печатать `opencode сессия: -`, вместо неё печатать `ревьюер: <result["reviewer"] or reviewer_label()>`. Обновить `test_summary_md_formats_session_by_impl_transport` (`tests/test_llm_loop.py:5529`).
- **`stats()`**: три опциональных блока (показываются только при наличии данных): (а) ревью по моделям `reviewer` (строки с `r.get("reviewer")`), (б) счётчики `short_circuit` (`clarify`/`noop`/`flake_check`), (в) медианы `read_coverage.ratio` и `context_reads` по строкам с `isinstance(r.get("read_coverage"), dict)`.

### 2. `exec_agy` (`step_update` `TOOL_ERROR` + `denied_actions`) и точный `is_full_check()`
- **`exec_agy()`**:
  - В реальном потоке `agy 1.6.1` ошибки инструментов приходят внутри `ev["event"] == "step_update"`, `su["step_type"] == "tool"`, `su["state"] == "ERROR"`, `su["tool_info"]["error"] == {"type": "TOOL_ERROR", "message": "..."}` (а НЕ через `ev_type == "error"` — ветка `elif ev_type == "error"` не затрагивается).
  - Отслеживать `state["last_tool_err"] = err_msg` в `on_event` при `step_type == "tool"` и `state == "ERROR"`.
  - Когда `result.get("response")` пуст при `status == "SUCCESS"`: собрать части диагностики из `denied = result.get("denied_actions") or []` (имена `a.get("action")`), `state["last_tool_err"]` и `_clean_agy_stderr(stderr_text)` (из Change 1). Если `AGY_SANDBOX` и `any(isinstance(a, dict) and a.get("action") == "command" for a in denied)` — добавить подсказку `"(на хосте без user namespaces попробуйте LLM_LOOP_AGY_SANDBOX=0)"`.
- **`is_full_check(command)`**:
  - Перед разбиением снимать внешнюю обёртку `sh -c '...'` / `bash -c '...'` (включая парные кавычки); затем разбивать `CHECK_CMD` по `&&`, `||`, `;`, с каждого сегмента снимать ведущие ключевые слова оболочки (`then`, `else`, `do`, `elif ...; then`) и отбрасывать чистую shell-обвязку (`set`, `if`, `[`, `[[`, `fi`, `done`, `trap`, `cd`, `export`, присваивания `VAR=...`), **без** произвольного порога длины (чтобы не сломать `pytest`, `go test`, `make ci`, `tox`).
  - Дополнительно, если `CHECK_CMD` содержит `cargo test`, `cargo nextest` или `pytest`, распознавать в `command` явные полные прогоны: `cargo test --workspace`, `cargo nextest run --workspace` и `pytest` без позиционного аргумента-пути и без флагов-селекторов (`-k`, `-m`, `--lf`, `--last-failed`, `--ff`, `--failed-first`; допускаются только общие флаги вроде `-q`, `-n 8`, `-p ...`, `-x`, `--tb=...`).

### 3. `forbidden_ignore` на всех 3 транспортах и `fcntl.flock` на `<git-dir>/llm-loop.lock`
- **`forbidden_ignore` (`DEFAULTS["forbidden_ignore"] = ["**/vendor/**", "**/third_party/**"]`)**:
  - **Матчинг (НЕ `PurePosixPath.match`!)**: в Python `PurePosixPath("a/vendor/b/Dockerfile").match("**/vendor/**")` возвращает `False`. Вместо него реализовать хелпер `matches_ignore(rel, patterns)`: для каждого шаблона `pat` проверять `fnmatch.fnmatchcase(rel, pat)`, а если `pat.startswith("**/")` — дополнительно `fnmatchcase(rel, pat[3:])` (покрывает корневой `vendor/foo/Dockerfile`), и при `/**` на конце / в середине сопоставлять префикс каталога (поддерживая `vendor/...` и `a/b/vendor/...` на любой глубине).
  - Применение в `locked_write_paths()` (`agy`/`claude`) и `check_scope()`: для файлов под `matches_ignore(rel, FORBIDDEN_IGNORE)` отключать только `anywhere`-шаблоны `FORBIDDEN` (без `/`), сохраняя путевые правила (`.github/*`, `migrations/*`) и `PROTECTED`.
  - **Паритет для `opencode` (`executor_config()` + `apply_config()` + `pipeline()`)**: передать `forbidden_ignore` в `executor_config(...)` и вставить правила `allow` строго между `anywhere`-запретами `FORBIDDEN` и путевыми запретами `FORBIDDEN` с `/`:
    1. `FORBIDDEN` без `/` (`anywhere`, `"deny"`)
    2. `forbidden_ignore` (`"allow"` — оба варианта `pat` и `pat[3:]` при `**/`)
    3. `FORBIDDEN` с `/` (`"deny"`)
    4. `unlock` (`"allow"`)
    5. `PROTECTED` (`"deny"` с учётом `TEMPLATE_SUFFIXES`)
    6. `.git/**`, `.llm-loop/**` (`"deny"`).
- **Пара неблокирующих замков `fcntl.flock(LOCK_EX | LOCK_NB)` в `run()` до `out_dir.mkdir()`**:
  - Два пути: (1) `Path(git("rev-parse", "--path-format=absolute", "--git-path", "llm-loop.lock").strip())` (защищает рабочее дерево worktree даже при разных `LLM_LOOP_HOME`) и (2) `RUNS / "llm-loop.lock"` (защищает общий журнал `RUNS/ledger.jsonl` и `RUNS/*/result.json`, которые хешируются в `protected_state()` всех worktree одного репозитория, см. `bin/llm-loop:544,1516`).
  - Захват в `run()` **после** валидации аргументов (`continue_source`/`gate_source`), но **строго до** `out_dir.mkdir()` (`RUNS.mkdir(parents=True, exist_ok=True)`): по очереди для обоих путей открываем fd (`O_CREAT | O_RDWR`) и вызываем `fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)`.
  - При `BlockingIOError` на любом из двух замков: освобождаем уже взятый замок (если был), best-effort читаем JSON (`pid`, `run_dir`, `started`) из занятого файла, печатаем понятное сообщение в `stderr` (указывая, что занят worktree или общий журнал `RUNS`, и подсказку про раздельный `LLM_LOOP_HOME` для параллельных worktree) и возвращаем `EXIT_SAFETY` (3) **без создания `out_dir`/`result.json` и без записи в `ledger.jsonl`**.
  - После успешного захвата обоих замков и создания `out_dir` записываем JSON `{"pid": os.getpid(), "run_dir": str(out_dir), "started": ...}` + `flush` в оба fd; в `finally` `run()` снимаем `flock` и закрываем только свои fd (при `SIGKILL` ядро ОС снимает оба `flock` мгновенно). Параллельные worktree с раздельным `LLM_LOOP_HOME` (как в `tools/ab_replay.py` / `tools/ab_matrix.py`) получают разные `<git-dir>` и разные `RUNS` и не мешают друг другу.

### 4. Явное предупреждение об отключённых MCP в `REVIEW_PROMPT` и `VALIDATE_PROMPT`
- **Решение**: добавить в `Правила:` и `REVIEW_PROMPT`, и `VALIDATE_PROMPT` 1 строку: `- MCP-инструменты и сеть в этом профиле отключены — не вызывай context7, deepwiki и веб-инструменты.`

## Risks / Trade-offs

- **[Risk]** `fcntl.flock` — POSIX-специфичный вызов (Linux/macOS); на Windows его нет. → **Mitigation**: `llm-loop` уже использует `os.killpg` / `start_new_session` / `SIGTERM`/`SIGHUP` и таргетирован на POSIX; при импорте `fcntl` можно обернуть guard'ом для чистоты.
- **[Risk]** Отклонённый по замку второй запуск не создаёт `result.json` (возвращает код 3 и сообщение в stderr). → **Mitigation**: именно это необходимо, чтобы не сломать `protected_state()` активного запуска #1 (который хеширует `RUNS/ledger.jsonl` и `RUNS/*/result.json`), и полностью соответствует поведению ошибок до старта `out_dir` (как код 64).
