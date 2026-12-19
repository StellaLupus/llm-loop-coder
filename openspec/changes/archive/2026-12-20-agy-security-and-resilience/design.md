# Design

## Context

Мотивация и статистика по 699 прогонам эпохи 3 описаны в `proposal.md`. Ниже — ключевые технические решения и результаты живого тестирования `agy 1.6.1`, на которые опирается реализация в `bin/llm-loop`.

**Подтверждённые живым тестом факты про `agy 1.6.1`:**
1. Правило `"unsandboxed(*)"` в `--settings` игнорируется на consumer-аккаунтах и печатает 285-байтный `warning:` в stderr на каждый запуск (переполняя срез `err[:500]`).
2. По умолчанию в `agy 1.5.7+` активен `agentMode: "auto"`, а правило `"command(*)"` в `permissions.allow` разрешает выполнение команд **и вне песочницы**: в живом тесте с `allow: ["command(*)"]` и `--sandbox` агент обошёл песочницу и прочитал `~/.gemini/config/config.json`.
3. С настройками `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "proceed-in-sandbox"` **без** `"command(*)"` в `allow` и без `"unsandboxed(*)"`: правки файлов в workspace (`edit_file`) и команды внутри Linux namespace sandbox работают без промптов, а попытка выхода из песочницы жёстко блокируется (`permission check failed for unsandboxed ...`, stderr без warning).
4. При выключенной песочнице с настройками `"agentMode": ""`, `"enableTerminalSandbox": false`, `"toolPermission": "request-review"` и `"command(*)"` в `allow` (без `"unsandboxed(*)"`): правки в workspace (`edit_file`) и `run_command` выполняются без промптов и без warning в stderr, `write_file(...)` из `permissions.deny` жёстко блокируется, а явный `"enableTerminalSandbox": false` гарантирует переопределение глобального `settings.json` при `LLM_LOOP_AGY_SANDBOX=0`.
5. Для read-only ревьюера `agy` с `"allowNonWorkspaceAccess": true`, `"agentMode": ""`, `"enableTerminalSandbox": true`, `"toolPermission": "request-review"`, без `"unsandboxed(*)"`, `allow: [read_file(*), git diff/log/show/status]`: `git status` проходит, а `python3 -c "open('a.txt','w')..."` отклоняется.
6. Для интерактивного оркестратора (`llm-loop epic` на `agy 1.6.1`) официальной заменой устаревшего `unsandboxed(cmd)` является `command(cmd)` в `permissions.allow` (в частности `command(llm-loop)`, `command(git commit)`, `command(git push)`, `command(gh pr)`) вместе с `BypassSandbox: true`.

## Goals / Non-Goals

**Goals:**
- Исключить ложные `SAFETY` от UI-ключей и переформатирования `config.json`/`settings.json`, не ослабляя защиту security/RCE-полей.
- Закрыть обнаруженные пробелы охраны `agy` (`hooks.json`, `mcp_config.json`, `config.json → globalPermissionGrants.allow`, обход `--sandbox` через `command(*)`).
- Сделать `review-1` `SAFETY` прозрачно диагностируемым и дёшево продолжаемым через `--continue`.
- Обеспечить 1 повтор транзиентных сбоев ревьюеров (включая `dual` / `gate_review_models`) с точным разбором ошибок (без повторов на квоте/авторизации/бюджете/`denied_actions`) и потоковым сохранением `<tag>.raw.json`.
- Сохранить возможность `--continue` даже после `SIGKILL` через чекпоинт `state.json` (без задвоения токенов и без потери `rounds`/`review_only`) и построчный `flush` всех `*.jsonl`.

**Non-Goals:**
- Исключение `permissions.allow`, `globalPermissionGrants`, `plugins`, `sidecars`, `statusLine`, `trustedWorkspaces`, `model` из хеша (доказанный риск RCE/privesc при `agy_sandbox = false`).
- Тихая деградация `dual` до одиночного ревьюера при сбое одной стороны.
- Диагностика `denied_actions` в `exec_agy` (вынесена в change `telemetry-and-ergonomics`), промпты связности и батчинг OpenSpec (вынесены в `review-cohesion-and-fast-loop`).

## Decisions

