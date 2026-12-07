# Tasks

## 1. Переиспользование проверок и быстрое продолжение

- [x] 1.1 Расширить `reuse_green_checks` в `bin/llm-loop` на все режимы запуска (снять ограничение `args.review_only` у `green_run_for(snapshot_tree())`, выполнять атомарный сброс `RUN.update(checks_rc=None, checks_tree=None, checks_log=None, checks_reused_from=None)` перед вызовом `checks(out_dir, name)` в `green_checks()`, обновить подпись в `stats()` на `запусков без повтора проверок` и гейтовые комментарии/докстринги в `bin/llm-loop`), сохранив флаг отключения `reuse_green_checks = false`; добавить тесты в `tests/test_llm_loop.py` на переиспользование при `--skip-impl`, повторный прогон при изменившемся дереве или `reuse_green_checks = false`, цепочку «reuse `checks-0` из A → правка в раунде → реальные зелёные `checks-1` в B (`checks_reused_from == None`) → переиспользование в C указывает на B с заголовком», таймаут/сбой `checks-1` в B после переиспользования `checks-0` из A (в `result.json` запуска B все четыре поля `checks_rc`/`checks_tree`/`checks_log`/`checks_reused_from` равны `None`, а следующий запуск C на исходном дереве ссылается на A без дублирования заголовка) и вывод `запусков без повтора проверок` в `stats()` (`make test`)
- [x] 1.2 Записывать `impl_tree` в `RUN` и `result.json` после штатного `impl` (и обновлять после каждого завершённого `checks-0-fix*`), реализовать пропуск повторного хода `impl` при `--continue` без `--note` для `INFRA`-запусков с `rounds == 0`, непустой `session`, `impl.md`, отсутствием файлов прерванных сессий исполнителя (`*.session.json`, кроме `review-*`/`validate-*`) и совпадением дерева с `impl_tree` (или `checks_tree` при отсутствии `impl_tree` в старых `result.json`), явно задавая `report = write(out_dir, "impl.md", (prev_dir / "impl.md").read_text()) + fixed(prev_notes)` и копируя все `(?:prev-)*checks-0-fix(\d+)\.md` в хронологическом порядке `(-p.name.count("prev-"), int(fix_num))` с префиксом `prev-`; покрыть тестами в `tests/test_llm_loop.py`: продолжение после сбоя проверок с сохранением текста `impl.md` в промпте ревью, `prev-checks-0-fix1.md` и нового `checks-0-fix1.md`, цепочку из двух быстрых `--continue` без потери `prev-prev-checks-0-fix1.md`, продолжение после сбоя ревью (0 вызовов `impl` + 0 вызовов проверок + сохранение `session` для `respond-1`), старый `result.json` без `impl_tree` (пропуск `impl` при совпадении `checks_tree` и обычный ход `impl` при отсутствии обоих хешей), а также обязательный вызов `impl` при `--note`, `OPEN`, грязной правке дерева, пустой `session` и наличии `checks-0-fix1.session.json` (`make test`)

## 2. Отсечка валидации на красных проверках и документация

- [x] 2.1 В цикле раундов `pipeline()` при `rc != 0` после `green_checks` останавливать запуск со статусом `OPEN` (код 1, причина о красных проверках раунда) без вызова валидатора; обновить описание `--continue`, `reuse_green_checks` и раундов в `README.md`, `skills/llm-loop/SKILL.md` и `skills/llm-loop-epic/SKILL.md`, покрыть тестом красный раунд с проверкой: `review-1` вызван ровно один раз, `validate-1` не вызывался (`make test`)

## 3. Итоговая проверка

- [x] 3.1 Прогнать полный набор `make test` и `openspec validate pipeline-fast-resume --strict`, убедиться в нуле ошибок и предупреждений

## Workflow follow-up

- Синхронизировать дельта-спеку и архивировать change (`openspec archive pipeline-fast-resume`) после реализации
- Закоммитить изменения по запросу пользователя (без `Co-Authored-By`)
