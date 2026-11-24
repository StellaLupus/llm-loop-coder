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
| 3 (ревьюер C) | Ревьюер тоже через opencode (`review_transport = "opencode"`, модель другого семейства — GLM-5.3) | **реализовано 24.11**; смоук на реальном diff, полный A/B желателен до боевого эпика |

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

## Этап 3 — ревьюер через opencode (реализовано 24.11)

Ключ `review_transport = "opencode"` + `review_model = "провайдер/модель"` (валидация: опечатка транспорта
и модель без «/» — код 64). Ревью и валидация идут через `opencode run --standalone --archived`
с read-only конфигом `reviewer_config()` (deny `edit *`, deny `bash *` + allow `git diff/log/show/status *`,
deny MCP/execute/question/subagent/task/webfetch/websearch/opencode_worktree_*/opencode_session_*).
Ход под охраной `check_guards` (HEAD + хеши защищённых путей), как у исполнителя; сбой связи — INFRA
с удалением прерванной сессии. `opencode()` параметризован (`config`, `timeout`, `executor=False`):
сессия и метрики исполнителя не затираются, `restore_session` игнорирует `review-*/validate-*.session.json`.
Не-Claude модели могут забыть итоговые строки — один догон `REVIEW_FMT_NUDGE` в той же сессии
(честный `COVERAGE: partial` догона не получает). Учёт: `step-finish` cost/tokens всех ходов opencode
в `result.json`/ledger (`opencode_cost_usd`, `tokens`), `spent`/`stats` показывают Claude + opencode;
у подписки cost=0. `review_budget_usd` действует только для транспорта claude; для opencode потолок —
`claude_timeout`. Судья `ab_replay.py` остаётся на Claude.

Модель ревьюера — **другого семейства, чем исполнитель**: qwen-исполнитель + `alibaba-token-plan/glm-5.3`
(1M контекст, выход 131k, reasoning; в каталоге Token Plan cost=0). Смоук-тест на реальном diff tasklerq
(0019 5.2, 26 КБ, 24.11): **пройден** — skill загружен, diff прочитан целиком, 48 read-инструментов
(24 read / 21 grep / 2 glob), ни одной правки; формат идеален (`COVERAGE: full`, `NONBLOCKING: F1,F2,F3`,
`VERDICT: APPROVE`); 3 находки (nit/nit/minor) с file:line и доказательствами из кода (комментарий
про запас суток, хрупкость тест-хелпера без LIMIT 1, расхождение спеки и реализации). Время ~12 мин
против медианы Sonnet 1–1.3 мин: `claude_timeout` поднят до 2400 с; гейты держать цепочкой ≤120 КБ.
Полный A/B против Sonnet на прошлых diff с «посеянными» багами и судьёй третьего семейства —
желателен до боевого эпика.

**A/B ревьюера проведён 24.11** (`tools/review_ab.py`, без шага исправления): 6 пунктов tasklerq
(8/13/30/46/57/96 КБ; пятый — с 2 раундами, первое ревью CHANGES_REQUESTED). База — уже сделанные
Sonnet-ревью из журнала; новые стороны читали тот же `diff-0.patch` в worktree на коммите пункта.
Судья — `qwen4-max-preview` (третье семейство), слепое сравнение с проверкой находок по коду.
Журналы: `~/.local/state/llm-loop-ab/review-ab-20261124-154229` (GLM), `review-ab-20261124-164433` (Kimi).

| Метрика | Sonnet 5.5 (база) | GLM-5.3 | Kimi K3.1 Pro |
|---|---|---|---|
| Победы судьи (из 6) | 4 и 5 | 2 | 1 |
| Формат COVERAGE+VERDICT | 6/6 | 6/6 | 6/6 |
| major найдено | 1 (item5; item6 пропущен) | 0 | **1 (item6, подтверждён)** |
| minor / nit | 11 / 13 | 3 / 13 | 3 / 0 |
| Ложные находки | 1 | 1 | **0** |
| Медиана времени | 66 с | 512 с | 328 с |

