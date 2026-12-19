# Spec Delta

## MODIFIED Requirements

### Requirement: Параллельное независимое ревью
При `review_transport = "dual"` (или при `gate_review_models` из двух моделей на `--review-only`) конвейер SHALL запускать двух ревьюеров параллельно над одним diff и промптом через их настроенные транспорты (`claude`, `opencode` или `agy`) с read-only профилями и без наследования разрешений проекта.

#### Scenario: Оба ревьюера отработали
- **WHEN** запуск с `review_transport = "dual"` (или `--review-only` с парой `gate_review_models`) дошёл до ревью и обе стороны вернули текст
- **THEN** конвейер формирует единое merged-ревью и передаёт его в разбор вердикта и исполнителю; сырые потоки и тексты обеих сторон сохранены в артефактах запуска раздельно

#### Scenario: Исполнитель не видит раздельных ревью
- **WHEN** исполнитель получает ревью в раунде ответа
- **THEN** он получает merged-ревью с единой нумерацией находок, а не два отдельных текста

### Requirement: Конфигурация dual-транспорта
Ключ `review_models` (перекрываемый `LLM_LOOP_REVIEW_MODELS`) SHALL содержать ровно две различные спецификации формата `claude[:модель]`, `agy[:модель]`, `opencode:провайдер/модель` или `провайдер/модель`; `review_transport = "dual"` без корректного `review_models` SHALL давать код 64. Умолчание `review_transport = "claude"` и одиночные транспорты SHALL работать без изменений.

#### Scenario: Опечатка или одна модель
- **WHEN** `review_transport = "dual"`, а `review_models` содержит одну модель, дубликаты или некорректную спецификацию
- **THEN** запуск отказывает с кодом 64 и понятным сообщением

#### Scenario: Старый конфиг без новых ключей
- **WHEN** проект настроен как раньше (`review_transport` не задан)
- **THEN** ревью идёт через `claude -p`, поведение не меняется

## ADDED Requirements

### Requirement: Эскалация ревьюера для гейтов через gate_review_models
Ключ `gate_review_models` (по умолчанию `[]`, перекрываемый `LLM_LOOP_GATE_REVIEW_MODELS`, пустая строка сбрасывает) SHALL принимать 1 спецификацию или ровно 2 различные спецификации ревьюера и применяться на всех `--review-only` запусках (включая цепочки `--after`), не влияя на обычные задачи; невалидное значение SHALL давать код 64.

#### Scenario: Эскалация --review-only на dual и разовый сброс через env
- **WHEN** в конфиге задан `review_transport = "agy"`, `review_model = "gemini-helium-xhigh"` и `gate_review_models = ["agy:gemini-helium-xhigh", "agy:gemini-4-neon-high"]`
- **THEN** обычные задачи ревьюит одиночный `gemini-helium-xhigh`, а любой `--review-only` (включая `--after`) — параллельная пара; при `LLM_LOOP_GATE_REVIEW_MODELS=""` гейт возвращается к обычному одиночному ревьюеру
