# План: llm-loop epic на alibaba-token-plan/qwen4-max

Основание: анализ кода конвейера, сравнение opencode/Claude Code и исследование моделей (три подагента,
24.11.2026), проверенные факты — официальный changelog Token Plan, каталог models.dev, документация
Alibaba Cloud Model Studio «Claude Code», документация opencode v2.4.1.

## Цель

Прогонять эпик (оркестратор + исполнитель) на модели `qwen4-max` подписки Alibaba Token Plan,
сохранив независимое ревью. Ревьюер остаётся `claude -p` Sonnet: он проверен 400+ запусками,
не зависит от семейства qwen и даёт работающий учёт расходов.

## Срочное: preview снят 25.11.2026

- `qwen4-max-preview` выведен из строя 25.11.2026 в 24:00 UTC+8 (официальный changelog Token Plan).
- GA `qwen4-max` в Token Plan с 16.11 (Individual и Team), но в каталоге models.dev у
  `alibaba-token-plan` его ещё нет (preview убрали, GA не добавили).
- GA тратит кредиты по полной ставке против 20% у preview (ночью 8%) — расход ~×5.
- **Сделано (этап 0, 24.11):** GA объявлен вручную в `~/.config/opencode/opencode.json` →
  `providers["alibaba-token-plan"].models["qwen4-max"]` (лимиты 1M/262144, cost 0 — подписка);
  проверено живым запросом (`opencode run -m alibaba-token-plan/qwen4-max` → OK).
  Бэкап конфига: `opencode.json.bak-qwen4max`. Когда каталог подтянет GA сам, объявление можно убрать.
  `impl_model` в tasklerq переведён на GA. Альтернатива при нехватке кредитов/скорости:
  `impl_model = deepseek-v4.1-flash` + `escalate_model = alibaba-token-plan/qwen4-max`.

## Архитектура: поэтапно, не «или-или»

У Alibaba есть **официальный Anthropic-совместимый эндпоинт Token Plan**
(`https://token-plan.ap-southeast-1.maas.aliyuncs.com/apps/anthropic`, документация Model Studio
«Claude Code», обновлена 23.11): Claude Code работает с qwen4-max без прокси, через
`ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN`. Все возможности эпик-skill имеют штатные эквиваленты
в opencode v2.4.1 (question, фоновый shell с уведомлением, skills из `~/.claude/skills`, префиксные
разрешения, автокомпакция, `--continue`, доступ к журналу вне проекта). Поэтому:

| Этап | Архитектура | Статус |
|---|---|---|
| 0 | GA-модель вместо preview | **сделано 24.11** |
| 1 (пилот D) | Оркестратор Claude Code + qwen4-max через официальный эндпоинт; ревьюер `claude -p` Sonnet | **реализовано 24.11**, пилот за пользователем |
| 2 (целевая B) | Оркестратор opencode TUI + qwen4-max; ревьюер остаётся `claude -p` | план ниже |
| 3 (опционально C) | Ревьюер тоже через opencode (другое семейство, напр. GLM-5.3) | только после A/B ревьюера |

Почему не полный перенос (C) сейчас: независимость и качество Sonnet-ревью проверены; учёт расходов
завязан на `total_cost_usd`; USD-бюджета в opencode нет; качество ревью не-Claude моделей не проверено.

## Этап 1 — пилот D (реализовано)

Доработки `bin/llm-loop`:

1. Новый ключ `epic_endpoint` (`""` — обычный Claude, `"token-plan"` — эндпоинт Alibaba; опечатка — код 64).
2. `epic()` с `epic_endpoint = "token-plan"` добавляет **только сессии оркестатора** env-профиль
   (рецепт Alibaba): `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_MODEL=auto`,
   `ANTHROPIC_DEFAULT_HAIKU_MODEL=qwen3.6-flash`, `ANTHROPIC_DEFAULT_SONNET_MODEL=qwen3.8-flash`,
   `ANTHROPIC_DEFAULT_OPUS_MODEL=<epic_model или qwen4-max>`, `CLAUDE_CODE_SUBAGENT_MODEL=auto`,
   `CLAUDE_CODE_MAX_CONTEXT_TOKENS=983616`, `CLAUDE_CODE_MAX_OUTPUT_TOKENS=131072`;
   claude запускается с `--model opus` (алиас маппится на модель плана).
   Порог автосжатия (`epic_compact_window`) и `--settings autoCompactEnabled` работают как раньше.
