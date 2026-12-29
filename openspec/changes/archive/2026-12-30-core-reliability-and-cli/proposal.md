# Proposal

## Why

Аудит 221 рабочего прогона `llm-loop` v1.0.0/v1.0.1 (36.6 ч по 10 репозиториям) и 16 оркестраторских сессий `/llm-loop-epic` выявил конкретные баги корректности и надёжности ядра `bin/llm-loop`, вызывающие 100% наблюдаемых `INFRA`-сбоев (9/10 — `denied_actions=read_file` на внешних каталогах планов/контрактов, 1/10 — отсутствие ретрая деградации каталога моделей в `exec_agy`), 47.6% лишних эскалаций во 2-й раунд из-за асимметрии `VALIDATE_PROMPT`, ложные `OPEN` в `snapshot_tree()` и `check_scope()`, а также потерю префиксного автоодобрения в 60.3% оркестраторских вызовов `llm-loop`. Эмпирические проверки на `agy 1.6.5` и 9-кейсовый A/B-тест подтвердили точные исправления (включая отказ от тёплых сессий валидации в пользу исправленного холодного `VALIDATE_PROMPT`).

## What Changes

- **Внешние read-only пути (`extra_read_paths` и `--read-path`) + устойчивость `exec_agy`:**
  - Новый ключ конфигурации `extra_read_paths` (`LLM_LOOP_EXTRA_READ_PATHS`, относительные пути разрешаются от `MAIN_ROOT` с наследованием в worktree) и повторяемый флаг CLI `--read-path <path>` (принимает каталоги и отдельные файлы вроде OpenAPI-схем, наследуется при `--continue`). Fail-closed валидация выполняется в `run()` (не ломая `show`/`config`/`commit`/`stats`): отказ с кодом 64 при совпадении с `/` или `~` (либо их предками), двустороннем пересечении с защищёнными путями/`RUNS`/текущим `.git`/секретами или при отсутствующем `--read-path` (отсутствующий путь из `extra_read_paths` пропускается с предупреждением в `stderr`); явный `write`-запрет (включая `resolve()`) и `read+write`-запрет на `<p>/.git` на всех трёх транспортах (`agy`, `claude`, `opencode`) и упоминание в `limits_text()`.
  - В `exec_agy`: трекинг отклонённых вызовов `read_file`/`run_command` со `state.lower() == "done"` без `output`, проверка `denied_actions` до проверки пустого `response` (устраняет тихие обрывы на середине хода) и до 2 восстановительных догонов в той же `conversation_id` при `denied_actions=read_file`.
  - Общий детектор `_agy_transient_model_error()` для `exec_agy` и `is_transient_review_error()` (строго при `Available models:` ≤ 2 либо отсутствии `Available models:` при `num_turns == 0`, с повторной отправкой исходного `prompt` вместо `RETRY_NUDGE` на `num_turns == 0`).
- **Корректность снимков дерева, валидации и парсеров находок:**
  - `snapshot_tree()` инициализирует временный индекс через `git read-tree HEAD` перед `git add -A`, устраняя фантомные удаления force-tracked файлов под `.gitignore`.
  - `VALIDATE_PROMPT` выравнивается с `REVIEW_PROMPT`: `minor`/`nit` уходят в `NONBLOCKING` и не блокируют `VERDICT: PASS` (с разбором `NONBLOCKING` из `validate-N.md` в `pipeline()`/`merge_reviews(mode="validate")` и сохранением в `leftover_findings` после вычитания `fixed_ids`); новые находки продолжают нумерацию `F<n>`; оба промпта (`REVIEW_PROMPT` и `VALIDATE_PROMPT`) получают явный `ROOT` в worktree, правило `EndLine >= StartLine`, приоритет `delta-N.patch` и отказ от лишних `git status`/`git diff --stat`/`git log`.
  - Парсер `parse_responses()` принимает `[A-Z]{1,3}\d+` (`F1`, `N1`, `R1`, `NF1`, `BL1`); `finding_ids()` и `finding_text()` оставляют мягкий матч для `F\d+` и требуют признак заголовка находки для прочих `[A-Z]{1,3}\d+` (исключая ложные разрывы на `- S3`/`- V2` и ложные совпадения с `SHA256`/`UTF8`/`HTTP2`), `shift` в `merge_reviews()` считается строго по `F\d+`, а проверка находок в `pipeline()` проверяет `finding_ids(review) or parse_ids(review, "OPEN_FINDINGS")`.
  - `IMPL_PROMPT`/`RESPOND_PROMPT` явно запрещают `cargo clippy`/полные сьюты с перекрытием `verification-before-completion`, а `limits_text()` сообщает исполнителю разрешённые/отключённые MCP.
  - `git ls-files` добавляется во все три профиля ревьюера (`reviewer_agy_settings`, `REVIEWER_TOOLS` для `claude`, `reviewer_config` для `opencode`) + подсказка про кавычки в `rg -n "a|b"`.
  - В `review_dual()` при сбое одной стороны вторая немедленно отменяется (`sink["cancelled"] = True` + `kill_marked`) с сохранением атрибуции первой упавшей стороны; в `GATE_DELTA` при `review-1.md` > 12 КБ на `APPROVE` применяется `_clip_report()`, а на `CHANGES_REQUESTED` — полный индекс всех находок (ID + заголовок) + итоговые строки + обязательная ссылка на `<prev>/review-1.md`; в `check_guards()` добавляется диагностическая подсказка при мутации dev-клона `bin/llm-loop`.
