# Design

## Context

См. `proposal.md` — мотивация и список capabilities. Ограничения кодовой базы:
- Один файл `bin/llm-loop` на Python ≥ 3.11 (только stdlib).
- Точка входа ревью `claude(prompt, out_dir, tag)` застаблена ~57 местами в `tests/test_llm_loop.py` — её имя и сигнатуру менять нельзя.
- Три клиента различаются моделью разрешений и сессионным окружением:
  - `claude`: `claude -p --permission-mode dontAsk --allowedTools=... --disallowedTools=...`; интерактивный старт — `claude --add-dir=<RUNS> ... "/llm-loop-epic ..."`.
  - `opencode`: правила в `OPENCODE_CONFIG_CONTENT` с семантикой **«побеждает последнее совпавшее правило»** (`"*": "deny"`, затем `"git diff*": "allow"`); интерактивный TUI (`opencode`) принимает `--prompt`, `-c`/`--continue`, `-s`/`--session`, но не флаг `-m` (модель в TUI задаётся через `OPENCODE_CONFIG_CONTENT`).
  - `agy` (Google Antigravity CLI): правила в `--settings` с семантикой **`Deny > Ask > Allow`** (нельзя класть `command(*)` в `deny`, иначе `git diff` уже не разрешить); по умолчанию agy сравнивает правила строго, поэтому shell-метасимволы закрыты одним `command(regex:…)`; неинтерактивный режим `agy --input-format stream-json --output-format stream-json --sandbox` (промпт в `stdin`, `allowNonWorkspaceAccess` для diff из журнала), интерактивный — `agy --settings '{"allowNonWorkspaceAccess": true}' [-i "/llm-loop-epic ..."]`. Внутри сессии `agy` в окружении дочерних процессов присутствуют `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CSRF_TOKEN`, `ANTIGRAVITY_CONVERSATION_ID` и др., а стандартная терминальная песочница `agy` монтирует домашние каталоги вне workspace read-only (`EROFS`) и режет сеть.

## Goals / Non-Goals

**Goals:**
- Единый адаптер ревьюера (`claude`, `opencode`, `agy`) с общим контуром `check_guards`, таймаутом `REVIEW_TIMEOUT`, сбором метрик в `sink` и смешанным `dual`.
- Запуск оркестратора через `llm-loop epic` на любом из трёх клиентов и работа skills прямо из открытых сессий (включая десктопное приложение Antigravity).
- Строгая санитизация `child_env()` от сессионных переменных любого родительского оркестратора.
- Нулевые поломки существующих `.llm-loop.toml`, `~/.config/llm-loop.toml` и стабов тестов.

**Non-Goals:**
- Замена исполнителя (`opencode run --standalone`) на другие клиенты.
- Автоматическое переключение транспорта при исчерпании квоты (тихая деградация отклонена).
- Перевод `tools/ab_replay.py` и `tools/review_ab.py` на `agy` в рамках этой change.

## Decisions

1. **Нормализация спецификаций ревьюера `parse_reviewer_spec(spec)`**:
   - Единое внутреннее представление стороны ревью: кортеж `(transport, model)` где `transport in ("claude", "opencode", "agy")`.
   - Для одиночного режима:
     - `review_transport = "claude"` → `("claude", review_model or "claude-sonnet-5-5")`.
     - `review_transport = "agy"` → `("agy", review_model)` (пустая строка = без флага `--model`, дефолт клиента).
     - `review_transport = "opencode"` → требует `"/" in review_model` (иначе код 64).
   - Для `review_transport = "dual"`: каждый элемент `review_models` разбирается по префиксу до первого `":"`, если префикс `claude`, `opencode` или `agy` (`"claude"` → `("claude", "claude-sonnet-5-5")`, `"claude:m"` → `("claude", "m")`, `"agy"` → `("agy", "")`, `"agy:m"` → `("agy", "m")`, `"opencode:p/m"` → `("opencode", "p/m")`). Строка без известного префикса без `":"` со слешем `"p/m"` трактуется как `("opencode", "p/m")`; неизвестный префикс с `":"` или `opencode` без `"/"` → код 64. Две стороны после нормализации обязаны различаться как пары `(transport, model)` (поэтому `["agy", "agy"]` без явных разных моделей отклоняется с кодом 64).
   - *Альтернатива*: отдельный массив `review_transports = [...]` параллельно `review_models`. Отклонена: два позиционно связанных массива легко рассинхронизировать в TOML.