3. Ключ: env `TOKEN_PLAN_API_KEY`, иначе хранилище opencode (`opencode.db`, таблица `credential`,
   `integration_id='alibaba-token-plan'`, JSON `{type:"key", key}`). Ключ не печатается. Нет ключа — код 64.
4. `child_env()` при включённом `epic_endpoint` снимает `ANTHROPIC_*` и `CLAUDE_CODE_SUBAGENT_MODEL`,
   `CLAUDE_CODE_MAX_CONTEXT_TOKENS`, `CLAUDE_CODE_MAX_OUTPUT_TOKENS` со всех дочерних процессов:
   **ревьюер, исполнитель и проверки не наследуют профиль** — ревьюер остаётся Claude на подписке
   пользователя (независимость семейства и учёт расходов). Без `epic_endpoint` поведение прежнее.
5. Профиль эндпоинта не задавайте через env-блок `~/.claude/settings.json`: claude применяет его внутри
   себя, мимо снятия. Глобальный shell-экспорт `ANTHROPIC_*` снимается с дочерних процессов при включённом
   `epic_endpoint` (и по факту профиля в окружении); без эндпоинта доходит до ревьюера, как и раньше.

Ограничения пилота D (принять осознанно):
- Anthropic не поддерживает роутинг Claude Code на не-Claude модели — конфигурация живёт на стыке
  двух вендоров и может сломаться на обновлении CC.
- Телефонный PushNotification недоступен (API-ключ + кастомный base URL): Notification hook с ntfy
  или desktop-уведомления.
- `/usage` оркестратора показывает фантомные $ (не-Anthropic модели прайсятся по Opus-ставкам);
  реальный расход — кредиты в консоли Token Plan. Конвейерный учёт (`spent`) не затронут: ревьюер на подписке.
- ToS Token Plan: «только интерактивные coding/agent-инструменты». Автономный эпик — серая зона;
  старт эпиком человеком сохраняется. Для полностью безнадзорной автоматизации — pay-as-you-go API.

**Пилот:** эпик 3–5 пунктов на qwen4-max-оркестраторе. Замерить: дисциплина после компакции
(перечитывание skill + epic.md), расход кредитов в консоли, поведение кеша на 1M-окне, retries,
качество арбитража. Критерий успеха: эпик доходит до конца без нарушений стоп-правил.

## Этап 2 — целевая B (opencode-оркестратор, ~2–4 дня)

1. `epic()`: вариант `exec opencode` (TUI) с `OPENCODE_CONFIG_CONTENT`: `model`,
   `compaction.buffer` ≈ окно−200k (для 1M ~800k; семантика — доля окна, не абсолютный порог),
   allow-правила `shell` (`llm-loop *`, `git commit *`, `git push origin <префикс>/*`, `gh pr *`),
   `agents.compaction.model` на дешёвый flash. `--continue` → `opencode -c`; skill — командой
   `~/.config/opencode/commands/llm-loop-epic.md` с `$ARGUMENTS`. `--add-dir` не нужен
   (`external_directory` allow по умолчанию). Новый ключ `epic_host = "claude"|"opencode"`.
2. Адаптация epic-skill (~15–20 мест): AskUserQuestion→`question`, PushNotification→ntfy-плагин
   (`opencode-ntfy-with-questions`), блок проверки автосжатия→конфиг compaction, синтаксис разрешений,
   `/autocompact`→`/compact`, PR-footer, предупреждения про `.claude/settings.local.json`→одобрения в БД
   opencode (вне защищённых путей — меньше ложных SAFETY).
3. Ревьюер, `spent`/`stats`, SAFETY-контур, исполнитель — без изменений.
4. Тесты: +4–6 epic-opencode, claude-тесты сохранить.