### 1. Fail-closed нормализация JSON-хеша только для двух глобальных путей `agy`
- **Решение**: ввести `_agy_json_norm_kind(logical_path)`, матчинг строго по `Path.home() / ".gemini/config/config.json"` и `Path.home() / ".gemini/antigravity-cli/settings.json"` (и их `.resolve()`). В `protected_digest(p)` при симлинке передавать `norm_path=p` в `file_digest(target, limit=PROTECTED_SYMLINK_MAX_BYTES, norm_path=p)`, чтобы проектные `config.json` из `protected_extra` никогда не нормализовались.
- **Соблюдение `limit`**: в `file_digest()` чтение сырых байтов для JSON-нормализации выполняется чанками с проверкой `total > limit` **до** `json.loads()`, строго соблюдая `PROTECTED_SYMLINK_MAX_BYTES`.
- **Белые списки UI-ключей**:
  - `AGY_CONFIG_BENIGN_USER_SETTINGS = frozenset({"contrast", "enableNotificationsForSpecialEvents"})`
  - `AGY_SETTINGS_BENIGN_KEYS = frozenset({"colorScheme", "lightColorScheme", "darkColorScheme", "showThinking", "usageIndicators", "pickerGrouping", "queuedMessages", "editorMode", "altScreenMode", "verbosity", "seasonalThemesOff", "useTerminalCursor", "clearScrollbackOnResize", "copyOnSelect", "agentViewOnStart"})`
- **Fail-closed**: декодирование `utf-8-sig`; при ошибке JSON или некорректном типе корня/`userSettings` возвращаем `sha256(raw)`. Иначе удаляем только ключи из белого списка и хешируем `json.dumps(..., sort_keys=True, ensure_ascii=False, separators=(",", ":"))`.

### 2. Атрибуция шага и JSON key-diff в `check_guards()` с сохранением обратной совместимости
- **Решение**: расширить сигнатуру `check_guards(head, before, out_dir, step=None, role="executor", json_before=None)` (существующие 3-аргументные вызовы в тестах продолжают работать). `protected_state(skip=None)` по-прежнему возвращает `dict[str, str]`.
- **Граничные случаи `check_guards()` и `protected_json_snapshot()`**:
  1. Перед вызовом `protected_state(skip=out_dir)` внутри `check_guards()` ловить `Stop(EXIT_SAFETY)` (нечитаемый файл, петля симлинков, превышение бюджета), выставляя `RUN["safety_step"] = step` и `RUN["safety_role"] = role` до повторного выброса, чтобы любая `SAFETY`-ветка сохраняла атрибуцию.
  2. Хелпер `protected_json_snapshot(before_keys)` разрешает как абсолютные ключи (`Path(k)`), так и относительные (`ROOT / k`), читает только `.json` файлы ≤ 256 КБ, применяя ту же нормализацию UI-ключей для двух путей `agy`.
  3. Сравнение до глубины 2 строит отображение `{dotted_key: subtree_value}`: если значение на уровне 1 — `dict`, его дочерние ключи записываются как `k1.k2 → полная ветка` (сохраняя полное вложенное значение для глубокого сравнения `before_val != after_val`, так что правка `userSettings.globalPermissionGrants.allow` гарантированно попадает как `userSettings.globalPermissionGrants`).
  4. Если файл в `touched`, но key-diff пуст (например, перенаправлен симлинк на файл с тем же нормализованным JSON) — выводить голый `path` без пустого `(ключи: )`. Иначе — `f"{path} (ключи: {', '.join(changed[:5])})"` или `(невалидный JSON)` / `(создан)` / `(удалён)`.
- В `builtin_protected()` добавить `home / ".gemini/config/hooks.json"` и `home / ".gemini/config/mcp_config.json"`.
- В `agy_mcp_deny()` добавить разбор `home / ".gemini/config/config.json"` → `userSettings.globalPermissionGrants.allow` через тот же fail-closed `_load_mcp_json()` (битый JSON → код 64).

