# multi-host-orchestrator Specification

## Purpose

Обеспечивает запуск сессии оркестратора `llm-loop epic` и установку skills для всех трёх клиентов (`claude`, `opencode`, `agy`), проброс внешних каталогов из `extra_read_paths`, очистку окружения дочерних процессов `child_env()` и защиту настроек/skills клиентов.

## Requirements

### Requirement: Выбор клиента в команде запуска эпика
Команда `llm-loop epic` SHALL выбирать клиента через `epic_transport` (`"claude"`, `"opencode"`, `"agy"`, по умолчанию `"claude"`) и флаг `--transport` (иное — код 64). Команда SHALL открывать интерактивную сессию в `ROOT` с доступом к `RUNS`, `epic_model`, промптом `/llm-loop-epic` и передачей аргументов после `--`, пропуская начальный промпт без нового задания при флагах продолжения (`-c`/`--continue`/`-r`/`--resume`/`-s`/`--session`/`--conversation`).

#### Scenario: Запуск эпика в claude, opencode и agy и продолжение прерванной сессии
- **WHEN** `llm-loop epic` вызван с `--transport claude|opencode|agy` и заданием (либо без задания с флагом продолжения после `--`, включая `--resume=id`, `--session=id`, `--conversation=id`)
- **THEN** в `ROOT` стартует выбранный клиент с доступом к `RUNS` (`--add-dir=<RUNS>` в `claude`, `external_directory` в `opencode --standalone`, `allowNonWorkspaceAccess: true` в `agy`) и начальным промптом `/llm-loop-epic ...`, а при продолжении без задания начальный промпт не отправляется

### Requirement: Ограничение профиля Token Plan клиентом Claude
Ключ `epic_endpoint = "token-plan"` SHALL применяться только при `epic_transport = "claude"`. Сочетание `epic_endpoint = "token-plan"` с `epic_transport = "opencode"` или `"agy"` (в конфиге либо через `--transport`) SHALL завершаться ошибкой конфигурации с кодом 64.

#### Scenario: Token Plan с opencode или agy отклоняется с кодом 64
- **WHEN** задан `epic_endpoint = "token-plan"` и выбран транспорт `opencode` или `agy`
- **THEN** `llm-loop epic` завершается с кодом 64 и пояснением, что для `opencode`/`agy` модель задаётся через `epic_model`/`--model`

### Requirement: Проброс extra_read_paths в сессию llm-loop epic
`llm-loop epic` SHALL до `RUNS.mkdir()` и ветвления транспорта вызывать `resolve_extra_read_paths(..., warn=True)` (запрещённое → 64) и `_epic_extra_dirs()` (тихий пропуск `ROOT`, fail-closed пропуск файла/симлинка с опасным `.parent`). Каталоги SHALL пробрасываться через `--add-dir=<dir>` (`claude`) и `<d>`+`<d>/**` (`opencode` `external_directory`), а rw-семантика без `.git`/`.env*` deny SHALL быть раскрыта в `docs/configuration.md` и `docs/security.md`.

#### Scenario: Существующие каталоги и файлы из extra_read_paths пробрасываются в claude и opencode, а отсутствующие и пути в ROOT пропускаются
- **WHEN** в конфиге заданы `extra_read_paths = ["../external-store", "../contracts/openapi.yaml", "README.md", "../missing-dir"]` (или безопасный симлинк `../links/spec.md -> ../other-store/spec.md`) и запускается `llm-loop epic` на транспорте `claude`, `opencode` или `agy`
- **THEN** `README.md` (`p.parent == ROOT`) пропускается тихо без предупреждения, `../missing-dir` пропускается с предупреждением в `stderr`, `claude` получает `--add-dir=<dir>` для `external-store`, `contracts` (и обоих `links` и `other-store` для безопасного симлинка) рядом с `--add-dir=<RUNS>`, `opencode` добавляет для каждого каталога `d` обе записи `str(d): "allow"` и `f"{d}/**": "allow"` в `external_directory` (а при пустом `extra_read_paths` оставляет только `RUNS`), `agy` работает с `allowNonWorkspaceAccess: true` без `--add-dir`, а rw-семантика без вложенных `.git`/`.env*` deny-правил отражена в `docs/configuration.md` и `docs/security.md`

