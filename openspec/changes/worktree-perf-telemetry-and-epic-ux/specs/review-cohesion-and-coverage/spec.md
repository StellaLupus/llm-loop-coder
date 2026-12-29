# Spec Delta

## MODIFIED Requirements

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