- **Быстрое продолжение `--continue` после `flake_check` при строгом `green_checks()`:**
  - `green_checks()` сохраняет строгий fail-closed на `flake_check` без автоматической маскировки флейков.
  - `can_skip_impl_on_continue()` расширяется на неизменённое дерево после `OPEN` с `short_circuit == "flake_check"` на `rounds == 0` (пропуск `impl` → сразу `checks-0`).
- **Эргономика CLI для оркестратора:**
  - Глобальный флаг `llm-loop -C <dir> <subcmd>` (аналог `git -C`), устраняющий `cd <repo> && llm-loop ...`.
  - Новая подкоманда `llm-loop show [RUN|NAME] [--json]` (компактная сводка ~15 строк с путями к `review-1.md`, последнему `validate-*.md` и `checks-*.log` даже при красных проверках, включая незавершённые каталоги со `state.json`) и подкоманда `llm-loop config [--json]` (итоговые `check_cmd`, `forbidden`, `extra_read_paths`, модели, настройки worktree).
  - Вывод `--base` из `<RUN>/result.json` при `--review-only --after <RUN>`, если `--base` не передан; алиас `--task-file` для `-f`/`--file`; все ошибки `argparse` завершаются с кодом `64` (`EXIT_USAGE`), а не `2` (`EXIT_INFRA`).
  - В `check_scope()`: точные пути из `--unlock` (`anywhere=False`) автоматически считаются входящими в `--scope`; буквальные `[...]`-пути (например, SvelteKit/Next.js `[bot_id]`) корректно сопоставляются без ложных `out_of_scope`.

## Capabilities

### New Capabilities
- `orchestrator-cli-ergonomics`: единая CLI-поверхность для автономных оркестраторов (`-C <dir>`, `show [--json]`, `config [--json]`, строгий код 64 для `argparse`, `--task-file`, автовывод `--base` из `--after`, согласование `--unlock` и буквальных `[...]`-путей в `--scope`).

### Modified Capabilities
- `multi-host-executor`: read-only внешние пути (`extra_read_paths` / `--read-path` с закрытием `<p>/.git`), полная обработка `denied_actions` и транзиентной деградации каталога моделей в `exec_agy`, `git read-tree HEAD` в `snapshot_tree()`, уточнение `IMPL_PROMPT`/`RESPOND_PROMPT` и `limits_text()` по тестам и MCP.
- `reviewer-resilience`: синхронизация `git ls-files` между `git_guard_dir()` и профилями ревьюеров (`agy`, `claude`, `opencode`), подсказка про кавычки в `rg`, расширение `_agy_transient_model_error()` на случай отсутствия `Available models:` при `num_turns == 0`.
- `dual-review`: немедленная отмена парной стороны при сбое в `review_dual()` (с атрибуцией первой упавшей стороны) и безопасная компактная передача больших прошлых `review-1.md` в `GATE_DELTA` (индекс всех находок при `CHANGES_REQUESTED`, `_clip_report` при `APPROVE`).
- `review-cohesion-and-coverage`: выравнивание критерия `VERDICT: PASS` и `NONBLOCKING` в `VALIDATE_PROMPT` с `REVIEW_PROMPT` (включая запись в `leftover_findings` и `dual`-слияние), подсказки по `delta-N.patch`/`ROOT`/`EndLine` в обоих промптах, безопасная поддержка `[A-Z]{1,3}\d+` в парсерах находок и ответов.
- `pipeline-fast-resume`: расширение `can_skip_impl_on_continue()` на `OPEN` с `short_circuit == "flake_check"` на `rounds == 0` при сохранении строгого `green_checks()`.

## Impact

- Код: [bin/llm-loop](file:///home/stellalupus/work_home/llm-loop-coder/bin/llm-loop).
- Тесты: [tests/test_llm_loop.py](file:///home/stellalupus/work_home/llm-loop-coder/tests/test_llm_loop.py).
- Зависимости: не меняются (только stdlib Python ≥ 3.11 и `git`).
- Совместимость: обратно совместимо со старыми `.llm-loop.toml`, `result.json` и `ledger.jsonl`. Change 2 (`worktree-perf-telemetry-and-epic-ux`) опирается на `llm-loop config`, `-C` и `show` из этого change.
