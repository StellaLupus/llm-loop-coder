# Design

## Context

См. `proposal.md` — мотивация и перечень изменений, `specs/multi-host-executor/spec.md` — поведенческий контракт. Ограничения кодовой базы:
- Один исполняемый файл `bin/llm-loop` на Python ≥ 3.11 (только stdlib).
- Функция `opencode(prompt, out_dir, tag, model, session=None, title=None, config=None, timeout=None, executor=True, sink=None)` подменяется в 17 точках `monkeypatch.setattr(dl, "opencode", ...)` в `tests/test_llm_loop.py` (включая хелпер `stub()`, вызываемый 41 раз, который также пишет напрямую `dl.RUN["cost_usd"] += 0.5`) — сигнатуру `opencode(...)` и совместимость со `stub()` ломать нельзя.
- Изменение внедряется **строго после** `pipeline-fast-resume` (`impl_tree`, `can_skip_impl_on_continue`, копирование `prev-checks-0-fix*.md`, отсечка валидации при `rc != 0`), поэтому все пути `pipeline()`, `green_checks()` и `restore_session()` проектируются напрямую поверх него.
- У `agy` и `claude` семантика разрешений **`Deny > Ask > Allow`**, в правилах путей Claude Code одиночный ведущий `/` означает путь от рабочей директории (абсолютный путь ФС требует `//`, каталоги — `/**`), а в `agy` поле `result.usage` кумулятивно на протяжении всей беседы (`conversation_id`).

## Goals / Non-Goals

**Goals:**
- Единая диспетчеризация `turn()` по транспортам `("opencode", "agy", "claude")` с общим циклом ретрая `Transient`, догона `BACKGROUND_NUDGE` и пост-проверки `check_guards`.
- Строгая пер-клиентская конфигурация песочницы (`agy_sandbox`, `claude_sandbox`) и fail-closed изоляция MCP на всех трёх клиентах даже при непустом `executor_mcp_allow`.
- Сохранение нативной сессии внутри одного транспорта и передача полного контекста без дублирования на всех бесcессионных входах (`respond-{rnd}`, `green_checks` после быстрого `--continue` со сменой транспорта, обычный `--continue` со сменой транспорта, `--skip-impl`).
- Потокобезопасный дельтовый учёт токенов `agy` (включая `--continue` и `dual`-ревью) и раздельный учёт стоимости исполнителя и ревьюера без поломки существующих тестов и формата `llm-loop spent`.

**Non-Goals:**
- Перевод диагностических утилит `tools/ab_replay.py` и `tools/review_ab.py` на `agy`/`claude`.
- Автоматическое переключение транспорта во время запуска при исчерпании квоты (тихая деградация запрещена).
- Внешняя ОС-песочница поверх `opencode`.

## Decisions

1. **Единый парсер спецификации исполнителя `parse_executor_spec(spec)`**:
   - Вход: непустая строка из `impl_model` (или непустого `escalate_model`; пустой `escalate_model` наследует разобранную пару `impl_model`).
   - Правила разбора по префиксу до первого `":"`:
     - `"claude"` → `("claude", "")`, `"claude:m"` → `("claude", "m")`;
     - `"agy"` → `("agy", "")`, `"agy:m"` → `("agy", "m")`;
     - `"opencode:p/m"` или строка без известного префикса со слешем `"p/m"` (включая `"openrouter/openai/gpt-4o:free"`) → `("opencode", "p/m")`;
     - пустая строка в `impl_model`, неизвестный префикс с `":"` без `"/"` или `opencode` без `"/"` → `usage(...)` (код 64).
   - Для исполнителя голый `"claude"` оставляет `model = ""` (без `--model`, работает модель подписки пользователя по умолчанию, как у `"agy"` и `epic_model = ""`), в отличие от ревьюера, где `"claude"` по обратной совместимости резолвится в `"claude-sonnet-5-5"`.
   - Запись в `RUN["impl_models"]`: для `"opencode"` сохраняется строка `model` (обратная совместимость с `stats`), для `"agy"` и `"claude"` — `"agy"`/`"agy:<m>"` и `"claude"`/`"claude:<m>"`.
   - *Альтернатива*: отдельный ключ `impl_transport`. Отклонена: не позволяет задать межтранспортную эскалацию без ещё одного ключа `escalate_transport`.