### 3. Профиль песочницы `agy 1.6.1` и правила оркестратора
- **Решение**:
  - `executor_agy_settings()` при `AGY_SANDBOX=True`: `{"agentMode": "", "enableTerminalSandbox": True, "toolPermission": "proceed-in-sandbox", "permissions": {"allow": [read_file(out_dir), read_file(skills), mcp(allow)], "deny": [...]}}` — **без `"command(*)"` и без `"unsandboxed(*)"`**.
  - `executor_agy_settings()` при `AGY_SANDBOX=False`: `{"agentMode": "", "enableTerminalSandbox": False, "toolPermission": "request-review", "permissions": {"allow": ["command(*)", ...], "deny": [...]}}` — без `"unsandboxed(*)"`.
  - `reviewer_agy_settings()`: `{"allowNonWorkspaceAccess": True, "agentMode": "", "enableTerminalSandbox": True, "toolPermission": "request-review", "permissions": {"deny": [... без unsandboxed(*)], "allow": [...]}}`.
  - В `docs/security.md`, `docs/configuration.md`, `skills/llm-loop/SKILL.md` и `skills/llm-loop-epic/SKILL.md`: заменить `unsandboxed(llm-loop)` / `unsandboxed(git)` / `unsandboxed(gh pr)` на `command(llm-loop)` / `command(git commit)` / `command(git push)` / `command(gh pr)` (и `BypassSandbox: true`), а также отразить поведение `agy 1.5.5+/1.6+` на хостах без user namespaces (откат `proceed-in-sandbox` на `request-review`).

### 4. Ретраи ревьюеров, точная диагностика ошибок и потоковый `_agy_raw()`
- **Очистка stderr (`_clean_agy_stderr(err)`)**: удаляет префиксные блоки `warning: ...` (вместе с вложенными строками списка и подсказкой `Fix: ...`) до первой строки `error:` или следующей содержательной строки; fallback — `cleaned or err.strip()`, чтобы warning-only stderr не давал пустой `reason`.
- **Точная диагностика до классификации ретрая**:
  - `review_agy()` / `response_of(data)`: при `status != "SUCCESS"` включать `data.get("error")` (и `denied_actions`, если есть) в `Stop`; при `status == "SUCCESS"` и пустом `response` включать `denied_actions` в `Stop`. Транзиентным «пустым ответом» считается **только** `status == "SUCCESS"` с пустым `response` **без** `denied_actions` и **без** `error` (либо отсутствие `result` без `NON_TRANSIENT_ERR_RE`).
  - `review_claude()`: при `data.get("is_error") or not data.get("result")` включать `data.get("subtype")` и `data.get("errors")` (по аналогии с `exec_claude`), чтобы `error_max_budget_usd` / квота / авторизация гарантированно не уходили в ретрай.
- **Классификация `is_transient_review_error(msg, agent)`**:
  - Отклоняет всё, что матчит `NON_TRANSIENT_ERR_RE` (кроме узкого исключения ниже), а также `denied_actions` и `error_max_budget`.
  - Допускает 1 повтор при: `is_transient_error(msg)`, `FAILED_PRECONDITION`, пустом ответе `status="SUCCESS"` без `denied_actions`/`error`, отсутствии события `result` без `NON_TRANSIENT_ERR_RE` (`"agy: в потоке нет результата:"`), и (только для `agent == "agy"`) `invalid model` / `not recognized`, **только если** в `msg` есть блок `Available models:` с не более чем 2 непустыми строками моделей (подсчёт непустых строк после `Available models:` с разбивкой по строкам/запятым).
- **Механика повтора**:
  - 1 повтор через прерываемое ожидание `RETRY_PAUSE` (в `dual` проверяем `sink.get("cancelled")` в коротком шаге `0.2 с` — при `KeyboardInterrupt` поток завершается немедленно и не запускает процесс после паузы!).
  - Артефакты второй попытки пишутся с суффиксом `-retry` (`<tag>-retry.raw.json`, `<tag>-retry.jsonl`, `<tag>-retry.session.json`), не затирая первую попытку.
  - В `review_opencode()` ретраится **только** первичный вызов `call(prompt, tag)` (после `retire_session` старой сессии новый вызов стартует без `session`); форматный догон `-fmt` **не** ретраится (иначе обратился бы к удалённой сессии).
  - В `metric_sink()` добавить `"retries": 0`; в `review_dual()` сливать `sink["retries"]` в `RUN["retries"]` в `finally`.
