# Design

## Context

См. `proposal.md` — мотивация на данных запусков `tasklerq`. Текущий поток `pipeline()` в `bin/llm-loop`:
1. Если `not args.skip_impl`: вызывает `turn(IMPL_PROMPT, ...)` (при `--continue` — с `CONTINUE_HEAD`), пишет `impl.md` и `check_scope`.
2. Перед `review-1`: вызывает `green_run_for(snapshot_tree())` **только при `args.review_only and REUSE_GREEN_CHECKS`**, иначе всегда запускает `green_checks`. Если `rc != 0 and session`, останавливается в `OPEN` («ревью не запускалось»).
3. В цикле раундов `1..args.rounds`: после `green_checks` запускает валидатор даже при `rc != 0`.

## Goals / Non-Goals

**Goals:**
- Свести к двум ортогональным инвариантам пропуск лишнего `impl` и переиспользование зелёных проверок без сериализации промежуточного состояния раундов.
- Исключить вызов валидаторов в раунде при `rc != 0`.
- Полная обратная совместимость с `result.json` прежних версий.

**Non-Goals:**
- Возобновление с середины раунда ответа (`respond-2` без `review-1`) — раунды редки (1–3 за эпик), а свежий `review-1` по полному diff проще и надёжнее.
- Кеширование частичных проверок внутри `green_checks` во время `fix`-ходов (там дерево меняется на каждом ходе, совпадения не бывает).

## Decisions

1. **Поле `impl_tree` и предикат `can_skip_impl_on_continue(prev_dir, prev, args, cur_tree)`**:
   - Сразу после штатного завершения `turn(..., "impl", ...)` и `check_scope` записывается `RUN["impl_tree"] = snapshot_tree()` (попадает в `result.json` аддитивно). Также при каждом штатном исправлении в `green_checks(..., "checks-0", ...)` `RUN["impl_tree"]` обновляется до актуального снимка дерева после `fix`-хода, чтобы таймаут проверок после `checks-0-fix1` (как в `20261124-060118`) тоже продолжался без холостого `impl`.
   - Предикат быстрого продолжения возвращает `True`, когда выполняются все условия:
     - `cont is not None` и `not args.note`;
     - `prev.get("status") == "INFRA"` и `prev.get("rounds", 0) == 0`;
     - `bool(prev.get("session"))`, `(prev_dir / "impl.md").is_file()` и в `prev_dir` нет файлов прерванных сессий исполнителя (`*.session.json`, кроме `review-*` и `validate-*` — то же правило фильтрации, что в `restore_session()`, покрывающее `impl*`, `checks-0-fix*` и их `-retry`/`-bg`);
     - `expected_tree = prev.get("impl_tree") or prev.get("checks_tree")` непусто и `cur_tree == expected_tree` (`checks_tree` работает как fallback только при отсутствии `impl_tree` в старых `result.json`).
   - При `True` шаг `turn(IMPL_PROMPT)` пропускается: `session = prev["session"]`, `RUN["session"] = session`, `RUN["impl_tree"] = cur_tree`, `RUN["impl_models"] = list(prev.get("impl_models") or [])`, `report = write(out_dir, "impl.md", (prev_dir / "impl.md").read_text())` (иначе `report` остался бы заглушкой `"(исполнитель отчёта не давал)"`), а все отчёты доревьюшных исправлений из `prev_dir`, подходящие под `(?:prev-)*checks-0-fix(\d+)\.md`, сортируются хронологически по ключу `(-p.name.count("prev-"), int(fix_num))` (более старые запуски с большим числом префиксов `prev-` идут первыми), копируются в `out_dir / f"prev-{p.name}"` и добавляются к `report` через `fixed(prev_notes)` — чтобы артефакты нового запуска были самодостаточны, новый `green_checks(..., "checks-0", ...)` не затирал отчёты прежнего запуска, а цепочка из двух и более быстрых `--continue` (например, таймаут проверок → квотный `INFRA` ревью → повторный `--continue`) не теряла `prev-checks-0-fix*.md`. После этого выполняется `check_scope(base, args)`.
   - *Альтернатива*: пропускать `impl` и для `SAFETY` или с `--note`. Отклонена: при `--note` человек или арбитр передаёт новые указания исполнителю, а `SAFETY` чаще всего прерывает сам ход исполнителя.