2. **Пер-клиентская песочница, `locked_write_paths(unlock)` и строгая изоляция MCP**:
   - В `DEFAULTS` добавляются скалярные ключи `"agy_sandbox": False`, `"claude_sandbox": False`, `"impl_budget_usd": 10.0` (отрицательный `impl_budget_usd` → код 64; `0` → без `--max-budget-usd`). В `apply_config()` экспортируются `AGY_SANDBOX`, `CLAUDE_SANDBOX`, `IMPL_BUDGET_USD` и `EXECUTOR_MCP_ALLOW = set(cfg["executor_mcp_allow"])`, а список четырёх глобальных каталогов skills выносится в отдельную функцию `global_skill_dirs()` (чтобы подмена `builtin_protected` на `lambda: []` в фикстуре `tests/test_llm_loop.py:55` не обнуляла список каталогов skills).
   - **Материализация запретов записи `locked_write_paths(unlock)`**:
     - возвращает список кортежей `(abs_path, is_dir_like)`, покрывающий:
       1. `ROOT / ".git"` и `ROOT / ".llm-loop"` (`is_dir_like=True`);
       2. абсолютные записи из `PROTECTED` (`Path(entry).expanduser()` при `is_absolute()`, как в `protected_state()` на `bin/llm-loop:1150`, с `is_dir_like = p.is_dir() or not p.exists()`);
       3. явные относительные записи `PROTECTED` как `ROOT / entry` (`is_dir_like = p.is_dir() or entry.endswith("/") or (not p.exists() and "." not in Path(entry).name.lstrip("."))`), а для glob-шаблонов (`".env*"`) — реальные совпадения `ROOT.glob(entry)` за вычетом `tracked_templates(entry)` плюс базовый `ROOT / ".env"`, если его ещё нет на диске;
       4. существующие файлы проекта (`git ls-files` + рабочее дерево) и корневые литералы без метасимволов из `FORBIDDEN`, которые **не** совпали с `unlock` (`matches(..., unlock, anywhere=True)`).
   - **Профиль исполнителя `agy`** (`executor_agy_settings(out_dir, unlock)`):
     - запускается **без** `--dangerously-skip-permissions` (запись вне workspace остаётся в `Ask` и в headless-режиме мягко отклоняется); при `AGY_SANDBOX == True` добавляется флаг `--sandbox`;
     - `permissions.allow`: `["command(*)", f"read_file({out_dir})", *(f"read_file({d})" for d in global_skill_dirs()), *(f"mcp({s}/*)" for s in sorted(EXECUTOR_MCP_ALLOW))]`;
     - `permissions.deny` для команд: литеральные запреты `"command(git commit)"`, `"command(git push)"`, `"command(git tag)"`, `"command(git config)"`, `"command(git -c)"`, `"command(git --config-env)"`, `"command(gh)"` плюс точечный regex без пробельных токенов для обхода через глобальные флаги `git` и неразбираемые строки оболочки:
       `r"command(regex:(?s)(?:^|.*[|;&`\n(]\s*)(?:git(?:\s+(?:-[C]\s+\S+|--(?:git-dir|work-tree|namespace|super-prefix)(?:=\S+|\s+\S+)|-\S+))*\s+(?:commit|push|tag|config|-c\S*|--config-env(?:=\S+)?)|gh)(?:\s|$).*)"`
       Шаблон строго совместим с Go RE2 (без lookaround): между `git` и запрещённой подкомандой/флагом (`commit|push|tag|config|-c|--config-env`) допускаются только `-`-опции, а `gh` якорится к началу команды или разделителю оболочки — поэтому `git -C repo -c a=b commit` и `git --no-pager --config-env=a=B status` блокируются, а `git diff config.py`, `git status tag/`, `git log --grep "fix commit"` и `pytest -k gh` проходят свободно;
     - `permissions.deny` для файлов, сети и песочницы: `"read_url(*)"`, `"execute_url(*)"`, `"download_url(*)"`, `*(["unsandboxed(*)"] if AGY_SANDBOX else [])`, `*(f"write_file({p})" for p, _ in locked_write_paths(unlock))`;
     - **строгая изоляция MCP в `agy` (валидация до старта запуска)**: при пустом `EXECUTOR_MCP_ALLOW` в `deny` кладётся `"mcp(*)"`. При непустом `EXECUTOR_MCP_ALLOW` и наличии `"agy"` в `impl_model` или `escalate_model` функция `agy_mcp_deny(allow)` вызывается уже в `apply_config(..., discover_mcp=True)` (до создания `out_dir`, чтобы код 64 на битом JSON не оставлял артефактов и не падал посреди раунда 2): читает `~/.gemini/config/mcp_config.json`, `ROOT / ".agents/mcp_config.json"`, `{~/.gemini/config, ROOT/.agents}/plugins/*/mcp_config.json` (собирая `<srv>` и `<plugin>_<srv>`) и правила `mcp(...)` из `permissions.allow` в `~/.gemini/antigravity-cli/settings.json`, и формирует список `"mcp(<srv>/*)"` в `deny` для всех серверов вне `allow` (плюс точные `mcp(...)`-цели из `settings.json`, чей сервер не входит в `allow`).
   - **Профиль исполнителя `claude`** (`exec_claude`):
     - форматирование путей `claude_tool_patterns(abs_path, is_dir_like)`: если `abs_path` лежит внутри `ROOT`, берётся относительный путь `rel` без ведущего `/` (при `rel == "."` пропускается); иначе — абсолютный синтаксис Claude Code `"//" + str(abs_path).lstrip("/")`. Для файла генерируются `Edit(<pat>)` и `Write(<pat>)`; для `is_dir_like=True` — и `Edit(<pat>)`/`Write(<pat>)`, и `Edit(<pat>/**)`/`Write(<pat>/**)` (закрывает любые вложенные файлы внутри `.git`, `.claude`, `.opencode`, `.agents`, `.llm-loop`);
     - полный список `--allowedTools`: базовые инструменты `Read,Edit,Write,Bash,Glob,Grep,Skill`, чтение логов текущего запуска `Read(//<out_dir_без_ведущего_слеша>/**)`, чтение глобальных каталогов skills `Read(//<d_без_ведущего_слеша>/**)` для каждого `d` из `global_skill_dirs()`, а также `mcp__<srv>__*` для серверов из `EXECUTOR_MCP_ALLOW`;
     - полный список `--disallowedTools`: командные и сетевые запреты `Bash(git commit:*),Bash(git push:*),Bash(git tag:*),Bash(git config:*),Bash(git -c:*),Bash(git --config-env:*),Bash(gh:*),WebFetch,WebSearch,NotebookEdit`, файловые запреты `Edit(...)/Write(...)` по `locked_write_paths(unlock)` и элементы `EXECUTOR_DENY`;
     - **строгая изоляция MCP в `claude` (валидация до старта и защита секретов)**: флаг `--strict-mcp-config` передаётся **всегда**. При непустом `EXECUTOR_MCP_ALLOW` и наличии `"claude"` в `impl_model` или `escalate_model` функция `claude_mcp_servers(allow)` вызывается в `apply_config(..., discover_mcp=True)` (битый JSON существующего `~/.claude.json` или `ROOT / ".mcp.json"` даёт код 64 до создания `out_dir`) и отбирает определения серверов из верхнего `mcpServers`, `projects[str(ROOT)].mcpServers` и `.mcp.json` только по ключам из `allow`. На время хода `exec_claude`, если отобранный словарь `filtered` непуст, `{"mcpServers": filtered}` пишется во временный файл с правами `0600` вне `out_dir` (передаётся в `--mcp-config <tmp_path>` и удаляется в `finally`, чтобы секреты `env`/`headers` не попадали ни в `argv`/`ps`/`<tag>.timeout.txt`, ни в артефакты `out_dir`); если `filtered` пуст, `--mcp-config` опускается;
     - итоговый вызов: `claude -p --input-format text --output-format stream-json --verbose --permission-mode dontAsk --setting-sources user --strict-mcp-config [--mcp-config <tmp_0600_json>] [--model <m>] [--resume <sid>] [--max-budget-usd <IMPL_BUDGET_USD>] [--settings '{"sandbox": {"enabled": true, "allowUnsandboxedCommands": false}}'] --allowedTools=... --disallowedTools=...`.
   - В `check_guards` (`bin/llm-loop:1186`) сообщение при сдвиге `HEAD` делается нейтральным к клиенту (`"во время хода исполнителя сделан commit вопреки правилам запуска (git log); результат не принят"`).
   - *Альтернатива*: упрощённый пропуск пользовательских глобальных `Allow` для MCP при непустом `executor_mcp_allow`. Отклонена пользователем на ревью спек в пользу единой строгой fail-closed изоляции.

