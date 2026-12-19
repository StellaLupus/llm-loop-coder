# Spec Delta

## MODIFIED Requirements

### Requirement: Быстрое продолжение после INFRA без повторного хода исполнителя
Конвейер SHALL сохранять `impl_tree` после `impl` и `checks-0-fix*`. При `--continue` без `--note`, `rounds = 0`, наличии `session` и `impl.md` и отсутствии `*.session.json` исполнителя конвейер SHALL пропускать `impl` (перенося `prev-*`), если `status = INFRA` на `impl_tree`/`checks_tree` либо `status = SAFETY` строго на `review-1` (`safety_role = "reviewer"`, `safety_step = "review-1"`, `checks_rc = 0`, `impl_tree == checks_tree`).

#### Scenario: Продолжение после сбоя на проверках или после завершённого checks-0-fix
- **WHEN** прежний запуск с непустой `session` штатно завершил `impl` (и, возможно, один или несколько ходов `checks-0-fix*`, обновивших `impl_tree`), затем упал в `INFRA` на таймауте проверок и продолжен через `--continue` без `--note` на том же дереве
- **THEN** ход `impl` не вызывается заново, `impl.md` и прошлые отчёты исправлений (с префиксом `prev-`) переносятся в каталог нового запуска и начальный отчёт для ревьюера, а конвейер сразу запускает проверки (и при красных проверках чинит их в сохранённой сессии исполнителя)

#### Scenario: Продолжение после сбоя на ревью и цепочка быстрых продолжений
- **WHEN** прежний запуск штатно завершил реализацию (включая возможные `checks-0-fix*` или уже перенесённые `prev-*checks-0-fix*.md`) и зелёные проверки, упал в `INFRA` на шаге ревью и продолжен через `--continue` без `--note` на том же дереве при `reuse_green_checks = true`
- **THEN** конвейер пропускает и ход `impl`, и повторный прогон проверок, переносит `impl.md` и все накопленные отчёты исправлений без потерь в хронологическом порядке и сразу переходит к шагу ревью, сохраняя сессию исполнителя для раундов ответа

#### Scenario: Продолжение после верифицированного review-1 SAFETY на том же дереве
- **WHEN** прежний запуск завершил `impl`, `check_scope` и зелёные `checks-0` (`checks_rc = 0`, `impl_tree == checks_tree`), получил `SAFETY` на шаге `review-1` (`safety_role = "reviewer"`, `safety_step = "review-1"`) и продолжен через `--continue` без `--note` на том же дереве
- **THEN** конвейер пропускает `impl`, переносит `session` и `impl.md` (с `prev-*checks-0-fix*.md`), повторно проверяет `check_scope`, переиспользует зелёные проверки при `reuse_green_checks = true` и сразу запускает свежий `review-1` с новой проверкой охраны

#### Scenario: Обратная совместимость со старым result.json без impl_tree
- **WHEN** `--continue` без `--note` вызван для `INFRA`-запуска старой версии без поля `impl_tree` (с непустой `session`, `impl.md`, `rounds = 0` и без прерванных сессий исполнителя)
- **THEN** при совпадении текущего дерева с `checks_tree` ход `impl` пропускается, а при отсутствии и `impl_tree`, и `checks_tree` конвейер запускает ход `impl` в штатном порядке

#### Scenario: Обязательный ход исполнителя при --note, прерванной сессии, пустой session, другом статусе или изменённом дереве
- **WHEN** `--continue` вызван с `--note`, либо прежний запуск имеет статус `OPEN` или `rounds > 0`, либо получил `SAFETY` вне `review-1` (`impl`, `checks-0-fix*`, `check_scope`, `respond-*`, `validate-*` или старый `result.json` без `safety_role`), либо отсутствует непустая `session`/`impl.md`, либо есть `*.session.json` исполнителя, либо дерево изменилось
- **THEN** конвейер запускает ход исполнителя в штатном порядке

## ADDED Requirements

### Requirement: Чекпоинт состояния запуска state.json для продолжения после SIGKILL
Конвейер SHALL атомарно записывать и обновлять `state.json` в `out_dir` (`run_dir`, `head`, `base_tree`, `args`, `review_only`, `rounds`, `session`, `impl_transport`, `impl_models`, `impl_tree`, `impl_agy_usage`) и удалять его в `finish()`. При отсутствии `result.json` (`FileNotFoundError`) команда `--continue` SHALL читать `state.json` с прежними проверками `HEAD`, `base_tree` и запретом на `--review-only`.

#### Scenario: Продолжение запуска, убитого SIGKILL во время impl после получения conversation_id
- **WHEN** запуск получил `conversation_id` в `agy`, записал его в `state.json` и был убит `SIGKILL` до создания `result.json` (правки остались в рабочем дереве, `HEAD` не сдвинулся)
- **THEN** `llm-loop run --continue <каталог>` принимает этот каталог, восстанавливает исходные `task.md`, `base_tree`, `--scope`, `--unlock`, `session` и `impl_agy_usage` из `state.json` и продолжает задачу в той же беседе `agy` без задвоения токенов и без ручного `--allow-dirty`

#### Scenario: Продолжение запуска, убитого SIGKILL в раунде 1, не пропускает ход исполнителя
- **WHEN** запуск дошёл до раунда 1 (`rounds = 1` записан в `state.json`) и был убит `SIGKILL` до изменения дерева
- **THEN** `llm-loop run --continue <каталог>` видит `rounds = 1` в `state.json`, не пропускает ход исполнителя по `can_skip_impl_on_continue()` и продолжает задачу с учётом прежних отчётов

#### Scenario: Продолжение аварийно убитого запуска до получения session
- **WHEN** запуск был убит `SIGKILL` после записи `base_tree`/`head`/`args` в `state.json`, но до получения `session`
- **THEN** `llm-loop run --continue <каталог>` стартует новую сессию исполнителя с исходными `task.md`, `base_tree`, `--scope`, `--unlock` и `CONTINUE_HEAD`

#### Scenario: Запрет --continue по state.json при сдвинувшемся HEAD, битом result.json или --review-only
- **WHEN** `HEAD` сдвинулся после аварийно прерванного запуска, либо в `state.json` указано `review_only = true`, либо в каталоге есть повреждённый `result.json`
- **THEN** `--continue` отказывает с кодом 64 с понятным сообщением
