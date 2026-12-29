# Spec Delta

## MODIFIED Requirements

### Requirement: Распознавание полных проверок в составных shell-командах check_cmd
`is_full_check()` SHALL снимать `sh -c`/`bash -c`, ведущие `VAR=VAL`/`env`/`timeout`, `then`/`else`/`do` и shell-обвязку (`set`, `if`, `[`, `fi`, `trap`), разбивать `CHECK_CMD` по `&&`/`||`/`;` без отсечения коротких команд и независимо от подстрок в `CHECK_CMD` (вкл. `scripts/check.sh`) распознавать полные `cargo test`/`cargo nextest run` (без селекторов и фильтра), `cargo clippy` (вкл. `-- -D warnings`, строго без `-p`/селекторов/`--fix`) и `pytest` без пути и селекторов.

#### Scenario: Полные проверки распознаются при check_cmd = "bash scripts/check.sh", timeout и clippy -- -D warnings
- **WHEN** `check_cmd = "bash scripts/check.sh"`, а исполнитель запускает `timeout -s KILL 120 cargo clippy --all-targets -- -D warnings`, `RUST_BACKTRACE=1 cargo test --locked`, `cargo nextest run`, `pytest -q` и отдельно точечные `cargo clippy -p my-crate --all-targets -- -D warnings`, `pytest tests/test_one.py -k foo`, `cargo test -p ads-flow test_bar`
- **THEN** первые четыре команды засчитываются в `executor.full_checks`, а все три точечных запуска не засчитываются

#### Scenario: Составной check_cmd с set -e, bash -c, if и короткими командами классифицируется точно
- **WHEN** `check_cmd = "set -e; if [ -f Cargo.toml ]; then cargo deny check && cargo nextest run --workspace; fi"` (или `"bash -c 'set -e; [ ! -d tests ] || pytest tests'"`, или `".venv/bin/pytest -q -n 8"`)
- **THEN** `set -e`, `cargo test -p ads-flow`, `pytest tests/test_one.py` и `pytest -k test_foo` не засчитываются в `executor.full_checks`, а `cargo nextest run --workspace`, `pytest tests` (из `bash -c`) и `pytest -q -n 8` (без пути и селекторов) засчитываются
