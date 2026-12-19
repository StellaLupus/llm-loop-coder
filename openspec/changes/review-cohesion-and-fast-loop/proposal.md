# Proposal

## Why

В 699 декабрьских прогонах на `agy` по 12 проектам ревью и валидация заняли **43,3% всего времени** (53,3 ч из 122,9 ч), при этом **35,1% задач имели diff < 30 КБ** и **65,3% соседних задач правили один и тот же модуль**, а гейты поймали **151 реальный `blocker`/`major`**, пропущенный по-пунктным ревью. Одновременно валидатор не получает дельту раунда (7+ отказов `diff -u`), пустые раунды с `CLARIFY` или флейком (`нужно решение:`) жгут 15–20 мин вхолостую (а повторный прогон при флейке рискует его замаскировать), а гигантские сгенерированные/lock-файлы (до 17 МБ в `angryscan-benchmarks`) ломают `diff_bytes` и оставляют `COVERAGE: full` непроверяемым.

## What Changes

- **Батчинг связанных пунктов OpenSpec по умолчанию (`llm-loop-epic`)**: заменить жёсткое правило «ровно один пункт за запуск» на группировку по умолчанию 2–4 связанных пунктов (один раздел/модуль/цепочка зависимостей, ожидаемый diff ≤ ~40–60 КБ, узкий `--scope`) с явным протоколом выборочных чекбоксов, доделкой частичного `PASS` через `llm-loop run -f <fix.md> --allow-dirty --base HEAD [--scope ...]` (без изменения запрета `--continue` на `PASS` в CLI), форматом `epic.md` и согласованием нарезки пакетов в §1. Крупные, `--unlock`, рискованные и «требует человека» пункты остаются одиночными.
- **Ритм гейтов и синхронизация `gate_review_models`**: оставить `gate_review_models` активным для всех `--review-only` (включая `--after` цепочки), обновить ритм промежуточных гейтов на «каждые 3–4 пакета или дельта > ~120 КБ» (типовой OpenSpec change обходится 1 финальным dual-гейтом), описать `gate_review_models` в `skills/llm-loop/SKILL.md` и `skills/llm-loop-epic/SKILL.md`, актуализировать `dual-review/spec.md` и покрыть `gate_review_models` в `test_config_template_examples_valid_in_load_config` и `pipeline()` (`--after`).
- **Ревью на связность с существующим кодом**: убрать тоннельное зрение из `TASK_SCOPE` и добавить в `REVIEW_PROMPT` 5-пунктовый чеклист связности (callers/интерфейсы, контракты/типы, совместимость с реальными бэкендами стека вроде `curl_cffi` vs `httpx`, ссылки в CI/Makefile/конфигах, дублирование с расхождением) вместе с жёстким предохранителем против раздувания скоупа на давний техдолг.
- **Дельта раунда `delta-{rnd}.patch` в валидации**: сохранять `delta-{rnd}.patch` (`prev_tree..cur_tree`, после `green_checks`) и `delta_stat` (с явным fallback при пустой дельте), передавать их в `VALIDATE_PROMPT` рядом с полным `diff-{rnd}.patch`, записывать `delta_bytes` в `verdicts`, удалить мёртвую ветку в `pipeline()` (`L3266`).
- **Быстрые отсечки `CLARIFY`, no-op и флейка → `OPEN`** (с записью `short_circuit` в `fresh_run()` и `result.json`):
  - в `green_checks()`: снимать `before_fix` перед `turn()`; при `after == before_fix` или `нужно решение:` в ответе `fixK` немедленно останавливать цикл в `OPEN` (`short_circuit = "flake_check"`), не маскируя флейк повторным прогоном и не тратя `fix2`;
  - в цикле раундов: при блокирующем `CLARIFY` (не из `NONBLOCKING` раунда 1; со сбросом всех 4 полей `checks_*` при частичных правках) или истинном no-op (`cur_tree == prev_tree` без всех блокирующих `REJECTED`) немедленно завершать запуск в `OPEN` до `green_checks` и `validate-{rnd}`; когда все блокирующие находки `REJECTED` на уже зелёном `cur_tree` при `reuse_green_checks = true` — пропускать `green_checks` и пускать `validate-{rnd}` с пустым `delta-{rnd}.patch`.