#### Scenario: Запрещённый путь в extra_read_paths даёт код 64, а файл или симлинк с опасным parent не открывает домашний каталог
- **WHEN** в `extra_read_paths` указан путь внутри `.git`, не-шаблонный `.env` или защищённый путь (группа А), либо файл `~/plan.md` или симлинк `../links/plan.md -> ~/plan.md` с опасным производным `.parent == ~` (группа Б), и запускается `llm-loop epic` на любом из трёх транспортов
- **THEN** группа А завершается с кодом 64 до создания `RUNS` и запуска клиента; в группе Б на всех трёх транспортах выводится предупреждение в `stderr`, вся запись отклоняется fail-closed (не добавляются ни `~`, ни `links` в `--add-dir` / `external_directory`, а `agy` не добавляет флагов сверх существующего `allowNonWorkspaceAccess: true`), и сессия стартует без расширения прав на домашний каталог

### Requirement: Установка skills для всех клиентов в install.sh
Установщик `install.sh` SHALL ставить `llm-loop` и `llm-loop-epic` симлинками в `~/.claude/skills` и `~/.config/opencode/skills`, а в `~/.gemini/config/skills` — управляемыми копиями с `.llm-loop-managed`, и удалять их во всех трёх каталогах по `--uninstall`. Наличие ≥ 1 из `claude`/`opencode`/`agy` в `PATH` SHALL завершать установку без предупреждений об остальных; отсутствие всех трёх — ненулевым кодом без установки.

#### Scenario: Установка и удаление для трёх клиентов с управляемыми копиями в ~/.gemini
- **WHEN** в `PATH` присутствует хотя бы один из `claude`, `opencode`, `agy`, выполняется `./install.sh`, а затем `./install.sh --uninstall`
- **THEN** установка завершается с кодом 0 без предупреждений об остальных клиентах, создаёт симлинки в `~/.claude/skills` и `~/.config/opencode/skills` и управляемые копии с `.llm-loop-managed` в `~/.gemini/config/skills`, а `--uninstall` удаляет их из всех трёх каталогов

#### Scenario: Отказ установки при отсутствии всех трёх CLI
- **WHEN** в `PATH` отсутствуют `claude`, `opencode` и `agy` и выполняется `./install.sh`
- **THEN** скрипт завершается с ненулевым кодом и сообщением в `stderr`, не создавая ссылок и копий

### Requirement: Очистка окружения дочерних процессов от сессии оркестратора
При запуске исполнителя, ревьюера, валидатора и проверок проекта `child_env()` SHALL безусловно удалять из окружения все переменные с префиксами `ANTIGRAVITY_*` и `CLAUDE_CODE_*`, а также `CLAUDECODE`, метку автосжатия эпика, наследуемые `OPENCODE_CONFIG_CONTENT`/`OPENCODE_CONFIG` и профиль `token-plan`.

#### Scenario: Сессионные переменные любого оркестратора не утекают в дочерние процессы
- **WHEN** `llm-loop run` вызван из сессии с `ANTIGRAVITY_CSRF_TOKEN`, `CLAUDECODE=1`, `CLAUDE_CODE_OAUTH_TOKEN`, `OPENCODE_CONFIG_CONTENT` или профилем `token-plan`
- **THEN** дочерние процессы исполнителя, проверок и ревьюера не наследуют ни одной из этих переменных

### Requirement: Защита глобальных skills и запрет подписи клиента в PR
Конвейер SHALL защищать `.agents`, статические глобальные настройки клиентов (`~/.claude/{settings.json,CLAUDE.md}`, `~/.config/opencode`), `review_skill` и `llm-loop*` (`~/.{claude,agents}/skills`, `~/.config/opencode/skills`, `~/.gemini/config/skills`) без хеширования `agy` `brain`/`log`/`crashes` и без `openspec/.local` в `DEFAULTS["protected"]`. Скиллы SHALL NOT требовать подписи клиента (`Generated with ...`) в PR/MR.

#### Scenario: Живые логи agy и openspec/.local не вызывают ложный SAFETY, а подпись клиента в PR запрещена
- **WHEN** во время хода обновляются `~/.gemini/antigravity-cli/brain/` или `openspec/.local/` (против правки `.agents/`, `~/.claude/settings.json` или `~/.gemini/config/skills/<review_skill>/`), либо оркестратор формирует описание PR/MR
- **THEN** изменения `brain/` и `openspec/.local/` не дают `SAFETY`, правка `.agents/`, глобальных настроек или `review_skill` даёт `SAFETY` (код 3), а описание PR/MR не содержит подписи `Generated with ...`
