# Design

## Context

Мотивация и статистика по 699 прогонам приведены в `proposal.md`. Данный change опирается на чистый `main` (после `2f9df36`, где `gate_review_models` уже реализован в `bin/llm-loop` и добавлен в `CONFIG_TEMPLATE:3603-3604` и `docs/configuration.md:72`) и логически идёт вторым — после `agy-security-and-resilience`. Все требования добавлены аддитивно и не конфликтуют с `agy-security-and-resilience`.

## Goals / Non-Goals

**Goals:**
- Сократить число лишних холодных стартов и мелких `<30 КБ` ревью через дефолтный батчинг связанных OpenSpec-пунктов в `llm-loop-epic`.
- Сдвинуть обнаружение интеграционных багов (callers, реальные бэкенды, CI/конфиги, дубли) с гейта на ревью каждого пакета без раздувания ревью техдолгом.
- Дать валидатору точную дельту раунда (`delta-{rnd}.patch`) и убрать пустые циклы на `CLARIFY`, no-op и флейках, сохраняя `short_circuit` в `result.json`.
- Изолировать гигантские lock/data-файлы от кодового diff (`diff_collapse`, `raw_diff_bytes`, `collapsed_files` в `result.json`) и начать собирать объективную телеметрию `read_coverage` + `context_reads` по всем трём клиентам.

**Non-Goals:**
- Принудительный `OPEN` по `read_coverage < порога` (включается отдельным решением только после калибровки метрики на 1–2 эпиках).
- Изменение `gate_review_models` на условие `not args.after` (подробнее в Решении 2 ниже).
- Изменение `continue_source()` для разрешения `--continue` на `PASS` (для частичного `PASS` пакета используется штатный `--allow-dirty --base HEAD`).
- Выгрузка новых полей в `ledger.jsonl` и агрегация в `llm-loop stats` (вынесены в 3-й change `telemetry-and-ergonomics`).

## Decisions

### 1. Батчинг OpenSpec в `llm-loop-epic` (скиллы, без усложнения CLI)
- **Решение**: изменить `skills/llm-loop-epic/SKILL.md` (`L26–36`, `L38–48` §1, `L60–66`, `L93–106`, `L114–127`, `L142–148`, `L196–199`, `L214`, `L242–244`), `skills/llm-loop/SKILL.md` (`L19–20`, `L95–120` про `gate_review_models`) и `docs/task-template.md`.
- **Границы пакета**: 2–4 последовательных связанных пункта (один раздел/модуль/цепочка зависимостей), ожидаемый diff ≤ ~40–60 КБ, узкий `--scope`. Одиночные: >30–40 КБ, `--unlock`, чужой домен, риск `CLARIFY`, «требует человека». Нарезка согласуется в §1.
- **Чекбоксы и частичный `PASS`**: исполнитель отмечает `- [x]` только полностью готовые пункты пакета; на `PASS` оркестратор проверяет `done: true` по всем пунктам пакета перед `llm-loop commit`. При частичной отметке (поскольку `continue_source()` в `bin/llm-loop:2974` запрещает `--continue` на `PASS`) оркестратор не коммитит молча, а при наличии «нужно решение» разбирает как `CLARIFY`, иначе запускает единственный дополнительный `llm-loop run -f <fix.md> --allow-dirty --base HEAD [--scope ...]` (как в `SKILL.md:145,212-213`).

### 2. `gate_review_models` на всех `--review-only` + ритм гейтов по пакетам
- **Решение**: сохранить текущую семантику `gate_review_models` для всех `--review-only` (включая `--after`).
- **Почему НЕ ограничивать `not args.after`**: (а) на ветках >300 КБ полный гейт не запускается вообще — вся ветка покрывается цепочкой `--after`; (б) повторный гейт `--after` после dual-находок обязан перепроверить находки обеих сторон.
- **Балансировка стоимости**: при батчинге 2–4 пунктов в пакет и пороге промежуточного гейта «3–4 пакета или >120 КБ» типовой OpenSpec change вообще не требует промежуточных гейтов и проходит 1 финальным dual-гейтом. Для разового дешёвого чекпоинта работает `LLM_LOOP_GATE_REVIEW_MODELS=""`.
- Добавить `gate_review_models` в `expected_keys` теста `test_config_template_examples_valid_in_load_config` (`tests/test_llm_loop.py:4233`) и добавить регрессионный тест `pipeline()` на `--review-only --after` с `gate_review_models` и `LLM_LOOP_GATE_REVIEW_MODELS=""`.

