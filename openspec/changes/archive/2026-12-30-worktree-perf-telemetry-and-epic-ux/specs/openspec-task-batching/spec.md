# Spec Delta

## ADDED Requirements

### Requirement: Эргономика оркестратора в Antigravity, мультирепозиторных эпиках и Forgejo/GitLab
Скиллы `llm-loop-epic` и `llm-loop` SHALL предписывать `-C`/`show`/`config`, запрет `>`/`2>&1`/`$(...)`/`&&`/`;`, `BypassSandbox` (§1), `WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 2700`/`1800`, `--scope 'dir/**'`, read-only внешние `tasks.md` (`--read-path`, без правки чекбоксов), `--continue` без `--note` при `flake_check`, `ask_question`, перечитывание `SKILL.md` после сжатия, `/compact` перед аудитом и Forgejo/GitLab (§5.2); `docs/task-template.md` SHALL совпадать с `IMPL_PROMPT`.

#### Scenario: Оркестратор на старте, с внешним *-plans и после flake_check не ломает автоодобрение и не падает на write_file
- **WHEN** оркестратор читает `skills/llm-loop-epic/SKILL.md` и `skills/llm-loop/SKILL.md` в мультирепозиторном воркспейсе с внешним `../plant-plans/.../tasks.md` или после остановки `OPEN` с `short_circuit = "flake_check"` (`rounds = 0`)
- **THEN** инструкции предписывают `llm-loop -C <repo> config` (`BypassSandbox: true`), одиночные команды без `cd &&`/`> log 2>&1`/`$(...)`, кавычки `--scope '...'`, `NotificationTimeoutSeconds: 2700`, передачу внешнего `tasks.md` строго через `--read-path` (без включения в `--scope`, без правки чекбоксов исполнителем и без `git show <tree>:<sourcePath>`), вызов `llm-loop run --continue <RUN|name>` без `--note` при `flake_check` и Forgejo/GitLab по фактическому `origin` в §5.2

## MODIFIED Requirements

### Requirement: Ритм гейтов под пакеты и gate_review_models
Скилл `llm-loop-epic` (§4 и §5) и `llm-loop` SHALL привязывать промежуточные гейты (`--review-only --after`) к **3–4 пакетам** либо к **~200 КБ** diff **при ≥ 2 закоммиченных пакетах с прошлого гейта**, документировать `gate_review_models` и `LLM_LOOP_GATE_REVIEW_MODELS=""`. Стоп на 2-м `OPEN` гейта SHALL требоваться при повторе находки или ≥ 2 проваленных циклах правок (допуская 2-й цикл, если прошлые находки закрыты и осталась одна узкая новая `major`-находка).

#### Scenario: Крупный одиночный пакет не вызывает дублирующий промежуточный dual-гейт
- **WHEN** в эпике закоммичен 1 пакет размером 180 КБ (после которого ещё остаются пакеты)
- **THEN** промежуточный `--review-only --after` не запускается сразу после этого единственного пакета; гейт выполняется после накопления ≥ 2 пакетов (либо как финальный гейт ветки)

#### Scenario: Второй OPEN гейта после закрытия прежних находок допускает ещё один узкий цикл правок
- **WHEN** после 1-го `OPEN` гейта все прежние `major`-находки закрыты, а на повторном гейте осталась 1 новая узкая `major`-находка (против случая, когда повторилась прежняя находка или провалились ≥ 2 цикла правок)
- **THEN** в первом случае инструкции (§4 и §5 согласованно) разрешают выполнить ещё один целевой цикл правок без прерывания эпика, а во втором требуют остановиться и эскалировать человеку

#### Scenario: Типовой OpenSpec change из 3 пакетов проходит одним финальным гейтом
- **WHEN** эпик выполнен 3 коммитами-пакетами суммарно ~150 КБ
- **THEN** промежуточные гейты не запускаются, а в финале выполняется один `--review-only --base <старт>` с эскалацией `gate_review_models`
