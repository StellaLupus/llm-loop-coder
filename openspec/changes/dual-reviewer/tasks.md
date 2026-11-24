# Tasks

## 1. Конфиг и слияние (чистые функции)

- [ ] 1.1 Тесты `merge_reviews(a, b, mode)`: вердикт OR (review) / PASS=оба (validate); покрытие худшее (partial/нет строки → OPEN-причина) только для review, для validate покрытие не проверяется; сквозная перенумерация находок B за max(F-id) A; пометка «подтверждено двумя» при пересечении file:line в блоках `finding_text`; объединение NONBLOCKING (review) / OPEN_FINDINGS (validate) со сдвигом; **merged-текст заканчивается синтезированными строками формата** — `last_verdict`/`coverage_gap`/`parse_ids` на merged возвращают OR/худшее/объединение, а не значения стороны B; оба APPROVE/full → APPROVE/full
- [ ] 1.2 Реализовать `merge_reviews(a, b, mode)` (чистая функция, использует last_verdict/coverage_gap/parse_ids/finding_text), тесты 1.1 зелёные
- [ ] 1.3 Тесты валидации конфига: `review_transport="dual"` требует `review_models` ровно из 2 различных `провайдер/модель` (одна модель, дубликаты, без «/», пустой список → 64); умолчания claude/одиночный opencode не меняются; реализовать ключ `review_models` в DEFAULTS/load_config/apply_config

## 2. Параллельный ход ревьюера

- [ ] 2.1 Параметр `sink` у `opencode()`: при заданном sink стоимость/токены step-finish **и `timed(kind)`** копятся в него, а не в RUN; тесты на накопление и неизменность RUN (включая `RUN["timings"]`)
- [ ] 2.2 Рефактор `review_opencode(prompt, out_dir, tag, model=None, guards=True)` (или side-helper): модель стороны передаётся, per-side охрана отключается. `review_dual(prompt, out_dir, tag)`: два потока opencode(executor=False, config=REVIEWER_CONFIG, timeout=CLAUDE_TIMEOUT, теги `<tag>-a/b`, модели REVIEW_MODELS, sink на сторону), замер wall пары один раз, слияние sink→RUN после join, охрана head/protected_state до старта и check_guards после обеих в finally; KeyboardInterrupt во время join гасит оба TURN_MARK и retire сессий. Тесты на fake-бинарях: обе успешны, отказ одной (INFRA с причиной и стороной, квотная ошибка в тексте), защищённое тронуто → SAFETY, commit стороны → SAFETY, прерывание → оба процесса убиты, сессии не затирают сессию исполнителя
- [ ] 2.3 Ветка `REVIEW_TRANSPORT=="dual"` в `claude()` → review_dual; форматный догон per-side до слияния; интеграционный тест: полный конвейер PASS с dual-ревьюером (fake-бинари ветвятся по -m)

## 3. Dual-валидация

- [ ] 3.1 Валидация раунда обеими моделями (теги `validate-N-a/b`, `merge_reviews(mode="validate")`): passed = rc==0 и merged VERDICT==PASS (оба PASS), OPEN_FINDINGS — объединение со сдвигом, покрытие не проверяется; тесты: один FAIL → раунд не закрыт и находка уходит дальше, оба PASS → закрыт, отсутствие COVERAGE у валидатора не даёт OPEN

## 4. Артефакты и метрики

- [ ] 4.1 Артефакты сторон `<tag>-a/b.jsonl/.md` + merged `<tag>.md`; `review_sides` в result.json (модель, вердикт, покрытие, время, токены стороны), `timings.review` = wall пары (не сумма), токены/стоимость в ledger — сумма сторон; `leftovers()` исключает per-side `-a/-b`/`-fmt` из glob `validate-*.md`; тесты на поля, сумму и wall

## 5. Документация и skill

- [ ] 5.1 README: транспорт dual, ключ review_models, слияние, поведение при отказе/квоте, время = max(сторон); CONFIG_TEMPLATE с примером пары
- [ ] 5.2 skills/llm-loop и llm-loop-epic: пара моделей другого семейства, чем исполнитель; квотный INFRA стороны — технический перерыв: распознать по тексту причины (429/quota/rate limit/insufficient_quota), ждать сброса окна и `--continue`, не звать человека сразу; прочий INFRA — человек; merged-ревью для разбора находок

## 6. Верификация

- [ ] 6.1 `make test` полностью зелёный (существующие + новые); детерминированный смоук слияния на реальных текстах Kimi/GLM пункта 6 из A/B (`~/.local/state/llm-loop-ab/`): merged-вердикт CHANGES_REQUESTED за счёт стороны Kimi, перенумерация и пометка дублей корректны; живой смоук dual на реальном diff — опционально, вердикт модели вероятностен и не ассертится
- [ ] 6.2 Конфиг tasklerq: `review_transport="dual"`, `review_models=["kimi-code-plan-global/k3.1-pro","alibaba-token-plan/glm-5.3"]` (после сброса квоты Kimi); пробный запуск `llm-loop run` на тестовой задаче

## Workflow follow-up

- Архивировать change (`openspec archive dual-reviewer`) после выполнения всех задач и синка спек
- Закоммитить реализацию по запросу пользователя (без Co-Authored-By)
