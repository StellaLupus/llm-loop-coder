# Spec Delta

## Purpose

Обеспечивает запуск сессии верхнеуровневого оркестратора конвейера из любого из трёх клиентов (`claude`, `opencode`, `agy`) — как напрямую через установленные skills, так и командой `llm-loop epic`, сохраняя изоляцию окружения дочерних процессов и защиту настроек всех клиентов.

## ADDED Requirements

### Requirement: Выбор клиента в команде запуска эпика
Команда `llm-loop epic` SHALL поддерживать выбор клиента оркестратора через ключ конфигурации `epic_transport` (`"claude"`, `"opencode"`, `"agy"`, по умолчанию `"claude"`) и флаг CLI `--transport`, перекрывающий конфигурацию. Команда SHALL открывать интерактивную сессию выбранного клиента в корне репозитория с доступом к внешнему каталогу журнала запусков, заданной `epic_model`, начальным вызовом `/llm-loop-epic` и передачей аргументов после `--` клиенту.

#### Scenario: Запуск эпика в Antigravity CLI
- **WHEN** `epic_transport = "agy"` (или передан `--transport agy`) и вызван `llm-loop epic "пункты 1.1–1.3"`
- **THEN** в корне репозитория запускается интерактивный `agy` с доступом к внешнему каталогу журнала запусков (`allowNonWorkspaceAccess`) без сдвига workspace через `--add-dir` и начальным интерактивным промптом `/llm-loop-epic пункты 1.1–1.3`

#### Scenario: Запуск эпика в OpenCode TUI
- **WHEN** `epic_transport = "opencode"` и задан `epic_model = "alibaba-token-plan/qwen4-max"`
- **THEN** в корне репозитория запускается интерактивный `opencode` с моделью из `epic_model`, включённым автосжатием, разрешением доступа к каталогу журнала запусков и начальным промптом `/llm-loop-epic`

#### Scenario: Продолжение прерванной сессии эпика
- **WHEN** `llm-loop epic` вызван без нового текста задания с флагом продолжения после `--` (`-c`, `--continue`, `-r`, `--resume`, `--resume=<id>`, `-s`, `--session`, `--session=<id>`, `--conversation` или `--conversation=<id>`)
- **THEN** выбранному клиенту передаются флаги продолжения без повторной отправки начального сообщения `/llm-loop-epic`

#### Scenario: Неизвестный транспорт оркестратора
- **WHEN** `epic_transport` или `--transport` имеет значение вне `("claude", "opencode", "agy")`
- **THEN** команда завершается с кодом 64 и понятным сообщением об ошибке

### Requirement: Ограничение профиля Token Plan клиентом Claude
Ключ `epic_endpoint = "token-plan"` SHALL применяться только при `epic_transport = "claude"`. Сочетание `epic_endpoint = "token-plan"` с `epic_transport = "opencode"` или `"agy"` SHALL завершаться ошибкой конфигурации с кодом 64.

#### Scenario: Token Plan при транспорте opencode или agy
- **WHEN** в конфигурации заданы `epic_endpoint = "token-plan"` и `epic_transport = "opencode"` (или передан `--transport agy`)
- **THEN** запуск `llm-loop` отказывает с кодом 64 и пояснением, что для `opencode`/`agy` модель задаётся напрямую через `epic_model`

### Requirement: Установка skills для всех клиентов
Установщик конвейера (`install.sh`) SHALL размещать симлинки skills `llm-loop` и `llm-loop-epic` в глобальных каталогах всех трёх клиентов (`~/.claude/skills`, `~/.config/opencode/skills`, `~/.gemini/config/skills`), а с флагом `--uninstall` удалять их из всех трёх каталогов. Если в `PATH` найден хотя бы один из `claude`, `opencode`, `agy`, установка SHALL проходить без предупреждений об отсутствующих клиентах; если не найден ни один — завершаться ошибкой с ненулевым кодом.

