#!/bin/sh
# Ставит llm-loop глобально симлинками: команда в ~/.local/bin, skills llm-loop и llm-loop-epic — в глобальные
# каталоги всех трёх клиентов: ~/.claude/skills, ~/.config/opencode/skills, ~/.gemini/config/skills.
# Обновление = git pull. Переопределить каталоги: LLM_LOOP_BIN_DIR, LLM_LOOP_SKILLS_DIR (один каталог вместо трёх).
# Удаление: ./install.sh --uninstall
set -eu
here=$(cd "$(dirname "$0")" && pwd)
bin_dir=${LLM_LOOP_BIN_DIR:-$HOME/.local/bin}

if [ -n "${LLM_LOOP_SKILLS_DIR:-}" ]; then
    skills_dirs=$LLM_LOOP_SKILLS_DIR
else
    skills_dirs="$HOME/.claude/skills
$HOME/.config/opencode/skills
$HOME/.gemini/config/skills"
fi

link() { # источник цель
    if [ -e "$2" ] && [ ! -L "$2" ]; then
        echo "install: $2 уже существует и не симлинк; уберите вручную" >&2
        exit 1
    fi
    ln -sfn "$1" "$2"
    echo "  $2 -> $1"
}

# Каталоги разделены переводом строки: пробелы внутри пути допустимы.
each_dir() { # команда каталог...
    old_ifs=$IFS
    IFS='
'
    for d in $skills_dirs; do
        if [ -n "$d" ]; then
            "$@" "$d"
        fi
    done
    IFS=$old_ifs
}

unlink_from() {
    for s in llm-loop llm-loop-epic; do
        if [ -L "$1/$s" ]; then
            rm "$1/$s"
            echo "  удалён $1/$s"
        fi
    done
}

if [ "${1:-}" = "--uninstall" ]; then
    if [ -L "$bin_dir/llm-loop" ]; then
        rm "$bin_dir/llm-loop"
        echo "  удалён $bin_dir/llm-loop"
    fi
    each_dir unlink_from
    exit 0
fi

python3 - <<'PY' || { echo "install: нужен python >= 3.11 (tomllib)" >&2; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY
# Достаточно любого из трёх клиентов: остальные могут быть не установлены — предупреждать о них не нужно.
found=0
for tool in claude opencode agy; do
    if command -v "$tool" >/dev/null 2>&1; then
        found=1
    fi
done
if [ "$found" -eq 0 ]; then
    echo "install: не найден ни один из claude, opencode, agy в PATH; установите хотя бы один клиент" >&2
    exit 1
fi
mkdir -p "$bin_dir"
each_dir mkdir -p
echo "ставлю:"
link "$here/bin/llm-loop" "$bin_dir/llm-loop"

link_skills_to() {
    for s in llm-loop llm-loop-epic; do
        link "$here/skills/$s" "$1/$s"
    done
}

each_dir link_skills_to
case ":$PATH:" in *":$bin_dir:"*) ;; *) echo "install: добавьте $bin_dir в PATH" >&2 ;; esac
echo "готово. В проекте: llm-loop init"
