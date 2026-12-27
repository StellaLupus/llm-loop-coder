# Spec Delta

## MODIFIED Requirements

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
- **WHEN** `HEAD` целевого рабочего дерева сдвинулся после аварийно прерванного запуска, либо в `state.json` указано `review_only = true`, либо в каталоге есть повреждённый `result.json`
- **THEN** `--continue` отказывает с кодом 64 с понятным сообщением
