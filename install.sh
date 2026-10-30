#!/bin/sh
# Ставит llm-loop глобально симлинками: команда в ~/.local/bin, skills в ~/.claude/skills.
# Обновление = git pull. Переопределить пути: LLM_LOOP_BIN_DIR, LLM_LOOP_SKILLS_DIR.
# Удаление: ./install.sh --uninstall
set -eu
here=$(cd "$(dirname "$0")" && pwd)
bin_dir=${LLM_LOOP_BIN_DIR:-$HOME/.local/bin}
skills_dir=${LLM_LOOP_SKILLS_DIR:-$HOME/.claude/skills}
skills="llm-loop llm-loop-epic"

link() { # источник цель
    if [ -e "$2" ] && [ ! -L "$2" ]; then
        echo "install: $2 уже существует и не симлинк; уберите вручную" >&2
        exit 1
    fi
    ln -sfn "$1" "$2"
    echo "  $2 -> $1"
}

if [ "${1:-}" = "--uninstall" ]; then
    for t in "$bin_dir/llm-loop" $(for s in $skills; do echo "$skills_dir/$s"; done); do
        [ -L "$t" ] && rm "$t" && echo "  удалён $t"
    done
    exit 0
fi

python3 - <<'PY' || { echo "install: нужен python >= 3.11 (tomllib)" >&2; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY
for tool in git opencode claude; do
    command -v "$tool" >/dev/null 2>&1 || echo "install: предупреждение: '$tool' не найден в PATH" >&2
done
mkdir -p "$bin_dir" "$skills_dir"
echo "ставлю:"
link "$here/bin/llm-loop" "$bin_dir/llm-loop"
for s in $skills; do link "$here/skills/$s" "$skills_dir/$s"; done
case ":$PATH:" in *":$bin_dir:"*) ;; *) echo "install: добавьте $bin_dir в PATH" >&2 ;; esac
echo "готово. В проекте: llm-loop init"