- **Потоковый `_agy_raw()`**: читает `proc.stdout` построчно с `open(..., "w", buffering=1)` и `raw.flush()`, отдельным `drain_stderr`-потоком, `heartbeat` (`SILENCE_LOG`) и `threading.Timer(REVIEW_TIMEOUT, ...)`, **сохраняя** `reviewer_child_env(**{TURN_MARK: mark})`, `sink["mark"] = mark`, проверку `sink.get("cancelled")` до запуска и `timed(kind, (RUN if sink is None else sink)["timings"])`.

### 5. Чекпоинт `state.json` и `flush` для выживания при `SIGKILL`
- **Построчный `flush`**: в `_stream_ndjson_turn()` и `opencode()` открывать `<tag>.jsonl` с `buffering=1` и вызывать `raw.flush()` после каждой строки.
- **Атомарный `write_state(out_dir)`**: пишет JSON через временный файл в `out_dir` + `os.replace(tmp, out_dir / "state.json")` с полями: `run_dir`, `head`, `base_tree`, `args`, `review_only`, `rounds`, `session`, `impl_transport`, `impl_models`, `impl_tree`, `impl_agy_usage`, `status: "RUNNING"`.
  - Точки записи: (1) сразу после `RUN["head"]` и `RUN["base_tree"]` в `pipeline()`, (2) в fast-skip ветке `pipeline()` (`bin/llm-loop:3084-3093`) после переноса `session`/`impl_transport`/`impl_tree`/`impl_models`/`_agy_usage_by_conv` из `cont`, (3) при начальном присваивании `session`/`impl_transport` на входе в `opencode`/`exec_agy`/`exec_claude` (`bin/llm-loop:1766-1767, 1879-1881, 2004-2006`) и при первом появлении/смене `(session, impl_transport)` в event-коллбэках, (4) после обновления `_agy_usage_by_conv` в `exec_agy()` (`bin/llm-loop:1972-1976`) на **всех** ходах (включая `impl`, `checks-0-fix*`, `respond-*` и `checks-{rnd}-fix*`) и после обновления `impl_tree` (в `impl` и `checks-0-fix*`), (5) на старте каждого раунда (`RUN["rounds"] = rnd`, чтобы `SIGKILL` в раунде 1 не позволил ложно пропустить `impl` и переиграть `review-1`).
  - В `finish()` после записи `result.json` вызывать `(out_dir / "state.json").unlink(missing_ok=True)`.
- **Восстановление в `read_result(run, allow_state=False)`**:
  - Передавать `allow_state=True` только из `continue_source()`.
  - Фолбэк на `state.json` срабатывает **только** при `FileNotFoundError` на `result.json` (битый `result.json` по-прежнему код 64!). Проверять `isinstance(state, dict)` и `state.get("run_dir") == str(out_dir)`.
  - Синтезировать `prev` со всеми полями из `state.json` (включая `review_only`, `rounds`, `impl_agy_usage`, `head`, `base_tree`, `args`, `session`, `impl_transport`, `impl_models`, `impl_tree`), `status = "INFRA"`, `reason = "запуск прерван аварийно без result.json"`.

## Risks / Trade-offs

- **[Risk]** При `agy_sandbox = true` отсутствие `"command(*)"` на хосте *без* поддержки Linux namespaces приведёт к тому, что `agy` откатится к `request-review` и в headless-режиме отклонит shell-команды. → **Mitigation**: `agy_sandbox` по умолчанию `false`, в `docs/security.md` явно документировано разовое отключение через `LLM_LOOP_AGY_SANDBOX=0` (расширенная диагностика `denied_actions` в `exec_agy` добавляется в 3-м change `telemetry-and-ergonomics`).
- **[Risk]** Автоматический повтор при `invalid model selection` с урезанным `Available models:` (≤ 2) добавит 15 с задержки при реальной опечатке на аккаунте с 1–2 доступными моделями. → **Mitigation**: максимум 1 повтор (15 с) — пренебрежимая цена за спасение 10–20-минутного прогона.
- **[Risk]** Пропуск `impl` после `review-1` `SAFETY` предполагает, что пользователь/оркестратор действительно проверил изменившиеся ключи в `reason` перед `--continue`. → **Mitigation**: в `reason` перечислены конкретные ключи JSON; в `SKILL.md` сохраняется остановка на `SAFETY`; на любых `SAFETY` вне `review-1` пропуск заблокирован.