#### Scenario: Установка при наличии хотя бы одного клиента и удаление симлинков
- **WHEN** в `PATH` присутствует хотя бы один из `claude`, `opencode`, `agy`, выполняется `./install.sh`, а затем `./install.sh --uninstall`
- **THEN** установка завершается с кодом 0 без предупреждений об остальных клиентах, симлинки обоих skills появляются во всех трёх каталогах, а после `--uninstall` удалены из всех трёх

#### Scenario: Ошибка установки при отсутствии всех трёх клиентов
- **WHEN** в `PATH` отсутствуют и `claude`, и `opencode`, и `agy`, и выполняется `./install.sh`
- **THEN** команда завершается с ненулевым кодом и сообщением об ошибке в `stderr`, симлинки не создаются

### Requirement: Очистка окружения дочерних процессов от сессии оркестратора
При запуске исполнителя, ревьюера, валидатора и проверок проекта конвейер SHALL удалять из окружения дочерних процессов все переменные с префиксами `ANTIGRAVITY_*` и `CLAUDE_CODE_*` (без исключений), а также `CLAUDECODE`, метку автосжатия эпика, наследуемые `OPENCODE_CONFIG_CONTENT` / `OPENCODE_CONFIG` и профиль `token-plan`.

#### Scenario: Запуск конвейера из сессии Antigravity
- **WHEN** `llm-loop run` вызван внутри сессии Antigravity, где в окружении заданы `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CSRF_TOKEN` и `ANTIGRAVITY_CONVERSATION_ID`
- **THEN** ни исполнитель, ни проверки, ни дочерний ревьюер не получают переменных `ANTIGRAVITY_*` в своём окружении

#### Scenario: Запуск конвейера из сессии OpenCode или Claude Code
- **WHEN** `llm-loop run` вызван из сессии с `OPENCODE_CONFIG_CONTENT` оркестратора, `CLAUDECODE=1` и произвольными переменными `CLAUDE_CODE_*` (включая `CLAUDE_CODE_OAUTH_TOKEN` и любые новые `CLAUDE_CODE_CUSTOM`)
- **THEN** дочерние процессы не наследуют ни одной переменной `CLAUDE_CODE_*`, `CLAUDECODE` и родительского `OPENCODE_CONFIG_CONTENT`, а исполнитель получает только собственный конфиг конвейера

### Requirement: Защита настроек и skills всех клиентов во время хода
Конвейер SHALL включать в сверку хешей защищённых путей вокруг ходов исполнителя и ревьюера проектный каталог `.agents`, статические файлы глобальных настроек клиентов и каталог `review_skill` во всех глобальных расположениях (`~/.claude/skills`, `~/.config/opencode/skills`, `~/.gemini/config/skills`, `~/.agents/skills`), не хешируя при этом рабочие журналы и сессии клиентов (`~/.gemini/antigravity-cli/brain`, `log`, `crashes`).

#### Scenario: Попытка правки .agents или skill ревьюера в каталоге Antigravity
- **WHEN** во время хода изменён файл в `.agents/` проекта или в `~/.gemini/config/skills/<review_skill>/`
- **THEN** запуск останавливается со статусом `SAFETY` (код 3)

#### Scenario: Запись самого оркестратора Antigravity в свой brain и логи
- **WHEN** оркестратор Antigravity во время `llm-loop run` пишет в `~/.gemini/antigravity-cli/brain/` или `log/`
- **THEN** это не вызывает ложного срабатывания `SAFETY`

### Requirement: Совместимость инструкций оркестратора со всеми клиентами
Инструкции в `skills/llm-loop/SKILL.md` и `skills/llm-loop-epic/SKILL.md` SHALL описывать работу без жёсткой привязки к инструментам одного клиента (учитывая запуск `llm-loop`, `git commit/push` и `gh pr` вне терминальной песочницы в `agy`) и SHALL NOT требовать добавления подписи клиента (`Generated with ...`) в описание PR.

#### Scenario: Оформление тела PR оркестратором
- **WHEN** оркестратор формирует описание PR по правилам `llm-loop-epic` в любом из трёх клиентов
- **THEN** описание содержит сведения об изменениях кода, решениях и ограничениях и не содержит рекламной подписи клиента
