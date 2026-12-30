# review-cohesion-and-coverage Specification

## Purpose

Повышает качество и скорость ревью и валидации: проверяет связность изменений с существующим кодом (без раздувания скоупа), передаёт валидатору дельту раунда, сворачивает шумные lock/data-файлы в патче и собирает фактическое покрытие чтения (`read_coverage` и `context_reads`).

## Requirements

### Requirement: Проверка связности diff с существующим кодом в ревью
Промпты `TASK_SCOPE` и `REVIEW_PROMPT` SHALL требовать от ревьюера оценивать не только diff в изоляции, но и его связность с существующим кодом (callers/интерфейсы, контракты/типы, совместимость с реальными бэкендами стека, ссылки в CI/конфигах, дублирование с расхождением), одновременно ограничивая область так, чтобы давний несвязанный техдолг не блокировал `APPROVE`.

#### Scenario: Промпт задачи включает чеклист связности и границу области
- **WHEN** конвейер формирует промпт для `review-1` обычного запуска
- **THEN** текст `TASK_SCOPE` не запрещает читать окружающий код (игнорируются только посторонние незакоммиченные правки вне diff), а `REVIEW_PROMPT` содержит явный чеклист проверки связности с существующим кодом и правило не заводить `blocker`/`major` на несвязанный техдолг; строка `Сводка изменений (git diff --stat):` сохраняется

### Requirement: Передача дельты раунда в валидацию
Перед `validate-{rnd}` конвейер SHALL сохранять `delta-{rnd}.patch` и `delta_stat`, передавая их в `VALIDATE_PROMPT` вместе с полным `diff-{rnd}.patch`, писать `delta_bytes` в `verdicts` и обновлять `prev_tree`. `REVIEW_PROMPT` и `VALIDATE_PROMPT` SHALL указывать читать дельту первой, передавать абсолютные пути внутри фактического `ROOT` (выводя `ROOT` в worktree) и `EndLine >= StartLine`, не дублировать `git status`/`diff --stat`/`log`, и запускать валидацию в новой независимой сессии.

#### Scenario: Валидатор раунда получает дельту правок и полный diff
- **WHEN** в раунде 1 (в `MAIN_ROOT` или управляемом worktree) исполнитель исправил находку, дерево перешло из `T0` в `T1` и проверки зелёные
- **THEN** создаётся `delta-1.patch` (`T0..T1`) рядом с `diff-1.patch` (`base..T1`), `VALIDATE_PROMPT` содержит пути обоих патчей, `delta_stat`, фактический `ROOT` (для worktree), указание читать дельту первой и правило `NONBLOCKING`, валидатор стартует в новой сессии, а `verdicts` содержит `delta_bytes`

#### Scenario: Чистый REJECTED передаёт пустую дельту и полный diff для проверки доводов
- **WHEN** в раунде 1 исполнитель отклонил все блокирующие находки (`REJECTED`) без правок в дереве (`T1 == T0`)
- **THEN** `delta-1.patch` пуст, `delta_stat` равен `"(правок в этом раунде не было)"`, а валидатор проверяет доказательство `REJECTED` по полному `diff-1.patch` и коду

### Requirement: Сворачивание шумных файлов в diff через diff_collapse
Конфигурация SHALL поддерживать `diff_collapse` (по умолчанию lock-файлы), `diff_collapse_extra` (`[]`) и `diff_collapse_min_bytes` (`8192`, строго `int >= 0`, иначе код 64). Чистый генератор патчей SHALL сворачивать файлы под `diff_collapse`, превысившие порог, в заголовок со статистикой (`--numstat --no-renames -z`, включая бинарные) и командой `git diff`, обновляя `raw_diff_bytes`/`collapsed_files` в `result.json` (не перезаписывая их дельтой валидации).

#### Scenario: Крупный lock-файл или снэпшот сворачивается, а мелкий diff остаётся инлайн
- **WHEN** изменение содержит `Cargo.lock` с diff 180 КБ и правку кода 12 КБ при `diff_collapse_min_bytes = 8192` (либо `Cargo.lock` с diff 2 КБ)
- **THEN** в первом случае `Cargo.lock` заменён в патче на заголовок-сводку со статистикой, `collapsed_files` содержит `["Cargo.lock"]`, `diff_bytes` отражает размер патча без шума, а `raw_diff_bytes` — полный размер; во втором случае 2 КБ остаются в патче инлайн

#### Scenario: Некорректный diff_collapse_min_bytes отклоняется с кодом 64
- **WHEN** в конфиге задано `diff_collapse_min_bytes = -1` или нецелое значение
- **THEN** запуск завершается с кодом 64 до начала работы

### Requirement: Телеметрия фактического покрытия чтения read_coverage и context_reads
После `review-1` конвейер SHALL считать `read_coverage` (`patch_lines`, `read_lines`, `ratio`, `git_diff_calls`, `context_reads` в `ROOT`) для `delta-0.patch`/`diff-0.patch` с приоритетом `<tag>-retry.*`, писать в `verdicts`/`review_sides` (`None` без потока) и предупреждать в stderr при `ratio < 0.95` и `git_diff_calls == 0` без `OPEN`. Для обычных текстовых `new file mode 100xxx` чтение новых файлов в `ROOT` SHALL засчитываться в `read_lines` (не в `context_reads`).