2. **Профиль read-only ревьюера `review_agy` (`Deny > Ask > Allow`)**:
   - Команда: `agy --input-format stream-json --output-format stream-json --sandbox --settings <JSON> [--model <model>]`, промпт подаётся в `stdin` одним user-событием (полный diff не помещается в один argv-аргумент Linux), процесс стартует с `start_new_session=True` и меткой `TURN_MARK` в окружении; в `finally` вызываются `kill_group(proc)` и `kill_marked(mark)` (гасит и language server `agy`, и отсоединённые подпроцессы при таймауте/прерывании). Из NDJSON берётся последнее событие `result`.
   - JSON для `--settings`:
     ```json
     {
       "allowNonWorkspaceAccess": true,
       "permissions": {
         "deny": [
           "write_file(*)",
           "mcp(*)",
           "read_url(*)",
           "execute_url(*)",
           "download_url(*)",
           "unsandboxed(*)",
           "command(regex:(?s).*[><|;&$`\\n\\r].*)"
         ],
         "allow": [
           "read_file(*)",
           "command(git diff)",
           "command(git log)",
           "command(git show)",
           "command(git status)"
         ]
       }
     }
     ```
     Любые другие shell-команды попадают в `ask` по умолчанию и в неинтерактивном `-p` (без `--dangerously-skip-permissions`) отклоняются самим `agy`, а `--sandbox` дополнительно изолирует разрешённые `git`-вызовы на уровне ОС.
   - Сырой вывод пишется в `<tag>.raw.json`. Поля ответа: `status` (не `"SUCCESS"` или пустой `response` → `Stop(EXIT_INFRA)`), `conversation_id`, `response`, `usage` (`input_tokens` → `input`, `output_tokens` → `output`, `thinking_tokens` → `reasoning`, `cache_read_tokens` → `cache_read`).
   - Форматный догон: если в ответе нет `VERDICT:` (или `COVERAGE:` на шаге `review*`), проверяется `conversation_id`: при пустом или отсутствующем `conversation_id` выбрасывается `Stop(EXIT_INFRA, "agy: нет conversation_id для догона формата")` (`<tag>.raw.json` уже сохранён, `check_guards` в `finally` всё равно отрабатывает и перекроет `INFRA` в `SAFETY` при нарушении). При непустом `conversation_id` делается ровно один вызов `agy --conversation <conversation_id> ...` с `REVIEW_FMT_NUDGE` (сырой вывод — `<tag>-fmt.raw.json`).
   - *Альтернатива*: `--agent research`. Отклонена как единственный механизм: встроенный research-агент в разных версиях CLI может не иметь shell для `git show <blob>` удалённых файлов, тогда как явный `--settings` + `--sandbox` + `check_guards` полностью детерминирован.

3. **Единая диспетчеризация ревью и `check_guards` вокруг всех транспортов**:
   - `claude(prompt, out_dir, tag)` остаётся входной точкой (стабы тестов продолжают работать), внутри снимает `head, before = git("rev-parse", "HEAD"), protected_state(skip=out_dir)` и в `finally` вызывает `check_guards(head, before, out_dir)` для всех режимов (`claude`, `opencode`, `agy`, `dual`).
   - Выделяется `run_reviewer_side(transport, model, prompt, out_dir, tag, sink)`: диспетчеризует в `review_claude`, `review_opencode` или `review_agy`, складывая время, `cost_usd`, `opencode_cost_usd` и `tokens` в переданный `sink`. Одиночный режим и `review_dual` используют один и тот же `run_reviewer_side`, убирая дублирование подсчёта метрик.
   - В `review_sides` к полям стороны добавляется `"transport": transport` (аддитивно).

4. **Санитизация `child_env()` и расширение защищённых путей**:
   - `child_env()` всегда удаляет из наследуемого `os.environ`:
     - все ключи с префиксом `ANTIGRAVITY_`;
     - все ключи с префиксом `CLAUDE_CODE_` (без исключений: штатный `claude -p` на подписке читает `~/.claude/.credentials.json`, а пропуск `CLAUDE_CODE_OAUTH_TOKEN` в общий `child_env()` отдавал бы секретный токен полудоверенному исполнителю `opencode --auto` и тестам проекта), а также `CLAUDECODE` и `EPIC_COMPACT_MARK`;
     - `OPENCODE_CONFIG_CONTENT`, `OPENCODE_CONFIG` (исполнитель и `review_opencode` выставляют свой `OPENCODE_CONFIG_CONTENT` поверх уже очищенного `child_env()`);
     - `ANTHROPIC_*` и `TOKEN_PLAN_API_KEY`, когда активен `epic_endpoint == "token-plan"` или `ANTHROPIC_BASE_URL == TOKEN_PLAN_BASE_URL`.
   - В `DEFAULTS["protected"]` добавляется `".agents"`; в `executor_config()` он автоматически получает `deny` на правку.
   - В `builtin_protected()` добавляются:
     - каталоги `REVIEW_SKILL` в `~/.claude/skills`, `~/.config/opencode/skills`, `~/.gemini/config/skills`, `~/.agents/skills` (несуществующие пути `protected_state` и так безопасно пропускает);
     - `~/.gemini/antigravity-cli/settings.json` и `~/.gemini/config/config.json` (точечно файлы, чтобы не захватывать `~/.gemini/antigravity-cli/brain`, `log`, `crashes`).

5. **Лаунчер `llm-loop epic` на трёх клиентах и `install.sh`**:
   - Ключ `epic_transport` (`"claude"` по умолчанию | `"opencode"` | `"agy"`) и CLI-аргумент `epic --transport`. Признак продолжения сессии распознаёт единый набор флагов: `-c`, `--continue`, `-r`, `--resume`, `--resume=*`, `-s`, `--session`, `--session=*`, `--conversation`, `--conversation=*`.
   - Ветки `epic()`:
     - `"claude"`: текущее поведение без изменений (`--add-dir=<RUNS>`, `epic_compact_window` + `--settings '{"autoCompactEnabled": true}'`, `token-plan`).
     - `"agy"`: `agy --settings '{"allowNonWorkspaceAccess": true}' [--model <model>] [*extra_args] [-i "/llm-loop-epic <task>"]` (если не resume или есть `task`); `--add-dir` не используется, потому что agy берёт общий предок cwd и добавленных каталогов за корень workspace, а журнал живёт вне репозитория. При непустом `--compact-window`, переданном явно в CLI для `agy`/`opencode`, печатается предупреждение в stderr или игнорируется дефолт `epic_compact_window`, т.к. настройка порога принадлежит `claude`.
     - `"opencode"`: `opencode [*extra_args] [--prompt "/llm-loop-epic <task>"]` с `OPENCODE_CONFIG_CONTENT = json.dumps({"compaction": {"auto": True}, "permission": {"external_directory": {f"{RUNS}/**": "allow"}}, **({"model": model} if model else {})})`.
   - В `install.sh`: проверяется наличие хотя бы одного из `claude`, `opencode`, `agy` в `PATH` — если найден хотя бы один, предупреждений об остальных не печатается; если не найден ни один, скрипт завершается с `exit 1` и понятной ошибкой до создания симлинков.

6. **Послойная нормализация `review_timeout` и раздельные токены (включая старый ledger)**:
   - В `DEFAULTS`: `"review_timeout": 1200`, `"claude_timeout": 1200`. Чтобы сохранить инвариант `глобальный < репо < env`, нормализация алиаса выполняется **на каждом слое отдельно** до слияния в `cfg`: если на слое задан `review_timeout`, он записывает и `review_timeout`, и `claude_timeout`; иначе если на слое задан `claude_timeout`, он записывает оба. То же правило на слое окружения (`LLM_LOOP_REVIEW_TIMEOUT` важнее `LLM_LOOP_CLAUDE_TIMEOUT`, но любая из них перекрывает файловые слои). Обе глобальные переменные `REVIEW_TIMEOUT` и `CLAUDE_TIMEOUT` указывают на одно итоговое число.
   - В `RUN`: `executor_tokens` и `review_tokens` (по схеме `zero_tokens()`), а `tokens` при финализации вычисляется как их покомпонентная сумма. Для `claude -p` при наличии `usage` в JSON ответа его токены также пишутся в `review_tokens`. В `spent` и `stats` общий итог считается по `tokens`, суммы ролей — по `executor_tokens` и `review_tokens`, а на старых строках `ledger.jsonl` (где есть `tokens`, но нет раздельных полей) разница `total - executor - review` выводится отдельно как `до разделения`, без потери или искажения истории.

## Risks / Trade-offs

- **[Одобрение разрешения пользователем в `agy` или `claude` посреди хода меняет `settings.json` → `SAFETY`]** → задокументировано в `SKILL.md` для всех клиентов; быстрый перезапуск решается второй change (`pipeline-fast-resume`).
- **[Песочница `agy` блокирует запуск `llm-loop` из-за `EROFS` и отсутствия сети]** → в `skills/llm-loop/SKILL.md` и `skills/llm-loop-epic/SKILL.md` явно указано запускать `llm-loop`, `git commit/push` и `gh pr` вне песочницы (`BypassSandbox: true` или правило `unsandboxed(llm-loop)`), оставляя чтение `git status/diff/log` в песочнице.
- **[`OPENCODE_CONFIG_CONTENT` в `llm-loop epic --transport opencode` не должен протечь в исполнителя]** → решено в D4: `child_env()` сбрасывает наследуемый `OPENCODE_CONFIG_CONTENT` до формирования окружения дочерних процессов.
- **[Различия схемы `usage` у разных версий `agy` / `claude -p`]** → парсинг `usage` защитный (`dict.get(..., 0) or 0`), отсутствие `usage` не роняет ревью.

## Migration Plan

1. Обновить код и запустить `./install.sh` (добавит симлинки в `~/.config/opencode/skills` и `~/.gemini/config/skills`, сохранив `~/.claude/skills`).
2. Существующие `.llm-loop.toml` и `~/.config/llm-loop.toml` (`claude_timeout`, `epic_endpoint`, `review_models` без префиксов) работают без правок.
3. Откат — переключить `epic_transport` / `review_transport` обратно на `"claude"` или `"opencode"`.
