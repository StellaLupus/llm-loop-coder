# Spec Delta

## MODIFIED Requirements

### Requirement: Быстрое продолжение после INFRA без повторного хода исполнителя
Конвейер SHALL сохранять `impl_tree` после `impl` и `checks-0-fix*`. При `--continue` без `--note`, `rounds == 0`, наличии `session`/`impl.md` и без `*.session.json` исполнителя конвейер SHALL пропускать `impl` (перенося `prev-*`) на том же дереве, если: (а) `INFRA` на `impl_tree`/`checks_tree`, (б) `SAFETY` строго на `review-1` (`safety_role == "reviewer"`, `checks_rc == 0`, `impl_tree == checks_tree`), либо (в) `OPEN` с `short_circuit == "flake_check"` на `impl_tree`.

#### Scenario: Продолжение после сбоя на проверках или после завершённого checks-0-fix
- **WHEN** прежний запуск с непустой `session` штатно завершил `impl` (и, возможно, один или несколько ходов `checks-0-fix*`, обновивших `impl_tree`), затем упал в `INFRA` на таймауте проверок и продолжен через `--continue` без `--note` на том же дереве
- **THEN** ход `impl` не вызывается заново, `impl.md` и прошлые отчёты исправлений (с префиксом `prev-`) переносятся в каталог нового запуска и начальный отчёт для ревьюера, а конвейер сразу запускает проверки (и при красных проверках чинит их в сохранённой сессии исполнителя)

#### Scenario: Продолжение после сбоя на ревью и цепочка быстрых продолжений
- **WHEN** прежний запуск штатно завершил реализацию (включая возможные `checks-0-fix*` или уже перенесённые `prev-*checks-0-fix*.md`) и зелёные проверки, упал в `INFRA` на шаге ревью и продолжен через `--continue` без `--note` на том же дереве при `reuse_green_checks = true`
- **THEN** конвейер пропускает и ход `impl`, и повторный прогон проверок, переносит `impl.md` и все накопленные отчёты исправлений без потерь в хронологическом порядке и сразу переходит к шагу ревью, сохраняя сессию исполнителя для раундов ответа

#### Scenario: Продолжение после верифицированного review-1 SAFETY на том же дереве
- **WHEN** прежний запуск завершил `impl`, `check_scope` и зелёные `checks-0` (`checks_rc = 0`, `impl_tree == checks_tree`), получил `SAFETY` на шаге `review-1` (`safety_role = "reviewer"`, `safety_step = "review-1"`) и продолжен через `--continue` без `--note` на том же дереве
- **THEN** конвейер пропускает `impl`, переносит `session` и `impl.md` (с `prev-*checks-0-fix*.md`), повторно проверяет `check_scope`, переиспользует зелёные проверки при `reuse_green_checks = true` и сразу запускает свежий `review-1` с новой проверкой охраны

#### Scenario: Продолжение после flake_check в checks-0 пропускает повторный impl
- **WHEN** прежний запуск остановился в `OPEN` (`short_circuit = "flake_check"`, `rounds = 0`, `checks_rc != 0`), дерево не менялось (`cur_tree == impl_tree`), и оркестратор вызывает `--continue` без `--note`
- **THEN** ход `impl` пропускается, `impl.md` и `prev-checks-0-fix*.md` переносятся, и конвейер сразу перезапускает `checks-0` (строгий fail-closed в `green_checks()` сохраняется)

#### Scenario: Обратная совместимость со старым result.json без impl_tree
- **WHEN** `--continue` без `--note` вызван для `INFRA`-запуска старой версии без поля `impl_tree` (с непустой `session`, `impl.md`, `rounds = 0` и без прерванных сессий исполнителя)
- **THEN** при совпадении текущего дерева с `checks_tree` ход `impl` пропускается, а при отсутствии и `impl_tree`, и `checks_tree` конвейер запускает ход `impl` в штатном порядке

#### Scenario: Обязательный ход исполнителя при --note, прерванной сессии, пустой session, другом статусе или изменённом дереве
- **WHEN** `--continue` вызван с `--note`, либо прежний запуск имеет статус `OPEN` без `short_circuit == "flake_check"` или `rounds > 0`, либо получил `SAFETY` вне `review-1` (`impl`, `checks-0-fix*`, `check_scope`, `respond-*`, `validate-*` или старый `result.json` без `safety_role`), либо отсутствует непустая `session`/`impl.md`, либо есть `*.session.json` исполнителя, либо дерево изменилось
- **THEN** конвейер запускает ход исполнителя в штатном порядке