Преимущества B: нативный провайдер (нет unsupported-конфигурации), одобрения не пишут в защищённые
пути, нагрузка оркестратора уходит с 5-часовых лимитов Claude на месячные кредиты Token Plan.

## Этап 3 — опционально C (ревьюер через opencode, только после A/B)

Ключ `review_transport`; `reviewer_config()` с V2-правами (deny `edit *`, deny `shell *` + allow
`git diff/log/show/status *`, deny `execute/question/subagent/webfetch/websearch/MCP_*`);
переиспользование `opencode()` с параметрами (не затирать `RUN["session"]`, метрики исполнителя, фон;
фильтр `restore_session`); охрана `check_guards` вокруг хода ревьюера; форматный догон за
COVERAGE/VERDICT (аналог `FINDINGS_NUDGE`); парсинг `step-finish` cost/tokens; `review_budget_usd` →
лимит шагов/токенов. ~150–250 строк, ~30–40 тестов правок + 15–20 новых. Судья `ab_replay.py`
тоже Claude-привязан. Модель ревьюера — другого семейства, чем исполнитель (кандидат GLM-5.3, 1M окно);
A/B против Sonnet на прошлых diff с «посеянными» багами, судья третьего семейства.

## Сквозные доработки (полезны независимо от этапа)

1. Учёт токенов исполнителя из `step-finish` (сейчас не учитывается вообще; у подписки cost=0):
   `spent`/`stats` — нейтральная формулировка + токены + API-эквивалент по прайсу каталога.
2. `read_coverage` (roadmap §2): проверяемое покрытие ревью по журналу Read-вызовов вместо самоотчёта.
3. INFRA при исчерпании кредитов («Insufficient balance» уже случался 2 раза): распознавать и
   останавливаться с понятным сообщением. После GA риск растёт (×5 расход).
4. Таймауты: qwen в 1,4–1,6× медленнее — проверить `claude_timeout`/`turn_timeout` на больших гейтах.
5. Миграция `executor_config` V1→V2 permissions (compat может исчезнуть в будущих opencode).
6. `install.sh`: проверка `claude` в PATH — необязательная при opencode-режиме.

## Модели

| Роль | Рекомендация | Запасной |
|---|---|---|
| Оркестратор | qwen4-max GA (после пилота) | Claude Opus 5.5 / Sonnet 5.5 |
| Исполнитель | qwen4-max GA или deepseek-v4.1-flash | эскалация deepseek→qwen с раунда 2 |
| Ревьюер | claude-sonnet-5-5 (оставить) | Opus 5.5 для спорных гейтов; GLM-5.3 после A/B в сценарии C |

Обоснование: qwen4-max — 1M контекст, лучший Agents' Last Exam (46.7 > Opus 43.4), русский подтверждён
15 запусками и сессией-оркестратором; слабости — терминальная агентика (TB4 48.5 vs Opus 59–66)
и медлительность. Ревьюер другого семейства, чем исполнитель — защита от общих слепых зон
и self-preference bias (наблюдался в A/B судьи).

## Экономика и лимиты

- Token Plan: месячные кредиты, 5-часовых окон нет (недельный лимит убран 22.09). Lite 20k — впритык
  на эпик 30–70 запусков, Standard 80k — комфортно, Pro 200k — с запасом. Конверсия кредитов
  не опубликована — замерять в консоли на пилоте.
- Claude-подписка: при ревьюере-only нагрузка мала → 5-часовой лимит почти не останавливает эпик.
- Оценка эпика 30–70 запусков по list-ценам qwen4-max: ~$35–100 ≈ 14–40 тыс. кредитов.

## Что проверить эмпирически

1. Пилот D: 3–5 пунктов, дисциплина/кредиты/кеш/компакция (см. выше).
2. A/B ревьюеров (для этапа 3): Sonnet vs qwen4-max vs glm-5.3 на одних diff, судья третьего
   семейства + посеянные баги, `read_coverage` на гейте 300 КБ, время против `claude_timeout` 1200 с.
3. Стабильность формата VERDICT/NONBLOCKING/COVERAGE у не-Claude ревьюеров.
4. Расход кредитов за запуск в консоли Token Plan → бюджет эпика и выбор тира.