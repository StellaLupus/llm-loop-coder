# Spec Delta

## ADDED Requirements

### Requirement: Согласованность критериев PASS/NONBLOCKING валидации и обобщённый разбор ID находок
`VALIDATE_PROMPT` SHALL выравнивать `VERDICT: PASS` с `REVIEW_PROMPT`: `minor`/`nit` идут в `NONBLOCKING:` (разбираются в `pipeline()` после `- fixed_ids` и в `merge_reviews(mode="validate")` → `leftover_findings`), новые находки продолжают `F<n>`. `parse_responses()` SHALL принимать `[A-Z]{1,3}\d+`; `finding_ids()`/`finding_text()` — `F\d+` и заголовки `[A-Z]{1,3}\d+` (не разрываясь на `- S3`/`- V2`), `shift` строго по `F\d+`, а проверка находок — `finding_ids or parse_ids("OPEN_FINDINGS")`.

#### Scenario: Валидация раунда 1 с оставшимися только minor/nit завершается PASS без эскалации в раунд 2
- **WHEN** в раунде 1 закрыты все `blocker`/`major` находки, проверки зелёные, а валидатор (одиночный или `dual`) фиксирует только `minor`/`nit` замечание в `NONBLOCKING:` (в т.ч. по находке, которую исполнитель объявил `FIXED`) и выдаёт `VERDICT: PASS`
- **THEN** конвейер завершает запуск в `PASS` без раунда 2 и сохраняет замечание из `NONBLOCKING:` валидации в `leftover_findings` (не стирая его вычитанием `fixed_ids`)

#### Scenario: Ответ исполнителя на N1/NF1/R1 разбирается без respond-2-fmt, а - S3 и SHA256 не ломают парсеры
- **WHEN** `validate-1.md` содержит `N1`/`NF1`/`R1` и внутри тела находки есть пункты `- S3 bucket` / `- V2 endpoint` и термины `SHA256`/`UTF8`/`HTTP2`, а исполнитель отвечает `FINDING NF1: FIXED — ...`
- **THEN** `parse_responses()` разбирает `NF1`/`N1`/`R1`, `respond-2-fmt` не запускается, `finding_text()` извлекает находку целиком без обрыва на `- S3`, а `merge_reviews()` не падает с `ValueError`

## MODIFIED Requirements

### Requirement: Передача дельты раунда в валидацию
Перед `validate-{rnd}` конвейер SHALL сохранять `delta-{rnd}.patch` и `delta_stat`, передавая их в `VALIDATE_PROMPT` вместе с полным `diff-{rnd}.patch`, писать `delta_bytes` в `verdicts` и обновлять `prev_tree`. `REVIEW_PROMPT` и `VALIDATE_PROMPT` SHALL указывать читать дельту первой, передавать абсолютные пути внутри фактического `ROOT` (выводя `ROOT` в worktree) и `EndLine >= StartLine`, не дублировать `git status`/`diff --stat`/`log`, и запускать валидацию в новой независимой сессии.

#### Scenario: Валидатор раунда получает дельту правок и полный diff
- **WHEN** в раунде 1 (в `MAIN_ROOT` или управляемом worktree) исполнитель исправил находку, дерево перешло из `T0` в `T1` и проверки зелёные
- **THEN** создаётся `delta-1.patch` (`T0..T1`) рядом с `diff-1.patch` (`base..T1`), `VALIDATE_PROMPT` содержит пути обоих патчей, `delta_stat`, фактический `ROOT` (для worktree), указание читать дельту первой и правило `NONBLOCKING`, валидатор стартует в новой сессии, а `verdicts` содержит `delta_bytes`

#### Scenario: Чистый REJECTED передаёт пустую дельту и полный diff для проверки доводов
- **WHEN** в раунде 1 исполнитель отклонил все блокирующие находки (`REJECTED`) без правок в дереве (`T1 == T0`)
- **THEN** `delta-1.patch` пуст, `delta_stat` равен `"(правок в этом раунде не было)"`, а валидатор проверяет доказательство `REJECTED` по полному `diff-1.patch` и коду