2. **Снятие ограничения `args.review_only` с `reuse_green_checks` и жизненный цикл `checks_reused_from`**:
   - В `pipeline()` условие `if args.review_only and REUSE_GREEN_CHECKS` заменяется на `if REUSE_GREEN_CHECKS`. В `stats()` подпись метрики `гейтов без повтора проверок` обновляется на `запусков без повтора проверок` (сумма считается по всем `timed_rows` с непустым `checks_reused_from`), а комментарии/докстринги в `bin/llm-loop` (`DEFAULT_CONFIG`, `fresh_run`, `green_run_for`, `reuse_checks`) отвязываются от одних только гейтов.
   - `green_run_for(tree)` уже сверяет криптографический хеш git-дерева (`r["checks_tree"] == tree`), точное совпадение строки `check_cmd`, `checks_rc == 0` и наличие файла лога. Это делает переиспользование безопасным для `--review-only`, `--skip-impl`, быстрого `--continue` и даже обычного `run`, если исполнитель выдал идентичное дерево.
   - `checks_reused_from` отражает источник **итогового** `checks_tree`/`checks_log` запуска: непосредственно **перед** каждым реальным вызовом `checks(out_dir, name)` внутри `green_checks()` выполняется атомарный сброс `RUN.update(checks_rc=None, checks_tree=None, checks_log=None, checks_reused_from=None)` (след о начальном переиспользовании `checks-0` сохраняется в заголовке файла `checks-0.log`). Сброс всех четырёх полей до старта `checks()` закрывает оба случая: (а) после правок в раунде и реальных зелёных `checks-1` следующий запуск C сошлётся на B вместо A и корректно добавит заголовок переиспользования; (б) если `checks-1` упадёт по `CheckTimeout → Stop(EXIT_INFRA)` или сигналу до возврата из `checks()`, в `result.json` запуска B не останутся устаревшие `checks_tree = T0, checks_rc = 0, checks_log = "checks-0.log"` при `checks_reused_from = null`, из-за которых следующий запуск C на дереве `T0` ошибочно взял бы B вместо A и продублировал заголовок в `checks-0.log`.
   - При сбое на ревью (`20261126-015526`) решения D1 и D2 складываются автоматически: D1 пропускает `impl`, D2 находит `checks_tree` упавшего запуска и пропускает `checks-0`, сохраняя `session` исполнителя для возможного `respond-1`.

3. **Отсечка валидации раунда при `rc != 0`**:
   - В цикле раундов сразу после `rc, tail, session, notes = green_checks(...)` и `report += fixed(notes)`: если `rc != 0`, выставляется `RUN["open_findings"] = [f"проверки красные (раунд {rnd})"]` и выбрасывается `Stop(EXIT_OPEN, f"проверки красные (код {rc}) после раунда {rnd} и ходов исправления: {len(notes)}; валидация не запускалась, см. checks-{rnd}*.log; нужен человек")`.
   - *Альтернатива*: переходить на раунд `rnd + 1` без валидации. Отклонена: исполнитель уже получил `1 + check_fix_turns` попыток починить сборку/тесты в этом раунде; ещё один раунд ответа на старое ревью без нового лога проверок дублировал бы работу `green_checks`.

## Risks / Trade-offs

- **[Нестабильные внешние тесты (date-bomb при смене суток)]** → поведение совпадает с существующим гейтовым `reuse_green_checks` и при необходимости отключается `reuse_green_checks = false` в `.llm-loop.toml`.
- **[Старые `result.json` без `impl_tree`]** → если прежний запуск дошёл до зелёных проверок, сработает fallback на `prev["checks_tree"]`; если упал раньше — безопасно выполнится обычный `--continue` с ходом исполнителя.
