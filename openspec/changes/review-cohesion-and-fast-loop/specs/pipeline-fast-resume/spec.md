# Spec Delta

## ADDED Requirements

### Requirement: Короткое замыкание раунда при CLARIFY и no-op
После `respond-{rnd}` конвейер SHALL останавливаться в `OPEN` до проверок/валидации при: (1) блокирующем `CLARIFY` (не `NONBLOCKING` раунда 1; при правках сбросить все 4 поля `checks_*`), (2) пустом diff от `base`, или (3) `cur_tree == prev_tree`, `rc == 0` без всех блокирующих `REJECTED` (`short_circuit = "noop"`). Когда все блокирующие `REJECTED` на зелёном `cur_tree == prev_tree` при `reuse_green_checks`, `green_checks` SHALL пропускаться.

#### Scenario: Блокирующий CLARIFY останавливает запуск сразу после respond-1 со сбросом checks_* при правках
- **WHEN** в раунде 1 исполнитель ответил `FINDING F1: CLARIFY` на блокирующую находку (при этом частично изменив файл до вопроса)
- **THEN** `checks-1`, `validate-1` и раунд 2 не запускаются, в `result.json` записаны `status = "OPEN"`, `short_circuit = "clarify"`, `open_findings = ["F1"]`, а `checks_rc`, `checks_tree`, `checks_log` и `checks_reused_from` сброшены в `null`

#### Scenario: CLARIFY только на NONBLOCKING-находке раунда 1 не прерывает раунд
- **WHEN** в раунде 1 исполнитель исправил блокирующую `F1: FIXED` (изменив дерево) и ответил `F2: CLARIFY` на находку из `NONBLOCKING: F2`
- **THEN** конвейер не прерывает раунд по `clarify` и штатно переходит к `green_checks` и `validate-1`

#### Scenario: Истинный no-op и смешанный фантомный FIXED без правок дают OPEN noop
- **WHEN** в раунде 1 дерево не изменилось (`cur_tree == prev_tree`), проверки зелёные, а исполнитель заявил блокирующий `FIXED` (даже рядом с `REJECTED`) либо дал ответ без `REJECTED`
- **THEN** `checks-1`, `validate-1` и раунд 2 не запускаются, в `result.json` записаны `status = "OPEN"`, `short_circuit = "noop"` и непустой `open_findings`

#### Scenario: Все блокирующие находки REJECTED без правок переиспользуют зелёные проверки и доходят до валидатора
- **WHEN** в раунде 1 все блокирующие находки отклонены (`REJECTED`) без изменения дерева при `reuse_green_checks = true` и зелёном `checks_tree == cur_tree`
- **THEN** `green_checks` пропускается, а `validate-1` запускается с пустым `delta-1.patch` для проверки доводов

### Requirement: Немедленный OPEN при флейке или «нужно решение» в green_checks
В `green_checks()` конвейер SHALL снимать `before_fix` непосредственно перед `turn()`; если после `fixK` дерево не изменилось (`after == before_fix`) либо в ответе содержится `нужно решение:`, цикл SHALL немедленно прерываться без повторного `check_cmd` и без следующих `fix`, завершая запуск в `OPEN` (`short_circuit = "flake_check"`, с подстрокой `"проверки красные"` в `reason`).

#### Scenario: Нестабильный или несвязанный тест не маскируется повторным прогоном
- **WHEN** проверки упали на несвязанном wall-clock флейке, исполнитель в `checks-0-fix1` (или `checks-1-fix1`) не менял файлы и написал `нужно решение: нестабильный тест ...`
- **THEN** конвейер не запускает повторный `check_cmd` и `fix2`, а сразу завершает запуск с `status = "OPEN"`, `short_circuit = "flake_check"`, `checks_rc != 0` и `checks_tree = null` в `result.json`
