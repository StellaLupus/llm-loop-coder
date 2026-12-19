[← README](../README.md) · [Конфигурация](configuration.md) · [Безопасность](security.md) · [Артефакты](artifacts.md) · **A/B** · [Шаблон задания](task-template.md)

# A/B-сравнение моделей исполнителя (`tools/ab_replay.py`)

Инструмент позволяет сравнить модели исполнителя на уже выполненной работе: пункты готового эпика переигрываются другой моделью в отдельном `git worktree` (от базы коммита каждого пункта, с тем же заданием и `--scope`, независимо друг от друга).

```mermaid
flowchart LR
    Commit["Коммиты готового эпика"] --> Replay["Переигровка моделью B (в отдельном worktree)"]
    Commit --> Judge["Слепой судья Claude (случайный порядок diff)"]
    Replay --> Judge
    Judge --> Report["report.md + results.json"]
```

Для каждой пары «исходный запуск / переигровка» считаются метрики: статус, число раундов, ходы исправления проверок, время хода и находки первого ревью.

---

## Запуск

Выполняется из основного репозитория проекта:

```sh
# Все коммиты эпика в диапазоне
tools/ab_replay.py \
  --worktree ../proj-ab \
  --from <коммит перед 1-м пунктом> \
  --to <последний коммит эпика> \
  --model провайдер/модель

# Выборочные пункты (например, где были раунды ревью)
tools/ab_replay.py \
  --worktree ../proj-ab \
  --runs <запуск1>,<запуск2> \
  --model провайдер/модель
```

Результаты (`report.md` и `results.json`) сохраняются в отдельный журнал `~/.local/state/llm-loop-ab/ab-<время>/`.

---

## Мультипроектная A/B-матрица (`tools/ab_matrix.py`)

Для одновременного сравнения нескольких моделей/уровней effort в ролях **исполнителя (`impl`)** и **ревьюера (`review`)** на задачах из разных репозиториев используется `tools/ab_matrix.py` с TOML-манифестом.

Главные отличия от `ab_replay.py`:
- **Мультипроектность и изоляция:** один detached `git worktree` на репозиторий (автосимлинк содержимого gitignored `.venv` / `node_modules` — кеши внутри них делятся с основным репозиторием; отдельный `CARGO_TARGET_DIR` для Rust), изолированный `LLM_LOOP_HOME`, принудительная фиксация `LLM_LOOP_ESCALATE_MODEL = модель кандидата` и `LLM_LOOP_REUSE_GREEN_CHECKS=0`.
- **Поддержка `agy` для ревьюера и судьи:** read-only вызов `agy --sandbox --input-format stream-json --output-format stream-json` с `reviewer_agy_settings()` (плюс `claude` и `opencode`).
- **Отложенное N-way судейство (экономия квоты Claude):** сначала `run` собирает все артефакты и объективные метрики без вызовов судьи, затем `judge` делает **1 слепой N-way вызов на задачу** (вместо `C(N, 2)` парных) и строит таблицу баллов, средних рангов и попарную матрицу побед.

```sh
tools/ab_matrix.py validate suite.toml                       # проверить манифест, коммиты и внешние ссылки
tools/ab_matrix.py run      suite.toml --out <dir>           # сбор данных (--phase impl|review|all, возобновляемо)
tools/ab_matrix.py judge    suite.toml --out <dir> --dry-run # оценить число вызовов и объём промптов судьи
tools/ab_matrix.py judge    suite.toml --out <dir>           # слепое N-way судейство поверх собранных данных
tools/ab_matrix.py report   suite.toml --out <dir>           # пересобрать report.md и summary.json
tools/ab_matrix.py cleanup  suite.toml                       # удалить временные worktree
```

---

## Ограничения

> [!WARNING]
> **Во время серии не меняйте** `bin/` и `skills/` этого репозитория, `.git/config` основного репозитория (переключать ветки можно) и конфиги `opencode` — это защищённые пути, запуск остановится с `SAFETY`.

- Один прогон на пункт и судья того же семейства, что ревьюер: различия в 1–2 пункта — статистический шум.
- Судья оценивает только итоговый diff и тесты не запускает.