#### Scenario: Чтение вновь созданных файлов напрямую из ROOT засчитывается в read_coverage и не попадает в context_reads
- **WHEN** `delta-0.patch` состоит из 4 новых текстовых файлов (`new file mode 100644`, в т.ч. 1-строчного `@@ -0,0 +1 @@` и файла с пробелом в пути), 1 пустого/бинарного файла и 1 нового симлинка (`120000`), а ревьюер (`agy`/`claude`/`opencode`) прочитал первые 100 строк `delta-0.patch` и полностью прочитал все 4 новых текстовых файла в `ROOT` с 1-й строки до EOF, выдав `COVERAGE: full`
- **THEN** `compute_read_coverage()` безопасно пропускает пустой/бинарный файл и симлинк, засчитывает прочитанные строки новых файлов (включая заголовочные строки ханка при чтении с 1-й строки и `\ No newline` при чтении до EOF) в `read_lines`, не добавляет эти новые файлы в `context_reads`, итоговый `ratio` близок к `1.0` и ложное предупреждение в `stderr` не выводится

#### Scenario: Расчёт покрытия чтения патча и контекстных файлов только внутри ROOT
- **WHEN** ревьюер прочитал 900 из 1 000 строк `diff-0.patch` (или `delta-0.patch` на `--after`), глобальный `SKILL.md` вне репозитория и 4 файла внутри `ROOT`, выдав `COVERAGE: full`
- **THEN** в `verdicts[0]["read_coverage"]` записаны `{"patch_lines": 1000, "read_lines": 900, "ratio": 0.9, "git_diff_calls": 0, "context_reads": 4}`, в stderr выведено предупреждение о неполном чтении, а вердикт не переводится принудительно в `OPEN`

#### Scenario: В dual-ревью предупреждение проверяется по каждой стороне независимо
- **WHEN** сторона A прочитала 50% патча с `git_diff_calls = 0`, а сторона B — 0% патча с `git_diff_calls = 2`
- **THEN** сторона B не маскирует недосмотр стороны A: в stderr выводится предупреждение для стороны A, `review_sides` содержит `read_coverage` обеих сторон, а `verdicts[0]["read_coverage"]` отражает худшую необъяснённую сторону

#### Scenario: Обратная совместимость парсера review_claude и отсутствующего сырого потока
- **WHEN** `review_claude` запускается с `--output-format stream-json --verbose`, либо мок возвращает одиночный JSON без tool-событий, либо `claude()` подменён без записи сырого лога
- **THEN** конвейер корректно извлекает текст/стоимость/токены, а при отсутствии потока событий `read_coverage` равен `None` без ложного предупреждения

### Requirement: Согласованность критериев PASS/NONBLOCKING валидации и обобщённый разбор ID находок
`VALIDATE_PROMPT` SHALL выравнивать `VERDICT: PASS` с `REVIEW_PROMPT`: `minor`/`nit` идут в `NONBLOCKING:` (разбираются в `pipeline()` после `- fixed_ids` и в `merge_reviews(mode="validate")` → `leftover_findings`), новые находки продолжают `F<n>`. `parse_responses()` SHALL принимать `[A-Z]{1,3}\d+`; `finding_ids()`/`finding_text()` — `F\d+` и заголовки `[A-Z]{1,3}\d+` (не разрываясь на `- S3`/`- V2`), `shift` строго по `F\d+`, а проверка находок — `finding_ids or parse_ids("OPEN_FINDINGS")`.

#### Scenario: Валидация раунда 1 с оставшимися только minor/nit завершается PASS без эскалации в раунд 2
- **WHEN** в раунде 1 закрыты все `blocker`/`major` находки, проверки зелёные, а валидатор (одиночный или `dual`) фиксирует только `minor`/`nit` замечание в `NONBLOCKING:` (в т.ч. по находке, которую исполнитель объявил `FIXED`) и выдаёт `VERDICT: PASS`
- **THEN** конвейер завершает запуск в `PASS` без раунда 2 и сохраняет замечание из `NONBLOCKING:` валидации в `leftover_findings` (не стирая его вычитанием `fixed_ids`)

#### Scenario: Ответ исполнителя на N1/NF1/R1 разбирается без respond-2-fmt, а - S3 и SHA256 не ломают парсеры
- **WHEN** `validate-1.md` содержит `N1`/`NF1`/`R1` и внутри тела находки есть пункты `- S3 bucket` / `- V2 endpoint` и термины `SHA256`/`UTF8`/`HTTP2`, а исполнитель отвечает `FINDING NF1: FIXED — ...`
- **THEN** `parse_responses()` разбирает `NF1`/`N1`/`R1`, `respond-2-fmt` не запускается, `finding_text()` извлекает находку целиком без обрыва на `- S3`, а `merge_reviews()` не падает с `ValueError`