### 3. Апгрейд `TASK_SCOPE`, `REVIEW_PROMPT` и `VALIDATE_PROMPT`
- **Решение**:
  - `TASK_SCOPE`: убрать запрет смотреть вокруг, оставив игнор только посторонних незакоммиченных правок вне diff.
  - `REVIEW_PROMPT`: добавить 5-пунктовый чеклист связности (callers/интерфейсы, контракты/типы, реальные бэкенды стека, ссылки CI/конфигов, дублирование) + жёсткий предохранитель *«давний техдолг вне затронутых стыков — не повод для blocker/major»*. Сохранить заголовок `Сводка изменений (git diff --stat):` (`tests/test_llm_loop.py:1589`) и не добавлять новых `{placeholder}` (иначе сломаются `.format(...)` в `tools/review_ab.py:207` и `tools/ab_matrix.py:917`).
  - `VALIDATE_PROMPT`: перед циклом раундов `prev_tree = RUN["reviewed_tree"]`. В раунде `rnd` **после** `green_checks` (включая правки из `checks-{rnd}-fixK`) снимаем `cur = snapshot_tree()`, строим `delta_patch_text, _, _ = make_diff(prev_tree, cur)` → `out_dir / f"delta-{rnd}.patch"` и `delta_stat = git("diff", "--stat=120", prev_tree, cur).rstrip() or "(правок в этом раунде не было)"`, передаём `{delta}` и `{delta_stat}` перед `{diff}` (`diff(f"diff-{rnd}")`), записываем `"delta_bytes": len(delta_patch_text.encode())` в элемент `verdicts` для `validate-{rnd}`, и в конце раунда обновляем `prev_tree = RUN["reviewed_tree"]`. Удалить недостижимую `else`-ветку в `bin/llm-loop:3266`.

### 4. Матрица отсечек `CLARIFY` / no-op / `REJECTED` / флейк → `OPEN`
- Добавить `"short_circuit": None`, `"raw_diff_bytes": 0`, `"collapsed_files": []` в `fresh_run()` и сохранять их в `result.json` внутри `finish()`.
- **В `pipeline()` сразу после `respond-{rnd}` + `write(respond-{rnd}.md)` + `check_scope()`**:
  Пусть `cur_tree = snapshot_tree()`, `parsed = RUN["responses"][-1]["findings"]`, `nb = set(nonblocking) if rnd == 1 else set()`:
  - `blocking_clarify = [f["id"] for f in parsed if f["status"] == "CLARIFY" and f["id"] not in nb]`
  - `has_blocking_rejected = any(f["status"] == "REJECTED" and f["id"] not in nb for f in parsed)`
  - `has_blocking_fixed = any(f["status"] == "FIXED" and f["id"] not in nb for f in parsed)`
  - `all_blocking_rejected = has_blocking_rejected and not has_blocking_fixed`
  1. `blocking_clarify` непуст → если `cur_tree != prev_tree`, сбросить **все 4 поля** проверок (`checks_rc=None, checks_tree=None, checks_log=None, checks_reused_from=None`); `RUN["open_findings"] = blocking_clarify`, `RUN["short_circuit"] = "clarify"` → `EXIT_OPEN`. (`CLARIFY` только на `NONBLOCKING` в раунде 1 не прерывает цикл.)
  2. `not changed_files(base, cur_tree)` → `EXIT_OPEN` («diff пуст»).
  3. `cur_tree == prev_tree and rc == 0 and not all_blocking_rejected` → `RUN["open_findings"] = [f["id"] for f in parsed if f["id"] not in nb] or [f"нет правок в раунде {rnd}"]`, `RUN["short_circuit"] = "noop"` → `EXIT_OPEN` (`reason`: «в раунде {rnd} дерево не изменилось (нет правок и нет оснований для валидации); валидация не запускалась, нужен разбор»).
  4. `cur_tree == prev_tree and rc == 0 and all_blocking_rejected and RUN["checks_tree"] == cur_tree and REUSE_GREEN_CHECKS` → пропустить `green_checks`, сразу запустить `validate-{rnd}` с пустым `delta-{rnd}.patch`.
- **В `green_checks()`**:
  - Снимать `before_fix = snapshot_tree()` непосредственно **перед** `turn()` (а не опираться на `before` до `checks()`, на случай если падающий `check_cmd` оставил артефакт).
  - После `turn()` + `check_scope()`: `after = snapshot_tree()`, обновить `RUN["impl_tree"] = after` при `tag == "checks-0"`.
  - Если `after == before_fix` ИЛИ `re.search(r"(?i)\bнужно решение\s*:", text)` → `RUN["short_circuit"] = "flake_check"`, `break` (в `pipeline()` `rc != 0` сразу переводит в `EXIT_OPEN` до ревью/валидации, с сохранением `"проверки красные"` в `reason`, не маскируя флейк повторным прогоном).
  - В `CHECK_FIX_PROMPT` (`bin/llm-loop:214`) уточнить: *«Если правки не внесены или ты написал „нужно решение: …“, конвейер сразу остановит запуск в OPEN без повторного прогона проверок.»*