- **Сворачивание шумных файлов `diff_collapse` и телеметрия `read_coverage` + `context_reads`**:
  - ключи `diff_collapse` (по умолчанию lock-файлы), `diff_collapse_extra` и `diff_collapse_min_bytes` (`8192`, валидация `int >= 0`) с чистым `make_diff()`, сворачивающим крупные шумные файлы в заголовок со статистикой (`--numstat -z`, включая бинарные) и записью `raw_diff_bytes`/`collapsed_files` в `fresh_run()` и `result.json`;
  - расчёт фактического `read_coverage` (по `delta-0.patch` на `--after`, иначе `diff-0.patch`; `.jsonl` для `opencode`, `.raw.json` для `claude`/`agy`, с переводом `review_claude` на `--output-format stream-json --verbose`) и `context_reads` (только файлы внутри `ROOT`, без `SKILL.md` и `out_dir`), сначала как телеметрия и per-side warning в stderr без принудительного `OPEN`.

## Capabilities

### New Capabilities
- `review-cohesion-and-coverage`: проверка связности diff с существующим кодом в `TASK_SCOPE`/`REVIEW_PROMPT`, передача `delta-{rnd}.patch` в `VALIDATE_PROMPT`, сворачивание шумных файлов `diff_collapse` и телеметрия фактического покрытия `read_coverage` + `context_reads` по всем трём клиентам.
- `openspec-task-batching`: правила пакетного выполнения связанных пунктов OpenSpec по умолчанию в `llm-loop-epic`, протокол выборочных чекбоксов, формат `epic.md` и ритм гейтов по пакетам.

### Modified Capabilities
- `dual-review`: актуализация спецификации под мультитранспортные спецификации (`claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель`) и эскалацию гейтов `gate_review_models` (1 или 2 модели на `--review-only`, включая `--after`).
- `pipeline-fast-resume`: раннее завершение в `OPEN` при блокирующем `CLARIFY`, истинном no-op в раунде и флейке/«нужно решение» в `green_checks()`, плюс пропуск повторных проверок, когда все блокирующие находки `REJECTED` на неизменном зелёном дереве.

## Impact

- Код: `bin/llm-loop` (`DEFAULTS`, `load_config`, `fresh_run`, `TASK_SCOPE`, `REVIEW_PROMPT`, `VALIDATE_PROMPT`, `CHECK_FIX_PROMPT`, `make_diff`, `compute_read_coverage`, `review_claude`, `green_checks`, `pipeline`, `finish`).
- Тесты: `tests/test_llm_loop.py` (обновление моков с неизменным файлом на `respond-*`/`checks-0-fix1`, маркера `review_claude` на `L5075`, добавление `gate_review_models` в `test_config_template_examples_valid_in_load_config` + новые тесты на связность промпта, `delta-{rnd}.patch`, `--after` + `gate_review_models`, матрицу `CLARIFY`/no-op/`REJECTED`/flake, `diff_collapse`, `read_coverage`/`context_reads`).
- Скиллы и документация: `skills/llm-loop-epic/SKILL.md`, `skills/llm-loop/SKILL.md`, `docs/task-template.md`, `docs/configuration.md`, `docs/artifacts.md`.
- Порядок внедрения: **2-й из 3 последовательных changes** (после архивации `agy-security-and-resilience`, до `telemetry-and-ergonomics`). `short_circuit`, `raw_diff_bytes` и `collapsed_files` добавляются в `fresh_run()` и `result.json` в этом change; их выгрузка в `ledger.jsonl` и агрегация в `llm-loop stats` вынесены в `telemetry-and-ergonomics`.