3. **Потоковые адаптеры `exec_agy` и `exec_claude`, критерии `Transient`, `retire_session` и дельта токенов**:
   - Оба адаптера запускают процесс в `start_new_session=True` с `child_env(**{TURN_MARK: mark})`, таймером `TURN_TIMEOUT`, пульсом `SILENCE_LOG`, записью сырого потока в `<tag>.jsonl` и зачисткой `kill_group(proc)` + `kill_marked(mark)` в `finally`. В момент захвата идентификатора сессии (`sessionID`, `conversation_id`, `session_id`) каждый адаптер синхронно обновляет оба поля `RUN["session"] = sid` и `RUN["impl_transport"] = transport`, чтобы даже при сбое посреди хода пара `(impl_transport, session)` в `result.json` оставалась согласованной.
   - В `exec_claude` из терминального события `result` поле `usage` (`input_tokens`, `output_tokens`, `reasoning_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, по той же схеме, что в `review_claude` на `bin/llm-loop:1621-1624`) прибавляется в `RUN["tokens"]` и `RUN["executor_tokens"]`, а `total_cost_usd` — в `RUN["executor_cost_usd"]` и `RUN["cost_usd"]`.
   - **Точные критерии `Transient` vs `Stop(EXIT_INFRA)`**:
     - `Transient(reason, sid)` поднимается в двух измеримых случаях (при условии, что ход не превысил `turn_timeout`):
       1. поток `stdout` оборвался (EOF / `returncode != 0`) **после** получения непустого `conversation_id`/`session_id` из события `init`, но **до** терминального события `result`;
       2. терминальное событие `result` вернуло ошибку, текст которой матчит транзиентный сетевой/серверный сбой (`(?i)(stream ended|connection reset|broken pipe|timed? out|econnreset|etimedout|502|503|504|overloaded|temporarily unavailable|internal server error)`), и при этом **не** матчит нетранзиентные отказы (`(?i)(quota|rate.?limit|auth|unauthorized|unauthenticated|forbidden|invalid model|not recognized|budget|billing|credit)`).
     - Все остальные ошибки (`returncode != 0` до `init`, неизвестная модель, исчерпание квоты/бюджета, ошибка авторизации, пустой текст при `SUCCESS`) сразу поднимают `Stop(EXIT_INFRA, ...)` без повтора.
   - В `turn()` вызовы `retire_session(...)` при повторном `Transient` и `KeyboardInterrupt` (`bin/llm-loop:1401-1406`) выполняются **только при `transport == "opencode"`** (у `agy` и `claude` нет фонового демона, доделывающего прерванные сессии без запретов).
   - **Потокобезопасный дельтовый учёт токенов `agy`**:
     - в `review_agy` дельта для форматного догона `-fmt` считается строго **локально** внутри вызова `review_agy` (`first_tok = agy_tokens(data.get("usage"))`, на `-fmt` записывается `{k: max(fmt_tok[k] - first_tok[k], 0) for k in first_tok}` в `sink` или `RUN["review_tokens"]`) — без обращения к общему словарю в `RUN`, что исключает гонку потоков в `review_dual` и коллизию тестовых `conversation_id` (`"conv-1"`) между исполнителем и ревьюером;
     - в `exec_agy` базовые уровни хранятся в `RUN["_agy_usage_by_conv"]` (только для бесед исполнителя), а в `finish()` поле `"impl_agy_usage"` в `result.json` заполняется последним кумулятивным `usage` текущей `RUN["session"]` только при `RUN.get("impl_transport") == "agy"` (иначе `None`). При `--continue` (обычном и быстром) в той же беседе `agy` `RUN["_agy_usage_by_conv"][session]` инициализируется из `prev.get("impl_agy_usage")`, поэтому следующий ход в продолженной беседе прибавляет в `executor_tokens` и `ledger.jsonl` ровно свой прирост.

4. **Сессии `(session_transport, session_id)`, стык с `pipeline-fast-resume` и разделение `CONTINUE_HEAD` / `HANDOFF_HEAD`**:
   - `restore_session(prev_dir, prev, target_transport="opencode")`:
     - аргумент `target_transport` имеет дефолт `"opencode"` (сохраняет совместимость существующих двухместных юнит-вызовов `dl.restore_session(dir, dict)` в `tests/test_llm_loop.py:1541,2945`); `pipeline()` передаёт целевой транспорт явно;
     - `prev_transport = prev.get("impl_transport") or "opencode"`; при `prev_transport != target_transport` возвращается `None`; иначе для `"opencode"` работает импорт `*.session.json` / `prev.get("session")`, для `"agy"` и `"claude"` — `prev.get("session")`.
   - **Стык с `pipeline-fast-resume` и `green_checks`**:
     - при быстром `--continue` (`can_skip_impl_on_continue == True`) копируются `session_transport = prev_transport`, `session = prev.get("session")`, `RUN["session"] = session`, `RUN["impl_transport"] = prev_transport`, и при `prev_transport == "agy"` и непустом `session` восстанавливается `RUN["_agy_usage_by_conv"][session]` из `prev.get("impl_agy_usage")`;
     - в `green_checks(args, base, out_dir, tag, session_state, spec, can_fix=True, handoff_ctx="")` признак разрешения правок задаётся явным параметром `can_fix` вместо прежней проверки `bool(session)`:
       - до первого ревью (`checks-0`) передаётся `can_fix = not args.skip_impl and not args.review_only` (сохраняет запрет слепой починки до ревью при `--skip-impl` из `tests/test_llm_loop.py:1725`, а проверка перед `review-1` имеет вид `if rc != 0 and can_fix:`);
       - внутри цикла раундов после `respond-{rnd}` (`checks-{rnd}`) передаётся `can_fix = True` (исполнитель уже ответил на ревью и обязан иметь `CHECK_FIX_TURNS` в том числе при `--skip-impl`).
       Если проверки красные, `can_fix == True`, а `session_transport != spec[0]` (или `session is None`), `green_checks` сбрасывает `session = None`, предваряет `CHECK_FIX_PROMPT` блоком `handoff_ctx` и запускает ход исправления в новой сессии целевого транспорта, возвращая обновлённую пару `(spec[0], new_session)`.
   - **Два контекстных построителя без дублирования**:
     1. *Обычный `--continue` на шаге `impl` без живой сессии (`session is None`)*: так как `IMPL_PROMPT` уже содержит `{task}`, `{limits}` и `{rules}`, функция `continue_reports_head(prev_dir, base)` добавляет к `CONTINUE_HEAD` только `git diff --stat=120` от `base` и сохранённые отчёты из `prev_dir` (`impl.md`, `prev-checks-0-fix*.md`, `checks-*fix*.md`, `respond-*.md` с подрезкой каждого до 12 КБ голова+хвост), без ревью-инструкций.
     2. *Бессессионный вход в `respond-{rnd}` или в `fix`-ход `green_checks` (`session is None` при межтранспортной эскалации, `--skip-impl`, либо быстром `--continue` со сменой транспорта)*: функция `build_handoff_head(task, args, base, out_dir, upto_round)` формирует шапку из (а) исходного `{task}`, `{limits}`, `{impl_rules}`, (б) `git diff --stat=120` от `base`, (в) всех отчётов текущего `out_dir` до этого шага (`impl.md`, `prev-checks-0-fix*.md`, `checks-0-fix*.md`, и для каждого завершённого раунда `k <= upto_round` — `respond-{k}.md` и `checks-{k}-fix*.md`, каждый до 12 КБ голова+хвост) и (г) анти-соглашательской установки сверять замечания с ТЗ и кодом и не откатывать обоснованные `REJECTED` без нового доказательства ошибки.
   - В `result.json` и `ledger.jsonl` записывается `impl_transport` (или `None` при `--review-only` без ходов исполнителя). В `finish()` строка сессии в `summary.md` форматируется по `impl_transport`:
     - `"opencode"` (или `None` при старом поведении): `opencode сессия: <sess> (открыть: opencode -s <sess>)`;
     - `"agy"`: `agy сессия: <sess> (открыть: agy --conversation <sess>)`;
     - `"claude"`: `claude сессия: <sess> (открыть: claude --resume <sess>)`.
   - В `RESPOND_PROMPT` загрузка `respond_skill` формулируется нейтрально к клиенту.

5. **Раздельный учёт стоимости исполнителя и ревьюера с сохранением совместимости `stub()` и `spent()`**:
   - В `RUN`, `result.json` и `ledger.jsonl` добавляются `executor_cost_usd` и `review_cost_usd`.
   - `review_claude` прибавляет `cost` в `sink["cost_usd"]` (в `review_dual` сумма `s["cost_usd"]` прибавляется и в `RUN["review_cost_usd"]`, и в `RUN["cost_usd"]`) либо напрямую в `RUN["review_cost_usd"]` и `RUN["cost_usd"]`; `exec_claude` прибавляет `cost` в `RUN["executor_cost_usd"]` и `RUN["cost_usd"]`.
   - В `finish()`: если `RUN["executor_cost_usd"] == 0 and RUN["review_cost_usd"] == 0 and RUN["cost_usd"] > 0` (прямая запись `dl.RUN["cost_usd"] += 0.5` в тестовом `stub()`), `review_cost_usd` полагается равным `RUN["cost_usd"]`, иначе `cost_usd = round(RUN["executor_cost_usd"] + RUN["review_cost_usd"], 3)`.
   - В `llm-loop spent` и `llm-loop stats` сохраняется точный префикс `"запусков: {len(rows)}, потрачено на Claude: ${total_claude:.2f}"` (проверяемый `test_spent_since` на `tests/test_llm_loop.py:569`), а при ненулевом `executor_cost_usd` в журнале следом добавляется скобка `" (исполнитель ${exec_claude:.2f}, ревьюер ${rev_claude:.2f})"` перед `", opencode: $..."`. На старых строках `ledger.jsonl` без `review_cost_usd` весь `cost_usd` относится к `rev_claude`.

## Risks / Trade-offs

- **[Тулчейны в `agy_sandbox = true` / `claude_sandbox = true` падают на записи в `$HOME`-кэши]** → по умолчанию оба ключа `false`; при включении песочница снимается на один запуск через `LLM_LOOP_AGY_SANDBOX=0` / `LLM_LOOP_CLAUDE_SANDBOX=0`, а пост-охрана `check_guards` работает всегда.
- **[Недоступность ОС-песочницы на конкретном хосте]** → `agy` на машинах без поддержки песочницы игнорирует `--sandbox` (поведение самого CLI); задокументировано в `README.md` и `SKILL.md`, а `check_guards` и `permissions.deny` остаются в силе.
- **[Разрастание промпта `HANDOFF_HEAD` / `continue_reports_head`]** → каждый исторический отчёт подрезается до 12 КБ (голова + хвост с путём к полному файлу в `out_dir`).
- **[Смена формата событий `stream-json` в будущих версиях `agy` / `claude`]** → защитный разбор словарей, сохранение полного сырого потока в `<tag>.jsonl` и обязательный `check_guards` в `finally`.

## Migration Plan

1. Сначала завершить реализацию `pipeline-fast-resume`, затем применить `multi-host-executor` к `bin/llm-loop`, `skills/llm-loop*/SKILL.md`, `README.md` и `tests/test_llm_loop.py`.
2. Существующие `.llm-loop.toml`, `~/.config/llm-loop.toml` и старые записи `ledger.jsonl` / `result.json` работают без правок и миграций.
3. Для перевода проекта или машины целиком на `agy` (или `claude`) достаточно задать `impl_model = "agy"`, `review_transport = "agy"`, `epic_transport = "agy"`; откат — вернуть прежнюю строку `impl_model`.