### 5. Чистый `make_diff()` (`diff_collapse`) и `read_coverage` / `context_reads`
- **`make_diff(src_tree, dst_tree)` — чистая функция, возвращает `(patch_text, raw_bytes, collapsed_files)` без мутации `RUN`:**
  - `DEFAULTS`: `diff_collapse = ["Cargo.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock", "go.sum"]`, `diff_collapse_extra = []`, `diff_collapse_min_bytes = 8192`.
  - Валидация в `load_config()`: `diff_collapse_min_bytes` обязан быть целым `int >= 0` (и не `bool`), иначе код 64.
  - Статистика строк берётся через `git diff --numstat --no-renames -z src_tree dst_tree` (корректно для путей с пробелами/кавычками/не-ASCII и переименований; бинарные `-\t-\t<file>` форматируются как `бинарный файл`).
  - `RUN["raw_diff_bytes"]` и `RUN["collapsed_files"]` обновляются **только** в `diff()` (для `diff-0`/`diff-{rnd}`) и в ветке `--after` (`delta-0.patch`), но **никогда** при генерации `delta-{rnd}.patch` валидации.
- **`compute_read_coverage(raw_path, patch_path, transport)` (вызывается в `pipeline()` после возврата `claude()` для `review-1`, без изменения сигнатуры `claude(prompt, out_dir, tag)`):**
  - Целевой патч: `delta-0.patch` на `--review-only --after`, иначе `diff-0.patch`.
  - Пути сырых логов: `<tag>.jsonl` для `opencode`, `<tag>.raw.json` для `claude` и `agy` с приоритетом файла повтора `<tag>-retry.<ext>` (если существует после ретрая из Change 1 `agy-security-and-resilience`) над `<tag>.<ext>` — как для одиночного ревьюера, так и для каждой стороны `dual` (`review-1-a-retry.*` / `review-1-b-retry.*` по транспорту из `RUN["review_sides"]`).
  - `review_claude`: перевести `--output-format json` → `--output-format stream-json --verbose` с fallback на одиночный JSON-объект (обновить маркер в `tests/test_llm_loop.py:5075` на `--no-session-persistence`).
  - Разбор интервалов `Read`/`read`/`read_file` по `patch_path` (дефолтное окно без диапазона: 2000 для `claude`/`opencode`, 800 для `agy`, обрезанное по `patch_lines`) + `git_diff_calls` + `context_reads` (число уникальных файлов с `resolved.is_relative_to(ROOT)` и вне `out_dir`/`patch_path`, что исключает `SKILL.md` и артефакты журнала).
  - Возврат `None` (без warning), если сырой лог отсутствует, это legacy single-JSON без tool-событий, либо `patch_lines == 0`.
  - В `dual`: проверять warning (`ratio < 0.95 and git_diff_calls == 0` при `COVERAGE: full`) **независимо по каждой стороне** (записывая `side["read_coverage"]`); в `verdicts[0]["read_coverage"]` агрегировать худшую сторону среди необъяснённых (`git_diff_calls == 0`, если такие есть, иначе худший `ratio` среди всех сторон) с `context_reads = max(...)` по сторонам.

## Risks / Trade-offs

- **[Risk]** Существующие юнит-тесты в `tests/test_llm_loop.py` (`edit_a` на `L92–93`, а также `L733, 922, 1269, 1688, 1874, 2038, 5216, 5289, 5445, 5492, 5586`) мокают `respond-*` / `checks-0-fix1` без реального изменения файла и попадут под новую отсечку no-op / flake. → **Mitigation**: обновить эти моки в задачах 3.1 и 3.2 (писать новое содержимое на `respond-*`/`fix*`).
- **[Risk]** Перевод `review_claude` на `stream-json --verbose` увеличит размер `<tag>.raw.json` (~50–200 КБ на ревью). → **Mitigation**: артефакты лежат вне репозитория (`~/.local/state/llm-loop/`), сопоставимо с `agy`/`opencode`.
- **[Risk]** Слишком агрессивный батчинг OpenSpec (6+ пунктов) может приводить к >120 КБ diff и потере качества ревью. → **Mitigation**: зафиксировать ориентир в `SKILL.md` (2–4 пункта, ≤ ~40–60 КБ, узкий `--scope`) и уменьшение пакетов при `COVERAGE: partial`.