**Методологическая ошибка первой версии (исправлена 24.11 вечером):** пункт 5 прошёл 2 раунда,
`diff-0.patch` снят ДО исправлений, а worktree первой версии стоял на финальном коммите ПОСле —
ревьюеры видели уже исправленный окружающий код. Из-за этого GLM и Kimi в первом прогоне «нашли»
major пункта 5 (ложный сигнал загрязнённого дерева), а судья GLM по Qwen-серии объявил находки
Sonnet ложными. Инструмент исправлен: worktree = **родитель + `git apply diff-0.patch`** (точное
состояние первого ревью), `reset_to --force`. Пункт 5 переигран всеми ревьюерами на честном дереве
(`fix5-glm`, `fix5-kimi`, `fix5-qwen`): **GLM, Kimi и Qwen дали APPROVE** (major занижен до minor
или пропущен), и только Sonnet дал верный CHANGES_REQUESTED с подтверждённым major (`owner.rs:145`
пишет `admin_recovery_issued` — событие восстановления — при выпуске claim-ссылки; design.md:194-197
резервирует его за recovery, задание предписывает «нужно решение»). Судья по всем трём — base (Sonnet),
high. Вывод: находки вероятностны, а major пункта 5 на честном дереве не поймал ни один подписочный
ревьюер поодиночке.

Ключевой факт (пункт 6, 0019 3.2): **Kimi единственный нашёл подтверждённый major** — конец события
в сводке вычисляется из текущего состояния, а не из снимка (`snapshot_event_when`, spec.md:46 «время
на момент доставки»); исполнитель молча сузил требование и отметил чекбокс. Sonnet и GLM дали APPROVE
с «расхождений со спекой нет». Судья подтвердил по спеке и коду (high) и потребовал «нужно решение».
При этом Kimi пропускает большинство minor-находок Sonnet (recall на мелочах низкий), GLM — часть.

Вывод: на подписке **Kimi K3.1 Pro — снайпер по spec-major** (0 ложных, 0 нитов, единственный поймал
item6), но recall на minor низкий и major пункта 5 на честном дереве он, как и GLM/Qwen, пропустил.
GLM-5.3 — сбалансированная альтернатива с большим recall на minor, без 5-часовых окон квоты.
**Выбран парный ревьюер (dual) Kimi ∥ GLM** (`review_transport="dual"`, реализован в change
`dual-reviewer`): OR-вердикт компенсирует пропуск major одним (item6), сквозная нумерация с пометкой
«подтверждено двумя», dual-валидация PASS=оба, отказ стороны → INFRA без тихой деградации (ждать
сброса квоты Kimi и `--continue`). Ограничение: общее занижение severity обоими (item5) OR не лечит —
там верен только Sonnet; если Claude-подписка доступна, гибрид с Sonnet-ревьюером надёжнее.
Ограничения замера: 6 пунктов, один прогон, один судья; различия в 1–2 пункта — шум; находки
вероятностны (GLM занизил item5 major во втором прогоне). «Посеянные» баги — следующий шаг для
замера recall/precision.

**Effort max не помогает** (прогон 4 пунктов 24.11, дальше — 5-часовая квота Kimi, допрогон отменён):
находки 0/0/1/0 против 0/0/0/0 на high, reasoning-токенов до 4888 против 2990, судья Sonnet 4/4 (high).
Профиль Kimi устойчив к effort: снайпер по major, minor не видит. У Kimi ForCoding есть **5-часовое окно
квоты** (как у подписки Claude) — per-item dual на длинном эпике упрётся в него; у Token Plan окон нет.

**Union Kimi(high)+GLM против Sonnet** (`union-ab-20261124-185723`, слияние уже собранных ревью,
сквозная нумерация, вердикт OR, судья qwen-preview): **2:2 при 2 ничьих** (ничьи 1, 2; Sonnet 3, 4;
union 5, 6). Пункт 6 — union CHANGES_REQUESTED за счёт Kimi (spec-major `snapshot_event_when`, high):
OR-компенсация работает, когда major ловит хотя бы одна сторона. **Пункт 5 (исправленный):** обе
стороны APPROVE (major занижен до minor у обоих), union APPROVE — **преждевременный вердикт**; судья
всего лишь medium отдал union за широту (доп. поведенческая находка мёртвого guard `bot_username`,
которую Sonnet пропустил), но по протоколу задачи верен Sonnet (CHANGES_REQUESTED + «нужно решение»).
**Ограничение OR:** когда major занижают ОБА ревьюера, объединение даёт неверный APPROVE — пара
компенсирует пропуск одного, но не общее занижение severity. Одинаковые находки двух ревьюеров —
сигнал достоверности (в боевом слиянии помечать «подтверждено двумя», не считать дважды).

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
| Ревьюер | dual: Kimi K3.1 Pro ∥ GLM-5.3 (Claude недоступен) | claude-sonnet-5-5 если вернётся подписка; одиночный GLM-5.3 при исчерпании квоты Kimi |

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