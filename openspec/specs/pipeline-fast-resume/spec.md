# pipeline-fast-resume Specification

## Purpose

Сокращает потери времени и квот конвейера при перезапусках и красных проверках: переиспользует уже подтверждённые зелёные проверки неизменившегося дерева, пропускает завершённый ход реализации при продолжении после инфраструктурного сбоя и исключает вызов валидатора на красном дереве.

## Requirements

### Requirement: Переиспользование зелёных проверок по хешу дерева в любом запуске
При `reuse_green_checks = true` конвейер SHALL переиспользовать зелёные проверки (`checks_rc = 0`, те же `check_cmd` и `checks_tree`, валидный `run_dir` и лог без симлинков и path traversal, исключая активный `out_dir` и каталоги со `state.json`) на `checks-0`: в `MAIN_ROOT` — из `RUNS/*/result.json` и `RUNS/committed-check.json`; в linked worktree — из них же и своего `RUNS/wt/<wt-slug>/*/result.json`. Перед `check_cmd` все 4 поля `checks_*` SHALL сбрасываться в `null`.

#### Scenario: Повторный запуск на уже проверенном дереве вне гейта
- **WHEN** `reuse_green_checks = true` и запуск (`--skip-impl`, `--continue` либо финальный `--review-only` гейт в `MAIN_ROOT` после кросс-worktree `llm-loop commit <RUN>`, записавшего `RUNS/committed-check.{json,log}` с сохранением первоисточника `checks_reused_from`) доходит до шага `checks-0` с тем же снимком дерева и той же `check_cmd`, что уже прошли с кодом 0
- **THEN** `check_cmd` не запускается заново, `checks_rc` равен 0, а `checks_reused_from` указывает на первоисточник проверок без дублирования шапки переиспользования

#### Scenario: Защита green_run_for от симлинков, path traversal и непроверенных чужих worktree
- **WHEN** в `RUNS/wt/other/` лежит незакоммиченный `result.json` с совпадающим `checks_tree`, либо запись относится к текущему активному `out_dir` или незавершённому каталогу со `state.json`, либо `committed-check.json`/`checks_log` является симлинком или содержит путь `../../secret`, либо `run_dir` не совпадает с каталогом метаданных
- **THEN** `green_run_for()` игнорирует такие записи и конвейер выполняет `check_cmd` в штатном порядке

#### Scenario: Сброс источника переиспользования при реальных проверках в раунде
- **WHEN** запуск B переиспользовал `checks-0` из запуска A, затем в раунде ответа изменил дерево и выполнил реальные зелёные проверки `checks-1`
- **THEN** в `result.json` запуска B поле `checks_reused_from` равно `null`, а следующий запуск C на итоговом дереве B указывает `checks_reused_from = B` и добавляет заголовок переиспользования к логу `checks-1.log`

#### Scenario: Таймаут или прерывание реальных проверок после переиспользования
- **WHEN** запуск B переиспользовал `checks-0` на дереве `T0` из запуска A, а затем в раунде ответа запустил реальный прогон `checks-1`, прерванный по таймауту или сигналу со статусом `INFRA`
- **THEN** в `result.json` запуска B поля `checks_rc`, `checks_tree`, `checks_log` и `checks_reused_from` равны `null`, и последующий запуск C на дереве `T0` переиспользует первоисточник A без дублирования заголовка в `checks-0.log`

#### Scenario: Отключённое переиспользование или изменившееся дерево
- **WHEN** `reuse_green_checks = false` либо снимок дерева или `check_cmd` отличается от всех прошлых зелёных запусков
- **THEN** конвейер выполняет `check_cmd` в штатном порядке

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

### Requirement: Чекпоинт состояния запуска state.json для продолжения после SIGKILL
Конвейер SHALL атомарно обновлять `state.json` в `out_dir` (`run_dir`, `head`, `base_tree`, `args`, `review_only`, `rounds`, `session`, `impl_transport`, `impl_models`, `impl_tree`, `impl_agy_usage`, `worktree`, `worktree_name`) и удалять его в `finish()`. `run --continue <RUN|name>` (по `result.json`/`state.json`) SHALL проверять `worktree` (`MAIN_ROOT` при `null`, иначе валидный linked worktree без симлинков) и входить в него до `HEAD`, `CHECK_CMD`, MCP и замков.

#### Scenario: Продолжение запуска из MAIN_ROOT в его worktree после коммита соседнего слота или SIGKILL
- **WHEN** слот `pkt-1` уже закоммичен в `MAIN_ROOT` (сдвинув `HEAD` в `MAIN_ROOT`), а слот `pkt-2` остановился в `OPEN`/`INFRA` или был убит `SIGKILL` после записи `state.json` в своём worktree, и из `MAIN_ROOT` вызван `llm-loop run --continue pkt-2` (либо `<RUN_2>`)
- **THEN** конвейер разрешает `pkt-2` в последний запуск `RUNS/wt/pkt-2/`, переключается в worktree `pkt-2` до сверки `HEAD` и `CHECK_CMD`, проверяет неизменность `HEAD` самого `pkt-2` и продолжает задачу в `pkt-2` без влияния активного параллельного слота `pkt-3`; при удалённом/симлинковом/вложенном в `RUNS` или защищённый путь `MAIN_ROOT`/чужом каталоге `worktree` либо передаче `--worktree` вместе с `--continue` возвращается код 64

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

### Requirement: Остановка раунда без валидации при красных проверках
Если в раунде ответа на ревью после исчерпания ходов исправления (`check_fix_turns`) проверки проекта остались красными (`checks_rc != 0`), конвейер SHALL NOT вызывать валидатор и SHALL завершать запуск со статусом `OPEN` (код 1) и указанием на красные проверки раунда в `reason` и `open_findings`.

#### Scenario: Проверки остались красными после ответа в раунде
- **WHEN** в раунде 1 исполнитель ответил на ревью, но `checks-1` и все отведённые `check_fix_turns` завершились с ненулевым кодом возврата
- **THEN** шаг `validate-1` не запускается, а запуск останавливается со статусом `OPEN` (код 1) и причиной о красных проверках раунда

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
